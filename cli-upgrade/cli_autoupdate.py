#!/usr/bin/env python3
"""官方 CLI 自动升级（由 flop_agent.py 每 20 分钟触发一次；也可以手动跑）。

  python3 cli-upgrade/cli_autoupdate.py            检查，需要就升级
  python3 cli-upgrade/cli_autoupdate.py --check    只检查，不改任何东西
  python3 cli-upgrade/cli_autoupdate.py --rollback 换回上一个版本

什么时候升级：
  * 现在的 CLI 不支持链上当前版本（这时推理已经停了），而官方新版支持 → 立刻升级；
  * 现在的还能用、官方有更新的版本、也支持当前链 → 等它发布满 6 小时再升级（链升级前就换好，避免停产）；
  * 链升级了、官方还没发支持它的版本 → 等，每 10 分钟查一次。
怎么换：官方新版装到 runtime/cli-versions/<版本>/ → 现在的 CLI 打过手续费补丁的话，新版也打上（没打过就不打）→ 检查多轮推理用的接口、手续费上限、支持当前链 → 全过了才把
npm-global 里的 cli 目录（链接）指到新版。旧版原样留着，正在跑的推理继续用旧版。换完 20 分钟后核对，明显不对就自动换回去。
只装官方 npm 包，不改版本检查；不碰钱包、密码、代理；直连 npm 和官方 RPC，不走钱包代理。
结果写在 agent100/cli-update-status.json 和 cli-upgrade/update.log。"""
import collections, glob, io, json, os, re, shutil, subprocess, sys, tarfile, time, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("FLOP_CLIUP_ROOT") or HERE.parent)
AGENT = Path(os.environ.get("FLOP_CLIUP_AGENT") or os.environ.get("FLOP_AGENT_DIR") or ROOT / "agent100")
WIN = os.name == "nt"
RT = ROOT / "runtime"
CUR = RT / "npm-global" / ("node_modules" if WIN else "lib/node_modules") / "@flop-labs" / "cli"
VERS = RT / "cli-versions"
_N, _P = RT / "node" / ("node.exe" if WIN else "bin/node"), RT / "node" / ("npm.cmd" if WIN else "bin/npm")     # 没放在 runtime/ 里就用系统装的
NODE = Path(os.environ.get("FLOP_CLIUP_NODE") or (_N if _N.exists() else shutil.which("node") or _N))
NPM = os.environ.get("FLOP_CLIUP_NPM") or str(_P if _P.exists() else shutil.which("npm") or _P)
PATCH = next((p for p in (HERE / "patch-cli-fee-ceiling.py", HERE.parent / "patch-cli-fee-ceiling.py") if p.exists()), HERE.parent / "patch-cli-fee-ceiling.py")
RPC, REG = "https://testnet.flop.network/", "https://registry.npmjs.org/"
STATUS, LOG, LOCK = AGENT / "cli-update-status.json", HERE / "update.log", AGENT / ".cli-update.lock"
MT_OFF = AGENT / "mt-off.txt"                 # 有这个文件时 flop_agent.py 只做单轮推理
REHEARSE = HERE / "rehearse.txt"
SOAK_H = float(os.environ.get("FLOP_CLIUP_SOAK_H", "6"))
FEE, KEEP = "110", 4
BJ = timezone(timedelta(hours=8))
SP = {"text": True, "encoding": "utf-8", "errors": "replace", **({"creationflags": 0x08000000} if WIN else {})}
MT_CHECKS = {"session_file", "chatTurn", "aggregateGn", "fields", "direct_session_calls_chatTurn_once"}


def log(m):
    line = f"{datetime.now(BJ):%Y-%m-%d %H:%M:%S} {m}"
    print(line, flush=True)
    try:
        if LOG.exists() and LOG.stat().st_size > 1_000_000:
            os.replace(LOG, LOG.with_suffix(".log.1"))
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def clean_env():
    """去掉钱包代理和密码之类的环境变量：npm、node 直连官方，也不该看到它们。"""
    drop = re.compile(r"proxy|password|passphrase|keystore|secret|token|mnemonic|^NODE_OPTIONS$|^NODE_USE_ENV_PROXY$|^npm_config_", re.I)
    e = {k: v for k, v in os.environ.items() if not drop.search(k)}
    e["PATH"] = str(NODE.parent) + os.pathsep + e.get("PATH", "")
    e["NO_UPDATE_NOTIFIER"] = "1"
    return e


