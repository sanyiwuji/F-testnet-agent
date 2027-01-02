#!/usr/bin/env python3
"""FLOP 每小时汇报（只读：不联网、不碰钱包密钥）。读 agent 目录下每个钱包的 run.log 最后一份报告、settlements.json、last-claim.json、state.json，
打印“推理 / 卡在哪 / 领水 / 凭证”四块和需要关注的点。唯一写的文件是 <agent 目录>/report-voucher-snapshots.json（每小时凭证快照，用来算增量）。
用法：python flop_hourly_report.py [agent 目录] [--name 机器名]
"""
import json, os, re, sys, time, collections
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
NOW = datetime.now(timezone.utc)
args = [a for a in sys.argv[1:] if not a.startswith("--")]
def _opt(k):
    return sys.argv[sys.argv.index(k) + 1] if k in sys.argv and sys.argv.index(k) + 1 < len(sys.argv) else None


NAME = _opt("--name") or (os.uname().nodename if hasattr(os, "uname") else "本机")
PUSH = _opt("--push")
TOKEN_FILE = _opt("--token-file")
JSON_ONLY = "--json" in sys.argv
NOSNAP = "--nosnap" in sys.argv          # 只读：不写凭证快照（监控网页每 10 分钟刷新时用）
args = [a for a in args if a not in {NAME, PUSH, TOKEN_FILE}]
BASE = os.path.abspath(args[0] if args else os.environ.get("FLOP_AGENT_DIR", "agent100"))
W = os.path.join(BASE, "wallets")
HDR = re.compile(r"===== FLOP 测试网 Agent 报告 (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")


def jload(p, d):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return d


def ptime(s):
    try:
        t = datetime.fromisoformat(str(s))
        return t if t.tzinfo else t.replace(tzinfo=CST)
    except (TypeError, ValueError):
        return None


def num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def tail_report(p, n=30000):
    try:
        with open(p, "rb") as f:
            f.seek(max(0, os.path.getsize(p) - n))
            t = f.read().decode("utf-8", "replace")
    except OSError:
        return None, ""
    b = [x for x in re.split(r"(?====== FLOP 测试网 Agent 报告 )", t) if HDR.search(x)]
    if not b:
        return None, ""
    return datetime.strptime(HDR.search(b[-1]).group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST), b[-1]


def infer_cat(inf, blk):
    """最后一轮“推理：”那句 → 分类（正常等待的用 ok: 开头）。"""
    if "✓ 推理成功" in blk and not inf:
        return "ok:本轮推理成功"
    s = inf
    m = re.search(r"上一轮没推理成功（(.*)），", s)
    if m:
        s = m.group(1)
    rules = [("先攒着", "ok:先攒着（花够了，等续领）"), ("CLI 版本太旧", "CLI 太旧"), ("排队", "排队等推理名额"), ("全队同时在推理", "排队等推理名额"),
             ("名额先让给", "排队等推理名额"), ("还没领到第一次水", "等第一次领水"), ("付不起", "余额不够"),
             ("不足", "余额不够"), ("手续费倍数涨到", "余额不够"), ("超过官方 CLI", "手续费超上限"),
             ("通道仍未关闭", "通道还没关"), ("进行中的通道", "通道还没关"), ("卡住的通道", "通道还没关"), ("结果未知", "结果待核对"),
             ("本轮失败", "矿工/报价失败"), ("探活失败", "矿工/报价失败"), ("没有可用的候选", "没有可用矿工"),
             ("正被其他钱包占用", "没有可用矿工"), ("连不上测试网 RPC", "RPC/网络"), ("读不到通道列表", "RPC/网络"),
             ("余额读取失败", "RPC/网络"), ("续领条件已满足", "ok:已花够，等续领"), ("花费已经够了", "ok:已花够，等续领"),
             ("达到上限", "ok:今天已到上限"), ("已关闭", "ok:推理已关闭")]
    for k, v in rules:
        if k in s:
            return v
    return "其他：" + re.sub(r"\d+(\.\d+)?", "N", s)[:24] if s else "ok:本轮没走到推理"


def fau_cat(fau):
    for k, v in (("冷却中", "冷却 24h"), ("先花后领", "要先花 0.425"), ("复查", "nonce 待复查"), ("网段", "网段额度用完"),
                 ("发起新请求", "正在请求"), ("跳过", "等待中"), ("要等到", "等待中")):
        if k in fau:
            return v
    return "其他"


def err_cat(msg):
    m = str(msg or "")
    for k, v in (("first turn failed", "第一轮失败·已快退"), ("Unsupported runtime", "CLI 太旧"), ("recovery failed", "回收失败·托管锁住"), ("State already discarded", "RPC 状态已裁剪"),
                 ("open outcome unknown", "开通道结果未知"), ("RPC unreachable", "RPC 连不上"), ("no live signed offer", "没有可用报价"),
                 ("OfferNonceUsed", "报价 nonce 被用掉"), ("CapacityFullyReserved", "矿工容量满"), ("outcome unknown", "结果未知"),
                 ("timed out", "矿工超时"), ("deadline", "矿工超时"), ("timeout", "矿工超时"), ("offer discovery HTTP", "报价索引出错"),
                 ("exceeds ceiling", "手续费超上限"), ("authentication challenge", "矿工鉴权失败")):
        if k in m:
            return v
    return "其他"


def fmt_n(x, d=2):
    return f"{x:,.{d}f}"


wallets = []
for d in sorted(os.listdir(W)) if os.path.isdir(W) else []:
    p = os.path.join(W, d)
    if os.path.isdir(p) and os.path.exists(os.path.join(p, "wallet.json")):
        wallets.append(d)
