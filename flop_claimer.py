#!/usr/bin/env python3
"""flop_claimer.py —— 轻量领水程序（一个进程管很多钱包）。

为什么：水龙头前面有一道“入口”，约九成请求直接被挡（503，queue=busy，“没有转发”）；后面的队伍一会儿开一会儿关。
官方程序每试一次都要重新启动、读规则、签名，一次十几秒、占几百 MB，试不了几次。这里每个钱包只签一次名，
盯着 /limits 里的队伍，开着的时候按水龙头给的 Retry-After 原样重发同一个 nonce（官方对“没有转发”就是这么要求的），
排进队伍后拿回执查结果，直到到账。

  python3 flop_claimer.py            运行（配置见下；没开、或已经有一个在跑就直接退出）
  python3 flop_claimer.py --dry      只看会选哪些钱包，不联网不签名
  python3 flop_claimer.py --stats    看最近的统计

配置：<agent 目录>/light-claim-config.json
  {"enabled": true, "max": 2000}
  max = 同时管几个钱包；可以加 "until": "2026-12-23T18:00:00+08:00" = 到点自动停。
管哪些：所有现在能领的（续领：花够就能领，12-23 实测没有 24 小时冷却；还没领过第一次水、又没被 IP 分工停掉的也管）。
续领窗口（12-23 下午起，官方没有公告，从链上数据看出来的）：官方只往回查 21,600 个区块（约 10 小时）的“上次领水”，更早的一律回
  “索引器不可用”。所以：还在窗口里、花够了的钱包排最前（快过线的先上，同 IP 上别的先让开）；过线的只留 PROBE_N 个轮流试探，
  有两个不同的过线钱包能排进队伍 = 官方恢复了，自动全部放开；放开后又连续 12 次都不行 = 又有限制，再收回来。
  每个钱包上次领水在哪个区块记在 grant-blocks.json；还在窗口里的名单写在 refill-window.json（主脚本据此安排推理先后）。
规则：每个钱包只走 proxies.txt 里自己的固定代理，不借 nstproxy，不走本机 IP；同一个 IP 同时只有一个钱包在发，按能领多少排先后。
固定 IP 的名额用完了（ip_ 开头的限流）：交回主脚本，它有自己的办法。
配合：正在管的钱包写在 light-claim.json（flop_agent.py 看到就不再给它们领水）；结果写在 light-claims/，由 flop_agent.py 下一轮合并进 last-claim.json。
"""
import base64, bisect, collections, gzip, http.client, json, os, random, re, ssl, subprocess, sys, threading, time
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import unquote, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import flop_agent as fa  # noqa: E402

BASE = fa.BASE_DIR
HOST, PATH_CLAIM = "faucet.flop.network", "/v1/testnet/agent-claims"
GENESIS = "0x918abd58fb16306b30ef3886514cfaebffecb4de43e82b6f8ec4795c43cfd800"
CFG, STATE, INBOX, LOGF, LOCKF = (BASE / "light-claim-config.json", BASE / "light-claim.json", BASE / "light-claims",
                                  BASE / "light-claim.log", BASE / ".light-claim.lock")
UA = "flop-agent-light-claim/1.0"
POLL_S, MAX_RUN_S, SELECT_S, HOLD_NEW_S = 5.0, 6 * 3600, 240, 45
WINF, GRANTF, CHAINF = BASE / "refill-window.json", BASE / "grant-blocks.json", BASE / "grant-chain.json"
SPAN, SLACK, PROBE_N, HEAD_S = 21600, 60, 8, 60       # 窗口多少个区块；容差；同时留几个过线的钱包试探；多久读一次链高
R_WIN, R_FIRST, R_FAR = 0, 1, 2                       # 先后：窗口里的续领 > 第一次领水 > 过线的
CTX = ssl.create_default_context()
STOP = threading.Event()
LOG_LOCK = threading.Lock()
GATE = {"open": False, "at": 0.0, "waiting": None, "opens": 0}
CNT = collections.Counter()
LINE = collections.deque(maxlen=4000)                             # 每次新建连接用了多久（秒），没连上 = None：看线路堵不堵
AUTO = {"cap": 0, "up": 0.0, "hold": 0.0, "log": 0.0}             # 自动调的“同时敲门数”
STATUS_NAMES = ("included", "finalized")


def log(ev, **kw):
    line = json.dumps({"t": fa.iso(fa.now()), "ev": ev, **kw}, ensure_ascii=False)
    with LOG_LOCK:
        try:
            if LOGF.exists() and LOGF.stat().st_size > 8 * 1024 * 1024:
                os.replace(LOGF, str(LOGF) + ".1")
            with open(LOGF, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def config():
    c = fa._safe_json(CFG, {})
    c = c if isinstance(c, dict) else {}
    u = fa.parse_time(c.get("until"))
    if not c.get("enabled") or (u and fa.now() >= u):
        return None
    return c


class Link:
    """经一个固定代理到水龙头的 HTTPS 长连接。断了自动重连；不打印代理账号。"""
    def __init__(self, url):
        u = urlsplit(url)
        self.host, self.port, self.hdr = u.hostname, u.port or 80, {}
        if u.username:
            tok = base64.b64encode(f"{unquote(u.username)}:{unquote(u.password or '')}".encode()).decode()
            self.hdr = {"Proxy-Authorization": "Basic " + tok}
        self.c, self.used = None, 0.0

    def close(self):
        try:
            if self.c:
                self.c.close()
        except OSError:
            pass
        self.c = None

    def call(self, method, path, body=None, headers=None, timeout=25):
        """返回 (状态码, 头, 文本)。连接问题抛异常。"""
        if self.c is not None and time.time() - self.used > 45:      # 有的代理会掐断空闲约 50 秒的连接
            self.close()
        fresh = self.c is None
        if fresh:
            self.c = http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=CTX)
            self.c.set_tunnel(HOST, 443, headers=self.hdr)
            CNT["conn"] += 1
            CNT["bytes"] += 5800                                     # 新建一次加密连接的开销（实测约 5.5 KB）
        try:
            if fresh:
                t = time.time()
                try:
                    self.c.connect()
                except (OSError, http.client.HTTPException):
                    LINE.append((time.time(), None))
                    raise
                LINE.append((time.time(), time.time() - t))
            self.c.request(method, path, body=body, headers={"User-Agent": UA, "Accept": "application/json", "Accept-Encoding": "gzip", **(headers or {})})
            r = self.c.getresponse()
            raw = r.read(65536)
            CNT["bytes"] += len(body or "") + len(raw) + 700
            data = (gzip.decompress(raw) if (r.getheader("content-encoding") or "").lower() == "gzip" else raw).decode("utf-8", "replace")
            self.used = time.time()
            if (r.getheader("connection") or "").lower() == "close":
                self.close()
            return r.status, r.headers, data
        except (OSError, http.client.HTTPException):
            self.close()
            if not fresh and method == "GET":                        # 长连接刚好被掐：换新连接再来一次（只对查询）
                return self.call(method, path, body, headers, timeout)
            raise