def get(url, data=None, timeout=40):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for i in range(3):
        try:
            with op.open(urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", "User-Agent": "flop-cli-update/1"}), timeout=timeout) as r:
                return r.read()
        except Exception:
            if i == 2:
                raise
            time.sleep(4 * (i + 1))


def vt(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v))[:3])


def specs(text):
    m = re.search(r"SUPPORTED_SPEC_VERSIONS\s*=\s*Object\.freeze\(\[([^\]]*)\]", text)
    return [int(x.strip().replace("_", "")) for x in m.group(1).split(",") if x.strip()] if m else []


def caret_ok(v, rng):
    base, x = vt(rng.lstrip("^~>=< ")), vt(v)
    if "-" in v or len(x) < 3 or len(base) < 3:
        return False
    if rng.startswith("^"):
        n = 1 if base[0] else 2 if base[1] else 3
        return x[:n] == base[:n] and x >= base
    return x[:2] == base[:2] and x >= base if rng.startswith("~") else x == base


def installed(d=None):
    d = Path(d or CUR)
    try:
        return (json.loads((d / "package.json").read_text("utf-8"))["version"],
                json.loads((d / "node_modules/@flop-labs/sdk/package.json").read_text("utf-8"))["version"],
                specs((d / "node_modules/@flop-labs/sdk/dist/runtime-compatibility.js").read_text("utf-8")))
    except (OSError, ValueError, KeyError):
        return None, None, []


def check():
    o = {"checked_at": datetime.now(BJ).isoformat(timespec="seconds")}
    o["chain_spec"] = int(os.environ.get("FLOP_CLIUP_SPEC") or json.loads(get(RPC, json.dumps({"id": 1, "jsonrpc": "2.0", "method": "state_getRuntimeVersion", "params": []}).encode()))["result"]["specVersion"])
    o["cli"], o["sdk"], sup = installed()
    o["supported"] = o["chain_spec"] in sup
    cli = json.loads(get(REG + "@flop-labs%2fcli"))
    v = o["npm_cli"] = cli["dist-tags"]["latest"]
    rng = cli["versions"][v].get("dependencies", {}).get("@flop-labs/sdk", "")
    sdk = json.loads(get(REG + "@flop-labs%2fsdk"))
    c = sorted((x for x in sdk["versions"] if caret_ok(x, rng)), key=vt)
    o["npm_sdk"] = c[-1] if c else None
    new = sup if (v, o["npm_sdk"]) == (o["cli"], o["sdk"]) else []      # 已经是最新就不用再下载 SDK 包来看
    if c and not new:
        with tarfile.open(fileobj=io.BytesIO(get(sdk["versions"][c[-1]]["dist"]["tarball"], timeout=120)), mode="r:gz") as tf:
            new = specs(tf.extractfile("package/dist/runtime-compatibility.js").read().decode("utf-8"))
    o["npm_supported"] = o["chain_spec"] in new
    pub = max(str(cli.get("time", {}).get(v) or ""), str(sdk.get("time", {}).get(o["npm_sdk"]) or "") if vt(v) == vt(o["cli"] or "0") else "")
    o["npm_age_h"] = round((datetime.now(timezone.utc) - datetime.fromisoformat(pub.replace("Z", "+00:00")[:19] + "+00:00")).total_seconds() / 3600, 1) if pub else 0
    newer = vt(v) > vt(o["cli"] or "0") or (vt(v) == vt(o["cli"] or "0") and vt(o["npm_sdk"] or "0") > vt(o["sdk"] or "0"))
    if newer and o["npm_supported"] and (not o["supported"] or o["npm_age_h"] >= SOAK_H):
        o["action"] = "upgrade"
    elif not o["supported"]:
        o["action"] = "wait"
    else:
        o["action"] = "soak" if newer and o["npm_supported"] else "none"
    return o