h1, h24, h6 = NOW - timedelta(hours=1), NOW - timedelta(hours=24), NOW - timedelta(hours=6)
S = collections.Counter()            # 推理计数
fail1 = collections.Counter(); waste1 = collections.defaultdict(float)
mt = []; ok_w1 = set(); ok_w24 = set(); ok_w6 = set(); rpc1 = collections.Counter()
stage = collections.Counter(); stuck = collections.defaultdict(list); normal = collections.Counter()
reported1 = 0; cli_old_w = 0
claims = collections.Counter(); fresp1 = collections.Counter()
new_tot = new_got = new_got24 = new_got1 = old_got1 = 0; new_wait = collections.Counter()
old_got24 = 0; old_state = collections.Counter()
vnow = {}
# 按整点统计的明细（北京时间整点，最近 48 格，最后一格是还没满的这一小时），给监控网页画图用
SER_N = 48
SER0 = NOW.astimezone(CST).replace(minute=0, second=0, microsecond=0) - timedelta(hours=SER_N - 1)
SER = {k: [0.0] * SER_N for k in ("ok", "ch", "spent", "waste", "v", "claims", "amt", "asks")}
VBIN = [0.005, 0.02, 0.05, 0.1]           # 单笔凭证的分档
vhist = [0] * (len(VBIN) + 1)
AB = {}                                   # 对比试验分组（settlements 的 mt.ab）
bal_total = bal_paused = 0.0
race_from = None                          # 抢位子白付的手续费从什么时候开始有记录


def known_bal(w, p, blk):
    """这个钱包最后一次真读到的余额：最后一轮没读到（网络断了一下）就往前找，别当成 0。"""
    m = re.search(r"当前余额：([\d.]+)", blk)
    if m:
        return num(m[1])
    b = (jload(os.path.join(BASE, "status", w + ".json"), {}) or {}).get("balance")
    if b is not None:
        return num(b)
    try:
        with open(os.path.join(p, "run.log"), "rb") as f:
            f.seek(max(0, os.path.getsize(os.path.join(p, "run.log")) - 60000))
            a = re.findall(r"当前余额：([\d.]+)", f.read().decode("utf-8", "replace"))
        return num(a[-1]) if a else 0.0
    except OSError:
        return 0.0


