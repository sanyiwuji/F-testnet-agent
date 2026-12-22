"""FLOP 监控网页的数据服务。只用 Python 标准库。

  * 每 10 分钟在本机跑一次上级目录的 flop_hourly_report.py --json --nosnap（只读）；每小时过 5 分的那次不带 --nosnap，顺便记凭证快照；
  * 收其他电脑的推送：POST /api/push，要带推送密钥（Authorization: Bearer 或 X-Dash-Token），密钥放在 push_token.txt，没有这个文件就不收；
  * GET /             页面（index.html）
    GET /api/data     所有电脑的最新数据 + 最近 7 天每小时一行的趋势
    POST /api/refresh 立刻重算本机（1 分钟最多一次）
默认只监听本机 127.0.0.1:8787。页面没有登录，不要直接暴露到公网。
数据都在本文件夹 data/ 下：latest/<电脑名>.json、history/<电脑名>.json。

可用环境变量：FLOP_DASH_HOST、FLOP_DASH_PORT、FLOP_DASH_LOCAL_NAME（本机显示名，只能用英文、数字、- 和 _）、
FLOP_DASH_SCRIPT_DIR（脚本目录，默认上级目录）、FLOP_AGENT_DIR（钱包目录，默认脚本目录下的 agent100）、FLOP_DASH_PYTHON。
"""
import hmac
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOST = os.environ.get("FLOP_DASH_HOST", "127.0.0.1")
PORT = int(os.environ.get("FLOP_DASH_PORT", "8787"))
SCRIPT_DIR = Path(os.environ.get("FLOP_DASH_SCRIPT_DIR", str(HERE.parent)))
AGENT_DIR = os.environ.get("FLOP_AGENT_DIR", "agent100")
LOCAL_NAME = os.environ.get("FLOP_DASH_LOCAL_NAME", "local")
PY = os.environ.get("FLOP_DASH_PYTHON", sys.executable)
DATA = HERE / "data"
TOKEN_FILE = HERE / "push_token.txt"
LOG = HERE / "dash.log"
REFRESH_S = 600
KEEP_DAYS = 7
STALE_MIN = 90
MAX_PUSH = 512 * 1024
CST = timezone(timedelta(hours=8))
MACHINE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
LOCK = threading.Lock()
STATE = {"last_run": 0.0, "last_snap_hour": None, "last_error": None, "running": False, "push_at": {}}


def log(msg):
    try:
        if LOG.exists() and LOG.stat().st_size > 1_000_000:
            os.replace(LOG, LOG.with_suffix(".log.1"))
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now(CST):%m-%d %H:%M:%S} {msg}\n")
    except OSError:
        pass


def ptime(s):
    try:
        t = datetime.fromisoformat(str(s))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def jload(p, d):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return d


def atomic_write(p: Path, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def hist_row(d):
    inf, fau, vou, adr = d["infer"], d["faucet"], d["voucher"], d["addr"]
    return {"t": d["time"], "ok1": inf.get("ok1"), "c1": inf.get("c1"), "a1": inf.get("a1"), "waste1": inf.get("waste1"),
            "f1": fau.get("n1"), "v1": vou.get("d1") if vou.get("d1") is not None else vou.get("est1"),
            "chain": vou.get("d1") is not None, "stuck": adr.get("stuck"), "wallets": d.get("wallets"),
            "levels": {k: (d["lights"].get(k) or {}).get("level") for k in ("infer", "faucet", "voucher")}}


def store(d):
    """最新一份覆盖 latest/；趋势按北京时间每小时一行（同一小时后来的覆盖先来的），留 7 天。"""
    name = d["machine"]
    with LOCK:
        atomic_write(DATA / "latest" / f"{name}.json", d)
        hp = DATA / "history" / f"{name}.json"
        rows = [r for r in jload(hp, []) if isinstance(r, dict) and ptime(r.get("t"))]
        row = hist_row(d)
        hour = ptime(row["t"]).astimezone(CST).strftime("%Y-%m-%d %H")
        rows = [r for r in rows if ptime(r["t"]).astimezone(CST).strftime("%Y-%m-%d %H") != hour]
        rows.append(row)
        cut = datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)
        rows = sorted((r for r in rows if ptime(r["t"]) >= cut), key=lambda r: r["t"])
        atomic_write(hp, rows)


def valid(d):
    return (isinstance(d, dict) and MACHINE_RE.match(str(d.get("machine") or "")) and ptime(d.get("time"))
            and all(isinstance(d.get(k), dict) for k in ("lights", "infer", "faucet", "voucher", "addr")))