# ---------------------------------------------------------------- 续领窗口
class Window:
    """每个钱包上次领水在哪个区块、现在链高多少、官方的限制还在不在。"""
    def __init__(self):
        d = fa._safe_json(GRANTF, {})
        d = d if isinstance(d, dict) else {}
        self.s = [x for x in d.get("samples") or [] if isinstance(x, list) and len(x) == 2]      # [时间, 区块]
        self.w = d.get("w") if isinstance(d.get("w"), dict) else {}                              # 名字 -> {"b": 区块, "t": 时间}
        self.limit, self.fails, self.oks = d.get("limit") is not False, 0, set()
        self.inwin, self.again, self.lk = {}, False, threading.Lock()

    def sync(self):
        """有人把从链上扫到的“上次领水区块”放进 grant-chain.json（每 6 小时的规则检查会放）：拿来校准。"""
        try:
            m = CHAINF.stat().st_mtime
        except OSError:
            return
        if m == self.cm:
            return
        self.cm, d, n = m, fa._safe_json(CHAINF, {}), 0
        for k, g in ((d.get("w") or {}).items() if isinstance(d, dict) else ()):
            if isinstance(g, dict) and isinstance(g.get("b"), int) and g["b"] >= int((self.w.get(k) or {}).get("b") or 0) - 200 and self.w.get(k) != g:
                self.w[k], n = {"b": g["b"], "t": g.get("t")}, n + 1
        log("sync", changed=n)
    cm = None

    def save(self):
        with self.lk:
            fa.save_json(GRANTF, {"at": time.time(), "limit": self.limit, "span": SPAN, "samples": self.s[-900:], "w": self.w})

    def add(self, head, t=None):
        t = t or time.time()
        with self.lk:
            if self.s and (head < self.s[-1][1] or t - self.s[-1][0] < 240):
                self.now_ = (t, head)
                return
            self.s = [x for x in self.s if t - x[0] < 60 * 3600] + [[round(t), head]]
            self.now_ = (t, head)
    now_ = None

    def block(self, t):
        """时间 → 区块（按记下的样本插值，两头按附近的速度推）。没有样本返回 None。"""
        s = self.s + ([list(self.now_)] if self.now_ and self.s and self.now_[0] > self.s[-1][0] + 5 else [])
        if not s:
            return None
        if len(s) == 1:
            return int(s[0][1] + (t - s[0][0]) / 1.65)
        i = max(1, min(len(s) - 1, bisect.bisect_left([x[0] for x in s], t)))
        a, b = s[i - 1], s[i]
        if t > s[-1][0]:                                         # 往后推：用最近一小时左右的速度
            a = s[max(0, len(s) - 13)]
        return int(b[1] + (t - b[0]) * (b[1] - a[1]) / max(1, b[0] - a[0]))

    def head(self):
        return self.block(time.time())

    def grant(self, name, ls):
        """上次领水的 (区块, 准不准, 时间或 None)。脚本是事后才查到的那种，只知道不早于 nonce 的时间。"""
        try:
            nt = int(ls.get("nonce")) / 1000
        except (TypeError, ValueError):
            nt = 0
        rt = fa.parse_time(ls.get("time"))
        rt = rt.timestamp() if rt else 0
        sure = not ls.get("reconcile") and rt > 0
        b = self.block(rt) if sure else self.block(nt if 1.6e9 < nt < rt + 60 else rt - 24 * 3600)
        if b is None:
            return None, False, None
        b -= 40 if sure else 0
        g = self.w.get(name)
        if isinstance(g, dict) and int(g.get("b") or 0) >= b - 200:
            return int(g["b"]), True, g.get("t")
        return b, sure, None

    def paid(self, name, t):
        b = self.block(t)
        if b:
            with self.lk:
                self.w[name] = {"b": b, "t": fa.iso(fa.now())}
                self.inwin[name] = {"left": SPAN, "need": True}

    def far(self, name, ok):
        """一个过线的钱包这次放行后的结果：排进队伍了没有。用来判断官方的限制还在不在。"""
        with self.lk:
            if ok:
                self.fails = 0
                self.oks.add(name)
                if self.limit and len(self.oks) >= 2:
                    self.limit, self.again = False, True
                    log("limit_off", w=sorted(self.oks))
            else:
                self.fails += 1
                if self.fails >= 12:
                    self.oks.clear()
                    if not self.limit:
                        self.limit, self.again = True, True
                        log("limit_on", fails=self.fails)

    def publish(self):
        fa.save_json(WINF, {"at": time.time(), "head": self.head(), "limit": self.limit, "span": SPAN, "in": dict(self.inwin)})


WIN = None
SKIP = {}                                                         # 被明确限流的续领：到什么时候之前不再选


def retry_after(h, dflt):
    v = str(h.get("retry-after") or "").strip()
    return min(int(v), 6 * 3600) if v.isdigit() else dflt


# ---------------------------------------------------------------- 选钱包
CAP = {"v": 100.0}                                                # 官方每个钱包 24 小时最多领多少：跟着 /limits 走，记在 claim-rules.json


def set_cap(v):
    """官方改了上限就记下来。提高了：以前因为“领满”在等的钱包马上可以再领（fa.cap_lifted 看 since）。"""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 10 <= v <= 1e7 or float(v) == CAP["v"]:
        return False
    old, CAP["v"] = CAP["v"], float(v)
    try:
        fa.save_json(BASE / "claim-rules.json", {"cap": CAP["v"], "old": old, "since": time.time() if CAP["v"] > old else 0, "at": fa.iso(fa.now())})
    except OSError as e:
        log("cap_fail", why=str(e)[:80])
    if CAP["v"] > old:
        SKIP.clear()
    log("cap", old=old, new=CAP["v"])
    return True


def expected(claims, st):
    """这个钱包现在去领大约能领多少：上次领水后花掉托管的 2 倍，最少 10，最多到官方的 24 小时上限（12-30 从 100 提到 10,000）；没领过的 5。"""
    lt = fa.parse_time((claims.get("last_success") or {}).get("time"))
    if not lt:
        return 5.0, 0.0
    sp = sum(float(fa.to_dec(s.get("escrow")) or 0) for s in st if isinstance(s, dict)
             and (s.get("ok") or s.get("channel_state") == "settled") and (fa.parse_time(s.get("time")) or lt) > lt and not fa.opened_before(s, lt))
    return min(CAP["v"], max(10.0, 2 * sp)), sp