def slot(t):
    i = int((t - SER0).total_seconds() // 3600)
    return i if 0 <= i < SER_N else None


_ipp = jload(os.path.join(BASE, "ip-plan.json"), {}) if (jload(os.path.join(BASE, "ip-plan-config.json"), {}) or {}).get("enabled") else {}
PAUSED = set((_ipp or {}).get("paused") or ()) & set(wallets)     # 12-23：同 IP 已有主力、停掉领水的地址：不算进“卡住”
wallets = [w for w in wallets if w not in PAUSED]
WI = {}                                   # 每个钱包的简况，拼成“每个 IP 的情况”给监控网页


def in_session(p, last_rec):
    """这个钱包现在是不是正在推理：开始推理时写 mt-cfg.json，做完才记进 settlements。"""
    try:
        a = os.path.getmtime(os.path.join(p, "mt-cfg.json"))
    except OSError:
        return False
    try:
        b = max(a, os.path.getmtime(os.path.join(p, "mt-stats.json")))
    except OSError:
        b = a
    return a > (last_rec.timestamp() if last_rec else 0) and NOW.timestamp() - b < 2700


for w in wallets + sorted(PAUSED):        # 2027-01-02：停着的地址也有余额、凭证和当天的记录，合计里要算；“卡在哪”和个数只看在跑的
    p = os.path.join(W, w)
    st = jload(os.path.join(p, "state.json"), {}) or {}
    vc = st.get("voucher_cache") if isinstance(st.get("voucher_cache"), dict) else {}
    if vc.get("v") is not None:
        vnow[w] = num(vc.get("v"))
    rt, blk = tail_report(os.path.join(p, "run.log"))
    if rt and rt >= h1 and w not in PAUSED:
        reported1 += 1
    inf = (re.findall(r"^推理：(.*)$", blk, re.M) or [""])[-1]
    fau = (re.findall(r"^领水：(.*)$", blk, re.M) or [""])[0]
    stg = (re.findall(r"^阶段：(.*)$", blk, re.M) or [""])[-1]
    bal = known_bal(w, p, blk)
    bal_total += bal
    if w in PAUSED:
        bal_paused += bal
    if "CLI 版本太旧" in blk and rt and rt >= h1:
        cli_old_w += 1
    # 推理记录
    last_ok = last_rec = None; v24w = 0.0
    for s in jload(os.path.join(p, "settlements.json"), []) or []:
        if not isinstance(s, dict):
            continue
        t = ptime(s.get("time"))
        if not t:
            continue
        last_rec = max(last_rec, t) if last_rec else t
        if s.get("ok"):
            last_ok = max(last_ok, t) if last_ok else t
            if t >= h24:
                v24w += num((s.get("mt") or {}).get("gn")) * 2e-8 if isinstance(s.get("mt"), dict) else 0.0
        i_ = slot(t)
        if i_ is not None:
            m_ = s.get("mt") if isinstance(s.get("mt"), dict) else {}
            v_ = (num(m_.get("gn")) * 2e-8 if m_.get("gn") is not None else num(s.get("voucher_delta"))) if s.get("ok") else 0.0
            sp_ = max(num(s.get("net_spent")), 0)
            SER["ok"][i_] += bool(s.get("ok")); SER["ch"][i_] += bool(s.get("channel")); SER["spent"][i_] += sp_; SER["v"][i_] += v_
            if not s.get("ok"):
                SER["waste"][i_] += sp_
            if s.get("ok") and t >= h24:
                vhist[sum(v_ >= b for b in VBIN)] += 1
            if m_.get("ab") and s.get("channel"):
                g_ = AB.setdefault(str(m_["ab"]), {"ch": 0, "ok": 0, "v": 0.0, "spent": 0.0, "ff": 0, "gn": [], "t0": None})
                g_["ch"] += 1; g_["ok"] += bool(s.get("ok")); g_["v"] += v_; g_["spent"] += sp_; g_["ff"] += m_.get("stop") == "first_fail"
                if s.get("ok"):
                    g_["gn"].append(num(m_.get("gn")))
                ts_ = ptime(s.get("started")) or t
                g_["t0"] = min(g_["t0"], ts_) if g_["t0"] else ts_
        if t < h24:
            continue
        ok, ch, spent = bool(s.get("ok")), bool(s.get("channel")), num(s.get("net_spent"))
        S["a24"] += 1; S["c24"] += ch; S["ok24"] += ok; S["spent24"] += max(spent, 0)
        if ok:
            ok_w24.add(w)
        if ok and t >= h6:
            ok_w6.add(w)
        if t >= h1:
            rpc1["备用" if s.get("rpc") and "testnet.flop.network" not in str(s.get("rpc")) else "官方"] += 1
            S["a1"] += 1; S["c1"] += ch; S["ok1"] += ok; S["spent1"] += max(spent, 0)
            if ok:
                ok_w1.add(w); S["esc1"] += num(s.get("escrow")); S["fee1"] += max(spent - num(s.get("escrow")), 0)
            else:
                k = err_cat((s.get("error") or {}).get("message"))
                fail1[k] += 1
                if spent > 0.001:
                    waste1[k] += spent; S["waste1"] += spent
            m = s.get("mt") if isinstance(s.get("mt"), dict) else None
            if m and ok:
                mt.append(m)
    # 阶段
    if w in PAUSED:
        for x in (jload(os.path.join(p, "last-claim.json"), {}) or {}).get("history") or []:
            t = ptime(x.get("time")) if isinstance(x, dict) else None
            i_ = slot(t) if t else None
            if i_ is not None:
                SER["asks"][i_] += 1
                if x.get("result") == "success":
                    SER["claims"][i_] += 1; SER["amt"][i_] += num(x.get("amount"))
            if t and t >= h24 and x.get("result") == "success":
                claims["n24"] += 1; claims["amt24"] += num(x.get("amount"))
                if t >= h1:
                    claims["n1"] += 1; claims["amt1"] += num(x.get("amount"))
        continue
    if "还没领到第一次水" in stg:
        sg = "未领水"
    elif "救不回来" in stg:
        sg = "救不回来"
    elif "还差花费" in stg or "付得起" in stg:
        sg = "第一次领水后待花费" if stg.startswith("第一次") else "续领后待花费"
    elif "钱多" in stg:
        sg = "钱多·分次花余额"
    elif "已完成" in stg or "花费已够" in stg:
        sg = "已花够·等续领"
    else:
        sg = "其他"
    stage[sg] += 1
    cat = infer_cat(inf, blk)
    if cat.startswith("ok:"):
        normal[cat[3:]] += 1
    elif not last_ok or last_ok < h6:
        hrs = (NOW - last_ok).total_seconds() / 3600 if last_ok else None
        stuck[cat].append((hrs, bal))
    # 领水
    lc = jload(os.path.join(p, "last-claim.json"), {}) or {}
    hist = [x for x in (lc.get("history") or []) if isinstance(x, dict)]
    succ = [x for x in hist if x.get("result") == "success"]
    if lc.get("last_success") and lc["last_success"] not in succ:
        succ.append(lc["last_success"])
    WI[w] = {"b": bal, "run": in_session(p, last_rec), "rt": rt, "ok": last_ok, "v": v24w, "got": bool(succ), "cat": cat[3:] if cat.startswith("ok:") else cat}
    created = ptime(st.get("created_at"))
    is_new = (created and created >= NOW - timedelta(hours=72)) or not succ
    first_succ = min((ptime(x.get("time")) for x in succ if ptime(x.get("time"))), default=None)
    for x in succ:
        t = ptime(x.get("time")); i_ = slot(t) if t else None
        if i_ is not None:
            SER["claims"][i_] += 1; SER["amt"][i_] += num(x.get("amount"))
    for x in hist:
        t = ptime(x.get("time"))
        i_ = slot(t) if t else None
        if i_ is not None:
            SER["asks"][i_] += 1
        if t and t >= h1:
            fresp1["成功" if x.get("result") == "success" else (x.get("reason") or x.get("code") or "其他")] += 1
    got24 = [x for x in succ if (ptime(x.get("time")) or h24) >= h24]
    for x in got24:
        amt = num(x.get("amount"))
        claims["n24"] += 1; claims["amt24"] += amt
        claims["5" if amt == 5 else "10" if amt == 10 else "其他"] += 1
        if (ptime(x.get("time")) or h1) >= h1:
            claims["n1"] += 1; claims["amt1"] += amt
    if is_new:
        new_tot += 1
        if succ:
            new_got += 1
            if first_succ and first_succ >= h24:
                new_got24 += 1
            if first_succ and first_succ >= h1:
                new_got1 += 1
        else:
            new_wait[fau_cat(fau)] += 1
    else:
        if got24:
            old_got24 += 1
        if any((ptime(x.get("time")) or h24) >= h1 for x in got24):
            old_got1 += 1
        old_state[fau_cat(fau)] += 1

N = len(wallets)
# 抢位子没抢到、一条通道也没开成的：手续费照付，但不在 settlements 里（flop_agent v64 起记在 race-loss.jsonl）
race1 = race24 = 0.0; race_n1 = 0
try:
    with open(os.path.join(BASE, "race-loss.jsonl"), encoding="utf-8", errors="replace") as f:
        for ln in f:
            try:
                x = json.loads(ln); t = datetime.fromtimestamp(float(x["t"]), timezone.utc); fee = num(x.get("fee"))
            except (ValueError, KeyError, TypeError):
                continue
            race_from = min(race_from, t) if race_from else t
            i_ = slot(t)
            if i_ is not None:
                SER["spent"][i_] += fee; SER["waste"][i_] += fee
            if t >= h24:
                race24 += fee; S["spent24"] += fee
            if t >= h1:
                race1 += fee; race_n1 += int(x.get("n") or 1); S["spent1"] += fee; S["waste1"] += fee; waste1["抢位子没抢到"] += fee; fail1["抢位子没抢到"] += int(x.get("n") or 1)
except OSError:
    pass
# 凭证快照
snap_p = os.path.join(BASE, "report-voucher-snapshots.json")
snaps = jload(snap_p, []) or []
snaps = [x for x in snaps if isinstance(x, dict) and ptime(x.get("t"))]


def delta_since(hours):
    target = NOW - timedelta(hours=hours)
    # 12-22 修正：取离目标时间最近的快照，再按实际间隔折算成整 hours 小时。以前取“50 分钟以前最近的一份”，
    # 间隔常常是 1.5 小时却照写成 1 小时，数字偏大
    tol = timedelta(minutes=35) if hours <= 1 else timedelta(minutes=90)
    cand = [x for x in snaps if abs(ptime(x["t"]) - target) <= tol]
    if not cand:
        return None, None
    base = min(cand, key=lambda x: abs(ptime(x["t"]) - target))
    v = base.get("v") or {}
    dsum = sum(vnow[w] - num(v[w]) for w in vnow if w in v and vnow[w] >= num(v[w]))
    sp = (NOW - ptime(base["t"])).total_seconds() / 3600
    return dsum * hours / sp, sp   # 折算


d1, span1 = delta_since(1)
d24, span24 = delta_since(24)
snaps.append({"t": NOW.isoformat(timespec="seconds"), "v": {w: round(v, 6) for w, v in vnow.items()}})
snaps = [x for x in snaps if ptime(x["t"]) >= NOW - timedelta(hours=30)]
try:
    last_ = max((ptime(x["t"]) for x in snaps[:-1]), default=None)
    if NOSNAP and last_ and NOW - last_ < timedelta(minutes=50):      # 只读的那几次也补：离上一份满 50 分钟就写（以前定时推送一律不写，三台新 Mac 一直没有“链上新增”）
        raise OSError("nosnap")
    tmp = snap_p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(snaps, f)
    os.replace(tmp, snap_p)
except OSError:
    pass
mult = None
try:
    with open(os.path.join(BASE, "gas-log.jsonl"), "rb") as f:
        f.seek(max(0, os.path.getsize(os.path.join(BASE, "gas-log.jsonl")) - 200))
        mult = float(f.read().decode().strip().splitlines()[-1].split()[1])
except (OSError, ValueError, IndexError):
    pass

# ---------------- 输出（表格版：先结论，再四张小表；建议放在等宽代码块里看）
import unicodedata


def dw(x):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in str(x))


