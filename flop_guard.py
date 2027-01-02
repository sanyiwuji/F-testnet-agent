#!/usr/bin/env python3
"""FLOP 脚本的自检自修：按“正常标准”每 10 分钟查一次，发现不对自己修，修不了的记下来等人或 agent 查。说明见 docs/self-check.md。

由 flop_agent.py 自动拉起（agent100/guard-config.json 里 "enabled": true 才启用，默认关），常驻一个进程。
  1. 按标准给每项指标打 正常 / 注意 / 异常；
  2. 命中下面的已知问题就自动修，能退回的修完隔一段时间复查，没好就退回去；
  3. 修不了的记进 need（“要查”）。

能自动做的只有这些：
  · 配置文件写坏了 → 换回上一次能用的；
  · 新换的脚本一跑就报错、或做成率断崖下跌 → 换回上一个好版本；
  · 调度程序意外退出超过 20 分钟 → 重新启动（收到停止信号的不管）；
  · 差矿工先停用、好矿工别误停：失败多而且产出低的、收了钱几乎不出凭证的先停，6 小时后自动恢复；
  · 某家矿工一开“连接保活”就连不上 → 对它不用保活；是自己程序的问题造成的旧失败，不算那家矿工的；
  · 名额空着太多 → 放宽停用；Windows 内存快满 → 临时少开几个名额，缓过来再加回去（不超过原来的数）；
  · Mac 内存还宽裕、名额又一直满着 → 每半小时加 2 个，最多加到 guard-config.json 的 "slots_max"（没写 = 不加）；内存紧了马上减 4 个；
  · 小费上限低于行情 → 在 tip_hard_max 以内抬一点。
绝不做：碰钱包 / 密码 / 代理文件、换 IP、转 FLOP、结束任何进程、改押金上限。不联网。

文件（都在 agent100）：guard-config.json 开关和标准线；guard-state.json 最新结果，汇报和监控网页读它；guard-lists.json 给 flop_agent.py 用的
停用名单和最近价钱；guard-log.jsonl 每次修了什么；guard/good 上一个好版本。
只看不修：放一个空文件 agent100/guard-off。关掉：guard-config.json 写 "enabled": false。

命令：python3 flop_guard.py agent100 --dry        现在查一次，只看不修
      python3 flop_guard.py agent100 --baseline   按自己最近 3 天的数据算标准线，照着填进 guard-config.json 的 lines
"""
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
IS_WIN = os.name == "nt"
VERSION = 8
IS_MAC = sys.platform == "darwin"
H = 3600.0
SHARED_SUFFIX = ("sslip.io", "nip.io", "duckdns.org", "ts.net", "trycloudflare.com", "ngrok.io", "ngrok-free.app", "ngrok.app", "dedyn.io",
                 "ddns.net", "github.io", "gradio.live", "runpod.net", "vast.ai")
CODE = ("flop_agent.py", "flop_multiturn.mjs", "flop_claimer.py")
CONF = ("mt-overrides.json", "ip-plan-config.json", "light-claim-config.json", "session-slots.txt", "guard-config.json", "dash-push.json")
# 标准线：[正常线, 异常线]。voucher = 每个名额每小时的凭证；claims = 3 小时领水次数，不写就按钱包数估。
# 每台电脑的钱包和余额不一样，跑几天后用 --baseline 算出自己的，写进 guard-config.json 的 lines
LINES = {"voucher": [0.25, 0.12], "ok_rate": [0.65, 0.55], "waste": [0.35, 0.45], "inblock": [0.70, 0.50], "slots": [0.88, 0.70], "claims": None, "vpf": [0.025, 0.015], "pre": [0.35, 0.5]}


# ---------------------------------------------------------------- 小工具
def jload(p, d=None):
    try:
        return json.loads(Path(p).read_text("utf-8-sig"))
    except (OSError, ValueError):
        return d


def replace(a, b):
    for i in range(8):                       # Windows 上目标文件偶尔正被别的进程读着
        try:
            return os.replace(a, b)
        except PermissionError:
            time.sleep(0.1 * (i + 1))
    os.replace(a, b)


def jsave(p, obj, indent=None):
    p = Path(p)
    t = p.with_name(p.name + f".{os.getpid()}.tmp")
    t.write_text(json.dumps(obj, ensure_ascii=False, indent=indent) + "\n", "utf-8")
    replace(t, p)


