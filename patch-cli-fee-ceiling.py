#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把官方 CLI（@flop-labs/cli 里的 SDK）开通道的手续费倍数上限从 50 改成 110（链上倍数最高 100，等于不拦）。Windows / Mac 都能用。
用法：python patch-cli-fee-ceiling.py [--value 110] [--cli-dir <@flop-labs/cli 目录>] [--restore]
  · 不给 --cli-dir 时依次找：环境变量 FLOP_CLI_DIR、`npm root -g` 下的 @flop-labs/cli、PATH 里 flop 命令旁边的。
  · CLI 要 ≥ 0.12.2（链上运行时 1014057 起，旧 CLI 连不上链）；低了先 npm i -g @flop-labs/cli@latest 再来。
  · 改 SDK 里 3 个文件（dist/compute-channel/fee-guard.js、dist/bundle/index.esm.js、dist/bundle/index.umd.cjs），
    每个先备份成 .bak-50x；--restore 用备份还原。以后重装 / 升级 CLI 会变回 50，要再跑一次。
"""
import json, os, re, shutil, subprocess, sys
from pathlib import Path

PATS = [  # (文件, 正则, 取当前值的组号)
    ("dist/compute-channel/fee-guard.js", re.compile(r"(DEFAULT_SDK_MAX_FEE_MULTIPLIER_RAW = )(\d+)(n \* FEE_MULTIPLIER_SCALE;)"), 2),
    ("dist/bundle/index.esm.js", re.compile(r"(const (\w+)=10n\*\*18n,\w+=)(\d+)(n\*\2,\w+=5000n\*\2;)"), 3),
    ("dist/bundle/index.umd.cjs", re.compile(r"(const (\w+)=10n\*\*18n,\w+=)(\d+)(n\*\2,\w+=5000n\*\2;)"), 3),
]


def arg(name, default=None):
    a = sys.argv
    return a[a.index(name) + 1] if name in a and a.index(name) + 1 < len(a) else default


def find_cli():
    cands = []
    if arg("--cli-dir"):
        cands.append(Path(arg("--cli-dir")))
    if os.environ.get("FLOP_CLI_DIR"):
        cands.append(Path(os.environ["FLOP_CLI_DIR"]))
    try:
        root = subprocess.run("npm root -g", shell=True, capture_output=True, text=True, timeout=60).stdout.strip()
        if root:
            cands.append(Path(root) / "@flop-labs" / "cli")
    except Exception:
        pass
    exe = shutil.which("flop")
    if exe:
        real = Path(os.path.realpath(exe))
        cands += [real.parent.parent, Path(exe).parent / "node_modules" / "@flop-labs" / "cli"]
    for c in cands:
        if (c / "package.json").exists():
            try:
                if json.loads((c / "package.json").read_text("utf-8")).get("name") == "@flop-labs/cli":
                    return c
            except (OSError, ValueError):
                pass
    return None


def main():
    value = int(arg("--value", "110"))
    cli = find_cli()
    if not cli:
        print("找不到 @flop-labs/cli 的安装目录，用 --cli-dir 指定（npm root -g 下的 @flop-labs/cli）"); sys.exit(1)
    ver = json.loads((cli / "package.json").read_text("utf-8")).get("version", "0")
    print(f"CLI 目录：{cli}（版本 {ver}）")
    if tuple(int(x) for x in re.findall(r"\d+", ver)[:3]) < (0, 12, 2):
        print("CLI 低于 0.12.2：链上运行时 1014057 起旧 CLI 连不上链。先运行 npm i -g @flop-labs/cli@latest，再跑本脚本。"); sys.exit(1)
    sdks = [p for p in (cli / "node_modules" / "@flop-labs" / "sdk", cli.parent / "sdk") if (p / "package.json").exists()]
    if not sdks:
        print("CLI 目录下找不到 @flop-labs/sdk"); sys.exit(1)
    for sdk in sdks:
        sv = json.loads((sdk / "package.json").read_text("utf-8")).get("version")
        print(f"SDK：{sdk}（版本 {sv}）")
        for rel, pat, gi in PATS:
            f = sdk / rel
            if not f.exists():
                print(f"  {rel}：没有这个文件，跳过"); continue
            bak = f.with_name(f.name + ".bak-50x")
            if "--restore" in sys.argv:
                if bak.exists():
                    shutil.copy2(bak, f); print(f"  {rel}：已用备份还原")
                continue
            s = f.read_text("utf-8")
            ms = list(pat.finditer(s))
            if len(ms) != 1:
                print(f"  {rel}：找到 {len(ms)} 处（应为 1 处），没改——这个 SDK 版本的写法变了，告诉 Mac 那边"); continue
            cur = int(ms[0].group(gi))
            if cur == value:
                print(f"  {rel}：已经是 {value}，不用改"); continue
            if not bak.exists():
                shutil.copy2(f, bak)
            m = ms[0]
            s2 = s[:m.start(gi)] + str(value) + s[m.end(gi):]
            tmp = f.with_name(f.name + ".tmp")
            tmp.write_text(s2, "utf-8")
            os.replace(tmp, f)
            print(f"  {rel}：{cur} → {value}")
    print("完成。不用重启脚本，下一次跑 CLI 就生效。")


if __name__ == "__main__":
    main()