def lp(x, w):
    return str(x) + " " * max(0, w - dw(x))


def rp(x, w):
    return " " * max(0, w - dw(x)) + str(x)


def row(label, *vals, vw=8):
    return ("".join(rp(v, vw) for v in vals) + "  " + label).rstrip()


def pct(a, b):
    return f"{a / b:.0%}" if b else "-"


def ni(x):
    return f"{x:,.0f}"


FAU = {"faucet_busy": "水龙头忙", "FAUCET_UNAVAILABLE": "水龙头不可用", "ip_range_daily_budget": "网段今日额度满",
       "FAUCET_OUTCOME_UNKNOWN": "结果未知", "signing_held": "签名排队", "indexer_unavailable": "索引器不可用",
       "rate_limited": "被限速"}
mt_g = [num(m.get("gn")) for m in mt]
est1 = sum(mt_g) * 2e-8
avg_v = est1 / len(mt) if mt else 0
tot1 = sum(fresp1.values())
fr1 = fresp1["成功"] / tot1 if tot1 else None
top_fail = fail1.most_common(1)[0][0] if fail1 else "—"
avg24 = S["ok24"] / 24
nst = sum(len(v) for v in stuck.values())
nwait = sum(normal.values())
nok6 = max(N - nst - nwait, 0)
new_left = new_tot - new_got

# 结论（每块一盏灯 + 一句话）
if cli_old_w >= max(5, 0.1 * max(reported1, 1)):
    v_inf = ("🔴", f"1h 成功 {S['ok1']} 次（24h 平均每小时 {avg24:.0f}）。{cli_old_w} 个钱包报 CLI 太旧：链上升级了，等官方新版")
elif S["a1"] >= 20 and S["ok1"] == 0:
    v_inf = ("🔴", f"1h 一次没成功，最多的原因：{top_fail}")