def run(cmd, timeout, extra=None):
    p = subprocess.run([str(x) for x in cmd], capture_output=True, timeout=timeout, env={**clean_env(), **(extra or {})}, cwd=str(HERE), **SP)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def fee_patched(d=None):
    """现在用的 CLI 打过手续费补丁吗：没打过说明用户没同意，自动升级也不替他打。"""
    try:
        t = (Path(d or CUR) / "node_modules/@flop-labs/sdk/dist/compute-channel/fee-guard.js").read_text("utf-8")
        return f"DEFAULT_SDK_MAX_FEE_MULTIPLIER_RAW = {FEE}n" in t
    except OSError:
        return False


def hook(d, spec, skip=False):
    env = {**({"SKIP_HOOK": "1"} if skip else {}), **({} if fee_patched() else {"SKIP_FEE": "1"})}
    rc, out = run([NODE, HERE / "hook_check.mjs", d / "dist" / "cli.js", spec], 180, env)
    try:
        j = json.loads([x for x in out.splitlines() if x.startswith("{")][-1])
    except (IndexError, ValueError):
        j = {"error": out[-300:]}
    return rc == 0, [k for k, v in (j.get("checks") or {}).items() if not v] or ([j["error"]] if j.get("error") else [])


def is_link(p):
    if p.is_symlink():
        return True
    if WIN and p.exists():
        try:
            return bool(os.lstat(p).st_file_attributes & 0x400)
        except (OSError, AttributeError):
            return False
    return False


def point_to(target):
    """把 CUR 指到 target（一个版本目录）。第一次运行时 CUR 还是真目录：先原样挪进 cli-versions，再建链接。"""
    target = Path(target).resolve()
    prev = None
    if is_link(CUR):
        prev = CUR.resolve()
    elif CUR.exists():                       # 只有第一次会走到这里
        prev = VERS / f"{installed()[0]}-orig-{time.strftime('%m%d%H%M%S')}"
        VERS.mkdir(parents=True, exist_ok=True)
        for i in range(15):
            try:
                os.rename(CUR, prev)
                break
            except OSError:
                if i == 14:
                    raise
                time.sleep(4)
    try:
        if WIN:
            if is_link(CUR):
                os.rmdir(CUR)
            import _winapi
            _winapi.CreateJunction(str(target), str(CUR))
        else:
            tmp = CUR.with_name(".cli-new")
            if tmp.is_symlink():
                tmp.unlink()
            os.symlink(os.path.relpath(target, CUR.parent), tmp)
            os.replace(tmp, CUR)
    except OSError:
        if prev and not CUR.exists():          # 建链接失败：把旧版放回原位，绝不留空
            if WIN:
                import _winapi
                _winapi.CreateJunction(str(prev), str(CUR))
            else:
                os.symlink(os.path.relpath(prev, CUR.parent), CUR)
        raise
    return prev


def link_only():
    """第一次运行：版本不变，只把 cli 目录挪进 cli-versions 并换成链接。以后切换版本时，正在跑的推理就不会读到新版的文件。"""
    d = VERS / f"{installed()[0]}-orig-{time.strftime('%m%d%H%M%S')}"
    VERS.mkdir(parents=True, exist_ok=True)
    os.rename(CUR, d)
    try:
        point_to(d)
    except OSError:
        if not CUR.exists():
            os.rename(d, CUR)
        raise
    log(f"cli 目录已改成链接（版本不变，{installed()[0]}）")