_CACHE = {}
_KEEP_C = ("last_success", "pending", "next_claim_after", "next_claim_reason", "spend_missing_at", "refill_needs_fresh_spend")


def records(d):
    """这个钱包的领水记录和上次领水以后的结算（文件没变就用上次读好的，1500 个钱包每次全读要很久）。"""
    fs, sig = (d / "last-claim.json", d / "settlements.json"), []
    for f in fs:
        try:
            st = f.stat()
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
    c = _CACHE.get(d.name)
    if c and c[0] == sig:
        return c[1], c[2]
    cl, st = fa._safe_json(fs[0], {}), fa._safe_json(fs[1], [])
    cl = {k: cl.get(k) for k in _KEEP_C if cl.get(k) is not None} if isinstance(cl, dict) else {}
    cut = fa.now() - timedelta(days=30)
    st = [{k: v for k, v in x.items() if k not in ("prompt", "answer", "mt") and not isinstance(v, (dict, list))} for x in (st if isinstance(st, list) else [])
          if isinstance(x, dict) and (fa.parse_time(x.get("time")) or cut) >= cut]
    _CACHE[d.name] = (sig, cl, st)
    return cl, st


def candidates(cfg, taken=(), ips=()):
    """能领水的钱包，按先后排好：窗口里的续领（快过线的先）→ 第一次领水 → 过线的（能领多少从多到少；有限制时只放 PROBE_N 个随机的）。
    返回 (现在就能上的——每个代理 IP 一个, 全部能领的名字, 窗口里但 IP 被占着的)。"""
    table, out, t, inwin = fa.load_proxy_table(), [], fa.now(), {}
    if table is None:
        return [], [], []
    paused = set(fa.ip_plan().get("paused") or ())
    boxed = {f.name.split(".")[0] for f in INBOX.glob("*.json")} if INBOX.is_dir() else set()
    if WIN:
        WIN.sync()
    head = WIN.head() if WIN else None
    for d in fa.wallet_dirs():
        n = d.name
        cl, st = records(d)
        first = not isinstance(cl.get("last_success"), dict)
        pend = cl.get("pending") if isinstance(cl.get("pending"), dict) and cl["pending"].get("nonce") else None
        rc = RESUME.get(n)
        if rc and str((cl.get("last_success") or {}).get("nonce")) == str(rc["n"]):
            rc = RESUME.pop(n, None) and None                    # 已经记上到账了
        if rc:
            pend = {"nonce": rc["n"], "maybe_paid": True}
        left, sure, hit = None, False, False
        if not first and head:
            b, sure, gt = WIN.grant(n, cl["last_success"])
            if b is not None:
                left = SPAN - (head - b)
                rt, g_ = fa.parse_time(cl["last_success"].get("time")), fa.parse_time(gt)
                if g_ and rt:                                    # 以链上到账的时间为准：从那时起的花费才算（本地记录可能记晚了，也可能还不知道）
                    hit = bool(pend and g_ > rt + timedelta(seconds=90) and int(pend["nonce"]) / 1000 < g_.timestamp() + 5)
                    cl = {**cl, "last_success": {**cl["last_success"], "time": gt}}
        ready = first or fa.refill_ready(cl, st)[0]
        if left is not None and left > 0:
            inwin[n] = {"left": left, "need": fa.spend_gap(cl, st) > 0}
        if n in taken or ((n in paused or n in boxed) and not rc):              # boxed：有结果还没合并进记录的先放着
            continue
        kind, val = fa._lookup(table, n)
        if kind != "ok":
            continue
        host = str(val["show"]).rsplit(":", 1)[0]
        ip = host if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", host) else None
        nb = fa.parse_time(cl.get("next_claim_after"))
        if nb and t < nb and cl.get("next_claim_reason") not in ("faucet_busy", "request_not_sent", None) and not fa.cap_lifted(cl):
            continue                                             # 水龙头说了要等到什么时候（比如 24 小时领满了；官方提高上限以后不用等）
        if SKIP.get(n, 0) > time.time():
            continue
        if first and fa.ip_claim_block(ip, n)[0]:                # 每个 IP 每天 3 次只挡第一次领水（续领 12-11 以后没有因为 IP 被拒过）
            continue
        rb = fa.range_until(".".join(ip.split(".")[:3])) if first and ip else None
        if rb and t < rb:
            continue                                             # 首领的网段名额用完：主脚本会想办法
        if not pend and not ready:
            continue
        lt = fa.parse_time((cl.get("last_success") or {}).get("time"))
        if lt and (t - lt).total_seconds() < 120 and not rc:
            continue
        e, sp = expected(cl, st)
        far = left is not None and left < -SLACK
        maybe_in = far and not sure and (WIN.block((fa.parse_time(cl["last_success"].get("time")) or t).timestamp()) or 0) > head - SPAN
        rank = R_FIRST if first or maybe_in else R_FAR if far else R_WIN      # maybe_in = 事后才查到的领水，说不准过没过线：试一次
        if rc:
            rank = R_WIN
        elif rank == R_WIN and not ready and not hit:              # 还没花够、只是有个旧 nonce 要复查：不急（hit = 链上看到这个 nonce 已经付过，查一下就能记上）
            rank = R_FIRST
        out.append({"name": n, "dir": str(d), "url": val["url"], "key": val["key"], "e": e, "sp": round(sp, 2), "first": first,
                    "age": round((t - lt).total_seconds() / 3600, 1) if lt else None, "left": left, "edge": head + left if left is not None else None, "rank": rank, "far": far and sure,
                    "pend": str(pend["nonce"]) if pend else None, "paid": bool(pend and pend.get("maybe_paid")), "rc": rc})
    if WIN:
        with WIN.lk:
            WIN.inwin = inwin
    lim = WIN is not None and WIN.limit and head is not None
    if lim:
        out.sort(key=lambda w: (w["rank"], w["left"] if w["rank"] == R_WIN and w["left"] is not None else random.random() if w["rank"] == R_FAR else -w["e"]))
    else:
        out.sort(key=lambda w: -w["e"])
    out.sort(key=lambda w: w["rc"] is None)                      # 手上有排队回执的最先接上
    seen, now_, wait, probes = collections.Counter(ips), [], [], PROBE_N - int(cfg.get("_probing") or 0)
    per = 1 if lim else max(1, min(KNOCK_PER_IP, fa._int_or(cfg.get("per_ip"), 1)))      # 每个 IP 同时几个敲门：默认 1，配置写 "per_ip": 2 可以两个；第二个只给续领（首领每个 IP 每天只有 3 次）
    for w in out:
        if w["rc"]:                                              # 只是查结果，不占这个 IP
            now_.append(w)
            continue
        if seen[w["key"]] >= (1 if w["first"] else per):
            if lim and w["rank"] == R_WIN:                       # 没有窗口限制时按金额排，先占到 IP 的那个领完再换；这时还让位，两个会来回顶、谁都领不到
                wait.append(w)
            continue
        if lim and w["rank"] == R_FAR:
            if probes <= 0 or not w["far"]:
                continue
            probes -= 1
        seen[w["key"]] += 1
        now_.append(w)
    return now_, [w["name"] for w in out], wait