def ts(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def bj(t):
    return time.strftime("%m-%d %H:%M", time.gmtime(t + 8 * H))


def md5(p):
    try:
        return hashlib.md5(Path(p).read_bytes()).hexdigest()
    except OSError:
        return None


def mtime(p):
    try:
        return os.path.getmtime(p)
    except OSError:
        return 0.0


def house(url):
    """矿工那一家（和 flop_agent.py 的 house_key 一样）。"""
    h = (urllib.parse.urlsplit(str(url or "")).hostname or "").lower().split(".")
    if len(h) < 2:
        return ""
    n = 3 if (len(h) >= 3 and len(h[-1]) == 2 and h[-2] in ("com", "co", "net", "org", "gov")) or ".".join(h[-2:]) in SHARED_SUFFIX else 2
    return ".".join(h[-n:])


def pid_alive(pid):
    if not pid:
        return False
    if IS_WIN:
        import ctypes
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = ctypes.c_void_p
        h = k.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        code = ctypes.c_ulong()
        k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
        k.CloseHandle(ctypes.c_void_p(h))
        return code.value == 259
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def mem_left():
    """Windows：(还能再申请的内存占总额的比例, 物理内存还剩几 GB)；别的系统返回 None。
    分页文件由系统自动管理时会自己变大（最多 3 倍内存、且不超过所在盘的八分之一），把还能扩的也算进去，不然快到当前上限就误报。"""
    if not IS_WIN:
        return None
    try:
        import ctypes
        import winreg

        class M(ctypes.Structure):
            _fields_ = [("n", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(k, ctypes.c_ulonglong) for k in ("tp", "ap", "tc", "ac", "tv", "av", "x")]
        m = M()
        m.n = ctypes.sizeof(M)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)) or not m.tc:
            return None
        cap = m.tc
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management") as k:
            pf = " ".join(winreg.QueryValueEx(k, "PagingFiles")[0])
        if "?:" in pf:
            c = shutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
            cap = max(cap, min(m.tp + min(3 * m.tp, c.total // 8), m.tc + max(0, c.free - 20 * 2 ** 30)))
        return (cap - (m.tc - m.ac)) / cap, m.ap / 2 ** 30
    except Exception:  # noqa: BLE001
        return None


def slots_of(cfg):
    """推理名额：guard-config.json 的 slots；没写就按启动参数算（FLOP_SESSION_SLOTS，或 LOOP_JOBS − 8）。"""
    for v in (cfg.get("slots"), os.environ.get("FLOP_SESSION_SLOTS"), num(os.environ.get("LOOP_JOBS")) - 8):
        if num(v) >= 1:
            return int(num(v))
    return 12


def mac_mem():
    """macOS：{gb 总内存, free 系统说的剩余比例, lv 压力（1 正常 2 偏高 4 很高）, swap 用掉的交换 GB}；读不到返回 None。
    闲着的推理进程会被系统压缩、换出，看“还空多少”没有意义，要看系统自己算的剩余比例和压力。"""
    if not IS_MAC:
        return None
    try:
        def out(*c):
            return subprocess.run(c, capture_output=True, text=True, timeout=15).stdout
        a = out("/usr/sbin/sysctl", "-n", "hw.memsize", "kern.memorystatus_vm_pressure_level", "vm.swapusage").splitlines()
        w = re.search(r"used = ([\d.]+)M", a[2])
        f = re.search(r"free percentage:\s*(\d+)%", out("/usr/bin/memory_pressure", "-Q"))
        return {"gb": round(int(a[0]) / 2 ** 30), "lv": int(a[1]), "swap": round(float(w[1]) / 1024, 1), "free": int(f[1]) / 100}
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- 读数据
def kind(x):
    """一条推理记录是哪种结果。"""
    if x.get("ok"):
        m = x.get("mt") if isinstance(x.get("mt"), dict) else {}
        if m.get("gn") is not None and num(m["gn"]) * 2e-8 < 0.02 and num(x.get("net_spent")) > 2.5:
            return "dud"                     # 钱收了、几乎没给凭证：不算做成
        return "ok"
    e = x.get("error")
    m = str(e.get("message") if isinstance(e, dict) else e or "")
    t = (x.get("mt") or {}).get("turns") or 0
    if any(k in m for k in ("OfferNonceUsed", "FullyReserved", "OfferExpired")):
        return "rej"                         # 被别人抢先 / 矿工满了
    if "offer open" in m:
        return "noblk"                       # 交易没排进区块
    if "cooperative settlement" in m:
        return "nosettle"                    # 做完没结算
    if "channel 0x" in m:
        return "noconn" if not t or "handshake" in m else "broke"
    return "none"                            # 没开通道（没有报价等）


class Fleet:
    """把所有钱包最近 72 小时的记录读进来。只读 settlements.json / last-claim.json / run.log 末尾，不碰钱包和密码文件。"""

    def __init__(self, base, now=None):
        self.base, self.now = Path(base), now or time.time()
        c, d = jload(self.base / "ip-plan-config.json", {}) or {}, jload(self.base / "ip-plan.json", {}) or {}
        self.paused = set(d.get("paused") or ()) if isinstance(c, dict) and c.get("enabled") and isinstance(d, dict) else set()
        self.rec, self.live, self.claims, self.balance, self.wallets, self.waiting = [], 0, 0, 0.0, 0, Counter()
        self.due = 0.0                       # 已经花够、下次领水能领到的合计（2 × 上次领水后付给矿工的，最少 10，最多到官方的 24 小时上限）
        cap = num((jload(self.base / "claim-rules.json", {}) or {}).get("cap")) or 100.0
        for p in glob.glob(str(self.base / "wallets" / "*")):
            if not os.path.exists(os.path.join(p, "wallet.json")) or os.path.basename(p) in self.paused:
                continue
            self.wallets += 1
            last, n0 = 0.0, len(self.rec)
            sp = os.path.join(p, "settlements.json")
            if mtime(sp) > self.now - 73 * H:
                for x in jload(sp, []) or []:
                    if not isinstance(x, dict):
                        continue
                    b = ts(x.get("time"))
                    if b > self.now:
                        continue
                    last = max(last, b)
                    if b < self.now - 72 * H:
                        continue
                    mt = x.get("mt") if isinstance(x.get("mt"), dict) else {}
                    k = kind(x)
                    v = (num(mt.get("gn")) * 2e-8 if mt.get("gn") is not None else num(x.get("voucher_delta"))) if k == "ok" else 0.0
                    e = x.get("error")
                    msg = str(e.get("message") if isinstance(e, dict) else e or "") + " " + str(mt.get("error") or "")
                    self.rec.append({"m": re.sub(r"0x[0-9a-f]{8,}|https?://\S+", "…", msg).strip()[:80] if k == "none" else "",      # 开单前就失败的：留下是什么报错
                                     "c": max(0.0, num(x.get("net_spent"))), "a": max(ts(x.get("started") or x.get("time")), b - 2 * H), "b": b, "k": k, "h": house(x.get("endpoint")), "v": v,
                                     "p": num(x.get("minerPaid")) if x.get("ok") or x.get("counts_as_spend") else 0.0, "h2": bool(mt.get("h2")) and mt.get("ab") != "base", "x4": bool(re.search(r"session/\w+ → 4\d\d", msg)) and "401" not in msg})
            a = mtime(os.path.join(p, "mt-cfg.json"))
            if a > last and self.now - max(a, mtime(os.path.join(p, "mt-stats.json"))) < 2700:
                self.live += 1
            lc = jload(os.path.join(p, "last-claim.json"), {}) or {}
            ls = lc.get("last_success") if isinstance(lc, dict) else None
            if isinstance(ls, dict) and self.now - 3 * H < ts(ls.get("time") or ls.get("at") or ls.get("t")) <= self.now:
                self.claims += 1
            lt = ts(ls.get("time") or ls.get("at") or ls.get("t")) if isinstance(ls, dict) else 0.0
            paid = sum(r["p"] for r in self.rec[n0:] if r["b"] > lt) if lt else 0.0
            if paid >= 0.5:
                self.due += min(cap, max(10.0, 2 * paid))
            try:
                with open(os.path.join(p, "run.log"), "rb") as f:
                    f.seek(0, 2)
                    f.seek(max(0, f.tell() - 5000))
                    s = f.read().decode("utf-8", "replace")
                b = re.findall(r"当前余额：([\d.]+)", s)
                self.balance += num(b[-1]) if b else 0.0
            except OSError:
                pass

    def window(self, a, b):
        """[a, b) 这段时间的指标。名额时间按重叠算。"""
        HR, N, v, sp = Counter(), Counter(), 0.0, 0.0
        for r in self.rec:
            o = min(r["b"], b) - max(r["a"], a)
            if o > 0:
                HR[r["k"]] += o / H
            if a < r["b"] <= b:
                N[r["k"]] += 1
                v += r["v"]
                sp += r["c"]
        op = N["ok"] + N["nosettle"] + N["noconn"] + N["broke"] + N["dud"]
        tr = op + N["noblk"] + N["rej"]
        tot = sum(HR.values())
        return {"v_h": v / ((b - a) / H), "opened": op, "tried": tr, "ok": N["ok"], "ok_rate": N["ok"] / op if op else None,
                "waste": (HR["nosettle"] + HR["noconn"] + HR["broke"] + HR["dud"]) / tot if tot else None, "inblock": (tr - N["noblk"]) / tr if tr else None,
                "rej": N["rej"] / tr if tr else None, "slot_h": tot, "y": v / tot if tot else None, "spent": sp, "vpf": v / sp if sp > 1 else None, "n": N}

    def houses(self, hours=6):
        """每一家近 6 小时：[坏, 成, 名额小时, 凭证]，和全队每名额小时的平均。"""
        D, tv, th, tc = defaultdict(lambda: [0, 0, 0.0, 0.0, 0.0]), 0.0, 0.0, 0.0
        for r in self.rec:
            if r["b"] <= self.now - hours * H or not r["h"]:
                continue
            d = D[r["h"]]
            d[0] += r["k"] in ("nosettle", "noconn", "dud")
            d[1] += r["k"] == "ok"
            d[2] += (r["b"] - r["a"]) / H
            d[3] += r["v"]
            d[4] += r["c"]
            tv, th, tc = tv + r["v"], th + (r["b"] - r["a"]) / H, tc + r["c"]
        self.vpf6 = tv / tc if tc > 100 else 0.0          # 全队每 FLOP 换到的凭证
        P = defaultdict(lambda: [0, 0.0, 0.0])            # 每家最近的价钱：真开成通道的条数、凭证、花掉的
        for r in self.rec:
            if r["b"] > self.now - hours * H and r["h"] and r["k"] in ("ok", "dud", "nosettle", "noconn", "broke"):
                x = P[r["h"]]
                x[0], x[1], x[2] = x[0] + 1, x[1] + r["v"], x[2] + r["c"]
        self.price = {h: [x[0], round(x[1], 4), round(x[2], 2)] for h, x in P.items()}
        self.vses = sum(x[1] for x in P.values()) / max(1, sum(x[0] for x in P.values()))
        return dict(D), tv / max(th, 1.0)


def judge_houses(D, avg, strict=False, vpf=0.0):
    """哪几家先停用。strict = 名额空着太多，只停最差的。先验：每家先算 1 小时 / 8 FLOP 的平均水平，样本少时不会因为一两次就停。
    vpf = 全队每 FLOP 凭证：钱收得快、几乎不出凭证的（占名额时间很少，按时间看不出来）按这个停。"""
    out = {}
    for h, (bad, ok, hrs, v, c) in D.items():
        rate, y, f = bad / max(bad + ok, 1), (v + avg) / (hrs + 1.0), (v + 8 * vpf) / (c + 8.0)
        slow = bad >= 2 and rate >= (0.7 if strict else 0.4) and (y < (0.4 if strict else 0.8) * avg or (vpf > 0 and f < 0.5 * vpf))
        dear = vpf > 0 and c >= 25 and f < (0.15 if strict else 0.3) * vpf
        if slow or dear:
            out[h] = {"bad": bad, "ok": ok, "y": round(v / max(hrs, 0.01), 3), "c": round(c), "why": "钱收了几乎不出凭证" if dear and not (bad >= 2 and y < 0.8 * avg) else "老是不结算或接不上"}
    return out


def runner_state(base, now):
    """调度程序：活着没有、日志多久没动、是不是有人特意停的、最近 15 分钟每轮有没有报错。"""
    log, r = HERE / "run-all-100.log", {"alive": None, "age": None, "asked": False, "runs": 0, "bad": 0, "clid": 0}
    try:
        r["alive"] = pid_alive((HERE / "loop_runner.pid").read_text("ascii", "ignore").strip().split()[0])
    except (OSError, IndexError, ValueError):
        pass
    # Windows 上只能用 Stop-Process 停，日志里不会留记录：停的时候把 loop_runner.pid 一起删掉，就当是特意停的
    r["nopid"] = r["asked"] = not (HERE / "loop_runner.pid").exists()
    if not log.exists():
        return r
    r["age"] = now - mtime(log)
    try:
        with open(log, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 900_000))
            L = f.read().decode("utf-8", "replace").splitlines()[1:]
    except OSError:
        return r
    end = None
    for s in reversed(L):
        if "loop_runner 启动" in s:
            break
        if "收到停止信号" in s or "loop_runner 已退出" in s:
            r["asked"] = True
            break
    for s in reversed(L):
        try:
            t = time.mktime(time.strptime(s[:19], "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            continue
        end = end or t
        if t < end - 900:
            break
        m = re.search(r"---- 本次结束 rc=(-?\d+)", s)
        if m:
            r["runs"] += 1
            r["bad"] += m.group(1) != "0"
        elif "CLI 版本太旧" in s or "Unsupported runtime" in s:
            r["clid"] += 1
    return r


# ---------------------------------------------------------------- 检查 + 修
class Guard:
    def __init__(self, base, dry=False, now=None):
        self.base, self.now, self.dry = Path(base).resolve(), now or time.time(), dry
        self.cfg = jload(self.base / "guard-config.json", {}) or {}
        self.st = jload(self.base / "guard-state.json", {}) or {}
        self.mem = self.st.get("mem") if isinstance(self.st.get("mem"), dict) else {}      # 跨次记着的东西
        self.items, self.need, self.did = [], [], []
        self.locked = (self.base / "guard-off").exists() or dry
        L = self.cfg.get("lines") if isinstance(self.cfg.get("lines"), dict) else {}
        self.lines = {k: L.get(k, v) for k, v in LINES.items()}
        self.good = self.base / "guard" / "good"

    # —— 记录
    def item(self, key, name, val, lv, note=""):
        self.items.append({"k": key, "n": name, "v": val, "lv": lv, "note": note})
        return lv

    def fix(self, key, what, why, fn, undo=None, cool=H, watch=None):
        """做一次修复：冷却时间内不重复；dry / guard-off 时只记不做。"""
        c = self.mem.setdefault("cool", {})
        if self.now - num(c.get(key)) < cool:
            return False
        if self.locked:
            self.did.append({"t": self.now, "key": key, "what": "（只看不修）" + what, "why": why, "res": "没做"})
            return False
        try:
            r = fn()
        except Exception as e:  # noqa: BLE001
            self.need.append(f"想修“{what}”没成：{type(e).__name__} {str(e)[:120]}")
            c[key] = self.now
            return False
        if r is False:
            return False
        c[key] = self.now
        d = {"t": self.now, "key": key, "what": what, "why": why, "res": "已修，等复查" if watch else "已修", "undo": undo, "watch": watch}
        self.did.append(d)
        self.log({"ev": "fix", **d})
        return True

    def log(self, d):
        if self.dry:
            return
        p = self.base / "guard-log.jsonl"
        try:
            if p.exists() and p.stat().st_size > 2_000_000:
                replace(p, p.with_name("guard-log.jsonl.1"))
            with open(p, "a", encoding="utf-8") as f:
                f.write(json.dumps({"at": bj(self.now), **d}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    # —— 1. 配置文件能不能读
    def check_conf(self):
        for n in CONF:
            p, g = self.base / n, self.good / n
            if not p.exists():
                continue
            try:
                s = p.read_text("utf-8-sig")
                ok = isinstance(json.loads(s), dict) if n.endswith(".json") else 0 < int(s.strip()) < 1000
            except (OSError, ValueError):
                ok = False
            if ok:
                continue
            if g.exists():
                self.fix("conf:" + n, f"{n} 写坏了，换回上一次能用的", "文件内容读不出来，脚本会当它不存在",
                         lambda p=p, g=g: (shutil.copy2(p, str(p) + ".bad"), shutil.copy2(g, str(p) + ".new"), replace(str(p) + ".new", p)) and None, cool=300)
            else:
                self.need.append(f"{n} 写坏了，又没有备份可以换")

    # —— 2. 脚本文件有没有换过、新版好不好
    def files(self):
        return {n: md5(HERE / n) for n in CODE if (HERE / n).exists()}

    def check_code(self, rs, F):
        cur = self.files()
        if self.mem.get("md5") != cur:
            if self.mem.get("md5"):
                self.log({"ev": "code", "files": [n for n in cur if cur[n] != (self.mem.get("md5") or {}).get(n)]})
            self.mem["md5"], self.mem["md5_at"] = cur, self.now
        meta = jload(self.good / "meta.json", {}) or {}
        diff = [n for n in cur if (meta.get("md5") or {}).get(n) not in (None, cur[n]) and (self.good / n).exists()]
        bad = rs["bad"] / rs["runs"] if rs["runs"] >= 15 else 0.0
        lv = self.item("code", "脚本有没有报错", f"{rs['bad']}/{rs['runs']} 轮出错" if rs["runs"] else "-", "r" if bad >= 0.3 else "y" if bad >= 0.05 else "g")
        why = None
        if bad >= 0.3:
            why = f"最近 15 分钟 {rs['bad']}/{rs['runs']} 轮直接报错"
        elif diff and self.now - num(self.mem.get("md5_at")) >= 2 * H:
            t = num(self.mem["md5_at"])
            a, b = F.window(t, self.now), F.window(t - 6 * H, t)
            if a["opened"] >= 20 and b["opened"] >= 20 and (a["ok_rate"] or 0) < 0.25 and (b["ok_rate"] or 0) >= 0.55:
                why = f"换新版后做成率从 {b['ok_rate']:.0%} 掉到 {a['ok_rate']:.0%}"
        if why and diff:
            def back():
                keep = self.base / "guard" / ("bad-" + time.strftime("%m%d-%H%M", time.gmtime(self.now + 8 * H)))
                keep.mkdir(parents=True, exist_ok=True)
                for n in diff:
                    shutil.copy2(HERE / n, keep / n)
                    shutil.copy2(self.good / n, str(HERE / n) + ".new")
                    replace(str(HERE / n) + ".new", HERE / n)
            if self.fix("rollback", "换回上一个好版本：" + "、".join(diff), why, back, cool=6 * H, watch={"m": "code", "after": 1800}):
                self.need.append("新版脚本有问题，已自动换回旧版，要查新版哪里错了")
        elif why:
            self.need.append(f"{why}，但脚本文件没换过，要查原因")
        return lv

    def save_good(self, level):
        """3 小时里没有异常、文件也没动过，就把这一版存成“好版本”。"""
        if self.locked or level == "r" or self.now - num(self.mem.get("md5_at")) < 3 * H or self.now - num(self.mem.get("red_at")) < 3 * H:
            return
        meta = jload(self.good / "meta.json", {}) or {}
        conf = {n: md5(self.base / n) for n in CONF if (self.base / n).exists()}
        if meta.get("md5") == self.mem.get("md5") and meta.get("conf") == conf:
            return
        self.good.mkdir(parents=True, exist_ok=True)
        for n in self.mem.get("md5") or {}:
            shutil.copy2(HERE / n, self.good / n)
        for n in conf:
            shutil.copy2(self.base / n, self.good / n)
        jsave(self.good / "meta.json", {"at": self.now, "when": bj(self.now), "md5": self.mem.get("md5"), "conf": conf})
        self.log({"ev": "good", "md5": self.mem.get("md5")})

    # —— 3. 调度程序
    def check_runner(self, rs):
        age = rs["age"]
        dead = (rs["alive"] is False or rs.get("nopid")) and (age is None or age >= 600)      # 看不到进程、但日志还在动：算活着
        lv = self.item("runner", "调度程序", "没在跑" if dead else "在跑" if (age or 0) < 900 else f"{age / 60:.0f} 分钟没动静", "r" if dead or (age or 0) >= 1800 else "g")
        if not dead:
            self.mem.pop("dead_at", None)
            if lv == "r":
                self.need.append("调度程序还在，但日志半小时没动，要查")
            return lv
        if rs["asked"]:
            self.items[-1]["note"] = "有人特意停的，不自动拉起"
            return lv
        t0 = self.mem.setdefault("dead_at", self.now)
        starts = [t for t in self.mem.get("starts") or [] if self.now - t < 24 * H]
        if self.now - max(t0, self.now - (age or 0)) < 1200 and (age or 0) < 1200:
            return lv                        # 刚停，等 20 分钟
        if len(starts) >= 3:
            self.need.append("调度程序 24 小时里已经自动拉起 3 次还是退出，要查原因")
            return lv

        def go():
            env = dict(os.environ)           # 沿用这次启动时的参数（LOOP_JOBS、FLOP_* 等），代理和密码类的变量在拉起自检时就去掉了
            cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(HERE / "start.ps1")] if IS_WIN else ["/bin/bash", str(HERE / "start.sh")]
            kw = {"creationflags": 0x08000000} if IS_WIN else {"start_new_session": True}
            p = subprocess.run(cmd, cwd=str(HERE), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90, **kw)
            if p.returncode:
                raise RuntimeError(f"启动脚本返回 {p.returncode}")
            self.mem["starts"] = starts + [self.now]
        self.fix("start", "重新启动调度程序", "它意外退出超过 20 分钟，钱包都停着", go, cool=1200, watch={"m": "runner", "after": 900})
        return lv

    # —— 4. 停用名单、保活名单
    def lists(self, F, idle):
        D, avg = F.houses()
        block = judge_houses(D, avg, strict=idle, vpf=self.vpf_of(F))
        old = jload(self.base / "guard-lists.json", {}) or {}
        skip = {h: d for h, d in (old.get("h2_skip") or {}).items() if self.now - num(d.get("at")) < 7 * 24 * H}
        # 是我们自己程序的问题（旧版一开保活就连不上），那一家的旧失败不该记它账上：forget = 这个时间以前的失败不算
        forget = {h: t for h, t in (old.get("forget") or {}).items() if self.now - num(t) < 73 * H}
        since = max(self.now - 48 * H, mtime(HERE / "flop_multiturn.mjs"))
        O = defaultdict(lambda: [0, 0, 0])
        for r in F.rec:
            if r["h2"] and r["b"] <= since and r["k"] in ("ok", "nosettle", "noconn", "broke"):
                o = O[r["h"]]
                o[0] += 1
                o[1] += r["k"] == "ok"
                o[2] += r["x4"]
        for h, (n, ok, x4) in O.items():
            if h not in forget and n >= 4 and ok == 0 and x4 >= 3 and since > self.now - 48 * H + 1:
                if self.fix("forget:" + h, f"{h} 的旧失败不算了，重新给它机会", f"换新版以前开成 {n} 次全没做成，{x4} 次是我们发的请求有问题", lambda: None, cool=24 * H):
                    forget[h] = round(since)
        S = defaultdict(lambda: [0, 0, 0])
        for r in F.rec:
            if r["h2"] and r["a"] > since and r["k"] in ("ok", "nosettle", "noconn", "broke"):
                s = S[r["h"]]
                s[0] += 1
                s[1] += r["k"] == "ok"
                s[2] += r["x4"]
        for h, (n, ok, x4) in S.items():
            if h not in skip and n >= 4 and ok == 0 and x4 >= 3:
                if self.fix("h2:" + h, f"对 {h} 不用连接保活", f"开着保活开成 {n} 次、一次没做成，{x4} 次是请求被它拒绝", lambda: None, cool=24 * H):
                    skip[h] = {"at": self.now, "n": n}
                    forget[h] = round(self.now)      # 之前的失败是保活害的，不算它的
        if not self.locked:
            jsave(self.base / "guard-lists.json", {"at": self.now, "block": block, "h2_skip": skip, "forget": forget, "avg": round(avg, 3), "strict": idle,
                                                         "price": getattr(F, "price", {}), "vpf": round(getattr(F, "vpf6", 0.0), 5), "vses": round(getattr(F, "vses", 0.0), 5)})
        new, gone = sorted(set(block) - set(old.get("block") or {})), sorted(set(old.get("block") or {}) - set(block))
        if new or gone:
            self.log({"ev": "house", "stop": {h: block[h] for h in new}, "back": gone})
        big = sorted(((h, d) for h, d in D.items() if d[2] >= 3), key=lambda z: -z[1][2])[:8]
        self.top = [{"h": h, "bad": d[0], "ok": d[1], "hrs": round(d[2], 1), "y": round(d[3] / max(d[2], .01), 3), "stop": h in block} for h, d in big]
        self.block, self.avg, self.skip = block, avg, skip
        return block

    @staticmethod
    def vpf_of(F):
        return getattr(F, "vpf6", 0.0)

    # —— 5. 内存、小费
    def check_mem(self):
        ml, p = mem_left(), self.base / "session-slots.txt"
        if ml is None:
            return self.check_mac(p)
        left, phys = ml
        low = left < 0.02 or phys < 1.2
        self.item("mem", "内存余量", f"{left:.0%}，物理内存剩 {phys:.1f} GB", "r" if low else "y" if left < 0.05 or phys < 3 else "g")
        try:
            cur = int(p.read_text("utf-8").strip())
        except (OSError, ValueError):
            return
        top = int(self.mem.get("slots_top") or cur)

        def put(n):
            Path(str(p) + ".new").write_text(str(n), "utf-8")
            replace(str(p) + ".new", p)
        if low and cur > 40:
            self.mem["slots_top"] = top
            self.fix("mem", f"名额先从 {cur} 减到 {max(40, cur - 4)}", f"内存只剩 {left:.1%}（物理 {phys:.1f} GB），再满推理会成片失败", lambda: put(max(40, cur - 4)), cool=1800)
        elif cur < top and left > 0.07 and phys > 4 and self.now - num((self.mem.get("cool") or {}).get("mem")) > 2 * H:
            if self.fix("memup", f"名额从 {cur} 加回 {min(top, cur + 2)}", "内存缓过来了", lambda: put(min(top, cur + 2)), cool=H) and cur + 2 >= top:
                self.mem.pop("slots_top", None)

    def check_mac(self, p):
        """12-31：Mac 的内存。名额一直满着、内存宽裕就往上加（要写 slots_max）；紧了就减，减完两小时内不再加，而且以后最多加到出事前的数。"""
        m = mac_mem()
        if m is None:
            return
        tight = m["lv"] >= 4 or m["free"] < 0.15
        self.item("mem", "内存", f"剩 {m['free']:.0%}（共 {m['gb']} GB，压力{'正常' if m['lv'] < 2 else '偏高' if m['lv'] < 4 else '很高'}，交换 {m['swap']} GB）",
                  "r" if tight else "y" if m["free"] < 0.3 else "g")
        base, top = int(self.cfg.get("slots") or 32), int(num(self.cfg.get("slots_max")))
        try:
            cur = int(p.read_text("utf-8").strip())
        except (OSError, ValueError):
            cur = base

        def put(n):
            Path(str(p) + ".new").write_text(str(n), "utf-8")
            replace(str(p) + ".new", p)
        low = max(20, base - 8)
        if tight and cur > low and self.fix("mac_dn", f"名额先从 {cur} 减到 {max(low, cur - 4)}", f"内存只剩 {m['free']:.0%}，再满推理会变慢", lambda: put(max(low, cur - 4)), cool=1200):
            self.mem["mac_cap"], self.mem["mac_cap_at"] = max(low, cur - 4), self.now
            return
        cap = int(num(self.mem.get("mac_cap"))) if self.now - num(self.mem.get("mac_cap_at")) < 24 * H else 0      # 出过一次紧的：一天内不再越过那个数
        lim = min(top, cap) if cap else top
        cool = self.mem.get("cool") or {}
        self.mem["full"] = (int(self.mem.get("full") or 0) + 1) if self.live >= cur - 1 else 0
        if cur < lim and self.mem["full"] >= 2 and m["free"] >= 0.4 and m["lv"] < 2 and self.now - num(cool.get("mac_dn")) > 2 * H:
            self.fix("mac_up", f"名额从 {cur} 加到 {min(lim, cur + 2)}", f"名额一直满着，内存还剩 {m['free']:.0%}", lambda: put(min(lim, cur + 2)), cool=1700)

    def check_tip(self, lv, m):
        if lv != "r":
            return
        ov, tm = jload(self.base / "mt-overrides.json", {}) or {}, jload(self.base / "tip-market.json", {}) or {}
        hit = [x for x in tm.get("s") or [] if isinstance(x, list) and len(x) >= 2 and self.now * 1000 - num(x[0]) < 2 * H * 1000]
        want = sorted(num(x[1]) for x in hit)[int(len(hit) * 0.75)] if hit else 0.0      # 取偏高的那档，不看个别离谱的
        cap, hard = num(ov.get("tip_max")) or 0.2, num(self.cfg.get("tip_hard_max")) or 0.3
        new = dict(ov)
        if ov.get("tip_auto") is False:
            new["tip_auto"] = True
        if want > cap * 0.95 and cap < hard:
            new["tip_max"] = round(min(hard, want * 1.2), 3)
        if new != ov:
            self.fix("tip", "小费改成自动跟价" if new.get("tip_max") == ov.get("tip_max") else f"小费上限从 {cap} 抬到 {new['tip_max']}",
                     f"开通道的交易只有 {m['inblock']:.0%} 进了区块", lambda: jsave(self.base / "mt-overrides.json", new, 2),
                     undo={"f": "mt-overrides.json", "keys": {k: ov.get(k) for k in ("tip_auto", "tip_max")}}, cool=6 * H, watch={"m": "inblock", "after": 2 * H})
        elif (lambda p: len(p) >= 5 and want > 0 and sorted(p)[len(p) // 2] < want * 0.9)([num(x[1]) for k in ("hit", "miss") for x in tm.get(k) or [] if isinstance(x, list) and len(x) >= 2 and self.now * 1000 - num(x[0]) < H * 1000]):
            self.items[-1]["note"] = f"我们付的小费比行情（{want:.3f}）低，自动跟价没跟上，要查"      # 12-31：链升级后封顶没了，旧公式把价压低，当时误报成“修不了”
        else:
            i = self.items[-1]
            i["note"] = "小费已经跟上行情，是链上太挤，修不了"
            if self.now - num((self.mem.get("cool") or {}).get("tip")) > 6 * H:
                i["lv"] = "y"

    # —— 复查之前修的
    def recheck(self):
        lv = {i["k"]: i["lv"] for i in self.items}
        for d in self.st.get("fixes") or []:
            w = d.get("watch")
            if not isinstance(w, dict) or d.get("res") != "已修，等复查" or self.now - num(d.get("t")) < num(w.get("after")):
                continue
            if lv.get(w.get("m")) != "r":
                d["res"] = "复查正常"
            else:
                d["res"] = "没好"
                u = d.get("undo")
                if isinstance(u, dict) and not self.locked:
                    p = self.base / u["f"]
                    c = jload(p, None)
                    if isinstance(c, dict):
                        for k, v in u["keys"].items():
                            c.pop(k, None) if v is None else c.__setitem__(k, v)
                        jsave(p, c, 2)
                        d["res"] = "没好，已退回"
                self.need.append(f"自动修过“{d.get('what')}”，没好，要查")
            self.log({"ev": "recheck", "what": d.get("what"), "res": d["res"]})

    def fleet_recent(self, F, hours):
        return [r for r in F.rec if self.now - hours * H < r["b"] <= self.now]

    # —— 总流程
    def run(self):
        self.check_conf()
        F, rs = Fleet(self.base, self.now), runner_state(self.base, self.now)
        self.check_runner(rs)
        self.check_code(rs, F)
        try:
            slots = int((self.base / "session-slots.txt").read_text("utf-8").strip())
        except (OSError, ValueError):
            slots = slots_of(self.cfg)
        L, m, m6 = self.lines, F.window(self.now - 3 * H, self.now), F.window(self.now - 6 * H, self.now)

        def low(v, ln):
            return "g" if v is None or v >= ln[0] else "y" if v >= ln[1] else "r"

        def high(v, ln):
            return "g" if v is None or v <= ln[0] else "y" if v <= ln[1] else "r"
        self.live = F.live
        occ = F.live / max(slots, 1)
        l_slot = self.item("slots", "推理名额", f"{F.live}/{slots} 个在用" if F.live <= slots else f"{slots} 个满了，另有 {F.live - slots} 个在等空位", low(occ, L["slots"]))
        self.mem["idle"] = (int(self.mem.get("idle") or 0) + 1) if occ < L["slots"][1] else 0
        l_v = self.item("voucher", "每小时凭证", f"{m['v_h']:.1f}（正常线 {L['voucher'][0] * slots:.0f}）", low(m["v_h"] / slots, L["voucher"]))
        l_ok = self.item("ok_rate", "开成后做成", "-" if m["ok_rate"] is None else f"{m['ok_rate']:.0%}（{m['ok']}/{m['opened']}）", low(m["ok_rate"] if m["opened"] >= 15 else None, L["ok_rate"]))
        self.item("waste", "白占的名额时间", "-" if m["waste"] is None else f"{m['waste']:.0%}", high(m["waste"], L["waste"]))
        l_in = self.item("inblock", "交易进块", "-" if m["inblock"] is None else f"{m['inblock']:.0%}", low(m["inblock"] if m["tried"] >= 20 else None, L["inblock"]))
        pre = [r for r in self.fleet_recent(F, 1) if r["k"] == "none"]      # 12-30：报价信箱 503，一小时里七八成的单子开单前就失败，“开成后做成”“交易进块”都看不出来
        n1 = len(self.fleet_recent(F, 1))
        if n1 >= 20:
            top = Counter(r["m"] for r in pre).most_common(1)
            lv = self.item("pre", "开单前就失败", f"{len(pre)}/{n1}（{len(pre) / n1:.0%}）", high(len(pre) / n1, L["pre"]), f"最多的是：{top[0][0]}（{top[0][1]} 次）" if top else "")
            if lv == "r":
                self.need.append(f"近 1 小时开单前就失败 {len(pre)}/{n1}，最多的是“{top[0][0]}”{top[0][1]} 次，要查")
        self.check_tip(l_in, m)
        if m["vpf"] is not None:
            self.item("vpf", "每 100 FLOP 换到凭证", f"{m['vpf'] * 100:.1f}", low(m["vpf"] if m["spent"] > 100 else None, L["vpf"]))
        cl = L["claims"] or ([F.wallets * 0.025, F.wallets * 0.005] if F.wallets >= 100 else [0, -1])      # 钱包少的时候，3 小时没领到很正常
        self.item("claims", "领水（3 小时）", f"{F.claims} 次", low(F.claims, cl))
        lc = jload(self.base / "light-claim-config.json", {}) or {}
        if isinstance(lc, dict) and lc.get("enabled"):
            st = jload(self.base / "light-claim.json", {}) or {}
            a = self.now - max(num(st.get("at")), num(st.get("end")))      # 每 6 小时自己重启一次：正常停下时 at 是 0，从 end 算起
            if self.item("claimer", "领水程序", "在跑" if a < 900 else f"{a / 60:.0f} 分钟没动静", "r" if a > 2700 else "y" if a > 900 else "g") == "r" and rs["alive"]:
                self.need.append("领水程序停了 45 分钟，主脚本也没把它拉起来，要查")
        idle = self.mem["idle"] >= 2 and rs["alive"] is not False and not rs.get("nopid")
        self.lists(F, idle)
        self.item("house", "矿工家", f"停用 {len(self.block)} 家", "g", "名额空着，已放宽" if idle else "")
        self.check_mem()
        try:
            free = shutil.disk_usage(str(self.base)).free / 2 ** 30
            if self.item("disk", "硬盘剩余", f"{free:.0f} GB", "r" if free < 3 else "y" if free < 10 else "g") == "r":
                self.need.append("硬盘快满了")
        except OSError:
            pass
        if rs["clid"] >= 10:
            self.item("cli", "官方 CLI", "版本太旧", "r")
            self.need.append("链升级了、CLI 太旧，看官方有没有出新版")
        # 余额：每小时记一个点，看 24 小时走势
        hist = [x for x in self.st.get("bal") or [] if isinstance(x, list) and self.now - num(x[0]) < 73 * H]
        if F.balance > 0 and (not hist or self.now - num(hist[-1][0]) > 3000):
            hist.append([round(self.now), round(F.balance)])
        old = [x for x in hist if 20 * H < self.now - num(x[0]) < 30 * H] or [x for x in hist if self.now - num(x[0]) >= 5 * H][-1:]
        if old:                              # 没有一天前的记录，就按最近 5 小时以上的速度估
            d = (F.balance - old[0][1]) / ((self.now - old[0][0]) / (24 * H))
            days = F.balance / -d if d < 0 else 999
            much = F.due > F.balance          # 排队等领的比手上的还多：钱没亏掉，只是在等水龙头
            self.item("bal", "总余额", f"{F.balance:,.0f}（一天 {d:+,.0f}）", "r" if days < 1.5 and not much else "y" if days < 5 else "g",
                      (f"花得比领得多，照这个速度够 {days:.1f} 天" if days < 5 else "") + (f"；另有约 {F.due:,.0f} 已经花够、等着领" if F.due > 500 else ""))
            if days < 1.5 and not much:
                self.need.append(f"余额按现在的速度只够 {days:.1f} 天")
        else:
            self.item("bal", "总余额", f"{F.balance:,.0f}", "g")
        # 凭证 / 做成率异常，又没有命中任何已知问题 → 要人查。连续两次才算
        core = l_v == "r" or l_ok == "r" or l_slot == "r"
        self.mem["core"] = (int(self.mem.get("core") or 0) + 1) if core else 0
        if self.mem["core"] >= 3:
            self.need.append("；".join(f"{i['n']} {i['v']}" for i in self.items if i["k"] in ("voucher", "ok_rate", "slots") and i["lv"] == "r") + "，连续 30 分钟异常，要查原因")
        self.recheck()
        lv = "r" if any(i["lv"] == "r" for i in self.items) else "y" if any(i["lv"] == "y" for i in self.items) else "g"
        if lv == "r":
            self.mem["red_at"] = self.now
        self.save_good(lv)
        fixes = ([d for d in self.st.get("fixes") or [] if self.now - num(d.get("t")) < 7 * 24 * H and d.get("res") != "没做"] + [d for d in self.did if d["res"] != "没做" or self.dry])[-60:]
        hs = ([x for x in self.st.get("hist") or [] if self.now - num(x[0]) < 48 * H] + [[round(self.now), lv]])[-300:]
        out = {"v": VERSION, "at": self.now, "when": bj(self.now), "level": lv, "off": self.locked, "items": self.items, "need": self.need, "fixes": fixes, "hist": hs, "bal": hist,
               "block": self.block, "h2_skip": self.skip, "top": self.top, "avg": round(self.avg, 3), "m3": {k: v for k, v in m.items() if k != "n"}, "m6": {k: v for k, v in m6.items() if k != "n"}, "mem": self.mem}
        if not self.dry:
            jsave(self.base / "guard-state.json", out)
            if self.need and self.need != self.st.get("need"):
                self.log({"ev": "need", "need": self.need})
        return out


def show(o):
    name = {"g": "正常", "y": "注意", "r": "异常"}
    print(f"自检 {o['when']} 北京｜总体 {name[o['level']]}{'（只看不修）' if o['off'] else ''}")
    for i in o["items"]:
        print(f"  {name[i['lv']]}  {i['n']}：{i['v']}{'  ' + i['note'] if i['note'] else ''}")
    print("  停用：" + ("、".join(f"{h}（坏{d['bad']}成{d['ok']}）" for h, d in o["block"].items()) or "没有"))
    for d in o["fixes"][-8:]:
        print(f"  修过 {bj(d['t'])} {d['what']}｜{d['why']}｜{d['res']}")
    for s in o["need"]:
        print("  要查：" + s)


def baseline(base):
    """按最近 3 天、每 3 小时一段的实际分布，算这台电脑自己的标准线：正常线 = 偏低的四分之一处，异常线 = 最低的十分之一再打八折（白占的反过来）。"""
    F, cfg = Fleet(base), jload(base / "guard-config.json", {}) or {}
    try:
        slots = int((base / "session-slots.txt").read_text("utf-8").strip())
    except (OSError, ValueError):
        slots = slots_of(cfg)
    M = [m for m in (F.window(F.now - (i + 1) * 3 * H, F.now - i * 3 * H) for i in range(23)) if m["opened"] >= 5]
    if len(M) < 8:
        return print(f"数据还不够：最近 3 天里只有 {len(M)} 段（每段 3 小时）开过 5 条以上通道，至少要 8 段。先用默认的，过两天再算")
    out, names = {}, {"voucher": "每名额每小时凭证", "ok_rate": "开成后做成", "waste": "白占的名额时间", "inblock": "交易进块", "vpf": "每 FLOP 凭证"}
    for k in names:
        v = sorted(m["v_h"] / slots if k == "voucher" else m[k] for m in M if k == "voucher" or m[k] is not None)
        if not v:
            continue
        q = lambda p: v[int((len(v) - 1) * p)]  # noqa: E731
        a, b = (q(0.75), min(0.95, q(0.9) * 1.2)) if k == "waste" else (q(0.25), q(0.1) * 0.8)
        nd = 4 if k == "vpf" else 3 if k == "voucher" else 2
        out[k] = [round(a, nd), round(b, nd)]
        print(f"  {names[k]}：中位 {q(0.5):.{nd}f}，正常线 {out[k][0]}，异常线 {out[k][1]}")
    print(f"共 {len(M)} 段，名额按 {slots} 个算。写进 {base / 'guard-config.json'} 的 lines：")
    print(json.dumps({"lines": out}, ensure_ascii=False))


def lock_or_exit(base):
    f = open(base / ".guard.lock", "a+")
    try:
        if IS_WIN:
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit(0)                          # 已经有一个在跑
    return f


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    base = Path(args[0] if args else os.environ.get("FLOP_AGENT_DIR") or "agent100")
    base = (base if base.is_absolute() else HERE / base).resolve()
    if "--baseline" in sys.argv:
        return baseline(base)
    if "--dry" in sys.argv or "--once" in sys.argv:
        return show(Guard(base, dry="--dry" in sys.argv).run())
    _keep = lock_or_exit(base)
    born = md5(__file__)
    while True:
        cfg = jload(base / "guard-config.json", None)
        if cfg is None and (base / "guard-config.json").exists():
            cfg = {"enabled": True}          # 开关文件写坏了：先继续跑，下面会换回上一次能用的
        if not isinstance(cfg, dict) or not cfg.get("enabled") or md5(__file__) != born:
            return                           # 关掉了、或脚本换了新版：退出，下一轮由 flop_agent.py 拉起新的
        (base / ".guard-tick").touch()
        try:
            Guard(base).run()
        except Exception as e:  # noqa: BLE001
            try:
                with open(base / "guard-log.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps({"at": bj(time.time()), "ev": "error", "err": f"{type(e).__name__}: {str(e)[:300]}"}, ensure_ascii=False) + "\n")
            except OSError:
                pass
        end = time.time() + max(120, num(cfg.get("every_s")) or 600)
        while time.time() < end:
            time.sleep(15)
            c = jload(base / "guard-config.json", None)
            if md5(__file__) != born or (isinstance(c, dict) and not c.get("enabled")):
                return


if __name__ == "__main__":
    main()