elif S["ok1"] < 0.5 * avg24 or (S["c1"] >= 10 and S["ok1"] / S["c1"] < 0.2):
    v_inf = ("🟡", f"1h 成功 {S['ok1']} 次，低于 24h 平均每小时 {avg24:.0f} 次；最多的原因：{top_fail}")
else:
    v_inf = ("🟢", f"1h 成功 {S['ok1']} 次（24h 平均每小时 {avg24:.0f}）")
fau_main = "、".join(FAU.get(k, k) for k, _ in [kv for kv in fresp1.most_common() if kv[0] != "成功"][:2])
if tot1 >= 50 and claims["n1"] == 0:
    v_fau = ("🔴", f"1h 一次没领到，主要被拒：{fau_main}")
elif (fr1 is not None and tot1 >= 50 and fr1 < 0.1) or (new_tot >= 20 and new_left / new_tot > 0.5):
    v_fau = ("🟡", f"1h 领到 {claims['n1']} 次（请求成功率 {pct(fresp1['成功'], tot1)}），主要被拒：{fau_main}"
             + (f"；新地址还有 {new_left} 个没领到第一次" if new_left else ""))
else:
    v_fau = ("🟢", f"1h 领到 {claims['n1']} 次，24h {claims['n24']} 次")
v_txt = (f"1h 链上 +{d1:.3f}" if d1 is not None else f"1h 预计 +{est1:.3f}") + (f"，每次平均 {avg_v:.4f}" if mt else "")
if S["ok1"] == 0:
    v_vou = ("🔴", "1h 没有新凭证（推理没成功）")
elif mt and avg_v < 0.01:
    v_vou = ("🟡", v_txt + "，偏低（矿工算力低或多轮中途出错）")
else:
    v_vou = ("🟢", v_txt)

def cli_update_note():
    """CLI 自动升级（cli-upgrade/cli_autoupdate.py）的结果：平时不显示，刚升级过或需要人看时才出一条提醒。"""
    try:
        with open(os.path.join(BASE, "cli-update-status.json"), encoding="utf-8") as f:
            c = json.load(f)
        ago = lambda k: (NOW - datetime.fromisoformat(c[k])).total_seconds() / 3600 if c.get(k) else 1e9
        if ago("checked_at") > 3:
            return f"CLI 自动检查已经 {min(ago('checked_at'), 999):.0f} 小时没跑，要看一下"
        if c.get("state") in ("waiting", "blocked", "failed", "attention", "rolled_back"):
            return f"CLI：{c.get('message')}"
        if int(c.get("errors") or 0) >= 6:
            return f"CLI 自动检查连续 {c['errors']} 次连不上官方"
        if os.path.exists(os.path.join(BASE, "mt-off.txt")):
            return "CLI 升级后多轮推理接口变了，暂时只做单轮，要适配"
        if ago("switched_at") <= 24:
            return f"CLI 已自动升级到 {c.get('cli')}（{datetime.fromisoformat(c['switched_at']).astimezone(CST):%m-%d %H:%M} 北京）" + ("，核对正常" if c.get("verified") else "")
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return ""


