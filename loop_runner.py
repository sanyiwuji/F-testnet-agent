#!/usr/bin/env python3
"""持续运行全部子钱包：效果等同于"每个钱包一条每分钟的 cron"，但限制同时运行的进程数（内存有限）。
每个钱包跑一次 `flop_agent.py run --wallet wNNN`，跑完后至少隔 LOOP_INTERVAL_S 秒再跑下一次。
脚本自己判断该不该领水/推理（冷却、retryAfter、先花后领），这里只负责反复调用，以及决定先轮到谁。
环境变量：FLOP_AGENT_DIR（必填）、LOOP_JOBS（同时运行数，默认 40）、LOOP_INTERVAL_S（默认 60）。
停止：kill $(cat loop_runner.pid)   —— 收到 SIGTERM 后不再启动新的轮次，等进行中的跑完再退出。

按余额分工（12-29）：agent100/roles-config.json 写 {"enabled": true} 就打开，没有这个文件 = 大家排一条队，和以前一样。
  领水   没领过水、或余额不够开一条通道（< open_min）：领水由 flop_claimer.py 做，这里隔 idle_s 秒看一眼就行，不占推理名额
  养号   余额不到 big：有空名额就做；有钱的在排队时，最多占 grow_share 的名额
  拿凭证 余额到 big：最先轮到
  领水有结果的（light-claims 里 final 的；“票作废、换编号接着领”那种不算）排在所有人前面：不并进记录就既不能花、也不能接着领。还欠续领花费的其次。
  “先攒着”“付不起手续费”的没事可做，也按 idle_s 看一眼；到时间才再试的（infer_retry_after）没到点不叫醒。
  每分钟把各角色的数目写进 agent100/roles.json。
"""
import json, os, re, signal, subprocess, sys, threading, time
from collections import Counter
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
AGENT = HERE / "flop_agent.py"
BASE = Path(os.environ["FLOP_AGENT_DIR"]).resolve()
JOBS = int(os.environ.get("LOOP_JOBS", "40"))
INTERVAL = float(os.environ.get("LOOP_INTERVAL_S", "60"))
QUICK_S = float(os.environ.get("LOOP_QUICK_S", "10"))         # 分工时：这么快就结束 = 上一趟还没跑完（重启调度后常见）或没事可做，5 分钟后再叫
LOG = HERE / "run-all-100.log"
LOG_MAX = 20 * 1024 * 1024
KEEP = re.compile(r"^(领水|推理|  →|  ⚠|\[跳过\]|错误|Traceback|  File |\w+Error|.*异常|.*失败)")
ROLE_DEF = {"big": 20.0, "open_min": 1.8, "grow_share": 0.2, "idle_s": 3600.0, "got_jobs": 20, "idle_jobs": 6, "scan": 10, "jobs": 0}
NOTHING = ("先攒着", "付不起")                        # infer_retry_why 里有这些字 = 等领水或等手续费降，叫醒也没事可做

stop = threading.Event()
lock = threading.Lock()


def log(line):
    with lock:
        try:
            if LOG.exists() and LOG.stat().st_size > LOG_MAX:
                os.replace(LOG, LOG.with_suffix(".log.1"))
        except OSError:
            pass
        for i in range(6):   # 12-22：日志文件偶尔被别的程序占着（Windows 上报 PermissionError），重试几次；实在写不进就丢这一行，不能让工人线程死掉
            try:
                with open(LOG, "a", encoding="utf-8") as f:
                    f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {line}\n")
                break
            except OSError:
                time.sleep(0.05 * (i + 1))


def wallets():
    root = BASE / "wallets"
    return sorted(d.name for d in root.iterdir() if d.is_dir() and (d / "wallet.json").exists())


