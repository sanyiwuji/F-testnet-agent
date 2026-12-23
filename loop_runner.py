#!/usr/bin/env python3
"""持续运行 100 个子钱包：效果等同于"每个钱包一条每分钟的 cron"，但限制同时运行的进程数（内存有限）。
每个钱包跑一次 `flop_agent.py run --wallet wNNN`（和 run-all 里调用的完全一样），跑完后至少隔 LOOP_INTERVAL_S 秒再跑下一次。
脚本自己判断该不该领水/推理（冷却、retryAfter、先花后领），这里只负责反复调用。
环境变量：FLOP_AGENT_DIR（必填）、LOOP_JOBS（同时运行数，默认 40）、LOOP_INTERVAL_S（默认 60）。
停止：kill $(cat loop_runner.pid)   —— 收到 SIGTERM 后不再启动新的轮次，等进行中的跑完再退出。
"""
import json, os, re, signal, subprocess, sys, threading, time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
AGENT = HERE / "flop_agent.py"
BASE = Path(os.environ["FLOP_AGENT_DIR"]).resolve()
JOBS = int(os.environ.get("LOOP_JOBS", "40"))
INTERVAL = float(os.environ.get("LOOP_INTERVAL_S", "60"))
LOG = HERE / "run-all-100.log"
LOG_MAX = 20 * 1024 * 1024
KEEP = re.compile(r"^(领水|推理|  →|  ⚠|\[跳过\]|错误|Traceback|  File |\w+Error|.*异常|.*失败)")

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


def run_one(name):
    t0 = time.time()
    env = dict(os.environ, PYTHONUNBUFFERED="1")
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
    gap = max(0.5, min(3.0, 900.0 / max(1, len(names))))   # 12-22：第一圈最多约 15 分钟排完
    due = {n: time.time() + i * gap for i, n in enumerate(names)}  # 错开启动，避免同一秒涌向水龙头
    running = set()
    cv = threading.Condition()
    scan = {"t": time.time(), "paused": paused_wallets()}

    def rescan():
        """每 30 秒重新扫描钱包目录：后来加进来的钱包也会被跑到（已有的不受影响）。"""
        if time.time() - scan["t"] < 30:
            return
        scan["t"] = time.time()
        old, scan["paused"] = scan["paused"], paused_wallets()
        if len(old) != len(scan["paused"]):
            log(f"停领的地址 {len(old)} → {len(scan['paused'])} 个（同 IP 已有主力）")
        try:
            for n in wallets():
                if n not in due:
                    due[n] = time.time()
                    log(f"发现新钱包 {n}，加入轮转")
        except OSError:
            pass

    def worker():
        while not stop.is_set():
            with cv:
                pick = None
                while not stop.is_set():
                    rescan()
                    t = time.time()
                    ready = [n for n in due if n not in running and due[n] <= t and n not in scan["paused"]]
                    if ready:
                        pick = min(ready, key=lambda n: due[n])
                        running.add(pick)
                        break
                    nxt = min((due[n] for n in due if n not in running and n not in scan["paused"]), default=t + 5)
                    cv.wait(timeout=max(0.5, min(5, nxt - t)))
                if pick is None:
                    return
            try:
                run_one(pick)
            except Exception as e:  # noqa: BLE001
                log(f"[{pick}] loop_runner 异常：{e!r}")
            with cv:
                running.discard(pick)
                due[pick] = time.time() + INTERVAL
                cv.notify_all()

    def on_term(*_):
        stop.set()
        log("收到停止信号：不再启动新的轮次，等进行中的跑完后退出")
        with cv:
            cv.notify_all()

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    log(f"loop_runner 启动：pid {os.getpid()}，{len(names)} 个钱包，并发 {JOBS}，每个钱包两次运行至少间隔 {INTERVAL:.0f}s")
    ts = [threading.Thread(target=worker, daemon=True) for _ in range(JOBS)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    log("loop_runner 已退出")


if __name__ == "__main__":
    main()