def sign(ws):
    """一次给一批钱包签名（每个 3 个递增的 nonce，水龙头要求换 nonce 时用）。"""
    mt = fa.mt_bin()
    cli = mt[2] if mt else (fa.FLOP_BIN[1] if len(fa.FLOP_BIN) > 1 else None)
    node = mt[0] if mt else fa.FLOP_BIN[0]
    if not cli:
        raise RuntimeError("找不到官方 CLI")
    req = []
    for w in ws:
        cl = fa._safe_json(Path(w["dir"]) / "last-claim.json", {}) or {}
        p = cl.get("pending") if isinstance(cl.get("pending"), dict) else None
        if w.get("rc"):
            w["pend"], w["paid"] = str(w["rc"]["n"]), True
        elif p and p.get("nonce"):                               # 主脚本手上有没结果的 nonce：接着用它，不另起一个
            w["pend"], w["paid"] = str(p["nonce"]), bool(p.get("maybe_paid"))
        n0 = int(fa.next_nonce(cl))
        w["nonces"] = ([w["pend"]] if w["pend"] else []) + [str(n0 + i) for i in range(NONCES)]
        req.append({"name": w["name"], "dir": w["dir"], "nonces": w["nonces"]})
    env = {k: v for k, v in os.environ.items() if not re.search(r"proxy|password|passphrase|keystore|secret|token|mnemonic|NODE_OPTIONS", k, re.I)}
    kw = {"creationflags": 0x08000000} if fa.IS_WIN else {}
    p = subprocess.run([node, str(HERE / "claim_sign.mjs"), cli], input=json.dumps(req), capture_output=True, timeout=600, env=env, **{**fa.SP, **kw})
    got = {}
    for line in (p.stdout or "").splitlines():
        try:
            j = json.loads(line)
            got[j["name"]] = j
        except (ValueError, KeyError, TypeError):
            continue
    ok = []
    for w in ws:
        j = got.get(w["name"]) or {}
        if j.get("sigs"):
            w["address"], w["sigs"] = j["address"], j["sigs"]
            ok.append(w)
        else:
            log("sign_fail", w=w["name"], why=str(j.get("error") or (p.stderr or "")[-120:]))
    return ok


class Pace:
    """12-31：官方网站按线路限次数（实测同一个出口一分钟大约 5 次），超了封 60 秒，返回里写明还要等几秒。
    以前每个钱包各等各的、一律至少等 60 秒；现在同一条线路的钱包一起等到它说的时间，封着的时候谁都不发。
    （试算过“被限后放慢敲门”：撞限流更少，但敲门也少了三四成，不划算，所以只等、不放慢。）"""
    def __init__(self):
        self.lk, self.until = threading.Lock(), {}

    def ask(self, key, now):
        """这条线路还要等几秒；0 = 现在就能发。"""
        with self.lk:
            u = self.until.get(key, 0)
            if u <= now:
                self.until.pop(key, None)
                return 0
            return u - now + random.uniform(0.5, 4)

    def hit(self, key, now, ra):
        """被限了：整条线路等 ra 秒（乱写的最多当 10 分钟）。"""
        with self.lk:
            self.until[key] = max(self.until.get(key, 0), now + max(1, min(ra, 600)))


PACE = Pace()
BAD_502 = 2                # 同一个 nonce 连着几次 502 就换新的
DEAD_502 = 3               # 排队回执连着查到几次 502 就算票死了（12-28 跟踪 86 张：变成 502 的再没好过；能到账的 5 分钟内就到账）
NONCES = 8                 # 一次签几个备用 nonce：一张票只有一两成能到账，死了要能马上换下一个
KNOCK_PER_IP = 2           # 同一个代理 IP 最多几个钱包同时敲门（排上队、只查结果的不算）
STREAK = {}                # 钱包 → [旧 nonce 已经连着几次 502, 第一次的时间]：启动时从日志读，重启不用从头数


def load_streaks(hours=48):
    """放行很难得（每个钱包一小时才一次左右），早就连着 502 的不再浪费一次去问。"""
    STREAK.clear()
    t0 = time.time() - hours * 3600
    for f in (Path(str(LOGF) + ".1"), LOGF):
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"fwd"' not in line and '"renonce"' not in line and '"paid"' not in line:
                        continue
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    n, ev = d.get("w"), d.get("ev")
                    if not n:
                        continue
                    if ev == "fwd" and d.get("st") == 502 and d.get("old"):
                        t = fa.parse_time(d.get("t"))
                        if t and t.timestamp() >= t0:
                            STREAK.setdefault(n, [0, t.timestamp()])[0] += 1
                    elif ev == "fwd" and d.get("st") == 429:
                        pass                                      # 限流的网页，说明不了这个 nonce 的好坏
                    elif ev in ("fwd", "renonce") or (ev == "end" and d.get("how") == "paid"):
                        STREAK.pop(n, None)
        except OSError:
            continue


def streak_of(w):
    x = STREAK.pop(w["name"], None)
    if not x or not w.get("pend") or w.get("rc"):
        return 0
    try:
        return x[0] if int(w["pend"]) / 1000 < x[1] else 0        # nonce 就是它的生成时间：晚于第一次 502 的，是另一个新 nonce
    except ValueError:
        return 0