def paused_wallets():
    """12-23：ip-plan.json 里停掉的地址（同一个 IP 已有能用的主力）：不启动它们，省 CPU 和并发。文件没有、没开或超过 3 小时没更新 = 都照常跑。"""
    try:
        if not json.loads((BASE / "ip-plan-config.json").read_text("utf-8")).get("enabled"):
            return set()
        d = json.loads((BASE / "ip-plan.json").read_text("utf-8"))
        return set(d.get("paused") or ()) if 0 <= time.time() - float(d.get("at") or 0) < 3 * 3600 else set()
    except (OSError, ValueError, TypeError, AttributeError):
        return set()


def role_config():
    """agent100/roles-config.json。没有、写坏了或 enabled 不是 true 返回 None = 不分工。"""
    try:
        c = json.loads((BASE / "roles-config.json").read_text("utf-8"))
        if not isinstance(c, dict) or c.get("enabled") is not True:
            return None
        out = {k: type(v)(c.get(k, v)) for k, v in ROLE_DEF.items()}
        out["grow_share"] = min(1.0, max(0.0, out["grow_share"]))
        out["idle_s"] = max(INTERVAL, out["idle_s"])
        out["idle_jobs"], out["got_jobs"] = max(1, out["idle_jobs"]), max(1, out["got_jobs"])
        return out
    except (OSError, ValueError, TypeError):
        return None


def slot_count():
    try:
        return int((BASE / "session-slots.txt").read_text("utf-8").strip())
    except (OSError, ValueError):
        pass
    v = os.environ.get("FLOP_SESSION_SLOTS") or ""
    return int(v) if v.isdigit() and int(v) else max(1, JOBS - 8)


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _when(v):
    try:
        return datetime.fromisoformat(v).timestamp() if v else 0.0
    except (TypeError, ValueError):
        return 0.0


class Roles:
    """每个钱包现在该干什么：只读本地的 status/*.json（主脚本每轮结束时写的），文件没变就不重读。"""
    def __init__(self):
        self.st, self.sig, self.inbox, self.box, self.wait, self.at = {}, {}, {}, {}, set(), 0.0

    def refresh(self, force=False):
        t = time.time()
        if not force and t - self.at < 5:
            return
        self.at = t
        try:
            for e in os.scandir(BASE / "status"):
                if e.name.endswith(".json"):
                    self.read(e.name[:-5], e.stat())
        except OSError:
            pass
        box, inbox, wait = {}, {}, set()
        try:                                                     # 领水程序手上的钱包（正在领的 + 排着要领的）
            d = json.loads((BASE / "light-claim.json").read_text("utf-8"))
            busy = set(d.get("wallets") or ()) if t - _num(d.get("at")) < 600 else None
        except (OSError, ValueError, AttributeError, TypeError):
            busy = None
        try:
            for e in os.scandir(BASE / "light-claims"):          # 名字.nonce.json；final 才是有结果了，别的还在排队
                if not e.name.endswith(".json"):
                    continue
                x = e.stat()
                sig = (x.st_mtime_ns, x.st_size)
                old = self.box.get(e.name)
                if not old or old[0] != sig:
                    try:
                        d = json.loads(Path(e.path).read_text("utf-8"))
                        old = (sig, d.get("final") is True, (d.get("rec") or {}).get("reason") == "nonce_502")
                    except (OSError, ValueError, AttributeError):
                        continue
                box[e.name] = old
                n = e.name.split(".")[0]
                # nonce_502 = 这张票作废、领水程序已经换了新编号接着领，每小时几百条：不急，下次轮到时一起并；它不在领了才要马上并（不并就不会再选它）
                if old[1] and not (old[2] and (busy is None or n in busy)):
                    inbox[n] = max(inbox.get(n, 0.0), x.st_mtime)
        except OSError:
            pass
        try:
            for e in os.scandir(BASE / ".first-spend-wait"):
                if t - e.stat().st_mtime < 1800:
                    wait.add(e.name)
        except OSError:
            pass
        self.box, self.inbox, self.wait = box, inbox, wait

    def read(self, name, s=None):
        p = BASE / "status" / f"{name}.json"
        try:
            s = s or p.stat()
            sig = (s.st_mtime_ns, s.st_size)
            if self.sig.get(name) == sig:
                return
            d = json.loads(p.read_text("utf-8"))
            b, was = d.get("balance"), self.st.get(name)
            blind = b is None and d.get("stage") != "new"        # 12-30：节点断了一下、这轮没读到余额：不是没钱。按上次读到的算，尽快再跑一次；以前当成 0，有几十 FLOP 的钱包会被晾两小时
            self.st[name] = {"bal": _num(b) if not blind else was["bal"] if was else 0.0, "blind": blind, "new": d.get("stage") == "new", "gap": _num(d.get("gap")), "retry": _when(d.get("infer_retry_after")),
                             "idle": any(x in str(d.get("infer_retry_why") or "") for x in NOTHING)}
            self.sig[name] = sig
        except (OSError, ValueError, AttributeError):
            pass                                                 # 正在被改写：下次再读

    def of(self, name, cfg):
        s = self.st.get(name)
        if s is None:
            return "养号"                                        # 还没有状态文件（新钱包）：先跑一次再说
        if s["new"] or s["bal"] < cfg["open_min"]:
            return "养号" if s.get("blind") else "领水"
        return "拿凭证" if s["bal"] >= cfg["big"] else "养号"