def run_local(snap=False):
    if STATE["running"]:
        return
    STATE["running"] = True
    try:
        args = [PY, str(SCRIPT_DIR / "flop_hourly_report.py"), AGENT_DIR, "--name", LOCAL_NAME, "--json"]
        if not snap:
            args.append("--nosnap")
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        flags = 0x08000000 if os.name == "nt" else 0          # CREATE_NO_WINDOW
        p = subprocess.run(args, cwd=str(SCRIPT_DIR), capture_output=True, timeout=600, env=env, creationflags=flags)
        d = json.loads(p.stdout.decode("utf-8"))
        if not valid(d):
            raise ValueError("汇报输出格式不对")
        store(d)
        STATE["last_error"] = None
        log(f"本机刷新完成{'（记快照）' if snap else ''}")
    except Exception as e:  # noqa: BLE001
        STATE["last_error"] = f"{type(e).__name__}: {str(e)[:200]}"
        log("本机刷新失败 " + STATE["last_error"])
    finally:
        STATE["last_run"] = time.time()
        STATE["running"] = False


def refresher():
    while True:
        now = datetime.now(CST)
        hour = now.strftime("%Y-%m-%d %H")
        snap = now.minute >= 5 and STATE["last_snap_hour"] != hour
        if snap or time.time() - STATE["last_run"] >= REFRESH_S:
            if snap:
                STATE["last_snap_hour"] = hour
            run_local(snap)
        time.sleep(20)


def view():
    now = datetime.now(timezone.utc)
    out = []
    for p in sorted((DATA / "latest").glob("*.json")) if (DATA / "latest").is_dir() else []:
        d = jload(p, None)
        if not valid(d):
            continue
        age = (now - ptime(d["time"])).total_seconds() / 60
        out.append({"name": d["machine"], "time": ptime(d["time"]).astimezone(CST).strftime("%m-%d %H:%M"),
                    "age_min": int(age), "stale": age > STALE_MIN, "data": d,
                    "history": jload(DATA / "history" / f"{d['machine']}.json", [])})
    out.sort(key=lambda m: -(m["data"].get("wallets") or 0))
    return {"now": now.astimezone(CST).strftime("%m-%d %H:%M"), "now_iso": now.isoformat(timespec="seconds"),
            "stale_min": STALE_MIN, "local_error": STATE["last_error"], "machines": out}


class H(BaseHTTPRequestHandler):
    server_version = "flop-dash"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Robots-Tag", "noindex")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            try:
                return self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
            except OSError:
                return self._send(500, {"error": "index.html missing"})
        if path == "/sample-data.js":          # 只给 ?demo 用
            try:
                return self._send(200, (HERE / "sample-data.js").read_bytes(), "text/javascript; charset=utf-8")
            except OSError:
                return self._send(404, {"error": "not_found"})
        if path == "/api/data":
            return self._send(200, view())
        if path == "/manifest.webmanifest":
            return self._send(200, {"name": "FLOP 监控", "short_name": "FLOP", "start_url": "/", "display": "standalone",
                                    "background_color": "#0f1412", "theme_color": "#0f1412"}, "application/manifest+json")
        return self._send(404, {"error": "not_found"})

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/refresh":
            if STATE["running"] or time.time() - STATE["last_run"] < 60:
                return self._send(429, {"ok": False, "error": "刚刷新过，1 分钟后再试"})
            threading.Thread(target=run_local, daemon=True).start()
            return self._send(202, {"ok": True})
        if path != "/api/push":
            return self._send(404, {"error": "not_found"})
        try:
            tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            tok = ""
        if len(tok) < 32:
            return self._send(503, {"ok": False, "error": "push_not_configured"})
        auth = self.headers.get("Authorization") or ""
        given = (self.headers.get("X-Dash-Token") or (auth[7:] if auth[:7].lower() == "bearer " else "")).strip()
        if not given or not hmac.compare_digest(given.encode(), tok.encode()):
            log(f"推送被拒（密钥不对）来自 {self.client_address[0]}")
            return self._send(401, {"ok": False, "error": "bad_token"})
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_PUSH:
            return self._send(413, {"ok": False, "error": "bad_size"})
        try:
            d = json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return self._send(400, {"ok": False, "error": "bad_json"})
        if not valid(d) or d["machine"] == LOCAL_NAME:
            return self._send(400, {"ok": False, "error": "bad_payload"})   # 格式不对，或名字和本机重名
        if abs((datetime.now(timezone.utc) - ptime(d["time"])).total_seconds()) > 3 * 3600:
            return self._send(400, {"ok": False, "error": "bad_time"})
        if time.time() - STATE["push_at"].get(d["machine"], 0) < 20:
            return self._send(429, {"ok": False, "error": "too_frequent"})
        STATE["push_at"][d["machine"]] = time.time()
        store(d)
        log(f"收到 {d['machine']} 推送，来自 {self.client_address[0]}")
        return self._send(200, {"ok": True, "machine": d["machine"]})


def main():
    while True:
        try:
            srv = ThreadingHTTPServer((HOST, PORT), H)
            break
        except OSError as e:
            if getattr(e, "winerror", None) == 10048 or getattr(e, "errno", None) in (48, 98):
                log("端口已被占用（多半已经在跑），这个实例退出")
                return
            log(f"还绑不上 {HOST}:{PORT}（{e}），30 秒后再试")
            time.sleep(30)
    log(f"启动：http://{HOST}:{PORT}")
    threading.Thread(target=refresher, daemon=True).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