# ---------------------------------------------------------------- 一个钱包
class Claim(threading.Thread):
    def __init__(self, w):
        super().__init__(daemon=True)
        self.w, self.link, self.i = w, Link(w["url"]), 0
        self.next_at = time.time() + HOLD_NEW_S + random.uniform(0, 25)   # 先等主脚本手上可能还在发的那次结束
        self.receipt, self.qat, self.done, self.tries, self.fwd, self.maybe = None, None, None, 0, 0, w["paid"]
        self.cf429 = self.neterr = self.sterr = self.n502 = self.p502 = 0
        self.tk = None                                            # 这张票是什么时候排上的
        self.stuck = streak_of(w)
        self.t0, self.quit = time.time(), threading.Event()
        if w.get("rc"):
            self.receipt, self.qat, self.maybe, self.next_at = w["rc"]["rc"], w["rc"]["q"], True, time.time() + random.uniform(0, 5)
            RESUME.pop(w["name"], None)
            CNT["resumed"] += 1

    @property
    def nonce(self):
        return self.w["nonces"][self.i]

    def put(self, rec, final):
        """结果写进 light-claims/，由主脚本合并。"""
        rec = {"time": fa.iso(fa.now()), "nonce": self.nonce, "reconcile": self.nonce == self.w["pend"], "via": "light", **rec}
        try:
            INBOX.mkdir(exist_ok=True)
            fa.save_json(INBOX / f"{self.w['name']}.{self.nonce}.json", {"final": final, "maybe_paid": self.maybe, "rec": rec})
        except OSError as e:
            log("put_fail", w=self.w["name"], why=str(e)[:80])

    def finish(self, how, **kw):
        self.done = how
        CNT["end_" + how] += 1
        log("end", w=self.w["name"], how=how, tries=self.tries, fwd=self.fwd, min=round((time.time() - self.t0) / 60, 1),
            queue_s=round(time.time() - self.qat) if self.qat else None, e=self.w["e"], age=self.w["age"], first=self.w["first"],
            old=bool(self.w["pend"]) and self.nonce == self.w["pend"] and not self.qat, **kw)      # old = 以前那次就到账了，这次才查到
        self.link.close()

    def renonce(self, rec):
        """作废现在这个 nonce，换下一个重新排。"""
        self.put({"result": "refused", **rec, "code": "NONCE_STUCK", "reason": "nonce_502", "message": "这个编号水龙头一直回 502，换新编号重新排"}, True)
        log("renonce", w=self.w["name"], old=bool(self.w["pend"]) and self.nonce == self.w["pend"], n=self.n502)
        CNT["renonce"] += 1
        self.n502, self.maybe, self.qat = 0, False, None
        if self.i + 1 < len(self.w["nonces"]):
            self.i += 1
        else:
            self.finish("nonce_used_up")                          # 备用的用完了：放下，下次选中时重新签

    def run(self):
        if self.stuck and not self.receipt:
            self.n502 = self.stuck
            if self.n502 >= BAD_502 and self.i + 1 < len(self.w["nonces"]):
                self.renonce({})
        while not STOP.is_set() and not self.done and (self.receipt or not self.quit.is_set()):      # 让位的时候刚好排上了：接着等结果
            t = time.time()
            if self.receipt:
                if t >= self.next_at:
                    self.guard(self.poll)
            elif t >= self.next_at and GATE["open"] and t - GATE["at"] < 20:
                d = PACE.ask(self.w.get("key"), t)
                if d:
                    self.next_at = t + d
                else:
                    self.guard(self.post)
            STOP.wait(1.0)
        if not self.done:
            if self.maybe:                                        # 停的时候还没结论、可能已经付款：交回给主脚本复查
                self.put({"result": "unknown", "detail": "轻量程序停止时还没有结果"}, False)
            self.finish("stopped")

    def guard(self, f):
        try:
            f()
            self.neterr = 0
        except (OSError, http.client.HTTPException, ValueError) as e:
            self.neterr += 1
            CNT["net"] += 1
            self.next_at = time.time() + min(120, 6 * self.neterr) + random.uniform(0, 3)
            if self.neterr in (3, 10):
                log("net", w=self.w["name"], n=self.neterr, why=type(e).__name__)
            if self.neterr >= 25:
                if self.maybe:
                    self.put({"result": "unknown", "detail": "代理一直连不上"}, False)
                self.finish("proxy_dead")

    # 发一次领水请求（同一个 nonce 可以反复发，不会重复付款）
    def post(self):
        body = json.dumps({"address": self.w["address"], "nonce": self.nonce, "signature": self.w["sigs"][self.nonce], "async": True})
        self.tries += 1
        CNT["post"] += 1
        self.next_at, self.sent = time.time() + 30, time.time()
        st, h, txt = self.link.call("POST", PATH_CLAIM, body, {"Content-Type": "application/json"}, timeout=30)
        self.answer(st, h, txt, False)

    def poll(self):
        self.next_at = time.time() + 5
        st, h, txt = self.link.call("GET", PATH_CLAIM + "/status", None, {"Authorization": "Bearer " + self.receipt, "Cache-Control": "no-store"})
        self.answer(st, h, txt, True)

    def answer(self, st, h, txt, polling):
        try:
            j = json.loads(txt)
            j = j if isinstance(j, dict) else {}
        except ValueError:
            j = {}
        reason, jit = j.get("reason"), random.uniform(0.3, 2.0)
        wait = lambda d, lo=1: setattr(self, "next_at", time.time() + max(lo, retry_after(h, d)) + jit)  # noqa: E731
        if st == 503 and j.get("queue") == "busy":                # 入口挡下、没有转发：按它说的时间原样再发
            CNT["poll_busy" if polling else "edge_busy"] += 1
            if not polling:
                self.cf429 = 0
            return wait(10 if polling else 30, 3 if polling else 10)
        if not polling:
            self.fwd += 1
            CNT["fwd"] += 1
            CNT[f"fwd_{('win', 'first', 'far')[self.w['rank']]}_{'ok' if st in (200, 202) else 'no'}"] += 1
            if self.w["far"] and WIN and (st == 202 or reason == "indexer_unavailable"):
                WIN.far(self.w["name"], st == 202)
            log("fwd", w=self.w["name"], st=st, r=reason, k=self.w["rank"], left=self.w["left"], age=self.w["age"], sp=self.w["sp"], first=self.w["first"], old=bool(self.w["pend"]) and self.nonce == self.w["pend"], ms=round((time.time() - self.sent) * 1000))
        if not polling and st != 502 and st != 429:
            self.n502 = 0
        if not polling and st != 429:
            self.cf429 = 0
        if st == 202:
            rc = j.get("receipt")
            if j.get("status") == "pending" and isinstance(rc, str) and re.fullmatch(r"0x[0-9a-f]{32}", rc):
                self.sterr = self.p502 = 0                        # 查得到 = 还在队里；之前零星的 502 不累加（12-24：队伍长时等 20 分钟以上，累加会误判成票丢了）
                if self.receipt != rc:
                    self.receipt, self.maybe, self.tk = rc, True, time.time()
                    if self.qat is None:
                        self.qat = time.time()
                        CNT["queued"] += 1
                        log("queued", w=self.w["name"], tries=self.tries, fwd=self.fwd, waiting=GATE["waiting"])
                        self.put({"result": "unknown", "detail": "已经排进队伍，等结果"}, False)
                return wait(20, 8)                                # 官方让等 30 秒再查，别查太勤
            raise ValueError("回执格式不对")
        if st == 200 and j.get("success") is True and isinstance(j.get("amount"), int) and j["amount"] > 0 and re.fullmatch(r"0x[0-9a-fA-F]{64}", str(j.get("txHash"))):
            fin = j.get("status") == "finalized"
            if not fin and j.get("status") in STATUS_NAMES and self.sterr < 40 and self.receipt:
                self.sterr += 1                                   # 已上链、还没最终确认：再等等，主脚本就不用复查
                return wait(6, 4)
            CNT["paid"] += 1
            CNT["flop"] += j["amount"]
            if WIN and self.qat:                                  # 这次排队领到的：上次领水的区块从这里算起
                WIN.paid(self.w["name"], self.qat)
            self.put({"result": "success", "amount": j["amount"], "tx_hash": j["txHash"], "transfer": j.get("status") or "unconfirmed", "finalized": fin}, True)
            return self.finish("paid", amount=j["amount"], sp=self.w["sp"], fin=fin)
        CNT[f"r_{st}_{reason or ('html' if txt.lstrip().startswith('<') else 'none')}"] += 1
        if polling:
            if st == 429 and not reason:
                PACE.hit(self.w.get("key"), time.time(), retry_after(h, 60))
            if st == 502 and reason == "transfer_failed":
                self.maybe = False
                self.put({"result": "refused", "code": "FAUCET_REFUSED", "reason": reason, "message": str(j.get("error"))[:200]}, True)
                return self.finish("transfer_failed")
            self.sterr += 1
            if st == 502 and time.time() - GATE["at"] < 20:       # 水龙头别的接口是好的，只有这张回执查不了
                self.p502 += 1
                if self.p502 >= DEAD_502:
                    CNT["dead"] += 1
                    log("dead", w=self.w["name"], s=round(time.time() - (self.tk or self.qat or time.time())), n=self.nonce[-6:])
                    self.receipt, self.sterr, self.p502 = None, 0, 0
                    self.renonce({"status": 502})
                    return wait(3, 12)
                return wait(20, 8)
            if self.sterr >= (12 if st < 500 else 90):            # 回执查不到了（5xx 是官方接口一时忙，多等一会儿）：回到原来的 nonce 重发，水龙头会认得它
                self.receipt, self.sterr = None, 0
            return wait(10, 5)
        if st == 503 and reason in ("signing_held", "indexer_unavailable", "low_balance"):
            self.maybe = self.maybe or reason == "indexer_unavailable"
            if reason == "indexer_unavailable" and self.w["rank"] == R_FAR and WIN and WIN.limit:
                self.put({"result": "unknown", "detail": "上次领水太久，官方查不到；换别的钱包试探"}, False)
                return self.finish("probed")
            if reason == "indexer_unavailable" and not self.w["first"] and WIN and WIN.limit and self.w["edge"] and (WIN.head() or 0) > self.w["edge"] + SLACK:
                self.put({"result": "unknown", "detail": "已经过了续领窗口，官方查不到上次领水"}, False)
                return self.finish("expired")
            return wait(60, 10)
        if reason == "faucet_busy" or reason == "nonce_reused":   # 送到了但没付款、要更大的 nonce
            if reason == "nonce_reused" and self.nonce == self.w["pend"]:
                self.maybe = False
            if self.i + 1 < len(self.w["nonces"]) and not self.maybe:
                self.i += 1
                return wait(30, 10)
            return self.finish("nonce_used_up")
        rec = {"result": "refused", "status": st, "reason": reason, "action": j.get("action"), "message": str(j.get("error") or txt)[:240]}
        if st == 429:
            det = j.get("details") if isinstance(j.get("details"), dict) else {}
            if not reason or reason == "daily_cap":               # 按 IP 限流的网页 / 全网额度满：多等一会儿，连续几次就先放下
                self.cf429 += 1
                if not reason:
                    PACE.hit(self.w.get("key"), time.time(), retry_after(h, 60))
                if self.cf429 < (6 if not reason else 4):
                    return wait(60, 1 if not reason else 60)      # 按线路限的：到它说的时间再发，同线路的一起等（PACE）
            ra = retry_after(h, 3600)
            if not reason:                                        # 连着 6 次都在封：先换别的线路敲，10 分钟后再来
                ra = max(ra, 600)
            nxt = det.get("nextEligibleAt") or det.get("nextFreeAt") or fa.iso(fa.later(fa.now(), ra))
            if not self.maybe:
                self.put({**rec, "code": "RATE_LIMITED", "until": nxt}, True)
            if not self.w["first"]:
                SKIP[self.w["name"]] = (fa.parse_time(nxt) or fa.now()).timestamp()
            return self.finish("limited", reason=reason, until=nxt, sp=self.w["sp"])
        if st == 502 and not polling:
            # 12-26：排队中断后留下的旧 nonce，水龙头会一直回 502，再问多少次都不会好（实测 124 个里 118 个再没好过），钱包就一直领不到水。
            # 连着两次就作废它、换下一个 nonce 重新排。万一旧的其实到账了，水龙头会按上次到账重新算花费，不会重复付款。
            self.n502 += 1
            if self.n502 >= BAD_502:
                self.renonce(rec)
                return wait(30, 10)
        if st >= 500 or st == 408:
            self.maybe = True
            return wait(60, 20)
        self.put({**rec, "code": "FAUCET_REFUSED"}, True)         # 明确拒绝（比如花费不够）：交给主脚本处理
        self.maybe = False
        return self.finish("refused", reason=reason, msg=rec["message"][:160], sp=self.w["sp"])