def upgrade(o, dry=False):
    v, spec = o["npm_cli"], o["chain_spec"]
    dst = VERS / f"{v}-{time.strftime('%m%d%H%M%S')}"
    stage = VERS / f".stage-{dst.name}"
    stage.mkdir(parents=True, exist_ok=True)
    log(("演练（不会换）：" if dry else "开始升级：") + f"CLI {o['cli']}（SDK {o['sdk']}）→ {v}（SDK {o['npm_sdk']}），链上版本 {spec}")
    rc, out = run([NPM, "install", "-g", "--prefix", stage, "--no-audit", "--no-fund", "--ignore-scripts", f"@flop-labs/cli@{v}"], 900)
    new = stage / ("node_modules" if WIN else "lib/node_modules") / "@flop-labs" / "cli"
    if rc or not (new / "package.json").exists():
        return "failed", "npm 安装失败：" + out[-300:]
    rc, out = run([sys.executable, PATCH, "--cli-dir", new, "--value", FEE], 120) if fee_patched() else (0, "")
    if rc:
        return "failed", "手续费补丁对不上新版：" + out[-300:]
    rc, out = run([NODE, new / "dist" / "cli.js", "--version"], 120)
    if rc or v not in out:
        return "failed", "新版 CLI 跑不起来：" + out[-300:]
    ok, bad = hook(new, spec)
    mt_off = False
    if not ok:
        if bad and set(bad) <= MT_CHECKS and not o["supported"]:
            ok, bad2 = hook(new, spec, skip=True)      # 推理已经停了：先恢复单轮，多轮等适配
            mt_off = ok
        if not ok:
            return "blocked", "新版没通过检查，没有换：" + "、".join(map(str, bad))[:200]
    if dry:
        shutil.rmtree(stage, ignore_errors=True)
        return "rehearsed", f"演练通过：{v} 能装上、手续费补丁打得上、能运行、检查全过"
    os.rename(new, dst)
    shutil.rmtree(stage, ignore_errors=True)
    prev = point_to(dst)
    if not mt_off and MT_OFF.exists():
        MT_OFF.unlink()
    if mt_off:
        MT_OFF.write_text(f"{datetime.now(BJ).isoformat(timespec='seconds')} CLI {v}：多轮接口变了，先只做单轮\n", encoding="utf-8")
    o.update(prev=str(prev) if prev else None, prev_cli=o["cli"], prev_supported=o["supported"], switched_at=datetime.now(BJ).isoformat(timespec="seconds"), verified=False)
    for d in sorted((x for x in VERS.iterdir() if x.is_dir() and not x.name.startswith(".")), key=lambda x: x.stat().st_mtime)[:-KEEP]:
        if d.resolve() not in (dst.resolve(), Path(prev).resolve() if prev else None):
            shutil.rmtree(d, ignore_errors=True)
    return "switched", f"CLI 已从 {o['cli']} 自动升级到 {v}" + ("；多轮推理接口变了，暂时只做单轮，要适配" if mt_off else "")


BREAK_RE = re.compile(r"Unsupported runtime|TypeError|ReferenceError|SyntaxError|is not a function|Cannot find|ERR_MODULE|not exported|unknown option", re.I)


def verify(st):
    """换完 20 分钟后看新记录：几乎全是“程序本身出错”就换回旧版。"""
    t0, c = datetime.fromisoformat(st["switched_at"]) + timedelta(minutes=2), collections.Counter()
    for p in glob.glob(str(AGENT / "wallets" / "*" / "settlements.json")):
        try:
            if os.path.getmtime(p) < t0.timestamp():
                continue
            rows = json.loads(Path(p).read_text("utf-8"))[-15:]
        except (OSError, ValueError):
            continue
        for s in rows:
            try:
                if datetime.fromisoformat(s["started"]) < t0:
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            c["all"] += 1
            c["ok"] += bool(s.get("ok"))
            c["chan"] += bool(s.get("channel"))
            c["break"] += bool(not s.get("ok") and BREAK_RE.search(str((s.get("error") or {}).get("message") or "") + str((s.get("mt") or {}).get("error") or "")))
    if c["all"] < 12:
        return None, c
    return not (c["ok"] == 0 and c["break"] >= 0.7 * c["all"]), c