def tip_note():
    """开通道小费的行情（脚本自己记在 tip-market.json）：返回 (一行说明, 提醒)。没开自动跟价 = ("", "")。"""
    o, d = jload(os.path.join(BASE, "mt-overrides.json"), {}), jload(os.path.join(BASE, "tip-market.json"), {})
    if not isinstance(o, dict) or not isinstance(d, dict) or o.get("tip_auto", True) is not True or o.get("tip") == 0:
        return "", ""
    try:
        t = datetime.now().timestamp() * 1000
        got = lambda k, m: [x for x in d.get(k) or [] if 0 <= t - x[0] < m * 60000]  # noqa: E731
        med = lambda a: (sorted(a)[(len(a) - 1) // 2] + sorted(a)[len(a) // 2]) / 2  # noqa: E731
        top, s, s10, hit, miss = float(o.get("tip_max") or 0.3), got("s", 40), got("s", 10), got("hit", 60), got("miss", 60)
        if not s:
            return "小费：最近 40 分钟没有行情", ""
        fl = max(med([x[1] for x in s10]) if s10 else 0, med([x[1] for x in s]))
        cap = (d.get("sat") or {}).get("open")                     # 封顶线：小费付到这里就满分了，再多付也不会更靠前
        real = fl                                                  # 真实行情；2027-01-01 起大家抢位子都付 1 以上，封顶线只剩判断排不排得进的用处
        fl = min(fl, cap) if cap else fl
        pay = med([x[1] for x in hit[-15:]]) if hit else None
        n = len(hit) + len(miss)
        line = f"小费：别人付的中位数 {real:.2f}" + (f"，我们付 {pay:.3f}" if pay is not None else "") + f"（上限 {top:g}）" + (f"；1h 开通道进块 {len(hit)}/{n}（{pct(len(hit), n)}）" if n else "")
        if fl >= top:
            return line, f"开通道的小费门槛 {fl:.2f} 已经超过上限 {top:g}：先不开通道了，要不要提高上限得你决定"
        if len(miss) >= 10 and len(miss) > len(hit):
            return line, f"开通道的交易大多没进区块（1h 没进 {len(miss)}、进了 {len(hit)}）：链上拥堵，小费没跟上"
        if (min(fl * 1.35 + 0.005, cap * 1.03) if cap else fl * 1.35 + 0.005) >= top:
            return line, f"开通道的小费门槛涨到 {fl:.2f}，快到上限 {top:g} 了"
        return line, ""
    except (TypeError, ValueError, IndexError, KeyError):
        return "", ""


# 其他提醒（最多 3 条，不重复结论里的）
A = []
TIP_LINE, TIP_UP = tip_note()
if TIP_UP:
    A.append(TIP_UP)
CLI_UP = cli_update_note()
if CLI_UP:
    A.append(CLI_UP)
if N and reported1 < 0.8 * N:
    A.append(f"1h 内只有 {reported1}/{N} 个钱包跑过一轮：runner 停了、卡住，或钱包太多轮不过来")
if S["waste1"] > 10:
    A.append(f"失败花掉或锁住 {S['waste1']:.0f} FLOP/h，主要是 " + "、".join(k for k, _ in sorted(waste1.items(), key=lambda kv: -kv[1])[:2])
             + "（锁住的托管等通道超时能退回）")
rpc_bad = fail1.get("开通道结果未知", 0) + fail1.get("RPC 状态已裁剪", 0)
if S["a1"] >= 20 and rpc_bad > 0.3 * S["a1"]:
    A.append(f"开通道结果未知 + RPC 状态已裁剪 {rpc_bad} 次（占尝试 {pct(rpc_bad, S['a1'])}）：RPC 不稳，或链上拥堵、小费不够"
             + (f"，1h 有 {rpc1['备用']} 次走备用 RPC" if rpc1["备用"] else ""))
big = sorted(stuck.items(), key=lambda kv: -len(kv[1]))
if big and N and len(big[0][1]) > 0.2 * N and big[0][0] != "CLI 太旧":
    A.append(f"{len(big[0][1])} 个钱包（{pct(len(big[0][1]), N)}）卡在“{big[0][0]}”")

def ip_rows():
    """每个 IP 一行：编号、状态（run 正在推理 / ok 正常 / wait 等续领 / bad 有问题 / stop 停了）、主力地址和余额、原因、同 IP 其他地址。不含代理地址。"""
    out, broke, start = [], (_ipp or {}).get("broke") or {}, set((_ipp or {}).get("starter") or ())
    for names in (_ipp or {}).get("ips") or []:
        ws = [n for n in names if n in WI]
        got = [n for n in ws if WI[n]["got"]]
        m = max(got, key=lambda n: WI[n]["b"]) if got else None
        run = [n for n in ws if WI[n]["run"]]
        oks = [WI[n]["ok"] for n in ws if WI[n]["ok"]]
        rts = [WI[n]["rt"] for n in ws if WI[n]["rt"]]
        lo, lr = max(oks) if oks else None, max(rts) if rts else None
        fed = bool(lo and lo >= h24)
        if run:
            s, r = "run", "正在推理（" + "、".join(run) + "）"
        elif not lr or NOW - lr > timedelta(hours=4):
            s, r = "stop", "停了：超过 4 小时没跑过一轮"
        elif not m:
            q = next((n for n in names if n in start), None)
            s, r = "bad", "没有一个地址领到过水" + (f"，{q} 在排队领" if q else "")
        elif WI[m]["b"] < 1.9:
            s, r = ("bad", "亏空：没钱，也没花够续领") if names[0] in broke else ("wait", "花够了，等续领")
        elif fed:
            s, r = "ok", WI[m]["cat"]
        elif WI[m]["cat"][:3] in ("先攒着", "已花够"):
            s, r = "wait", "花够了，等续领（超过 24 小时没出凭证）"
        else:
            s, r = "bad", "有钱，但 24 小时没出过凭证：" + WI[m]["cat"]
        g = re.search(r"(\d+)", names[0])
        out.append({"n": int(g.group(1)) if g else len(out) + 1, "s": s, "r": r, "m": m, "b": round(WI[m]["b"], 2) if m else None,
                    "v": round(sum(WI[n]["v"] for n in ws), 3), "h": round((NOW - lo).total_seconds() / 3600, 1) if lo else None,
                    "o": [[n, round(WI[n]["b"], 1) if n in WI else None, "停领" if n in PAUSED else "没领过水" if not WI[n]["got"] else "备用"]
                          for n in names if n != m and (n in WI or n in PAUSED)]})
    return out


L = []
if PAUSED:
    NAME_N = f"{N}（另有 {len(PAUSED)} 个停领）"
else:
    NAME_N = str(N)
L.append(f"【{NAME}】{NOW.astimezone(CST):%m-%d %H:%M} 北京｜钱包 {NAME_N}｜手续费 {mult:.0f}×" if mult else f"【{NAME}】{NOW.astimezone(CST):%m-%d %H:%M} 北京｜钱包 {N}")
L.append("")


def guard_brief():
    """自检程序（flop_guard.py）最新的结果；没装、没开或 40 分钟没更新时返回 None。"""
    g = jload(os.path.join(BASE, "guard-state.json"), None)
    if not isinstance(g, dict) or not (jload(os.path.join(BASE, "guard-config.json"), {}) or {}).get("enabled"):
        return None
    t = NOW.timestamp()
    fx = [f for f in g.get("fixes") or [] if isinstance(f, dict)]
    return {"at": g.get("at"), "when": g.get("when"), "stale": t - num(g.get("at")) > 2400, "level": {"g": "green", "y": "yellow", "r": "red"}.get(g.get("level")),
            "off": bool(g.get("off")), "items": [{k: i.get(k) for k in ("k", "n", "v", "lv", "note")} for i in g.get("items") or []], "need": [str(x)[:200] for x in g.get("need") or []][:8],
            "fixes": [{"t": f.get("t"), "what": f.get("what"), "why": f.get("why"), "res": f.get("res")} for f in fx[-12:]],
            "fix24": sum(t - num(f.get("t")) < 86400 for f in fx), "block": g.get("block") or {}, "h2_skip": sorted(g.get("h2_skip") or {}), "top": g.get("top") or [], "avg": g.get("avg"), "hist": (g.get("hist") or [])[-150:]}


GUARD = guard_brief()
if GUARD:
    L.append(f"{ {'green': '🟢', 'yellow': '🟡', 'red': '🔴'}.get(GUARD['level'], '⚪')} 自检：{'40 分钟没更新' if GUARD['stale'] else {'green': '全部正常', 'yellow': '有几项要注意', 'red': '有异常'}.get(GUARD['level'], '-')}"
             f"｜24h 自动修了 {GUARD['fix24']} 次" + (f"｜还要查 {len(GUARD['need'])} 件" if GUARD["need"] else ""))
L.append(f"{v_inf[0]} 推理：{v_inf[1]}")
if TIP_LINE:
    L.append(TIP_LINE)
L.append(f"{v_fau[0]} 领水：{v_fau[1]}")
L.append(f"{v_vou[0]} 凭证：{v_vou[1]}")
for a in A[:3]:
    L.append(f"⚠️ {a}")

L.append("")
L.append("① 推理")
L.append(row("", "1h", "24h"))
L.append(row("成功次数", ni(S["ok1"]), ni(S["ok24"])))
L.append(row("成功的钱包数", ni(len(ok_w1)), ni(len(ok_w24))))
L.append(row("尝试次数", ni(S["a1"]), ni(S["a24"])))
L.append(row("开了通道", ni(S["c1"]), ni(S["c24"])))
L.append(row("通道成功率", pct(S["ok1"], S["c1"]), pct(S["ok24"], S["c24"])))
L.append(row("净花费 FLOP", ni(S["spent1"]), ni(S["spent24"])))
L.append(row("其中失败花掉/锁住", ni(S["waste1"]), "-"))
if fail1:
    L.append("失败最多：" + " · ".join(f"{k} {v}" for k, v in fail1.most_common(4)))

L.append("")
L.append(f"② 地址卡在哪（共 {N}，1h 内跑过一轮 {reported1}）")
L.append(row("6 小时内推理成功过", ni(nok6), pct(nok6, N)))
L.append(row("正常等待（等续领）", ni(nwait), pct(nwait, N)))
L.append(row("超过 6 小时没成功", ni(nst), pct(nst, N)))
def row2(a, b, c, d):
    return rp(b, 8) + rp(c, 8) + rp(d, 8) + "  " + a
L.append("  卡住原因：个数｜已卡多久｜余额（后两列是中位数，- 表示从没成功过）")
for k, v in big[:6]:
    hrs = sorted(x[0] for x in v if x[0] is not None)
    bals = sorted(x[1] for x in v)
    never = sum(1 for x in v if x[0] is None)
    took = f"{hrs[len(hrs) // 2]:.0f}h" if hrs and never < len(v) / 2 else "-"
    L.append(row2(k[:9], ni(len(v)), took, f"{bals[len(bals) // 2]:.1f}"))
if len(big) > 6:
    L.append(row2("其他", ni(sum(len(v) for _, v in big[6:])), "", "").replace("    ", "    ", 1))

L.append("")
L.append("③ 领水")
L.append(row("", "1h", "24h"))
L.append(row("领到次数", ni(claims["n1"]), ni(claims["n24"])))
L.append(row("领到 FLOP", ni(claims["amt1"]), ni(claims["amt24"])))
L.append(row("请求成功率", pct(fresp1["成功"], tot1), "-"))
L.append(row(f"新地址领到第一次", ni(new_got1), ni(new_got24)))
L.append(row(f"老地址领到（24h 是 领到/老地址总数）", ni(old_got1), f"{old_got24}/{N - new_tot}"))
if fresp1:
    L.append("1h 被拒：" + " · ".join(f"{FAU.get(k, k)} {v}" for k, v in [kv for kv in fresp1.most_common() if kv[0] != "成功"][:4]))
if new_left:
    L.append(f"新地址没领到的 {new_left}：" + " · ".join(f"{k} {v}" for k, v in new_wait.most_common(3)))
L.append("老地址现在：" + " · ".join(f"{k} {v}" for k, v in old_state.most_common(4)))

L.append("")
L.append("④ 凭证（G_n × 2e-8）")
L.append(row("", "1h", "24h"))
L.append(row("链上新增" + ("（跑满 1 小时 / 1 天后才有数）" if d1 is None or d24 is None else ""),
             f"{d1:.3f}" if d1 is not None else "-", f"{d24:.2f}" if d24 is not None else "-"))
L.append(row("多轮预计新增", f"{est1:.3f}", "-"))
L.append(row("每次推理平均", f"{avg_v:.4f}" if mt else "-", "-"))
L.append(row("每花 1 FLOP 得", f"{est1 / S['spent1']:.4f}" if S["spent1"] and mt else "-", "-"))
if mt:
    stops = collections.Counter(str(m.get("stop")) for m in mt)
    caps = sorted(num(m.get("cap")) for m in mt if m.get("cap"))
    STOP = {"target": "到目标", "time": "到时间", "error": "出错", "turns": "到轮数", "max_turns": "到轮数", "deadline": "快到期", "busy": "矿工一直忙", "cap_lost": "矿工校准失效"}
    L.append(f"多轮：平均 {sum(num(m.get('turns')) for m in mt) / len(mt):.1f} 轮 · 停在 "
             + " · ".join(f"{STOP.get(k, k)} {v}" for k, v in stops.most_common(3))
             + (f" · 矿工算力中位 {caps[len(caps) // 2]:,.0f}" if caps else ""))
L.append(f"全部钱包凭证合计 {sum(vnow.values()):,.2f}")
TEXT = "\n".join(L)
LV = {"🔴": "red", "🟡": "yellow", "🟢": "green"}


def _med(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else None


order = ["未领水", "第一次领水后待花费", "续领后待花费", "已花够·等续领", "钱多·分次花余额", "救不回来", "其他"]
stuck_rows = []
for k, v in big:
    hrs = [x[0] for x in v if x[0] is not None]
    never = sum(1 for x in v if x[0] is None)
    stuck_rows.append({"reason": k, "n": len(v), "hours": None if never >= len(v) / 2 else _med(hrs),
                       "never": never, "balance": _med([x[1] for x in v])})
DATA = {
    "v": 1, "machine": NAME, "time": NOW.isoformat(timespec="seconds"), "wallets": N, "reported1": reported1, "gas_mult": mult,
    "lights": {"infer": {"level": LV[v_inf[0]], "text": v_inf[1]}, "faucet": {"level": LV[v_fau[0]], "text": v_fau[1]},
               "voucher": {"level": LV[v_vou[0]], "text": v_vou[1]}},
    "alerts": A[:3],
    "guard": GUARD,
    "ips": ip_rows(),
    "infer": {"ok1": S["ok1"], "ok24": S["ok24"], "okw1": len(ok_w1), "okw24": len(ok_w24), "a1": S["a1"], "a24": S["a24"],
              "c1": S["c1"], "c24": S["c24"], "spent1": round(S["spent1"], 3), "spent24": round(S["spent24"], 3),
              "waste1": round(S["waste1"], 3), "fails1": fail1.most_common(8),
              "waste_by1": sorted(((k, round(v, 3)) for k, v in waste1.items()), key=lambda kv: -kv[1])[:5],
              "rpc_fallback1": rpc1["备用"], "rpc_total1": sum(rpc1.values())},
    "addr": {"ok6": nok6, "wait": nwait, "stuck": nst, "stages": [[k, stage[k]] for k in order if stage[k]], "stuck_rows": stuck_rows[:10]},
    "faucet": {"n1": claims["n1"], "n24": claims["n24"], "amt1": round(claims["amt1"], 3), "amt24": round(claims["amt24"], 3),
               "resp1": tot1, "ok_resp1": fresp1["成功"],
               "rejects1": [[FAU.get(k, k), v] for k, v in fresp1.most_common() if k != "成功"][:6],
               "new_tot": new_tot, "new_got": new_got, "new_got1": new_got1, "new_got24": new_got24, "new_left": new_left,
               "new_wait": new_wait.most_common(5), "old_tot": N - new_tot, "old_got1": old_got1, "old_got24": old_got24,
               "old_state": old_state.most_common(6)},
    "voucher": {"d1": None if d1 is None else round(d1, 6), "d24": None if d24 is None else round(d24, 6), "est1": round(est1, 6),
                "sessions1": len(mt), "avg": round(avg_v, 6), "per_flop": round(est1 / S["spent1"], 6) if S["spent1"] and mt else None,
                "turns_avg": round(sum(num(m.get("turns")) for m in mt) / len(mt), 2) if mt else None,
                "stops": collections.Counter(str(m.get("stop")) for m in mt).most_common(4),
                "cap_median": _med([num(m.get("cap")) for m in mt if m.get("cap")]), "total": round(sum(vnow.values()), 4)},
    "balance": round(bal_total, 2), "balance_paused": round(bal_paused, 2), "paused": len(PAUSED),
    "race": {"n1": race_n1, "fee1": round(race1, 2), "fee24": round(race24, 2), "from": race_from.isoformat(timespec="seconds") if race_from else None},
    "series": {"t0": SER0.isoformat(timespec="seconds"), "n": SER_N, **{k: [round(x, 5) if k in ("v", "spent", "waste", "amt") else int(x) for x in v] for k, v in SER.items()}},
    "vhist": {"edges": VBIN, "n": vhist},
    "ab": {k: {"ch": g["ch"], "ok": g["ok"], "v": round(g["v"], 5), "spent": round(g["spent"], 3), "ff": g["ff"], "gn_med": _med(g["gn"]),
               "t0": g["t0"].isoformat(timespec="seconds") if g["t0"] else None} for k, g in AB.items()},
    "text": TEXT,
}
if JSON_ONLY:
    print(json.dumps(DATA, ensure_ascii=False))
else:
    print(TEXT)
if PUSH:
    import urllib.request
    tok = (os.environ.get("FLOP_REPORT_TOKEN") or "").strip()
    if not tok and TOKEN_FILE:
        try:
            tok = open(TOKEN_FILE, encoding="utf-8").read().strip()
        except OSError:
            tok = ""
    if not tok:
        print("推送跳过：没有 token（--token-file 或 FLOP_REPORT_TOKEN）", file=sys.stderr)
        sys.exit(2)
    req = urllib.request.Request(PUSH, data=json.dumps(DATA, ensure_ascii=False).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + tok,
                                          "User-Agent": "flop-hourly-report/1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            print(f"推送成功：HTTP {resp.status}", file=sys.stderr)
    except Exception as e:  # 不打印 token
        print(f"推送失败：{type(e).__name__}: {getattr(e, 'code', '')} {str(getattr(e, 'reason', e))[:120]}", file=sys.stderr)
        sys.exit(3)