# ---------------------------------------------------------------- 盯队伍
def watch(live):
    """每 5 秒看一次 /limits 里的队伍开没开。轮流借各个钱包自己的代理看，每个看 2 分钟。"""
    link, since, fails, th = None, 0.0, 0, 0.0
    while not STOP.is_set():
        t = time.time()
        try:
            if link is None or t - since > 120 or fails >= 2:
                if link:
                    link.close()
                ws = [c.w for c in list(live.values())] or list(SPARE)
                if not ws:
                    STOP.wait(2)
                    continue
                link, since, fails = Link(random.choice(ws)["url"]), t, 0
            st, _, txt = link.call("GET", "/limits", timeout=10)
            ag = ((json.loads(txt).get("faucet") or {}).get("agent") or {}) if st == 200 else {}
            q = ag.get("queue") or {}
            set_cap(ag.get("rolling24HourCapFlop"))
            if "accepting" not in q:
                raise ValueError("没有队伍信息")
            o = q["accepting"] is True and int(q.get("waiting") or 0) < int(q.get("capacity") or 1e9)
            if o != GATE["open"]:
                GATE["opens"] += o
                log("gate", open=o, waiting=q.get("waiting"))
                if o:                                             # 刚开门：大家错开几秒一起上
                    for c in list(live.values()):
                        if not c.receipt and c.next_at < time.time() + 6:
                            c.next_at = time.time() + random.uniform(0, 12)
            GATE.update(open=o, at=time.time(), waiting=q.get("waiting"))
            CNT["gate_open_s" if o else "gate_shut_s"] += POLL_S
            fails = 0
            if WIN and t - th > HEAD_S:
                th = t
                st, _, txt = link.call("GET", "/health", timeout=10)
                h = (((json.loads(txt).get("dependencies") or {}).get("indexer") or {}).get("details") or {}) if st == 200 else {}
                if isinstance(h.get("chainHead"), int):
                    WIN.add(h["chainHead"])
        except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError):
            fails += 1
            CNT["watch_fail"] += 1
        STOP.wait(max(0.5, POLL_S - (time.time() - t)))