def choose(names, due, last, running, roles, cfg, t, slots):
    """从到点的钱包里挑下一个。返回 (名字, 这一趟算什么) 或 (None, None)。running = {名字: (算什么, 开始时间)}，last = {名字: 上一趟什么时候结束}。"""
    act, young = Counter(), 0
    for k, a in running.values():
        act[k] += k not in ("到账", "看一眼") or t - a < 150     # 到账的并完账、看一眼的看完，都可能接着推理，跑很久：只数刚开始的
        young += k in ("拿凭证", "养号", "欠花费") and t - a < 60
    got, owe, big, grow, idle = [], [], [], [], []
    for n in names:
        if n in running or due[n] > t:
            continue
        m = roles.inbox.get(n)
        if m is not None and (m > last.get(n, 0.0) - 60 or t - last.get(n, 0.0) > 900):      # 跑过一趟还在（并不进去）：别一直叫，15 分钟一次
            got.append(n)
            continue
        k, s = roles.of(n, cfg), roles.st.get(n)
        if k == "领水" or (s and s["idle"]):
            if t - last.get(n, 0.0) >= cfg["idle_s"]:
                idle.append(n)                                   # 没事可做的：隔一阵看一眼（回收到期的托管、更新余额）
        elif not s or s["retry"] <= t:
            (owe if s and (n in roles.wait or s["gap"] > 0) else big if k == "拿凭证" else grow).append(n)

    def first(L):
        return min(L, key=lambda n: due[n])
    if got and act["到账"] < cfg["got_jobs"]:                    # 刚启动时可能攒了一两百个：别一下全放出去
        return min(got, key=roles.inbox.get), "到账"
    if idle and act["看一眼"] < cfg["idle_jobs"]:
        n = min(idle, key=lambda n: last.get(n, 0.0))
        if act["看一眼"] == 0 or t - last.get(n, 0.0) >= 1.5 * cfg["idle_s"] or not (owe or big or grow):
            return n, "看一眼"
    if young < (cfg["scan"] or max(4, slots // 8)):              # 正在找矿工、抢名额的够多了：再叫也抢不到，白跑一趟
        if owe:
            return first(owe), "欠花费"
        if grow and (not big or act["养号"] < cfg["grow_share"] * slots):
            return first(grow), "养号"
        if big:
            return first(big), "拿凭证"
    return None, None


def next_due(kind, took, s, miss, t):
    """分工时，这个钱包最早什么时候再叫。返回 (时间, 连着白跑了几趟)。
    白跑 = 叫去推理、两分半内就结束、脚本又没说多久后再试（还有没结算的通道、卡住的通道太多……）：间隔 2、4、8、16 分钟，最多 30 分钟。"""
    if took < QUICK_S:
        return t + 300, miss
    if kind in ("欠花费", "养号", "拿凭证") and took < 150 and not (s and (s["retry"] > t or s["idle"])):
        return t + min(1800.0, INTERVAL * 2 ** min(miss + 1, 6)), miss + 1
    return t + INTERVAL, 0


def run_one(name, slots=0):
    t0 = time.time()
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    if slots > 1:                                                # 分工时欠续领花费的本来就先叫，不用再给它们留一排空名额（实测会空着 5 个）：最多留 1 个
        env.setdefault("FLOP_EXTRA_MIN_SLOTS", str(slots - 1))
    # Windows: CREATE_NO_WINDOW (0x08000000). A detached loop_runner has no console;
    # spawning without this flag makes Windows attach a new console (conhost/OpenConsole)
    # and the child hangs before python313.dll even loads.
    # Non-Windows: start_new_session so stopping loop_runner does not kill in-flight inference.
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {"start_new_session": True}
    p = subprocess.Popen([sys.executable, "-u", str(AGENT), "run", "--wallet", name], cwd=str(HERE), env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                         **kw)
    kept = []
    for line in p.stdout:
        line = line.rstrip("\n")
        if KEEP.match(line):
            kept.append(line)
    rc = p.wait()
    for line in kept:
        log(f"[{name}] {line}")
    log(f"[{name}] ---- 本次结束 rc={rc} 用时 {time.time() - t0:.0f}s")


def main():
    try:
        os.setsid()  # 脱离启动它的终端/会话（Windows 没有此函数）
    except (OSError, AttributeError):
        pass
    names = wallets()
    gap = max(0.5, min(3.0, 900.0 / max(1, len(names))))   # 12-22：第一圈最多约 15 分钟排完（原来固定 3 秒一个，钱包多时要一个多小时）
    t0 = time.time()
    due = {n: t0 + i * gap for i, n in enumerate(names)}  # 错开启动，避免同一秒涌向水龙头
    running, last, miss = {}, {}, {}
    cv = threading.Condition()
    scan = {"t": t0, "paused": paused_wallets(), "cfg": role_config(), "slots": slot_count(), "out": 0.0, "bad": 0, "gone": set(), "told": 0}
    roles = Roles()
    if scan["cfg"]:
        roles.refresh(True)
        for i, n in enumerate(names):                        # 分工时不用排第一圈：到点的先跑；没事可做的在 idle_s 里摊开看
            due[n] = t0 + min(i * 0.05, 30)
            last[n] = t0 - scan["cfg"]["idle_s"] * (i % 97) / 97.0

    def rescan():
        """每 30 秒重新扫描钱包目录：后来加进来的钱包也会被跑到（已有的不受影响）。"""
        if time.time() - scan["t"] < 30:
            return
        scan["t"] = time.time()
        old, scan["paused"] = scan["paused"], paused_wallets()
        if len(old) != len(scan["paused"]):
            log(f"停领的地址 {len(old)} → {len(scan['paused'])} 个（同 IP 已有主力）")
        was, scan["cfg"], scan["slots"] = scan["cfg"], role_config(), slot_count()
        if bool(was) != bool(scan["cfg"]):
            log("按余额分工：" + ("打开" if scan["cfg"] else "关闭，恢复大家排一条队"))
        try:
            cur = set(wallets())
            for n in cur:
                if n not in due:
                    due[n] = time.time()
                    log(f"发现新钱包 {n}，加入轮转")
            gone = {n for n in due if n not in cur}              # 12-29：搬到别的电脑去的（目录或 wallet.json 不在了）：不再启动；搬回来自动恢复
            if len(gone) != scan["told"]:
                log(f"搬走的钱包 {scan['told']} → {len(gone)} 个，不再启动")
            scan["gone"], scan["told"] = gone, len(gone)
        except OSError:
            pass

    def publish(cfg, t):
        """每分钟把分工写出来，给汇报和监控看。"""
        if t - scan["out"] < 60:
            return
        scan["out"] = t
        C, B = Counter(), Counter()
        for n in due:
            if n in scan["gone"]:
                continue
            if n in scan["paused"]:
                C["停着"] += 1
                continue
            r = roles.of(n, cfg)
            C[r] += 1
            B[r] += roles.st.get(n, {}).get("bal", 0)
        d = {"at": t, "count": dict(C), "balance": {k: round(v, 1) for k, v in B.items()}, "running": dict(Counter(r for r, _ in running.values())), "slots": scan["slots"], "cfg": cfg}
        try:
            p = BASE / "roles.json"
            q = p.with_name("roles.json.tmp")
            q.write_text(json.dumps(d, ensure_ascii=False), "utf-8")
            os.replace(q, p)
        except OSError:
            pass

    def limit():
        return (scan["cfg"] or {}).get("jobs") or JOBS

    def pick(t):
        """挑一个；刚被搬走的（还没轮到 30 秒一次的检查）跳过，重新挑。"""
        while True:
            n, k = pick_one(t)
            if n is None or (BASE / "wallets" / n / "wallet.json").exists():
                return n, k
            scan["gone"].add(n)

    def pick_one(t):
        """返回 (名字, 角色)；都没到点返回 (None, None)。分工出错就按老办法排。"""
        cfg = scan["cfg"]
        if len(running) >= limit():
            return None, None
        live = [n for n in due if n not in scan["paused"] and n not in scan["gone"]]
        if cfg:
            try:
                roles.refresh()
                publish(cfg, t)
                return choose(live, due, last, running, roles, cfg, t, scan["slots"])
            except Exception as e:  # noqa: BLE001
                scan["bad"] += 1
                if scan["bad"] <= 5:
                    log(f"按余额分工出错，这次按老办法排：{e!r}")
        ready = [n for n in live if n not in running and due[n] <= t]
        return (min(ready, key=lambda n: due[n]), "轮到") if ready else (None, None)

    def worker():
        while not stop.is_set():
            with cv:
                name = None
                while not stop.is_set():
                    rescan()
                    t = time.time()
                    name, role = pick(t)
                    if name is not None:
                        running[name] = (role, t)
                        break
                    full = len(running) >= limit()
                    if full or scan["cfg"]:                    # 满了等别人跑完叫醒；分工时没有合适的，2 秒后再看
                        cv.wait(timeout=5 if full else 2)
                        continue
                    nxt = min((due[n] for n in due if n not in running and n not in scan["paused"] and n not in scan["gone"]), default=t + 5)
                    cv.wait(timeout=max(0.5, min(5, nxt - t)))
                if name is None:
                    return
            t1 = time.time()
            try:
                run_one(name, scan["slots"] if scan["cfg"] else 0)
            except Exception as e:  # noqa: BLE001
                log(f"[{name}] loop_runner 异常：{e!r}")
            with cv:
                running.pop(name, None)
                last[name] = t = time.time()
                due[name] = t + INTERVAL
                if scan["cfg"]:
                    roles.read(name)
                    due[name], miss[name] = next_due(role, t - t1, roles.st.get(name), miss.get(name, 0), t)
                cv.notify_all()

    def on_term(*_):
        stop.set()
        log("收到停止信号：不再启动新的轮次，等进行中的跑完后退出")
        with cv:
            cv.notify_all()

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    n_thr = max(JOBS, int((scan["cfg"] or {}).get("jobs") or 0), 100)      # 真正同时跑几个由 pick_one 里的上限管；多开的线程只是等着，以后改 jobs 不用重启
    log(f"loop_runner 启动：pid {os.getpid()}，{len(names)} 个钱包，并发 {limit()}，每个钱包两次运行至少间隔 {INTERVAL:.0f}s"
        + ("，按余额分工" if scan["cfg"] else ""))
    ts = [threading.Thread(target=worker, daemon=True) for _ in range(n_thr)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    log("loop_runner 已退出")


if __name__ == "__main__":
    main()