def save(st):
    tmp = STATUS.with_name(STATUS.name + ".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATUS)


def take_lock():
    f = open(LOCK, "a+")
    try:
        if WIN:
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        return None


def main():
    lk = take_lock()
    if not lk:
        print("另一个检查正在进行")
        return 0
    try:
        st = json.loads(STATUS.read_text("utf-8"))
    except (OSError, ValueError):
        st = {}
    if not (CUR / "package.json").exists():
        print(f"没找到 {CUR}：自动升级只管按 AGENTS.md 第 2 步装在本目录 runtime/ 里的 CLI")
        return 0
    if "--rollback" in sys.argv:
        if not st.get("prev") or not Path(st["prev"]).exists():
            log("没有可以换回的旧版")
            return 2
        point_to(st["prev"])
        st.update(state="rolled_back", message=f"手动换回 {installed()[0]}", hold=st.get("npm_cli"))
        save(st)
        log(st["message"])
        return 0
    try:
        o = check()
    except Exception as e:  # noqa: BLE001
        n = int(st.get("errors") or 0) + 1
        log(f"检查出错（连续第 {n} 次，下次再试）：{type(e).__name__}: {str(e)[:160]}")
        if "--check" not in sys.argv:
            st.update(errors=n, checked_at=datetime.now(BJ).isoformat(timespec="seconds"))
            save(st)
        return 1
    if "--check" in sys.argv:
        print(json.dumps(o, ensure_ascii=False))
        return 0
    if REHEARSE.exists():                        # 演练一遍（除了真的换）：在 cli-upgrade/ 下放一个 rehearse.txt 就行
        REHEARSE.unlink()
        try:
            log(upgrade(o, dry=True)[1])
        except Exception as e:  # noqa: BLE001
            log(f"演练出错：{type(e).__name__}: {str(e)[:200]}")
    keep = {k: st[k] for k in ("prev", "prev_cli", "prev_supported", "switched_at", "verified", "hold", "state", "message", "since", "fail_key", "fails", "fail_at") if k in st}
    o = {**keep, **o, "errors": 0}
    # 刚换过：先核对
    if o.get("switched_at") and not o.get("verified"):
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(o["switched_at"])).total_seconds() / 60
        if age >= 20 and o["supported"]:
            good, c = verify(o)
            if good is False:
                if o.get("prev") and o["chain_spec"] in installed(o["prev"])[2]:
                    point_to(o["prev"])
                    MT_OFF.exists() and MT_OFF.unlink()
                    o.update(state="rolled_back", hold=o["npm_cli"], verified=True, message=f"新版 CLI {o['cli']} 推理全出错，已自动换回 {installed()[0]}，要看一下")
                else:
                    o.update(state="attention", verified=True, message=f"CLI {o['cli']} 换上后推理全出错，旧版又不支持当前链，要看一下")
                log(o["message"] + f" {dict(c)}")
                save(o)
                return 0
            if good or age > 360:
                o.update(verified=True, state="ok", message=f"CLI {o['cli']} 已核对正常")
                log(o["message"] + f" {dict(c)}")
    if not is_link(CUR) and o["supported"] and o["action"] != "upgrade":
        try:
            link_only()
        except Exception as e:  # noqa: BLE001
            log(f"改成链接没成功，下次再试：{type(e).__name__}: {str(e)[:160]}")
    if MT_OFF.exists() and o["supported"] and hook(CUR.resolve(), o["chain_spec"])[0]:
        MT_OFF.unlink()
        o.update(state="ok", message="多轮推理接口已适配，恢复多轮")
        log(o["message"])
    key = f"{o['npm_cli']}/{o['npm_sdk']}/{o['chain_spec']}"
    if o["action"] == "upgrade" and o.get("hold") == o["npm_cli"] and o["supported"]:
        o["action"] = "hold"                     # 这个版本换上后出过问题：旧版还能用就不再换它，等更新的
    if o["action"] == "upgrade" and o.get("fail_key") == key and int(o.get("fails") or 0) >= 3:
        if o["supported"] or time.time() - float(o.get("fail_at") or 0) < 3600:      # 同一个版本失败 3 次：能用旧版就不再试，停产时每小时再试一次
            o["action"] = "hold"
    if o["action"] == "upgrade":
        try:
            state, msg = upgrade(o)
        except Exception as e:  # noqa: BLE001
            state, msg = "failed", f"{type(e).__name__}: {str(e)[:200]}"
        if state != "switched":
            o["fails"] = int(o.get("fails") or 0) + 1 if o.get("fail_key") == key else 1
            o["fail_key"], o["fail_at"] = key, time.time()
            for d in VERS.glob(".stage-*"):
                shutil.rmtree(d, ignore_errors=True)
        o.update(state=state, message=msg)
        log(msg)
        o["cli"], o["sdk"], sup = installed()
        o["supported"] = o["chain_spec"] in sup
    elif o["action"] == "wait":
        if o.get("state") != "waiting":
            o["since"] = datetime.now(BJ).isoformat(timespec="seconds")
            log(f"链上升级到 {o['chain_spec']}，官方还没发支持它的 CLI，等着")
        o.update(state="waiting", message=f"链上升级到 {o['chain_spec']}，官方还没发支持它的 CLI，发布后会自动升级")
    elif o.get("state") in (None, "waiting"):
        o.update(state="ok", message=f"CLI {o['cli']} 支持当前链")
    save(o)
    return 0


if __name__ == "__main__":
    sys.exit(main())