RECF, RESUME = BASE / "light-claim-receipts.json", {}              # 停下来时还在排队的：回执记下来，重新启动后接着等，不用再挤一次入口


def save_receipts(live):
    try:
        fa.save_json(RECF, {"at": time.time(), "w": {n: {"n": c.nonce, "rc": c.receipt, "q": c.qat} for n, c in list(live.items()) if c.receipt and not c.done}})
    except OSError:
        pass


def load_receipts():
    d = fa._safe_json(RECF, {})
    if isinstance(d, dict) and time.time() - float(d.get("at") or 0) < 3600:
        for n, x in (d.get("w") or {}).items():
            if isinstance(x, dict) and re.fullmatch(r"0x[0-9a-f]{32}", str(x.get("rc"))) and x.get("n") and time.time() - float(x.get("q") or 0) < 7200:
                RESUME[n] = x


def line_state(t, win=90):
    """最近 win 秒新建连接：(次数, 中位用时, 没连上或超过 6 秒的占比)。"""
    L = [x for x in list(LINE) if t - x[0] <= win]
    ok = sorted(x[1] for x in L if x[1] is not None)
    return len(L), (ok[len(ok) // 2] if ok else None), (sum(x[1] is None or x[1] > 6 for x in L) / len(L) if L else 0.0)


def tune(cfg, live, t):
    """12-30：同时敲门数按线路状况自动调（light-claim-config.json 写 "live_auto": [最少, 最多]；没写就用固定的 live）。
    建连接变慢或连不上变多：马上减四分之一，5 分钟内不再加，多出来的（没排上队的、能领得少的）先停；最近 5 分钟都顺（官方关门时不敲门、没有样本，所以看长一点）：每 3 分钟最多加 10 个。返回现在的上限。"""
    lo, hi = (int(x) for x in cfg["live_auto"])
    slow, good = float(cfg.get("line_slow") or 2.5), float(cfg.get("line_good") or 1.8)
    if not AUTO["cap"]:
        AUTO["cap"] = min(hi, max(lo, int((fa._safe_json(STATE, {}) or {}).get("cap") or cfg.get("live") or lo)))
    n, med, bad = line_state(t)
    if n >= 12 and (bad > 0.15 or (med or 99) > slow):
        if t >= AUTO["hold"] - 180:                               # 减过以后先看 2 分钟，还慢才再减
            AUTO.update(cap=max(lo, int(min(AUTO["cap"], max(len(live), lo)) * 0.75)), hold=t + 300)
            log("line", n=n, med=round(med or -1, 2), bad=round(bad, 2), cap=AUTO["cap"], live=len(live), act="down")
    else:
        n, med, bad = line_state(t, 300)
        if n >= 20 and bad < 0.05 and med < good and t >= AUTO["hold"] and t - AUTO["up"] >= 175 and AUTO["cap"] < hi and len(live) >= AUTO["cap"] - 5:
            AUTO.update(cap=min(hi, AUTO["cap"] + 10), up=t)
            log("line", n=n, med=round(med, 2), bad=round(bad, 2), cap=AUTO["cap"], live=len(live), act="up")
    if t - AUTO["log"] > 600:
        AUTO["log"] = t
        n, med, bad = line_state(t, 600)
        log("line", n=n, med=round(med or -1, 2), bad=round(bad, 2), cap=AUTO["cap"], live=len(live))
    over = len(live) - AUTO["cap"]
    if over > 0:
        L = sorted((c for c in list(live.values()) if not c.receipt and not c.done and not c.quit.is_set()), key=lambda c: (c.w["rank"] != R_WIN if WIN and WIN.limit else 0, -(c.w["e"] or 0)))
        for c in L[max(0, len(L) - over):]:
            c.quit.set()
            CNT["line_quit"] += 1
    return AUTO["cap"]


def live_cap(cfg):
    """同时最多几个敲门：自动调的优先，没有就用固定的 live。"""
    return AUTO["cap"] if cfg.get("live_auto") and AUTO["cap"] else int(cfg.get("live") or 0)


def pick_live(a, cfg, n_live):
    """这一轮让哪些钱包开始敲门。light-claim-config.json 的 live = 同时最多几个（0 或没写 = 只受 max 限制，和以前一样）。
    12-29：几台电脑共用一条宽带时，每敲几次门就要新建一条连接，几百个一起敲会把线路占满、推理跟着变慢。
    位置不够时八成给能领得多的（a 已经按先后排好），两成给等得最久的和还没领过第一次水的；手上有排队回执的照样接上。名单 pool 不变，别的钱包不会回到主脚本去领。"""
    room = int(cfg.get("max") or 25) - n_live
    cap = live_cap(cfg)
    if cap <= 0:
        return a[:max(0, room)]
    room = max(0, min(room, cap - n_live))
    rc, rest = [w for w in a if w["rc"]], [w for w in a if not w["rc"]]
    if len(rc) >= room or len(rest) <= room - len(rc):
        return rc + rest[:max(0, room - len(rc))]
    room -= len(rc)
    old = room // 5
    top, left = rest[:room - old], rest[room - old:]
    fresh = random.sample([w for w in left if w["first"]], min(old // 2, sum(bool(w["first"]) for w in left)))       # 其中一半给还没领过第一次水的，不然它们永远排不上
    return rc + top + fresh + sorted((w for w in left if not w["first"]), key=lambda w: -(w["age"] or 0))[:old - len(fresh)]


def crowd(live):
    """票死了会回来接着敲门，同一个 IP 上可能挤了好几个：留能领得多的，别的先让位，下次再选。"""
    by = collections.defaultdict(list)
    for c in list(live.values()):
        if not c.done and not c.receipt and not c.quit.is_set():
            by[c.w["key"]].append(c)
    for L in by.values():
        L.sort(key=lambda c: (c.w["rank"] != R_WIN if WIN and WIN.limit else 0, -(c.w["e"] or 0)))
        for c in L[KNOCK_PER_IP:]:
            c.quit.set()
            CNT["yield"] += 1


SPARE = []                                                        # 没有钱包在领的时候，借谁的代理看队伍


def check_chain(ws):
    for w in ws[:4]:
        try:
            st, _, txt = Link(w["url"]).call("GET", "/chain", timeout=15)
            j = json.loads(txt)
            if st == 200:
                return j.get("genesisHash") == GENESIS and j.get("asyncClaims") is True and (j.get("agentClaims") or {}).get("path") == PATH_CLAIM
        except (OSError, http.client.HTTPException, ValueError):
            continue
    return None


def main():
    global WIN
    cfg = config()
    WIN = Window()
    if "--stats" in sys.argv:
        print(json.dumps(fa._safe_json(STATE, {}), ensure_ascii=False, indent=1)[:3000])
        return
    if "--dry" in sys.argv:
        t = time.time()
        CAP["v"] = fa.claim_cap()
        a, b, c = candidates(cfg or {})
        print("链高", WIN.head(), "有限制" if WIN.limit else "没有限制", "窗口里", len(WIN.inwin), "其中还欠花费", sum(x["need"] for x in WIN.inwin.values()),
              "先后分布", dict(collections.Counter(w["rank"] for w in a)), "窗口里但同 IP 有别的", len(c))
        print("窗口里能领的", [(w["name"], w["left"], round(w["e"], 1), w["pend"] is not None) for w in a + c if w["rank"] == R_WIN])
        print("全部能领的", len(b), "现在能上的（每个 IP 一个）", len(a), "其中首领", sum(w["first"] for w in a), "不到 24 小时的", sum((w["age"] or 99) < 24 for w in a),
              "待复查", sum(bool(w["pend"]) for w in a), "预计合计", round(sum(w["e"] for w in a)), "FLOP，用时 %.1f 秒" % (time.time() - t))
        print([(w["name"], round(w["e"], 1)) for w in a[:30]])
        return
    if not cfg:
        print("没开（light-claim-config.json 的 enabled 不是 true，或已到 until）")
        return
    lock = open(LOCKF, "a+")
    if not fa._try_lock(lock):
        print("已经有一个在跑")
        return
    t0, live, tsel, tsave, ttune = time.time(), {}, 0.0, 0.0, 0.0
    CAP["v"] = fa.claim_cap()
    load_receipts()
    load_streaks()
    log("start", max=cfg.get("max"), pid=os.getpid(), resume=len(RESUME), stuck=sum(x[0] >= BAD_502 for x in STREAK.values()))
    threading.Thread(target=watch, args=(live,), daemon=True).start()
    seen_chain, pool = None, []

    def beat(extra=()):
        save_receipts(live)
        try:
            WIN.publish()
        except OSError:
            pass
        fa.save_json(STATE, {"at": time.time(), "wallets": sorted(set(live) | set(pool) | set(extra)), "live": len(live), "pid": os.getpid(), "since": t0,
                             "gate": dict(GATE), "ver": 7, "cap": AUTO["cap"], "held_ip": len(PACE.until), "queued": sum(bool(c.receipt) for c in list(live.values())), "count": dict(CNT)})
    try:
        while time.time() - t0 < MAX_RUN_S:
            cfg = config()
            if not cfg:
                break
            for n in [n for n, c in live.items() if c.done]:
                live.pop(n)
            if cfg.get("live_auto") and time.time() - ttune > 60:
                ttune, was = time.time(), AUTO["cap"]
                try:
                    if tune(cfg, live, ttune) > was > 0:          # 放宽了：不用等下一轮，马上补人
                        tsel = 0.0
                except (TypeError, ValueError, KeyError) as e:    # 配置写错：当没开
                    AUTO["cap"] = 0
                    log("tune_fail", why=repr(e)[:120])
            if WIN.again:                                         # 限制刚解除 / 刚出现：马上重选；多余的过线钱包先撤下
                WIN.again, tsel = False, 0.0
                if WIN.limit:
                    for c in [c for c in live.values() if c.w["rank"] == R_FAR and not c.receipt][PROBE_N:]:
                        c.quit.set()
            if time.time() - tsel > SELECT_S or not tsel:
                a, pool, held = candidates({**cfg, "_probing": sum(c.w["rank"] == R_FAR for c in live.values())}, set(live), [c.w["key"] for c in list(live.values()) if not c.receipt or c.w["first"]])      # 已经排进队的只是查结果：同 IP 的下一个可以开始
                if not SPARE:
                    SPARE.extend(random.sample(a, min(20, len(a))))
                out_ = 0
                for w in held:                                    # 窗口里的在等同一个 IP：让排在后面的那个先停
                    for c in live.values():
                        if c.w["key"] == w["key"] and c.w["rank"] > R_WIN and not c.receipt:
                            c.quit.set()
                            out_ += 1
                pick = pick_live(a, cfg, len(live))
                if int(cfg.get("max") or 25) < 1000:              # 小范围试：只管选中的，别的还归主脚本
                    pool = [w["name"] for w in pick]
                if pick and seen_chain is None:
                    seen_chain = check_chain(pick)
                    if seen_chain is False:
                        log("chain_mismatch")
                        break
                if pick and seen_chain:
                    for k in range(0, len(pick), 40):             # 一次签 40 个，签好的先上
                        beat()
                        for w in sign(pick[k:k + 40]):
                            live[w["name"]] = c = Claim(w)
                            c.start()
                        if STOP.is_set() or not config():
                            break
                    log("select", add=len(pick), live=len(live), pool=len(pool), win=sum(w["rank"] == R_WIN for w in pick), first=sum(w["first"] for w in pick),
                        probe=sum(w["rank"] == R_FAR for w in pick), inwin=len(WIN.inwin), need=sum(x["need"] for x in list(WIN.inwin.values())), limit=WIN.limit)
                tsel = time.time() - (SELECT_S - 20 if out_ else 0)
                WIN.save()
            if time.time() - tsave > 20:
                tsave = time.time()
                crowd(live)
                beat()
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    except Exception as e:  # noqa: BLE001  没有窗口可看：错误写进日志
        log("crash", why=repr(e)[:300])
    finally:
        save_receipts(live)
        STOP.set()
        for c in list(live.values()):
            c.join(8)
        try:
            WIN.save()
        except OSError:
            pass
        try:
            fa.save_json(STATE, {"at": 0, "wallets": [], "cap": AUTO["cap"], "count": dict(CNT), "since": t0, "end": time.time()})
        except OSError:
            pass
        log("stop", count=dict(CNT))


if __name__ == "__main__":
    main()
