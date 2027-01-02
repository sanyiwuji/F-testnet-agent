#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FLOP 测试网 · Agent 脚本（主钱包 + 批量子钱包；领水 + 向独立矿工购买推理 + 结算记录）

依赖：Python 3.8+、Node.js 22.21+ 或 24.5+、官方 CLI @flop-labs/cli >= 0.10.5
      安装/升级：npm i -g @flop-labs/cli@latest
      （Node 版本要求来自代理：更早的 Node 不认 NODE_USE_ENV_PROXY，CLI 会绕过代理直接用本机 IP，脚本会拒绝运行）

代理（每个钱包一个固定 IP）：
  代理写在主钱包目录（$FLOP_AGENT_DIR）下的 proxies.txt，每行一个，只支持 HTTP 代理（不支持 SOCKS）。
  每个代理支持这几种写法：
    1.2.3.4:8000                    1.2.3.4:8000:用户名:密码
    用户名:密码@1.2.3.4:8000        http://用户名:密码@1.2.3.4:8000
  怎么对应到钱包：
    · 只写代理的行按顺序编号：第 1 个给 w001，第 2 个给 w002……第 N 个给 wN（w001 ~ w200 正好 200 行）
    · 行首写“钱包名 + 空格”就是指定给那个钱包，例如  main 1.2.3.4:8000（main = 主钱包）、w005 5.6.7.8:8000
      主钱包和自定义名字的子钱包只能这样指定
    · 某个位置暂时没有代理，就写一个 - 占位；不要直接删中间的行，否则后面所有钱包的 IP 都会错位
    · 空行和 # 开头的行会被忽略
  没有分到代理的钱包（或者它的代理写错了、和别的钱包重复了）不会运行，原因写进它自己的 run.log；
  run-all 汇总里会单独列出这些钱包。脚本的所有网络请求（自己发的和 CLI 发的）都走这个钱包的代理。

nstdata（nstproxy）住宅代理（一个账号，每个钱包自动分到自己的出口 IP，2026-12-10）：
  把后台生成的代理粘贴到主钱包目录下的 nstproxy.txt（http://通道ID-residential_lite-country_ANY-r_1440m-s_xxx:密码@代理网关:端口，
  整条 curl 命令也行），然后在 proxies.txt 里用 nst 代替代理：
    · 某个位置写 nst（或者 w150 nst）= 这个钱包走 nstproxy
    · 写一行 * nst = proxies.txt 里没分到代理的子钱包都走 nstproxy（主钱包不算在内，要单独写 main nst）
  URL 里的 s_ 会被换掉：每个钱包用自己的会话号（由通道 ID + 钱包名算出，代数记在钱包目录的 nst-session.json），
  会话时长就是 URL 里的 r_：同一个钱包在会话时长内一直是同一个出口 IP，r_ 越长 IP 越固定（r_0m 每个请求换 IP，不允许）。
  住宅出口掉线（连不上 RPC，而且同一个会话查出口 IP 也不通）时，这一轮自动给这个钱包换一个新会话再试一次。
  水龙头的“每 IP / 每 /24 网段”本地记账只对固定 IP 代理生效；nst 钱包的出口 IP 会变，这部分交给水龙头自己的限流应答。

领水被按 IP 限流时自动改走 nstproxy（有 nstproxy.txt 就默认打开，FLOP_NST_FALLBACK=0 关闭）：
  · 算“按 IP 限流”的：水龙头返回 RATE_LIMITED 且 reason 是 ip_cooldown（这个 IP 最近有人领过）或
    ip_range_daily_budget（同 /24 网段当日 20 次用完），或者水龙头前面的 CDN 直接回 HTTP 429 网页（没有 reason）；
    还有本地记账已经知道固定 IP 被挡着（网段额度用完 / IP 冷却 / 这个 IP 24 小时内次数用满）的。
    agent_daily_cap（按钱包的每日上限）、faucet_busy（排队满）不是 IP 的问题，照旧等。
  · 固定 IP 被挡着：这次领水请求直接走本钱包自己的 nst 会话，不用等；领水请求被按 IP 限流：用同一个 nonce
    马上经 nst 重发（同一个 nonce 不会重复付款）。nst 出口也被限流就换一个新会话再发，一次领水最多用
    FLOP_NST_FALLBACK_TRIES 个 nst 出口（默认 2），都不行就 FLOP_NST_IP_RETRY_S 秒（默认 1800）后换新出口再试。
  · 只有领水请求（和它前面读水龙头 /chain、/limits 被 429 的情况）走 nst；余额、推理等其它请求照旧走固定代理。
    经 nst 领到的水不记到固定 IP 的次数里；每笔领水记录的 via 字段写着这次走的是哪个代理。

用法：
  python3 flop_agent.py init     首次运行：新建一个加密 Ed25519 钱包和 600 权限的密码文件，只输出地址
  python3 flop_agent.py run      跑一轮：预检 → 对账 → 领水 → 推理 → 结算记录 → 汇报
  python3 flop_agent.py run --no-wait   同上（旧参数，保留兼容，现在和 run 一样）
  python3 flop_agent.py status   只读：余额、未关闭通道、领水冷却、今日推理次数、下次推理时间
  python3 flop_agent.py discover 检索矿工：拉取所有索引源 → 解析 → 探活 → 写入 miners.json
  python3 flop_agent.py add-source <名字> <URL>   新增一个矿工索引源（先试拉一次，能解析出矿工才保存）
  python3 flop_agent.py gen-prompts [--count 3000] [--force]   随机生成推文题库 prompts.json
  python3 flop_agent.py batch-init --count 10   批量新建 10 个子钱包（wallets/w001、w002…），只输出地址
  python3 flop_agent.py wallets [--balance]     列出主钱包和所有子钱包的地址和代理（加 --balance 顺带查余额）
  python3 flop_agent.py proxy-check [--wallet w001] [--rotate-bad]   经每个钱包自己的代理查出口 IP、找撞 IP 的钱包
                                                （--rotate-bad：nst 钱包不通或撞 IP 就换新会话再测；每个钱包约 5 KB 流量）
  python3 flop_agent.py reclaim [--dry-run]     回收已过期卡住的通道（链上 timeout / expireForceOpen / finalize，退回托管）
  python3 flop_agent.py run-all [--with-main] [--no-wait]   每个子钱包一个独立进程各跑一轮 run（--with-main 连主钱包一起）

批量钱包：
  每个子钱包是 $FLOP_AGENT_DIR/wallets/<名字>/ 下的一个独立目录，结构和主钱包目录完全一样
  （各自的 keystore、600 权限密码文件、state、领水与结算记录、日志、矿工缓存、题库），互不影响。
  batch-init 从 w001 开始找空位编号，已有 wallet.json 的目录一律跳过、绝不覆盖；每个钱包的密码都单独随机生成。
  主钱包的 miner-sources.json 会复制给新建的子钱包；地址清单写到 wallets/addresses.csv（只有地址，不含密钥）。
  其它命令加 --wallet <名字> 就作用在那个子钱包上，例如：
    python3 flop_agent.py run --wallet w001
    python3 flop_agent.py status --wallet w001
    python3 flop_agent.py init --wallet mywallet     新建一个自定义名字的子钱包
  每个钱包有自己的锁文件，可以各自配一条 cron，互不阻塞。

矿工索引源、手动矿工、屏蔽域名都在 miner-sources.json 里，可直接编辑。
run 发现 miners.json 超过 24 小时会先自动跑一次 discover。
run 发现 prompts.json 不存在会先自动随机生成 3000 条推文；也可以直接编辑或换成自己的题库
（JSON 字符串数组，或 {"prompts": [{"prompt": "..."}]} 都行）。

推理（有钱就花完）：
  水龙头只给“自己领、自己花在推理上并结算”的 FLOP 记 Agent 凭证，持有和别的钱包转来的都不算；续领要求上一笔赠款之后
  已结算推理的矿工实得累计 ≥ 水龙头的 minimumRefillSpendFlop（2026-12-10 起 0.425，脚本自动读取）。
  所以只要可用余额 ≥ 0.6 FLOP（托管下限 0.5 + 手续费预留 0.1），这一轮就开一条通道，托管 = 余额 − 0.1
  （单次上限 FLOP_SESSION_ESCROW，默认 2；超出的部分下一轮接着花）。12-09 官方规则：代金券 = min(托管, 处理的算力 G_n × 固定价格)，
  托管大不多拿，所以钱多的钱包分几次花、每次最多生成 FLOP_MAX_TOKENS（默认 256）个 token。领到水的那一轮，钱到账了就当轮推理，
  没到账就下一轮。手续费：开通道由 agent 付，链上实测约 0.03 FLOP；结算交易由矿工签名并付费。
  一轮里最多失败 2 次（换矿工重试）；这一轮没推理成功就等 FLOP_INFER_RETRY_MIN 分钟（默认 10）再试。

随机化：
  · 选矿工：默认加权随机（24h 成功率高的概率大，给你结算成功过的矿工加权，最近 3 次用过的降权），见 FLOP_MINER_PICK
  · 推理问题：从推文题库里洗牌抽取，一轮 3000 条全部用完之前不会重复

建议用 cron 每分钟跑一次 run（* * * * *）；上一轮还没跑完时，新的一轮直接跳过（退出码 0）。
脚本每轮自己判断该不该领水、该不该推理：
领水被拒时按水龙头给的等待时间（retryAfter）重试——要等的时间在 FLOP_CLAIM_RETRY_BUDGET_S（默认 40 秒）以内
就在本轮等完再试，更久的留给到点后的下一轮，本轮照常往下推理；推理最多失败 2 次，
两次推理之间至少隔最小间隔。官方文档变化检查每 6 小时最多一次；run.log 超过 5 MB 自动轮换成 run.log.1。
cron 示例（PATH 要能找到 node 和 flop，或者把 FLOP_BIN 设成绝对路径；输出已写进 run.log，丢掉即可）：
  * * * * * cd /path/to/flop && /usr/bin/python3 flop_agent.py run >/dev/null 2>&1
  * * * * * cd /path/to/flop && /usr/bin/python3 flop_agent.py run --wallet w001 >/dev/null 2>&1

可选环境变量：
  FLOP_AGENT_DIR       钱包和记录所在目录，默认：用户目录/flop-agent
  FLOP_BIN             CLI 命令，默认 flop（Windows 上自动改用 node 直接运行 CLI 的入口文件）；也可以写 "npx -y -p @flop-labs/cli@latest flop"
  FLOP_INFER_PER_DAY   每个北京时间自然日最多推理成功几次，默认不限；设 0 = 不推理（只领水）
  FLOP_INFER_RETRY_MIN 一轮推理没成功（矿工都失败、都探活失败、没有候选矿工）后，等多少分钟再试，默认 10
  FLOP_MINER_PICK      选矿工方式：random（默认，加权随机）/ uniform（完全等概率）/ rank（旧的按成功率排序）
  FLOP_PROMPT_COUNT    自动生成题库的条数，默认 3000
  FLOP_CLAIM_RETRY_BUDGET_S  一轮里领水重试最多等多少秒，默认 40；水龙头要求等更久的留给之后的轮次
  FLOP_RUN_ALL_JOBS    run-all 同时跑几个钱包，默认 钱包数 和 200 取小的（每个钱包都会起 Node 进程，内存不够就调小）
  FLOP_MAX_ESCROW      单次托管上限，默认 20；托管 = min(余额 − 0.1, 上限)；矿工最低押金高于上限或高于可用余额就跳过它
  FLOP_DISCOVER_HOURS  miners.json 过期时间（小时），默认 24
  FLOP_BATCH_MAX       batch-init 单次最多新建多少个钱包，默认 200（防手滑）
  FLOP_MIN_ESCROW      单次托管下限，默认按水龙头续领门槛算：门槛 ÷ 85% + 0.01（门槛 0.425 → 0.51，0.5 → 0.60）
  FLOP_TOPUP_SPEND     补差额推理，默认 0（关）；设 1 = 全部钱包打开。也可以只对某个钱包打开：在它的目录里放一个空文件 .topup-spend
                       作用：上次领水后已有花费但不到 0.5（比如之前托管 0.5、矿工实得 0.425），只补一笔刚好够的小额推理
                       （托管约 差额 ÷ 0.85），不用再花一整笔 0.6。前提：水龙头按“上次领水后累计”计算花费
  FLOP_SESSION_VIA     session run 的 --via，默认 offer（只给签了报价的矿工开通道）；可选 auto / force
  FLOP_MAX_DURATION    通道寿命（秒），默认 1200，传给 --max-duration
  FLOP_NO_THINK        qwen3 系列模型的问题末尾加 /no_think，默认 1；设 0 关闭
  FLOP_EXPLORER_API    区块浏览器 API，默认 https://testnet.flopscan.io/api（查通道状态和凭证，读不到时退回 CLI）
  FLOP_AUTO_RECLAIM    推理前自动回收已过期的卡住通道，默认 1；设 0 只提示、不提交交易
  FLOP_CLI_DIR         @flop-labs/cli 的包目录（回收通道要借用它自带的 @polkadot 依赖），一般能自动找到
  FLOP_NST_FALLBACK    领水被按 IP 限流时改走 nstproxy，默认 1（要有 nstproxy.txt）；设 0 关闭
  FLOP_NST_FALLBACK_TRIES  一次领水最多用几个 nst 出口，默认 2
  FLOP_NST_IP_RETRY_S  nst 出口也被限流时，多少秒后换新出口再试，默认 1800
  FLOP_SESSION_SLOTS   全队同时推理的钱包上限，默认 LOOP_JOBS − 8（loop_runner 下）；0 = 不限
  FLOP_TIGHT_MAX_MULT  余额只差一点、还欠续领花费时按实测手续费留预留（不受 0.05 下限），只在倍数 ≤ 它时用，默认 1.5
  FLOP_FAUCET_BUSY_MIN_S  水龙头入口满（faucet_busy）后至少隔几秒再领，默认 15；实际按水龙头给的 Retry-After + 1–6 秒随机
  FLOP_FAUCET_BUSY_TRIES  一轮里最多碰几次入口满，默认 3
  FLOP_MAX_TOKENS      每次推理最多生成多少 token，默认 256（12-09 起代金券看处理的算力）
  FLOP_SESSION_ESCROW  每次推理最多托管多少 FLOP，默认 2；钱多的钱包分几次花，报价最低押金高于它的矿工不选
  FLOP_CAPACITY_CHECK  开通道前到链上看矿工算力预留满没满（满了跳过，不白付手续费）：1（默认）只给余额紧、还欠续领花费的钱包查；
                       all 每次都查；0 不查

凭证（Agent voucher）：
  每笔结算成功的推理会给 agent 地址铸造数量等于托管额的 Agent 凭证（托管全部花掉：85% 给矿工，15% 协议抽成）。
  CLI 有时报 SESSION_FAILED 但链上其实已经结算，所以脚本以链上通道状态为准，之后几轮还会复查补记。
  报告和 status 会显示凭证累计（flopscan /api/accounts/<地址>/vouchers，按 finalized 区块统计）。

Windows / macOS：
  同一份脚本可以直接运行；安装步骤见同目录的 README.md 和 AGENTS.md。
  Windows 上没有 Unix 文件权限，钱包文件靠用户目录的默认权限保护（只有本账户和管理员能读）。

安全：脚本只通过 --password-env 把密码交给 CLI，从不读取或输出 keystore、助记词、密码。
"""

import argparse
import base64
import csv
import http.client
import ssl
try:
    import fcntl          # macOS / Linux
except ImportError:       # Windows
    fcntl = None
    import msvcrt
import gzip
import hashlib
import json
import os
import random
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import zlib
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_UP, Decimal, InvalidOperation
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


# ---------------------------------------------------------------- 配置

CST = timezone(timedelta(hours=8))  # 北京时间
UNIT = Decimal(10) ** 18            # 1 FLOP = 10^18 最小单位

IS_WIN = os.name == "nt"
PROXY_MAX_SHARE = max(1, int(os.environ.get("FLOP_PROXY_MAX_SHARE", "1").strip() or "1"))  # 同一个代理最多几个钱包共用，默认 1
# 子进程统一按 UTF-8 读写（Windows 默认用本地代码页，中文和 emoji 会乱码甚至报错）；Windows 上不弹黑窗口
SP = {"encoding": "utf-8", "errors": "replace"}
if IS_WIN:
    SP["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def split_cmd(s):
    """把 FLOP_BIN 这类命令字符串拆成参数列表；Windows 路径里的反斜杠不能当转义符。"""
    if IS_WIN:
        return [t[1:-1] if len(t) > 1 and t[0] == t[-1] == '"' else t for t in shlex.split(s, posix=False)]
    return shlex.split(s)


DEFAULT_DIR = str(Path.home() / "flop-agent")
WORKDIR = Path(os.environ.get("FLOP_AGENT_DIR", DEFAULT_DIR)).expanduser().resolve()
FORBIDDEN_DIR = Path(os.environ.get("FLOP_FORBIDDEN_DIR") or (Path.home() / "flop-do-not-touch")).expanduser().resolve()  # 不想让脚本碰的钱包目录（可选）
FLOP_BIN = split_cmd(os.environ.get("FLOP_BIN", "flop"))

HTTP_RPC = "https://testnet.flop.network"   # 查询、领水
WSS_RPC = "wss://testnet.flop.network"      # session run 必须用 WSS：HTTP 不支持订阅，CLI 提交开通道/结算交易会直接 SubmissionError（已实测）
RPC_TIMEOUT_MS = "60000"
FAUCET = "https://faucet.flop.network"
GENESIS = "0x918abd58fb16306b30ef3886514cfaebffecb4de43e82b6f8ec4795c43cfd800"
CLAIM_PATH = "/v1/testnet/agent-claims"
MIN_CLI = (0, 10, 5)
DOCS = ["https://flop.network/llms.txt", "https://flop.finance/testnet/"]
EXPLORER = "https://testnet.flopscan.io/transactions/"

_IPD = os.environ.get("FLOP_INFER_PER_DAY", "").strip()
INFER_PER_DAY = int(_IPD) if _IPD else None   # None = 不限次数（有钱就推理）；0 = 不推理
INFER_RETRY_S = max(60.0, float(os.environ.get("FLOP_INFER_RETRY_MIN", "10")) * 60)  # 一轮没推理成功后，至少隔这么久再试
MINER_PICK = os.environ.get("FLOP_MINER_PICK", "random").strip().lower()
if MINER_PICK not in ("random", "uniform", "rank"):
    MINER_PICK = "random"
RECENT_MINERS = 3              # 加权随机时，最近 N 次推理用过的矿工降权
RECENT_PENALTY = 0.25          # 降权系数
PROMPT_COUNT = int(os.environ.get("FLOP_PROMPT_COUNT", "3000"))
RNG = random.SystemRandom()    # 选矿工、抽间隔、洗牌都用系统随机源
MAX_FAIL_PER_RUN = 2           # 每轮推理最多失败 2 次
MAX_CANDIDATES = 40            # 12-31 从 20 改成 40（没报价的、自己别的钱包占着的跳过几乎不花时间）。每轮最多尝试的矿工数（12-20 从 10 改成 20：候选少时全队挤同几个矿工，经常被自己别的钱包占着）
MAX_ESCROW = Decimal(os.environ.get("FLOP_MAX_ESCROW", "20"))  # 单次托管上限
FEE_RESERVE = Decimal(os.environ.get("FLOP_FEE_RESERVE", "0.2"))  # 托管之外留的手续费：开通道约 0.05，失败后退款交易（expireForceOpen/timeout）也要约 0.06；
# 原来留 0.1，开完通道只剩约 0.05，退款交易付不起手续费（1010 Inability to pay some fees），钱就卡在通道里（2026-12-03 实测）
# 续领门槛：水龙头 /limits 的 minimumRefillSpendFlop（上次领水后合格花费至少这么多才能续领）。
# 2026-12-10 起从 0.5 降到 0.425：每次读 /limits 都记进 BASE_DIR/faucet-rules.json，所有钱包启动时读它（环境变量可强制指定）。
# 2026-12-04 实测（门槛 0.5 时）：托管 0.50（矿工实得 0.425）的推理不算，托管 0.59（实得 0.5015）及以上的都续领成功。
FAUCET_RULES_NAME = "faucet-rules.json"
FAUCET_RULES_S = 6 * 3600                # 超过 6 小时没读过 /limits，就由一个钱包顺手读一次（约 3 KB）


def _faucet_rules_refill():
    """faucet-rules.json 里记的续领门槛（FLOP），读不到返回 None。启动时 BASE_DIR 还没定义，这里直接用 FLOP_AGENT_DIR。"""
    try:
        p = Path(os.environ.get("FLOP_AGENT_DIR", DEFAULT_DIR)).expanduser().resolve() / FAUCET_RULES_NAME
        v = Decimal(str(json.loads(p.read_text("utf-8"))["minimumRefillSpendFlop"]))
        return v if Decimal("0.05") <= v <= Decimal("10") else None
    except Exception:  # noqa: BLE001  文件不存在、坏了：用默认值
        return None


REFILL_MIN_SPEND = (Decimal(os.environ["FLOP_REFILL_MIN_SPEND"]) if os.environ.get("FLOP_REFILL_MIN_SPEND")
                    else (_faucet_rules_refill() or Decimal("0.5")))
# 托管下限：矿工实得 = 托管 × 85% 要 ≥ 续领门槛，再多 0.01 余量（门槛 0.5 → 0.60；0.425 → 0.51）
MIN_ESCROW = (Decimal(os.environ["FLOP_MIN_ESCROW"]) if os.environ.get("FLOP_MIN_ESCROW")
              else (REFILL_MIN_SPEND / Decimal("0.85") + Decimal("0.01")).quantize(Decimal("0.01"), rounding=ROUND_UP))
MINER_SHARE = Decimal("0.85")   # 协作结算时矿工拿到托管的 85%（另 15% 是协议抽成）；水龙头按矿工实得计算花费
SPEND_CONFIRM_S = 10 * 60       # 刚结算的花费先等这么久（确保链上 finalized、水龙头看得到）再拿去续领
SPEND_LAG_S = 30 * 60           # 续领被拒时，最近一笔花费若在这么久以内，按“水龙头还没看到”处理：过一会儿再领，不要求再花一笔
TOPUP_MARGIN = Decimal("1.05")  # 补差额推理：托管 = 差额 / 85% × 1.05，留一点余量
TOPUP_MIN_ESCROW = Decimal("0.05")  # 补差额推理的托管至少这么多
SESSION_VIA = os.environ.get("FLOP_SESSION_VIA", "offer").strip().lower()
# offer：只给在官方报价信箱里签了报价（signed offer）的矿工开通道，矿工事先同意，不用等 ack。
# force：不经矿工同意强开通道，要等矿工 ack；2026-12-03 实测 180 次失败里 158 次是 ACK_TIMEOUT（矿工报价的最低押金多为 5~30 FLOP）
if SESSION_VIA not in ("auto", "offer", "force"):
    SESSION_VIA = "offer"
OFFER_INDEXER = os.environ.get("FLOP_INDEXER_URL", "https://mailbox.testnet.flop.network").strip().rstrip("/")
# 官方报价信箱查不了（比如 12-20 一直 502）时依次改查这些镜像（报价都有矿工签名，SDK 会逐条验签、查 nonce 有没有用过，镜像造不了假）
OFFER_MIRRORS = [u.strip().rstrip("/") for u in os.environ.get(
    "FLOP_INDEXER_MIRRORS",
    "https://hayesfloptribe.com,https://flopmesh.com,https://flop.tensormesh.app").split(",")
    if u.strip() and u.strip().rstrip("/") != OFFER_INDEXER]
# “整份列表”模式的镜像（12-20 加 hayesfloptribe）：挑候选时只读它的整份报价列表（全队共用缓存），绝不按矿工逐个查——
# 它每按矿工查一次就发出一个新的专属报价 nonce，逐个查会白白耗掉它的队列。列表里有的矿工优先用它的报价，
# 开通道时 CLI 用 --indexer 指向它，按矿工查一次，拿到别人拿不到的专属报价（少撞“报价已被使用”）。
OFFER_LIST_MIRRORS = [u.strip().rstrip("/") for u in os.environ.get("FLOP_INDEXER_LIST_MIRRORS", "https://hayesfloptribe.com").split(",")
                      if u.strip()]
ONDEMAND_MINER_SLOTS = int(os.environ.get("FLOP_ONDEMAND_MINER_SLOTS") or ("3" if os.name == "nt" else "2"))  # 按需报价的矿工同一时间最多几个钱包一起用
OFFER_LIST_S = 120        # 整份列表全队缓存 2 分钟
OFFER_LIST_STALE_S = 1800  # 别的进程正在刷新、或这会儿拉不到时，30 分钟内的旧列表先用着（12-22 从 10 分钟放宽）
OFFER_LIST_PAGES = 5      # 最多读几页（每页 100 条，约 100 KB）
OFFER_IDX_BAD_S = 300     # 报价索引查询失败后，全队 5 分钟内先不查它
OFFER_COVER_S = 300       # 镜像有哪些矿工的报价（它的整份列表），全队缓存 5 分钟：只向有这个矿工的镜像查，省流量
OFFER_COVER_KEEP_S = 3600 # 镜像的整份列表随报价轮换会变：1 小时内在它列表里出现过的矿工都算它有（只看最新一份会漏掉约三分之一）
MINER_ALLOW = {x.strip() for x in os.environ.get("FLOP_MINER_ALLOW", "").split(",") if x.strip()}  # 只用这些名字的矿工（测试用，默认不限）
GATEWAY_MODELS = "https://gateway.testnet.flop.network/v1/models"
OFFER_MAX_AGE_S = int(float(os.environ.get("FLOP_OFFER_MAX_AGE_MIN", "30")) * 60)  # 报价算“新鲜”的最长时间（矿工每 5 分钟重发一次，报价约 15 分钟过期）


def _env_num(name, default=None):
    v = os.environ.get(name, "").strip()
    if not v:
        return default            # 没设置 = 用默认值
    if v.lower() in ("off", "none", "-"):
        return None               # 写 off = 关闭这个条件
    try:
        return Decimal(v)
    except InvalidOperation:
        return default


def _names(s):
    return {x.strip() for x in str(s or "").split(",") if x.strip()}


# ---- 选矿工的筛选条件（全部可用环境变量设置；`flop_agent.py miners` 命令用同一套条件预览）。数字条件：不设 = 默认值，off = 关闭
MINER_DENY = _names(os.environ.get("FLOP_MINER_DENY", ""))                 # 黑名单：矿工名或地址，逗号分隔
MINER_MAX_ESCROW = _env_num("FLOP_MINER_MAX_ESCROW")                         # 报价押金（FLOP）上限；另外还受 FLOP_MAX_ESCROW 和余额限制
MINER_MAX_PRICE = _env_num("FLOP_MINER_MAX_PRICE")                           # 推理单价上限：FLOP / 1000 token（prompt、completion 取较大者）
MINER_MIN_SUCCESS = _env_num("FLOP_MINER_MIN_SUCCESS", Decimal("0.5"))       # 默认 0.5；off = 不限。24h 成功率下限（0~1 或百分数）；目录没有时用链上 结算/(结算+超时+作废)
MINER_MIN_SETTLED = _env_num("FLOP_MINER_MIN_SETTLED", Decimal("5"))         # 默认 5；off = 不限。结算次数下限：链上累计结算数，没有就用目录的 24h 结算数
EXCLUDE_TUNNELS = os.environ.get("FLOP_MINER_EXCLUDE_TUNNELS", "1") != "0"   # 默认排除 trycloudflare / ngrok 等临时隧道端点
REQUIRE_FRESH_OFFER = os.environ.get("FLOP_MINER_REQUIRE_FRESH_OFFER", "1") != "0"  # 默认只认 FLOP_OFFER_MAX_AGE_MIN 分钟内的报价
KEEP_BALANCE = _env_num("FLOP_KEEP_BALANCE", Decimal("0.2"))                 # 推理后至少留下的 FLOP（但“先花一笔才能续领”的那一笔只留手续费预留）
CUR_RESERVE = FEE_RESERVE   # 本轮推理实际使用的“托管之外必须留下”的余额，inference_flow 每轮按钱包状态重算
CUR_MIN_ESCROW = None       # 本轮推理的托管下限：平时 MIN_ESCROW；补差额推理时按差额算，inference_flow 每轮重算
CUR_SPEND_ALL = False       # 本轮是否把钱花掉（第二次领水后钱多 / 零头）：托管 = min(余额 − 预留, SESSION_ESCROW)；否则按需要的最少托管
TUNNEL_MARKS = ("trycloudflare.com", "ngrok", "loca.lt", "localtunnel", "serveo.net", "lhr.life", "localhost.run",
                "pinggy", "tunnelmole", "devtunnels.ms", "cloudflared")
MAX_DURATION_S = int(os.environ.get("FLOP_MAX_DURATION", "1200"))  # 通道寿命（秒），传给 --max-duration
NO_THINK = os.environ.get("FLOP_NO_THINK", "1") != "0"              # qwen3 模型的问题末尾加 /no_think
EXPLORER_API = os.environ.get("FLOP_EXPLORER_API", "https://testnet.flopscan.io/api")
VOUCHER_SOURCE = "Agent"        # 推理结算后铸给 agent 的凭证来源
STUCK_GRACE_S = 15 * 60         # 通道开通超过 寿命+15 分钟仍未终结，算卡住
MAX_STUCK = 5                   # 卡住的通道达到这个数就不再开新通道，避免继续锁钱（12-29 从 2 放宽：手续费一直 100 倍时，退不划算的小额通道越攒越多，会把还有余额的钱包挡住）
IP_COOLDOWN_S = 4 * 3600        # 水龙头 ip_cooldown 没给等待时间时，默认等 4 小时
PROVEN_BONUS = 1.5              # 加权随机时，给你结算成功过的矿工加权
AUTO_RECLAIM = os.environ.get("FLOP_AUTO_RECLAIM", "1") != "0"  # 推理前自动回收已过期的卡住通道
RECLAIM_MARGIN_BLOCKS = 5       # 过了截止区块再多等几个块才提交，避免踩边界
DOC_CHECK_HOURS = 6             # 官方文档变化检查的最短间隔（cron 每分钟跑也不会每分钟抓文档）
LOG_MAX_BYTES = 5 * 1024 * 1024 # run.log 超过这个大小就轮换成 run.log.1
DISCOVER_MAX_AGE_H = float(os.environ.get("FLOP_DISCOVER_HOURS", "24"))
# 多钱包（--wallet）时所有钱包共用一份矿工列表 BASE_DIR/miners-shared.json，多久刷新一次（分钟）。
# 以前每个钱包各自缓存、24 小时才刷新，而且只有推理时才刷新，很多钱包的列表一两天前的，看不到新上线的矿工。
DISCOVER_SHARED_MIN = float(os.environ.get("FLOP_DISCOVER_SHARED_MIN", "60"))
SHARED_MINERS_NAME = "miners-shared.json"
SHARED_MINERS_LOCK = ".miners-refresh.lock"
SHARED_MINERS_WAIT_S = 150    # 共用列表还不存在、别的钱包正在检索时，最多等它这么久
# 链上手续费是动态的：TransactionPayment.NextFeeMultiplier 平时 4–6，拥堵时会涨到几十上百
# （2026-12-04 runtime 升级后一小时内从 4 涨到 233，开一次通道就扣 0.449 手续费）。
FEE_MULT_KEY = "0x3f1467a096bcd71a5b6a0c8155e208103f2edf3bdf381debe331ab7446addfdc"  # 这个存储项的键（twox128 两段）
MAX_FEE_MULT = Decimal(os.environ.get("FLOP_MAX_FEE_MULT", "0"))   # 全局推理上限；0 = 不设：每个钱包按自己余额判断
GAS_NORMAL_MAX = Decimal(os.environ.get("FLOP_GAS_NORMAL_MAX", "12"))  # "手续费正常"的上限：超过时不提交通道退款、不做小额补款，报警也按它
OPEN_FEE_PER_MULT = Decimal("0.0112")   # 开通道手续费 ≈ 0.0111 × 倍数（12-04 两笔实测：倍数 12.06 → 0.134，40.54 → 0.449）
FEE_HIGH_WAIT_S = 10 * 60               # 手续费太高时多久后再看
# 官方 CLI（SDK fee-guard，运行时 1014049 起）在链上倍数超过 50 时拒绝开通道，CLI 没有参数能改；链上倍数最高封顶 100。
CLI_FEE_CEILING = Decimal(os.environ.get("FLOP_CLI_FEE_CEILING", "110"))   # 2026-12-20：CLI 里 SDK 的上限已从 50 改成 110
FEE_CEILING_WAIT_S = 5 * 60             # 超过 CLI 上限时多久后再看
REFUND_FEE_PER_MULT = Decimal("0.018")  # 通道超时要自己付的退款手续费 ≈ 0.018 × 倍数（以前退款约是开通道的 1.6 倍，按这个估）
FEE_RESERVE_FLOOR = Decimal(os.environ.get("FLOP_FEE_RESERVE_FLOOR", "0.05"))  # 手续费预留最少留这么多（倍数约 1 时真实预留约 0.05，让余额 0.65～0.72 的钱包也能推理）
FEE_MARGIN = Decimal("0.02")            # 手续费预留另加的余量
GAS_REF_MULT = Decimal(os.environ.get("FLOP_GAS_REF_MULT", "5"))  # 平时的手续费倍数：补款金额按它算（补完平时就能推理）
GAS_LOW_MULT = Decimal(os.environ.get("FLOP_GAS_LOW_MULT", "4"))  # 安静时段的倍数：连这个都付不起才算“救不回来”，否则等费率降
GAS_LOG_NAME = "gas-log.jsonl"          # 全队共用的手续费倍数记录（BASE_DIR 下）
GAS_SAMPLE_S = 60                       # 同一分钟只记一次
GAS_KEEP_H = 48                         # 保留 48 小时
OFFERS_CACHE_NAME = "offers-cache.json" # 全队共用的报价缓存
OFFERS_CACHE_S = 600                    # 整份报价缓存超过 10 分钟才重新抓（约 170 页、5 MB；报价 30 分钟内都算新鲜）
OFFERS_STALE_S = 900                    # 别人在抓时，最多用 15 分钟前的
OFFERS_MINER_S = 180                    # 单矿工报价缓存 3 分钟（和原来整份缓存的刷新间隔一样新鲜）
MINER_STATS_NAME = "miner-stats.json"   # 全队矿工战绩缓存
MINER_STATS_S = 600                     # 10 分钟重算一次
FLEET_WINDOW_H = 72                     # 战绩看最近 72 小时
FLEET_BAD_EXCLUDE = 3                   # 全队开了通道却失败 ≥3 次、一次没成功的矿工：所有钱包都不选
OWN_WEIGHT = 5                          # 估成功率时，我们自己的一次结果顶链上记录的几次
CHAIN_CAP = 20                          # 链上记录最多按 20 次算，不让链上大样本盖过我们自己的实际结果
SESSION_ESCROW = Decimal(os.environ.get("FLOP_SESSION_ESCROW", "2"))   # 每次推理最多托管这么多（12-09 规则：托管大不多拿代金券，
# 同样的钱分几次花、每次的算力都算；报价最低押金高于它的矿工不选）
RICH_MIN = Decimal(os.environ.get("FLOP_RICH_MIN", "3"))  # 领过 10 FLOP 且余额 ≥ 它：一次花完，并且可以给别的钱包补一次
RESCUE_MAX_TOPUP = Decimal(os.environ.get("FLOP_RESCUE_MAX_TOPUP", "0.4"))  # 缺口不超过它才请富钱包补，否则换新地址
RESCUE_WAIT_H = float(os.environ.get("FLOP_RESCUE_WAIT_H", "6"))           # 等富钱包补款最多等几小时，等不到就换新地址
RESCUE_CONFIRM_MIN = float(os.environ.get("FLOP_RESCUE_CONFIRM_MIN", "30"))  # 连续这么久都救不回来才处理（防止误判）
RESCUE_STUCK_H = float(os.environ.get("FLOP_RESCUE_STUCK_H", "6"))         # 这么久都找不到付得起的靠谱矿工，也算救不回来
RESCUE_MARKET_FLOOR = Decimal(os.environ.get("FLOP_RESCUE_MARKET_FLOOR", "0.5"))  # 上面那种情况按押金这么多的矿工算缺口
REPLACE_PER_DAY = int(os.environ.get("FLOP_REPLACE_PER_DAY", "0"))         # 24 小时内最多换几个地址；0 = 不限
REPLACE_MIN_GAP_H = float(os.environ.get("FLOP_REPLACE_MIN_GAP_H", "12"))  # 同一个钱包位置两次换地址至少隔这么久（防 bug 循环重建）
RESCUE_MAX_WAIT_H = float(os.environ.get("FLOP_RESCUE_MAX_WAIT_H", "24"))  # 等补款的总时长上限（手续费一直高时也不会无限等）
FAUCET_UNAVAILABLE_S = 300              # 水龙头 /limits 读取失败（多半是网络超时）后 5 分钟再试
IDLE_MAX_S = 600                        # 结果没法预判的空转钱包，最多隔这么久跑一次完整检查
# 省流量（2026-12-10）：下一次会有变化的时间能确定时（等冷却续领、被 IP 次数挡着、等补款/等费率），就睡到那时再联网，
# 但最长不超过下面的上限；期间有本地信号就提前醒：脚本或救援配置改过、FLOP_* 环境变量变了、
# 别的钱包给它转了钱（写唤醒标记 wake/<钱包>）、共用费率记录降到它付得起。
IDLE_LONG_S = int(float(os.environ.get("FLOP_IDLE_LONG_MIN", "120")) * 60)   # 等冷却续领 / 等第一次领水（被挡着）最长睡多久
IDLE_STUCK_S = int(float(os.environ.get("FLOP_IDLE_STUCK_MIN", "60")) * 60)  # 救不回来 / 等费率的钱包最长睡多久
GAS_IDLE_SAMPLE_S = 600                 # 共用费率记录超过 10 分钟没更新时，由一个空转的钱包顺手读一次（一个小请求）
ALIVE_EVERY_S = 300                     # 空转跳过时最多每 5 分钟在状态文件记一次 alive_at（fleet 据此判断运行器还活着）
KEEPALIVE = os.environ.get("FLOP_KEEPALIVE", "1") != "0"   # 同一进程对同一主机的 HTTPS 请求复用连接（省掉重复的 TLS 握手）
OFFER_DIRECT_MAX = int(os.environ.get("FLOP_OFFER_DIRECT_MAX", "2000"))  # 候选矿工不超过这么多时逐个查报价（有报价的约 5 KB，没报价的不到 1 KB），不下载整个报价信箱（约 5 MB）
OFFERS_BY_MINER_DIR = "offers-by-miner"  # 全队共用的单矿工报价缓存（BASE_DIR 下）
GATEWAY_MODELS_CACHE = "gateway-models.json"  # 全队共用的 gateway 模型表缓存
GATEWAY_MODELS_S = 3600                 # 模型表 1 小时刷新一次（原来每个进程都下载一次，约 70 KB）
DOC_CHECK_SHARED = "doc-check.json"     # 官方文档检查：全队 6 小时查一次（原来每个钱包各查一次）
VOUCHER_CACHE_H = 6                     # 报告里的凭证累计：没有新结算时最多 6 小时查一次浏览器
META_CACHE = os.environ.get("FLOP_META_CACHE", "1") != "0"   # 缓存链元数据：CLI / Node 每次连链不用再下载（约 210 KB）
META_CACHE_NAME = "chain-metadata.json"     # BASE_DIR 下，按 创世哈希-运行时版本 存，链升级后自动重新下载
META_PRELOAD_NAME = ".flop-meta-preload.mjs"
IP_FUND_COOLDOWN_S = 86400 + 120        # 水龙头按 24 小时滚动窗口算每个 IP 的次数
IP_GRANTS_PER_DAY = int(os.environ.get("FLOP_IP_GRANTS_PER_DAY", "3"))  # 水龙头每个 IP 24 小时最多 3 次（/limits perClient.ipGrantsPerDay）
NST_FALLBACK = os.environ.get("FLOP_NST_FALLBACK", "1") != "0"   # 领水被按 IP 限流时改走 nstproxy（要有 nstproxy.txt）
NST_FALLBACK_TRIES = max(1, int(os.environ.get("FLOP_NST_FALLBACK_TRIES", "2")))  # 一次领水最多用几个 nst 出口
NST_IP_RETRY_S = max(60, int(os.environ.get("FLOP_NST_IP_RETRY_S", "1800")))     # nst 出口也被限流：多久后换新出口再试
_LJ = os.environ.get("LOOP_JOBS", "")
SESSION_SLOTS = int(os.environ.get("FLOP_SESSION_SLOTS") or (max(1, int(_LJ) - 8) if _LJ.isdigit() and int(_LJ) > 8 else 0))
try:   # 12-22：不重启 runner 也能调推理名额：<agent 目录>/session-slots.txt 里写一个整数（要比 runner 的并发数小几个，留给领水和检查）；删掉文件就回到上面的算法
    _ss = (WORKDIR / "session-slots.txt").read_text("utf-8").strip()
    if _ss.isdigit():
        SESSION_SLOTS = int(_ss)
except OSError:
    pass
# 全队同时在推理的钱包最多这么多个（loop_runner 传进来的 LOOP_JOBS − 8；0 = 不限）。一次推理要 10–35 分钟，
# 不限的话 LOOP_JOBS 个并发全被推理占住，别的钱包要等半小时以上才轮到一次（领水排队、续领都跟着慢）
if os.name == "nt" and not os.environ.get("SSL_CERT_FILE"):   # pre-minerfix 补丁：Windows 上补 certifi 根证书
    try:
        import certifi
        os.environ["SSL_CERT_FILE"] = certifi.where()
    except ImportError:
        pass
IP_LIMIT_REASONS = ("ip_cooldown", "ip_range_daily_budget", "ip_daily_budget")   # 水龙头按 IP 限流的 reason（ip_ 开头的都算）
MAX_DONORS_PER_IP = int(os.environ.get("FLOP_MAX_DONORS_PER_IP", "20"))  # 每个 IP 最多建几个捐款地址
TRANSFER_FEE_PER_MULT = Decimal("0.0024")  # 转账手续费 ≈ 0.0023 × 倍数（12-06 实测：倍数 276 → 0.639，310 → 0.696）
SWEEP_MAX_FEE_RATIO = Decimal("0.5")       # 归集转账的手续费超过转出金额的一半就不转
SWEEP_MAX_MULT = Decimal("150")            # 倍数低于 150 才归集
# 2026-12-10 官方规则：只有钱包自己从水龙头领、自己花在推理上的 FLOP 才算代金券。归集给主地址的钱主地址花了不算，
# 捐款地址转走的钱也没花在推理上；富钱包补款同理。所以钱包之间不再转账（代码里关死，不受 rescue/config.json 影响）。
SWEEP_ENABLED = False      # 归集（捐款地址 → 主地址）
DONATE_ENABLED = False     # 救援补款（富钱包 → 缺钱的钱包）
# 剩下的也花掉（2026-12-10）：持有 FLOP 不算代金券，续领额度以后还会随推理花费增加。续领条件已满足、余额减去手续费预留
# 还够一笔小托管时，就把余额花掉（托管 = 余额 − 手续费预留，只找最低押金不超过它的矿工）。为了不浪费流量：失败后隔
# LEFTOVER_RETRY_S 再试，每次领水后最多试 LEFTOVER_MAX_TRIES 轮，都不成就等下一次领水。
SPEND_LEFTOVER = os.environ.get("FLOP_SPEND_LEFTOVER", "1") != "0"
LEFTOVER_MIN_ESCROW = Decimal(os.environ.get("FLOP_LEFTOVER_MIN_ESCROW", "0.1"))   # 零头至少这么多才开一次通道
LEFTOVER_RETRY_S = int(float(os.environ.get("FLOP_LEFTOVER_RETRY_MIN", "180")) * 60)
LEFTOVER_MAX_TRIES = int(os.environ.get("FLOP_LEFTOVER_MAX_TRIES", "3"))
# 零头不急：全队每分钟最多放 LEFTOVER_PER_MIN 个钱包去试（12-10 上线时 98 个钱包同时抢同几个矿工，容量占满、报价用光，
# 连第一次推理的钱包也被挤掉），每轮最多试 LEFTOVER_ATTEMPTS 个矿工（链上失败也要付手续费）。
LEFTOVER_PER_MIN = int(os.environ.get("FLOP_LEFTOVER_PER_MIN", "2"))
LEFTOVER_ATTEMPTS = int(os.environ.get("FLOP_LEFTOVER_ATTEMPTS", "2"))
# flopscan 上 gateway 实时检测为可用的矿工排在前面先试（12-08~10 全队记录：可用的成功率 70%，其余 55%）。不剔除其余矿工。
AVAIL_CACHE_NAME = "miners-available.json"
AVAIL_CACHE_S = int(float(os.environ.get("FLOP_AVAIL_CACHE_MIN", "30")) * 60)   # 全队共用，30 分钟刷新一次（约 140 KB）
SWEEP_WINDOW_H = 3                         # 转账时段长度（小时）
SWEEP_WINDOW_DAYS = 3                      # 用最近几天的费率记录算转账时段
TRANSFER_MAX_FEE = Decimal("0.1")       # 补款转账的手续费超过它就不转
MAX_TOKENS = str(int(os.environ.get("FLOP_MAX_TOKENS", "256")))  # 每次推理最多生成多少 token：12-09 起代金券看处理的算力 G_n，
# 32 时 85% 的回答被截断；256 时单次 G_n 约是原来的 4 倍（同样的托管）
# 12-21 多轮长上下文（凭证 = 通道累计 G_n × 2e-8，上限是托管额；合作结算时托管额的 85% 照付给矿工，G_n 再小也一样）：
# 同一条通道里连续跑多轮长输入，把 G_n 做到接近“托管额 ÷ 价格”。由 flop_multiturn.mjs 包着官方 CLI 跑，见 mt_bin()。
MULTITURN = os.environ.get("FLOP_MULTITURN", "1") != "0"   # 默认打开；FLOP_MULTITURN=0 关闭
MT_ESCROW = Decimal(os.environ.get("FLOP_MT_ESCROW", "1.5"))       # 花余额时每条通道的托管上限；实际按矿工算力定（mt_apply_caps）
MT_FILL = float(os.environ.get("FLOP_MT_FILL", "0.92"))           # 目标把 G_n 做到托管额的这个比例（留余量给最后一轮的估算误差）
MT_SETTLE_BLOCKS = int(os.environ.get("FLOP_MT_SETTLE_BLOCKS", "600"))   # G_n 不超过“矿工算力 × 这么多区块”，否则要等太久才能结算
MT_CLOSE_MARGIN = int(os.environ.get("FLOP_MT_CLOSE_MARGIN", "330"))      # 通道寿命里留给合作结算的区块
MT_MAX_SECONDS = int(os.environ.get("FLOP_MT_MAX_SECONDS", "600"))       # 多轮最多跑这么多秒
MT_MAX_TURNS = int(os.environ.get("FLOP_MT_MAX_TURNS", "45"))      # 12-25：200 → 45。矿工每轮要登记一笔上链，轮数太多来不及登记完，整条通道就白做
MT_MAX_TOKENS = str(int(os.environ.get("FLOP_MT_MAX_TOKENS", "48")))     # 每轮只要短回答：G_n 主要来自输入
MT_DOC_CHARS = int(os.environ.get("FLOP_MT_DOC_CHARS", "8000"))          # 第 1 轮的材料长度（字）
MT_DOC_STEP = int(os.environ.get("FLOP_MT_DOC_STEP", "6000"))            # 之后每轮追加多少字
MT_DOC_MAX_CHARS = int(os.environ.get("FLOP_MT_DOC_MAX_CHARS", "30000"))  # 材料最长（约 2 万多 token，留在 32k 上下文以内）
MT_LAUNCHER = Path(os.environ.get("FLOP_MT_LAUNCHER") or (Path(__file__).resolve().parent / "flop_multiturn.mjs"))
# 12-22（opt1，启动器 v2）：链上实际约 1.5 秒一块，结算规则按区块算（G_n ≤ 通道速率 × 已过区块，最多算到通道寿命），所以都按区块定。
MT_MAX_BLOCKS = int(os.environ.get("FLOP_MT_MAX_BLOCKS", "2400"))       # 一条通道最多用这么多区块（约 1 小时）；寿命更长的也在这里收尾
MT_TURN_BUDGET_S = int(os.environ.get("FLOP_MT_TURN_BUDGET_S") or ("28" if IS_WIN else "90"))   # 每轮材料长度按“大约跑这么多秒”自动调。
# Windows 默认 28：上用的那家代理会掐断等了约 1 分钟还没回应的请求，实测每轮超过 50 秒的没有一次成功
MT_FIRST_CHARS = int(os.environ.get("FLOP_MT_FIRST_CHARS") or ("3000" if IS_WIN else "6000"))  # 第 1 轮材料长度（字），先短后长
MT_BLOCK_S = 1.5                                                         # 每块大约几秒（只是初值，启动器会自己量）
MT_WALL_S = int(MT_MAX_BLOCKS * 1.9) + 300                               # 多轮（含等结算）最长这么多秒
MT_SESSION_TIMEOUT_S = max(MT_WALL_S + 900, int(MT_MAX_BLOCKS * 2.7) + 900)   # 多轮模式下等 CLI 的上限（再加合作结算的时间）；12-23：链上实际约 2.3 秒一块，结算要等到通道真正到期
MT_SLOW_MINER_S = int(os.environ.get("FLOP_MT_SLOW_MINER_S", str(12 * 3600)))   # 第 1 轮等太久被掐断的矿工，全队这么久不再选
MT_QUEUE_FULL_S = int(os.environ.get("FLOP_MT_QUEUE_FULL_S") or 900)   # 12-22：第 1 轮矿工显卡排队满（launcher 已等过约 95 秒）→ 全队 15 分钟内不再选它
MT_H2_PING_S = int(os.environ.get("FLOP_MT_H2_PING_S") or 0)   # 12-22：>0 时发给矿工的请求走 HTTP/2 并每隔这么多秒发一个 PING，
# 代理就不会把“等了 50 秒没数据”的连接掐掉（有的代理会这样）。0 = 关（和以前一样）。也可在 mt-overrides.json 里写 h2_ping_s。
# 12-22（opt2）：链上实测，矿工给每条通道的速率（computeChannel.minerCapacityReservationRate）才是一条通道能做多少 G_n 的上限，
# 比矿工总算力小十几倍；最低押金 7–8 FLOP 的那批矿工速率更高（中位 7.7k，便宜档 4.6k）、空位多得多。
# 水龙头续领 = 2 × 上次领水后结算的托管合计（最少 10、最多 100），所以两次领水之间托管花到 50 以内都会翻倍领回来。
MT_HIGH_ESCROW = Decimal(os.environ.get("FLOP_MT_HIGH_ESCROW", "0"))      # 钱够的钱包可以用最低押金到这个数的矿工；设成 2 以下 = 关掉高档
MT_CYCLE_ESCROW = Decimal(os.environ.get("FLOP_MT_CYCLE_ESCROW", "50"))   # 两次领水之间托管累计到这个数就回到便宜档（再多续领也不多给）
MT_EST_BLOCKS = int(os.environ.get("FLOP_MT_EST_BLOCKS", "870"))          # 估预计凭证时按这么多可用区块算（多数通道寿命 1200 − 330）
RATE_STORAGE_PREFIX = "130ba67ef498736437f36679a246a754648e6b8e92ce856eade5e985d5c8c9fe"   # twox128(ComputeChannel)+twox128(MinerCapacityReservationRate)
CUR_HIGH_ESCROW = [None]    # 本轮这个钱包能用的高档托管上限；None = 只用便宜档
MT_OVERRIDABLE = ("fill", "close_margin_blocks", "short_life", "short_margin", "max_blocks", "turn_budget_s", "max_wall_s", "max_doc_chars", "max_turns",
                  "first_retry_within_s", "fast_fail", "max_fails", "min_doc_chars", "h2_ping_s",
                  "open_fail_fast", "open_wait_s", "offer_wait_s")   # mt-overrides.json 里能改的键（不用重启 runner）
MT_PRICE = Decimal("2e-8")          # 每 G_n 的价格 = 每 G_n 的凭证（链上 modelRegistry.marketStates.epochPricePerGflop = 2e10 raw）
CAP_STORAGE_PREFIX = "539f98b909cfe8e8302962f85ef79ea25bb3ebca2f8052bb57cc401c9814665f"   # twox128(HwCalibration)+twox128(BenchmarkBurstCaps)
CAP_LEASE_BLOCKS = 604800           # hwCalibration.calibrationLeaseBlocks：校准过了这么多区块就失效
MINER_CAPS_S = 6 * 3600             # 矿工校准算力全队缓存多久
SESSION_TIMEOUT_S = MAX_DURATION_S + 1200  # 通道寿命 + 结算余量（SDK 注释：测试网关闭约 4.5 分钟）；中途杀掉 CLI 会把通道留在半路
CLAIM_COOLDOWN_S = int(os.environ.get("FLOP_CLAIM_COOLDOWN_S", "0"))   # 12-23：官方写明续领没有按地址的冷却，实测隔 2.6 小时又领到 24；只剩每个钱包 24 小时最多 100
MINER_COOLDOWN_S = 6 * 3600     # 失败过的矿工 6 小时内不再选
CLAIM_RETRY_S = 1               # 同一轮里两次领水请求之间至少隔这么久（秒）；实际等多久按水龙头给的 retryAfter
FAUCET_BUSY_MIN_S = max(1, int(os.environ.get("FLOP_FAUCET_BUSY_MIN_S", "15")))  # 水龙头入口满（faucet_busy）后至少隔这么久再领
# （2026-12-11 起按水龙头给的 Retry-After（实测 21–36 秒）+ 1–6 秒随机重试，原来固定至少 60 秒，每次都比它说的晚一倍）
FAUCET_BUSY_TRIES = max(1, int(os.environ.get("FLOP_FAUCET_BUSY_TRIES", "3")))  # 一轮里最多碰几次入口满，再多交给下一轮（不长时间占着并发）
                                # 三四次就会被水龙头前面的 Cloudflare 限流 1 小时（实测）；每分钟一次则一直没被限流
CLAIM_RETRY_BUDGET_S = int(os.environ.get("FLOP_CLAIM_RETRY_BUDGET_S", "40"))   # 12-20 从 120 改成 40：入口满时干等占着运行器进程（实测占了 23% 的进程时间）  # 一轮里领水重试最多等这么久，更久的留给之后的轮次
PENDING_RECHECK_S = 600         # 未定结果 / 未 finalized 的领水，10 分钟后再复查
PW_ENV = "FLOP_AGENT_PW"

KEYSTORE = WORKDIR / "wallet.json"
PWFILE = WORKDIR / ".wallet-password"
STATE = WORKDIR / "state.json"
CLAIMS = WORKDIR / "last-claim.json"
SETTLEMENTS = WORKDIR / "settlements.json"
CLOSED_CH = WORKDIR / "closed-channels.json"   # 链上已确认结束的通道 ID（不再重复核对）
LOG = WORKDIR / "run.log"
LOCK = WORKDIR / ".lock"

SOURCES = WORKDIR / "miner-sources.json"   # 可编辑：索引源、手动矿工、屏蔽域名
MINERS = WORKDIR / "miners.json"           # discover 的结果缓存
PROMPTS_FILE = WORKDIR / "prompts.json"    # 推文题库，可编辑

BASE_DIR = WORKDIR                         # 主钱包目录；子钱包在 BASE_DIR/wallets/<名字>/


# 矿工白名单文件（可选，放在 BASE_DIR）：存在时以它为准，覆盖 FLOP_MINER_ALLOW 环境变量——改名单不用重启运行器。
# 写法：矿工名用逗号或换行分隔，# 开头是注释；写 * 或者没有任何名字 = 不限（靠筛选条件选矿工）。删掉这个文件就回到环境变量。
MINER_ALLOW_FILE = BASE_DIR / "miner-allow.txt"
MINER_ALLOW_SRC = "环境变量 FLOP_MINER_ALLOW"
try:
    _allow_txt = MINER_ALLOW_FILE.read_text("utf-8-sig")
except FileNotFoundError:
    _allow_txt = None
except (OSError, UnicodeDecodeError):
    _allow_txt = None
if _allow_txt is not None:
    _names_in_file = {x.strip() for line in _allow_txt.splitlines() if not line.strip().startswith("#")
                      for x in line.split(",") if x.strip()}
    MINER_ALLOW = set() if (not _names_in_file or _names_in_file == {"*"}) else _names_in_file - {"*"}
    MINER_ALLOW_SRC = f"文件 {MINER_ALLOW_FILE.name}"
WALLETS_SUBDIR = "wallets"
WALLET_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
BATCH_MAX = int(os.environ.get("FLOP_BATCH_MAX", "200"))  # batch-init 单次最多新建的个数
BATCH_JOBS = 4                             # batch-init 同时生成的个数
RUN_ALL_JOBS = 200                         # run-all 默认最多同时跑的钱包数（FLOP_RUN_ALL_JOBS 可改）
PROXY_FILE_NAME = "proxies.txt"            # 代理清单，放在主钱包目录（BASE_DIR）
MAIN_NAMES = ("main", "主钱包")            # proxies.txt 里指定给主钱包时用的名字
EXIT_NO_PROXY = 3                          # 钱包没有可用代理、本轮不运行时的退出码（run-all 据此单独汇总）
NST_FILE_NAME = "nstproxy.txt"             # nstdata（nstproxy）住宅代理账号，放在主钱包目录（BASE_DIR）
NST_SESSION_NAME = "nst-session.json"      # 每个钱包自己的 nst 会话代数（在钱包目录里；没有这个文件 = 第 0 代）
NST_WORD = "nst"                           # proxies.txt 里写 nst = 这个钱包走 nstproxy
DEFAULT_LINE_NAME = "*"                    # proxies.txt 里 "* nst" = 没分到代理的子钱包都走 nstproxy
IPIFY_URL = "https://api.ipify.org"        # 查出口 IP（只在 proxy-check 和判断 nst 出口掉线时用）

# miner-sources.json 的初始内容（社区索引，非官方）
DEFAULT_SOURCES = {
    "sources": [
        {"name": "tensormesh", "url": "https://flop.tensormesh.app/api/miners"},
        {"name": "trackingport", "url": "https://flop.trackingport.com/api/miners"},
        {"name": "flopmesh", "url": "https://flopmesh.com/live"},
        {"name": "flop-front", "url": "https://flop-front.vercel.app/annuaire/liste.json"},
        {"name": "hayesfloptribe", "url": "https://hayesfloptribe.com/api/miners?ready=1"},   # 12-20 加：多运营方矿工目录
    ],
    "manual_miners": [],      # 手动指定的矿工：{"name": 名字, "miner": 地址, "endpoint": 网址, "model": 模型}
    "blocked_hosts": [],      # 不想用的矿工域名
}
ALWAYS_BLOCKED = ("127.0.0.1", "localhost", "0.0.0.0", ":8645")  # 本地假端点，花不出有效花费

PROMPTS = [  # 题库读不到时的备用问题
    "用一句话解释什么是区块链。",
    "2 加 3 等于几？只回答数字。",
    "说出一种常见的水果。",
    "用一个词形容晴天。",
]
UA = {"User-Agent": "flop-agent-script/1.0", "Content-Type": "application/json"}


# ---------------------------------------------------------------- 通用工具

def die(msg):
    print(f"[错误] {msg}", file=sys.stderr)
    try:  # 定时任务的屏幕输出一般被丢掉，错误也记进 run.log，方便事后查
        if LOG.parent.is_dir():
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(f"[{now().strftime('%Y-%m-%d %H:%M:%S')}] [错误] {msg}\n\n")
    except (OSError, NameError):
        pass
    sys.exit(1)


def now():
    return datetime.now(CST)


def iso(dt):
    return dt.astimezone(CST).isoformat(timespec="seconds")


def parse_time(s):
    if not s:
        return None
    try:
        s = str(s).replace("Z", "+00:00")
        s = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], s)
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=CST)
    except ValueError:
        return None


def cst(dt):
    return dt.astimezone(CST).strftime("%Y-%m-%d %H:%M:%S")


def fmt(d):
    return "?" if d is None else f"{d:.6f}".rstrip("0").rstrip(".")


def to_dec(x):
    try:
        return Decimal(str(x))
    except (InvalidOperation, TypeError, ValueError):
        return None


def fmt_amount(a):
    """CLI 返回的赠款金额可能是最小单位整数，也可能是 FLOP 小数。"""
    if a is None:
        return "?"
    s = str(a)
    if s.isdigit() and len(s) > 12:
        return fmt(Decimal(s) / UNIT)
    return s


def tx_link(h):
    return f"{h}（{EXPLORER}{h}）" if h else "无"


def load_json(path, default):
    # Windows：别的进程正在用 os.replace 换这个文件的那一瞬间，打开会报 PermissionError（WinError 5 / 32），重试几次（共约 1.8 秒）
    for i in range(8):
        try:
            return json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            return default
        except PermissionError:
            if i == 7:
                raise
            time.sleep(0.05 * (i + 1))


def load_json_or_die(path, default):
    """读状态文件；文件损坏时直接停下报错，绝不拿默认值覆盖它。"""
    try:
        return load_json(path, default)
    except ValueError:
        die(f"{path} 不是合法 JSON（可能被手动改坏了），请先修复或从备份恢复；脚本不会覆盖它")


def _replace_retry(tmp, path, tries=6):
    """os.replace；Windows 上目标文件正被别的进程打开时会 PermissionError，等一下再试。"""
    for i in range(tries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.05 * (i + 1))


def write_cache_json(path, obj):
    """写全队共用的缓存文件（报价索引状态、镜像覆盖表、单矿工报价缓存）：失败就算了（只是缓存），临时文件不留下。"""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(exist_ok=True)
        tmp.write_text(json.dumps(obj, separators=(",", ":")), "utf-8")
        _replace_retry(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def read_cache_json(path, default):
    """读缓存文件：读不了（损坏、Windows 上一直被占用）就当没有。"""
    try:
        return _safe_json(path, default)
    except OSError:
        return default


def save_json(path, obj):
    # 临时文件名带进程号和线程号：多个进程或线程同时写同一个文件也不会互相踩
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), "utf-8")
        os.chmod(tmp, 0o600)
        _replace_retry(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def parse_json(text):
    """从 CLI 输出里取出 JSON（输出前面可能夹着提示行）。"""
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    dec, best = json.JSONDecoder(), None
    for m in re.finditer(r"(?m)^\{", text):
        try:
            best, _ = dec.raw_decode(text[m.start():])
        except ValueError:
            continue
    return best


def find_key(obj, key):
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = find_key(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = find_key(v, key)
            if r is not None:
                return r
    return None


def _gunzip(resp, raw):
    """请求里带了 Accept-Encoding: gzip，服务器压缩了响应就解开（JSON 一般能压到 1/5，省代理流量）。"""
    if raw and str(resp.headers.get("Content-Encoding") or "").lower() == "gzip":
        return gzip.decompress(raw)
    return raw


# ---------------------------------------------------------------- 省流量：HTTPS 连接复用（2026-12-10）
# urllib 每个请求都新开一条 TLS 连接（经代理时还要先 CONNECT），握手约 4–5 KB，比余额查询本身大十倍。
# 同一进程里对同一主机的请求复用一条连接（每个线程各用各的）；复用的连接被对方关了就新开一条重试一次。
# 只在有代理时启用（没代理时 urllib 可能要读系统代理设置，保持原样）；遇到重定向等少见情况退回 urllib。

_KA = threading.local()


class _KAFallback(Exception):
    """这个请求不走连接复用，调用方改用 urllib。"""


def _ka_request(url, data=None, headers=None, timeout=20, proxy=None):
    """返回 (状态码, 响应头, 原始字节)。网络错误照常抛出；不适合复用时抛 _KAFallback。"""
    proxy = proxy or PROXY_URL
    u = urllib.parse.urlsplit(url)
    if not KEEPALIVE or not proxy or u.scheme != "https" or u.port not in (None, 443) or not u.hostname:
        raise _KAFallback()
    pool = getattr(_KA, "pool", None)
    if pool is None:
        pool = _KA.pool = {}
    key = (proxy, u.hostname)
    path = (u.path or "/") + ("?" + u.query if u.query else "")
    hdrs = {k: v for k, v in (headers or {}).items() if data is not None or k.lower() != "content-type"}
    for attempt in (0, 1):
        c = pool.get(key)
        if c is None:
            pu = urllib.parse.urlsplit(proxy)
            c = http.client.HTTPSConnection(pu.hostname, pu.port or 80, timeout=timeout,
                                            context=ssl.create_default_context())
            th = {}
            if pu.username is not None:
                cred = f"{urllib.parse.unquote(pu.username)}:{urllib.parse.unquote(pu.password or '')}"
                th["Proxy-Authorization"] = "Basic " + base64.b64encode(cred.encode()).decode()
            c.set_tunnel(u.hostname, 443, headers=th)
            pool[key] = c
        reused = c.sock is not None
        c.timeout = timeout
        if reused:
            try:
                c.sock.settimeout(timeout)
            except OSError:
                pass
        try:
            c.request("POST" if data is not None else "GET", path, body=data, headers=hdrs)
            r = c.getresponse()
            raw = r.read()
        except (http.client.HTTPException, OSError) as e:
            c.close()
            pool.pop(key, None)
            if reused and attempt == 0 and not isinstance(e, (TimeoutError, socket.timeout)):
                continue   # 复用的连接已经被服务器关掉：新开一条再试一次
            raise
        if r.will_close:
            c.close()
            pool.pop(key, None)
        if r.status in (301, 302, 303, 307, 308):
            raise _KAFallback()
        return r.status, r.headers, raw
    raise _KAFallback()


def _ka_close_all():
    """关掉本线程复用池里的所有连接（换代理时用，旧连接还连着旧出口）。"""
    pool = getattr(_KA, "pool", None) or {}
    for c in list(pool.values()):
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass
    pool.clear()


def _gunzip_h(headers, raw):
    if raw and str(headers.get("Content-Encoding") or "").lower() == "gzip":
        return gzip.decompress(raw)
    return raw


def http_json(url, timeout=20, data=None, proxy=None):
    """proxy 不给就走当前钱包的全局代理；给了就这一个请求走它（领水限流时临时走 nst 用）。"""
    body = json.dumps(data).encode() if data is not None else None
    try:
        st, h, raw = _ka_request(url, body, {**UA, "Accept-Encoding": "gzip"}, timeout, proxy=proxy)
    except _KAFallback:
        pass
    except Exception as e:  # 网络错误、超时
        return None, f"{type(e).__name__}: {e}"
    else:
        try:
            raw = _gunzip_h(h, raw)
        except (OSError, EOFError) as e:
            return (st, None) if st >= 400 else (None, f"{type(e).__name__}: {e}")
        if st >= 400:
            try:
                return st, json.loads(raw or b"null")
            except ValueError:
                return st, None
        try:
            return st, (json.loads(raw) if raw else None)
        except ValueError as e:
            return None, f"{type(e).__name__}: {e}"
    req = urllib.request.Request(url, data=body, headers={**UA, "Accept-Encoding": "gzip"})
    try:
        if proxy:
            resp = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy})).open(
                req, timeout=timeout)
        else:
            resp = urllib.request.urlopen(req, timeout=timeout)
        with resp as r:
            raw = _gunzip(r, r.read())
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(_gunzip(e, e.read()) or b"null")
        except (ValueError, OSError, EOFError):
            return e.code, None
    except Exception as e:  # 网络错误、超时、非 JSON
        return None, f"{type(e).__name__}: {e}"


def http_json_retry(url, timeout=20, data=None, tries=3, proxy=None):
    """http_json，遇到网络错误、429 限流、5xx 时稍等重试（2 秒、4 秒）。用在预检这类“失败就整轮作废”的请求上。"""
    for i in range(tries):
        code, body = http_json(url, timeout, data, proxy=proxy)
        if code is not None and code != 429 and code < 500:
            return code, body
        if i < tries - 1:
            time.sleep(2 * (i + 1))
    return code, body


def http_text(url, timeout=20):
    hdr = {**UA, "Accept-Encoding": "gzip"}
    try:
        st, h, raw = _ka_request(url, None, hdr, timeout)
        return _gunzip_h(h, raw).decode("utf-8", "replace") if 200 <= st < 300 else None
    except _KAFallback:
        pass
    except Exception:
        return None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=timeout) as r:
            return _gunzip(r, r.read()).decode("utf-8", "replace")
    except Exception:
        return None


def probe(endpoint):
    """GET /session/info：未签名返回 401 说明在线。"""
    url = endpoint.rstrip("/") + "/session/info"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=10) as r:
            return True, str(r.status)
    except urllib.error.HTTPError as e:
        return e.code == 401, str(e.code)
    except Exception as e:
        return False, type(e).__name__


def probe_ready(endpoint, miner=None, model=None):
    """开通道前的探活：POST /session/info-proof（带随机 challenge），矿工自己报 ready、正在跑的模型和账户。
    ready 不是 true、模型和报价对不上、账户和矿工地址对不上都不开通道（开了也会失败，还白付手续费）。
    矿工没有这个接口（404/405）时退回 GET /session/info（401 = 在线）。返回 (能用, 说明)。"""
    url = endpoint.rstrip("/") + "/session/info-proof"
    body = json.dumps({"challenge": secrets.token_hex(32)}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=UA), timeout=15) as r:
            j = json.loads(r.read(65536) or b"null")
    except urllib.error.HTTPError as e:
        if e.code in (404, 405):
            ok, why = probe(endpoint)
            return ok, f"/session/info 返回 {why}"
        return False, f"info-proof HTTP {e.code}" + ("（矿工已退役）" if e.code == 410 else "")
    except Exception as e:  # noqa: BLE001  网络错误、超时、不是 JSON
        return False, f"info-proof {type(e).__name__}"
    if not isinstance(j, dict):
        return False, "info-proof 返回看不懂"
    gh = str(j.get("genesis_hash") or "").lower()
    if gh and gh.replace("0x", "") != GENESIS.lower().replace("0x", ""):
        return False, "端点不是测试网"
    if j.get("ready") is not True:
        return False, "矿工自报 ready=false"
    acc = str(j.get("account_id") or "").lower().replace("0x", "")
    pk = ss58_pubkey(miner) if miner else None
    if acc and pk and acc != pk.hex():
        return False, "端点报的矿工账户和地址对不上"
    slug = str((j.get("model_identity") or {}).get("requested_slug") or "").lower()
    if slug and model and slug != str(model).lower():
        return False, f"端点现在跑的是 {slug}，不是报价里的 {model}"
    return True, "info-proof ready"


# ---------------------------------------------------------------- 区块浏览器（只读：通道状态、凭证；读不到时由调用方退回 CLI）

TERMINAL_WORDS = ("settled", "expired", "fraud", "timedout", "timed_out", "refunded", "closed", "missing")


def explorer(path, timeout=20):
    for attempt in range(3):
        code, data = http_json(EXPLORER_API.rstrip("/") + path, timeout)
        if code == 200 and isinstance(data, dict) and "error" not in data:
            return data
        if code == 404:  # 确实没有（比如通道从没上链），不用重试
            return None
        if attempt < 2:
            time.sleep(1 + attempt)  # 偶发 503（Era-T reader unavailable），稍等再试
    return None


def explorer_channel(cid):
    """单个通道的链上记录（status / paymentStatus / minerPaid / cooperative / openedAt …），读不到返回 None。"""
    if not cid:
        return None
    d = explorer(f"/compute-channels/{cid}")
    return d if d and d.get("channelId") else None


def explorer_agent_channels(addr, limit=100):
    """这个地址作为 agent 的通道（新的在前）。浏览器不可用或没按地址过滤时返回 None。"""
    d = explorer(f"/compute-channels?agent={addr}&limit={limit}")
    rows = d.get("data") if d else None
    if not isinstance(rows, list) or any(not isinstance(r, dict) or r.get("agent") != addr for r in rows):
        return None
    return [{**r, "channel_id": r.get("channelId"), "state": r.get("status"), "_src": "explorer"} for r in rows]


def voucher_total(addr):
    """Agent 来源的凭证累计（单位 FLOP，按 finalized 区块）；读不到返回 None。"""
    d = explorer(f"/accounts/{addr}/vouchers")
    if not d or not isinstance(d.get("streams"), list):
        return None
    total = Decimal(0)
    for st in d["streams"]:
        if st.get("source") == VOUCHER_SOURCE:
            total += to_dec(st.get("totalUnits")) or Decimal(0)
    return total / UNIT


def voucher_total_cached(addr, state, settlements):
    """报告里的 Agent 凭证累计（只用于显示）：30 分钟内有新结算、结算笔数变了、或缓存超过 VOUCHER_CACHE_H 小时才去浏览器查；
    浏览器读不到时显示上次的值。"""
    done = [x for x in settlements if isinstance(x, dict) and x.get("counts_as_spend")]
    recent = any((parse_time(x.get("time")) or now() - timedelta(days=1)) > now() - timedelta(minutes=30) for x in done)
    c = state.get("voucher_cache") if isinstance(state.get("voucher_cache"), dict) else {}
    t = parse_time(c.get("at"))
    if (not recent and c.get("n") == len(done) and c.get("v") is not None and t
            and timedelta(0) <= now() - t < timedelta(hours=VOUCHER_CACHE_H)):
        return to_dec(c["v"])
    v = voucher_total(addr)
    if v is not None:
        state["voucher_cache"] = {"v": str(v), "n": len(done), "at": iso(now())}
        return v
    return to_dec(c.get("v")) if c.get("v") is not None else None


def chan_paid(info):
    """浏览器记录里，这条通道是否已经结算付款。"""
    return bool(info) and (str(info.get("status") or "").lower() == "settled" or info.get("paymentStatus") == "PAID")


def channel_stuck(c):
    """开通超过 通道寿命+宽限 还没终结的通道：托管锁着，要等链上 timeout / expireForceOpen 才退。
    只有浏览器记录带毫秒开通时间；CLI 来源的记录一律当作“仍在进行”。"""
    if "_stuck" in c:  # 已经到链上核对过（reclaim_channels），以链上为准
        return c["_stuck"]
    if c.get("_src") != "explorer" or is_terminal(ch_state(c)):
        return False
    try:
        opened = datetime.fromtimestamp(int(c.get("openedAt")) / 1000, CST)
    except (TypeError, ValueError, OverflowError, OSError):
        return False
    return now() - opened > timedelta(seconds=MAX_DURATION_S + STUCK_GRACE_S)


# ---------------------------------------------------------------- 回收卡住的通道（链上无需许可的退款/收尾交易）
#
# 链上通道状态只有 Open / PendingAck / Settling / Closed 四种，过期后不会自己关：
#   Open 超过 openedAt + sla.maxDuration      → timeout          退回全部托管（矿工没交付）
#   PendingAck 超过 ackDeadline               → expireForceOpen  退回全部托管（矿工没 ack）
#   Settling 超过 challengeEnd                → finalize         按已验证的工作量结算、退回剩余
# CLI 0.10.5 只有 finalize 命令，所以这里借用 CLI 自带的 @polkadot 依赖，用一小段 Node 脚本到链上核对并提交。
# 只处理 agent 是本钱包的通道；先读链上状态，确认已过截止区块才提交。

META_PRELOAD_JS = r"""// flop_agent: reuse cached chain metadata (keyed by genesis + runtime spec version) so each CLI / Node run
// does not download it again (~1 MB, ~210 KB compressed). Any problem here is ignored: the CLI then works as before.
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
const cache = process.env.FLOP_META_CACHE_FILE;
const cliDir = process.env.FLOP_CLI_DIR;
function find(from, name) {
  for (let d = from; ;) {
    const p = path.join(d, 'node_modules', name);
    if (fs.existsSync(path.join(p, 'package.json'))) return p;
    const up = path.dirname(d);
    if (up === d) return null;
    d = up;
  }
}
function patch(ApiPromise) {
  if (!ApiPromise || typeof ApiPromise.create !== 'function' || ApiPromise.__flopMeta) return;
  const orig = ApiPromise.create;
  ApiPromise.__flopMeta = true;
  ApiPromise.create = function (options = {}) {
    let meta = {};
    try { const j = JSON.parse(fs.readFileSync(cache, 'utf8')); if (j && typeof j === 'object' && !Array.isArray(j)) meta = j; } catch {}
    const p = orig.call(this, { ...options, metadata: { ...meta, ...(options && options.metadata || {}) } });
    p.then((api) => {
      try {
        const key = `${api.genesisHash.toHex()}-${api.runtimeVersion.specVersion.toString()}`;
        if (!meta[key]) {
          const tmp = `${cache}.${process.pid}.tmp`;
          fs.writeFileSync(tmp, JSON.stringify({ [key]: api.runtimeMetadata.toHex() }));
          fs.renameSync(tmp, cache);
        }
      } catch {}
    }, () => {});
    return p;
  };
}
try {
  if (cache && cliDir) {
    const sdk = find(cliDir, '@flop-labs/sdk');
    const apiDir = find(sdk || cliDir, '@polkadot/api');
    if (apiDir) {
      try { patch((await import(pathToFileURL(path.join(apiDir, 'index.js')).href)).ApiPromise); } catch {}
    }
  }
} catch {}
"""


CAPACITY_JS = r"""// 开通道前看矿工的链上算力预留还有没有位置：和 SDK compute-channel/capacity-reservation.js 的 minerCapacity 同样的算法
// （SDK 的 direct session 开通道前不查，满了要等开通道交易上链才报 MinerCapacityFullyReserved，白付手续费）。
// 用法：node - <cli package.json> <rpc> <矿工地址...>；输出 {地址: {fits, reason, lapse_blocks}}，读不了输出 {_unsupported} / {_fatal}
const [pkg, rpc, ...miners] = process.argv.slice(2);
const out = {};
const finish = () => { process.stdout.write(JSON.stringify(out) + "\n"); process.exit(0); };
setTimeout(() => { out._fatal = out._fatal || "timeout"; finish(); }, 25000);
(async () => {
  try {
    const req = require("module").createRequire(pkg);
    const { ApiPromise, HttpProvider } = req("@polkadot/api");
    const fs0 = require("fs"), metaFile = process.env.FLOP_META_CACHE_FILE;
    let meta = {};
    try { if (metaFile) { const j = JSON.parse(fs0.readFileSync(metaFile, "utf8")); if (j && typeof j === "object" && !Array.isArray(j)) meta = j; } } catch (e) {}
    const api = await ApiPromise.create({ provider: new HttpProvider(rpc), noInitWarn: true, metadata: meta });
    try {
      const mk = `${api.genesisHash.toHex()}-${api.runtimeVersion.specVersion.toString()}`;
      if (metaFile && !meta[mk]) { const t = `${metaFile}.${process.pid}.tmp`; fs0.writeFileSync(t, JSON.stringify({ [mk]: api.runtimeMetadata.toHex() })); fs0.renameSync(t, metaFile); }
    } catch (e) {}
    const hash = await api.rpc.chain.getFinalizedHead();
    const at = await api.at(hash);
    const cc = at.query.computeChannel, cal = at.query.hwCalibration;
    if (!cc || typeof cc.minerCapacityReservations !== "function" || typeof cc.minerCapacityReservationRate !== "function"
        || !cal || typeof cal.benchmarkBurstCaps !== "function" || !at.consts.hwCalibration || at.consts.hwCalibration.calibrationLeaseBlocks == null) {
      out._unsupported = true; return finish();
    }
    const big = (v) => BigInt(v.toString());
    const f = (v, a, b) => (v && (v[a] !== undefined ? v[a] : v[b]));
    const lease = big(at.consts.hwCalibration.calibrationLeaseBlocks);
    const maxR = at.consts.computeChannel && at.consts.computeChannel.maxCapacityReservationsPerMiner;
    const block = big((await api.rpc.chain.getHeader(hash)).number);
    const margin = 30n;
    for (const m of miners) {
      try {
        const [capRaw, rateRaw, listRaw, rec] = await Promise.all([
          cal.benchmarkBurstCaps(m), cc.minerCapacityReservationRate(m), cc.minerCapacityReservations(m),
          typeof cal.recoveryRenewals === "function" ? cal.recoveryRenewals(m) : Promise.resolve(null)]);
        const stored = capRaw && capRaw.isSome ? capRaw.unwrap() : undefined;
        const live = [...(listRaw || [])].map((e) => ({ rate: big(f(e, "rateGnPerSec", "rate_gn_per_sec")), lapses: big(f(e, "lapsesAt", "lapses_at")) }))
                       .filter((r) => r.lapses > block);
        const reserved = live.reduce((s, r) => s + r.rate, 0n);
        const pending = !!(rec && rec.isSome);
        const atB = block + margin;
        const capLive = !pending && stored !== undefined && ((atB > big(f(stored, "acceptedAt", "accepted_at")) ? atB - big(f(stored, "acceptedAt", "accepted_at")) : 0n) < lease);
        const cap = capLive ? big(f(stored, "capGflopsPerSec", "cap_gflops_per_sec")) : 0n;
        const rate = rateRaw && rateRaw.isSome ? big(rateRaw.unwrap()) : cap;
        const lapse = live.length ? Number(live.reduce((a, r) => (r.lapses < a ? r.lapses : a), live[0].lapses) - block) : null;
        let fits = true, reason = "";
        if (cap === 0n || rate === 0n) { fits = false; reason = "no_cap"; }
        else if (reserved + rate > cap) { fits = false; reason = "fully_reserved"; }
        else if (maxR != null && live.length >= Number(maxR.toString())) { fits = false; reason = "too_many_reservations"; }
        out[m] = { fits, reason, lapse_blocks: lapse, live: live.length };
      } catch (e) { out[m] = { error: String(e && e.message || e).slice(0, 160) }; }
    }
  } catch (e) { out._fatal = String(e && e.message || e).slice(0, 200); }
  finish();
})();
"""

RECLAIM_JS = r"""// 到链上读通道真实状态；apply 时对已过期、属于本钱包的通道提交无需许可的退款/收尾交易。
// 用法：node - <cli package.json> <keystore> <rpc> <check|apply> <密码环境变量名> <余量区块> <通道ID...>
const [pkg, keystore, rpc, mode, pwEnv, marginArg, ...ids] = process.argv.slice(2);
const out = [];
const finish = () => { process.stdout.write(JSON.stringify({ results: out }) + "\n"); process.exit(0); };
(async () => {
  try {
    const req = require("module").createRequire(pkg);
    const { ApiPromise, HttpProvider, WsProvider } = req("@polkadot/api");
    const { Keyring } = req("@polkadot/keyring");
    const { cryptoWaitReady } = req("@polkadot/util-crypto");
    const { u8aToHex } = req("@polkadot/util");
    const margin = Number(marginArg) || 5;
    await cryptoWaitReady();
    const provider = rpc.startsWith("ws") ? new WsProvider(rpc) : new HttpProvider(rpc);
    const fs0 = require("fs"), metaFile = process.env.FLOP_META_CACHE_FILE;
    let meta = {};
    try { if (metaFile) { const j = JSON.parse(fs0.readFileSync(metaFile, "utf8")); if (j && typeof j === "object" && !Array.isArray(j)) meta = j; } } catch (e) {}
    const api = await ApiPromise.create({ provider, noInitWarn: true, metadata: meta });
    try {
      const mk = `${api.genesisHash.toHex()}-${api.runtimeVersion.specVersion.toString()}`;
      if (metaFile && !meta[mk]) { const t = `${metaFile}.${process.pid}.tmp`; fs0.writeFileSync(t, JSON.stringify({ [mk]: api.runtimeMetadata.toHex() })); fs0.renameSync(t, metaFile); }
    } catch (e) {}
    const head = (await api.rpc.chain.getHeader(await api.rpc.chain.getFinalizedHead())).number.toNumber();
    let pair = null, me = null;
    if (mode === "apply") {
      const json = JSON.parse(require("fs").readFileSync(keystore, "utf8"));
      const type = (json.encoding && json.encoding.content && json.encoding.content[1]) || "sr25519";
      pair = new Keyring({ type, ss58Format: 42 }).addFromJson(json);
      pair.decodePkcs8(process.env[pwEnv]);
      me = u8aToHex(pair.publicKey);
    }
    for (const id of ids) {
      const v = await api.query.computeChannel.channels(id);
      if (v.isNone) { out.push({ id, state: "missing", head, action: null }); continue; }
      const c = v.unwrap();
      const st = c.state.type;
      let action = null, due = null;
      if (st === "Open") { due = c.openedAt.toNumber() + c.sla.maxDuration.toNumber(); action = "timeout"; }
      else if (st === "PendingAck") { due = c.state.asPendingAck.ackDeadline.toNumber(); action = "expireForceOpen"; }
      else if (st === "Settling") { due = c.state.asSettling.challengeEnd.toNumber(); action = "finalize"; }
      if (due !== null && head <= due + margin) action = null;  // 还没到期
      const rec = { id, state: st, head, due, action, escrow: c.escrow.toString(), mine: me ? c.agent.toHex() === me : null };
      if (action && mode === "apply") {
        if (!rec.mine) rec.result = "skipped_not_mine";
        else {
          try {
            const tx = api.tx.computeChannel[action](id);
            const tip = Number(process.env.FLOP_RECLAIM_TIP) || 0, era = Number(process.env.FLOP_RECLAIM_ERA) || 0;
            await tx.signAsync(pair, { ...(era ? { era } : { nonce: -1 }), ...(tip > 0 && tip <= 1 ? { tip: BigInt(Math.round(tip * 1e6)) * 10n ** 12n } : {}) });
            rec.tx_hash = (await api.rpc.author.submitExtrinsic(tx)).toHex();
            rec.result = "submitted";
            for (let i = 0; i < 40; i++) {  // 最多等 2 分钟看状态变化
              await new Promise(r => setTimeout(r, 3000));
              const v2 = await api.query.computeChannel.channels(id);
              const st2 = v2.isSome ? v2.unwrap().state.type : "missing";
              if (st2 !== st) { rec.result = "done"; rec.new_state = st2; break; }
            }
          } catch (e) { rec.result = "error"; rec.error = String((e && e.message) || e).slice(0, 300); }
        }
      }
      out.push(rec);
    }
    await api.disconnect();
  } catch (e) { out.push({ fatal: String((e && e.message) || e).slice(0, 300) }); }
  finish();
})();
"""
_CLI_PKG = []


def raw_to_flop(v):
    """链上金额（最小单位）→ FLOP；兼容整数、十进制字符串和 0x 十六进制（CLI 的 toJSON 会给十六进制）。"""
    try:
        if isinstance(v, str) and v.lower().startswith("0x"):
            return Decimal(int(v, 16)) / UNIT
    except ValueError:
        return None
    d = to_dec(v)
    return d / UNIT if d is not None else None


def cli_package_json():
    """找到 @flop-labs/cli 的 package.json（优先 FLOP_CLI_DIR，其次 flop 命令所在的包，最后 npm 全局目录）。"""
    if _CLI_PKG:
        return _CLI_PKG[0]
    cands = []
    if os.environ.get("FLOP_CLI_DIR"):
        cands.append(Path(os.environ["FLOP_CLI_DIR"]).expanduser())
    if len(FLOP_BIN) > 1 and FLOP_BIN[1].endswith(".js"):  # FLOP_BIN = [node, …/dist/cli.js]
        cands.append(Path(FLOP_BIN[1]).resolve().parent.parent)
    for exe in filter(None, {shutil.which(FLOP_BIN[0]) if FLOP_BIN else None, shutil.which("flop")}):
        real = Path(os.path.realpath(exe))
        # Linux/macOS：bin/flop → lib/node_modules/@flop-labs/cli/dist/cli.js；Windows：npm\flop.cmd 旁边的 node_modules
        cands += [real.parent.parent, real.parent, Path(exe).parent / "node_modules" / "@flop-labs" / "cli"]
    npm = shutil.which("npm")
    try:
        root = subprocess.run([npm, "root", "-g"], capture_output=True, **SP, timeout=60).stdout.strip() if npm else ""
        if root:
            cands.append(Path(root) / "@flop-labs" / "cli")
    except (OSError, subprocess.TimeoutExpired):
        pass
    found = None
    for c in cands:
        try:
            if json.loads((c / "package.json").read_text("utf-8")).get("name") == "@flop-labs/cli":
                found = c / "package.json"
                break
        except (OSError, ValueError):
            continue
    _CLI_PKG.append(found)
    return found


def chain_channels(ids, apply):
    """到链上读这些通道的真实状态；apply=True 时对已过期、属于本钱包的通道提交回收交易。
    返回 {通道ID小写: 记录}；找不到 node / CLI 依赖时返回 None；链上出错时返回 {"_fatal": 原因}。"""
    ids = [str(i) for i in ids if re.fullmatch(r"0x[0-9a-fA-F]{64}", str(i or ""))]
    if not ids:
        return {}
    pj, node = cli_package_json(), shutil.which("node")
    if not pj or not node:
        return None
    env = meta_env(proxy_env(os.environ.copy(), PROXY_URL))
    env.pop(PW_ENV, None)
    if apply:
        env[PW_ENV] = read_password()
        if tip_cfg()["auto"]:
            env["FLOP_RECLAIM_TIP"], env["FLOP_RECLAIM_ERA"] = str(reclaim_tip()), str(OPEN_ERA)
    cmd = [node, "-", str(pj), str(KEYSTORE), HTTP_RPC, "apply" if apply else "check", PW_ENV,
           str(RECLAIM_MARGIN_BLOCKS)] + ids
    try:
        p = subprocess.run(cmd, input=RECLAIM_JS, capture_output=True, **SP, env=env,
                           cwd=str(WORKDIR), timeout=180 + 150 * len(ids))
    except subprocess.TimeoutExpired:
        return {"_fatal": "链上查询/提交超时"}
    out = parse_json(p.stdout)
    rows = out.get("results") if isinstance(out, dict) else None
    if not isinstance(rows, list):
        return {"_fatal": (p.stderr or "").strip()[-200:] or f"node 退出码 {p.returncode}"}
    for r in rows:
        if r.get("fatal"):
            return {"_fatal": r["fatal"]}
    return {str(r.get("id", "")).lower(): r for r in rows}


CAPACITY_CHECK = os.environ.get("FLOP_CAPACITY_CHECK", "1").strip().lower()   # 1 = 只给余额紧的钱包查；all = 每次都查；0 = 不查


def miner_capacity(miner):
    """开通道前到链上看这个矿工的算力预留还有没有位置（CAPACITY_JS）。返回 (True/False/None, 原因, 最早空出来的秒数)；
    None = 看不了（没有 node / CLI 依赖、链上还没有这个功能、读失败），这时不挡，照原来的做法开通道。"""
    pj, node = cli_package_json(), shutil.which("node")
    if CAPACITY_CHECK == "0" or not pj or not node:
        return None, "", None
    env = meta_env(proxy_env(os.environ.copy(), PROXY_URL))
    env.pop(PW_ENV, None)
    try:
        p = subprocess.run([node, "-", str(pj), HTTP_RPC, str(miner)], input=CAPACITY_JS, capture_output=True, **SP,
                           env=env, cwd=str(WORKDIR), timeout=40)
    except (subprocess.TimeoutExpired, OSError):
        return None, "链上查询超时", None
    out = parse_json(p.stdout)
    if isinstance(out, dict) and out.get("_unsupported"):
        return None, "unsupported", None     # 链上还没有算力预留功能：不挡
    r = out.get(str(miner)) if isinstance(out, dict) else None
    if not isinstance(r, dict) or "fits" not in r:
        return None, str((out or {}).get("_fatal") or (r or {}).get("error") or "")[:80] if isinstance(out, dict) else "", None
    lb = r.get("lapse_blocks")
    return bool(r["fits"]), str(r.get("reason") or ""), (int(lb / 0.8) if isinstance(lb, (int, float)) and lb > 0 else None)


RECLAIM_FEE_PER_MULT = {"timeout": Decimal("0.0137"), "expireForceOpen": Decimal("0.0069")}  # 12-20 链上实测：倍数 100 时 1.356 / 0.685
RECLAIM_MARGIN = Decimal(os.environ.get("FLOP_RECLAIM_MARGIN", "0.05"))   # 手续费高时：托管至少比回收手续费多这么多才回收


def reclaim_fee(action, mult):
    """回收一条过期通道（timeout / expireForceOpen）大约要付的手续费。"""
    return RECLAIM_FEE_PER_MULT.get(str(action), RECLAIM_FEE_PER_MULT["timeout"]) * Decimal(mult) + reclaim_tip()


def reclaim_channels(addr, chans, rep, apply=None):
    """核对未结束的通道，能回收的回收掉。返回链上仍未结束的通道（每条标上 _stuck：True=已过期没回收成，False=还没到期）。
    手续费倍数高于 GAS_NORMAL_MAX 时：先只核对，再把托管比回收手续费多 RECLAIM_MARGIN 以上的过期通道回收掉（退回的钱比手续费多）。"""
    high = None
    if apply is None:
        apply = AUTO_RECLAIM
        if apply:
            mult = fee_multiplier_cached()
            if mult is not None and mult > GAS_NORMAL_MAX:
                apply, high = False, Decimal(mult)
    res = chain_channels([c.get("channel_id") for c in chans], apply)
    if res is None:
        rep.add("  通道回收：找不到 node 或 @flop-labs/cli 的依赖（可设 FLOP_CLI_DIR），只能按时间估算通道是否卡住")
        return chans
    if "_fatal" in res:
        rep.add(f"  通道回收：链上核对失败（{res['_fatal']}），只能按时间估算通道是否卡住")
        return chans
    small_ids = set()
    if high is not None:
        worth, small = [], 0
        for c in chans:
            rec = res.get(str(c.get("channel_id")).lower())
            if not rec or rec.get("action") not in RECLAIM_FEE_PER_MULT or rec.get("state") in ("Closed", "missing"):
                continue   # finalize（结算后的收尾）不在这里：退给自己的不一定有托管那么多，矿工自己会去 finalize
            esc = raw_to_flop(rec.get("escrow")) or Decimal(0)
            if esc >= reclaim_fee(rec["action"], high) + RECLAIM_MARGIN:
                worth.append(c.get("channel_id"))
            else:
                small += 1
                small_ids.add(str(c.get("channel_id")).lower())
        if worth:
            res2 = chain_channels(worth, True)
            if res2 and "_fatal" not in res2:
                res.update(res2)
        if worth or small:
            rep.add(f"  通道回收：链上手续费高（倍数 {high:.1f}）：托管比回收手续费多 {fmt(RECLAIM_MARGIN)} 以上的 {len(worth)} 条照常回收"
                    + (f"；另 {small} 条托管太少（回收不划算），等手续费降到倍数 {GAS_NORMAL_MAX:g} 以下再收" if small else ""))
    left = []
    for c in chans:
        cid = str(c.get("channel_id"))
        rec = res.get(cid.lower())
        if not rec:
            left.append(c)
            continue
        st, act, result = rec.get("state"), rec.get("action"), rec.get("result")
        amt = fmt(raw_to_flop(rec.get("escrow")))
        if result == "done":
            rep.add(f"  通道回收：{cid} 已执行 {act}（现在 {rec.get('new_state')}），退回托管约 {amt} FLOP，tx {tx_link(rec.get('tx_hash'))}")
            continue
        if st in ("Closed", "missing"):
            continue  # 链上已经结束（浏览器还没跟上）
        c["_escrow_raw"] = rec.get("escrow")
        c["_stuck"] = bool(act)
        c["_small"] = cid.lower() in small_ids      # 手续费高时回收不划算的：先放着，不算进“卡住上限”
        if act and result == "submitted":
            rep.add(f"  通道回收：{cid} 已提交 {act}（tx {rec.get('tx_hash')}），2 分钟内没看到状态变化，下一轮再核对")
        elif act and result == "error":
            rep.add(f"  通道回收：{cid} 执行 {act} 失败：{rec.get('error')}")
        elif act and result == "skipped_not_mine":
            rep.add(f"  通道回收：{cid} 的 agent 不是本钱包，跳过")
        elif act:
            rep.add(f"  通道回收：{cid}（{st}）已过截止区块 {rec.get('head', 0) - (rec.get('due') or 0)} 个块，"
                    f"可执行 {act} 退回约 {amt} FLOP（只查看，未提交）")
        left.append(c)
    return left


# ---------------------------------------------------------------- 代理（每个钱包一个固定代理 IP，清单在 BASE_DIR/proxies.txt）

PROXY_URL = None   # 当前钱包的代理 URL；进程里只在 use_wallet_proxy() 成功后才有值
PROXY_SHOW = ""    # 给报告看的代理地址（host:port，不含用户名和密码；nst 代理是 nst:<会话号>）
PROXY_NST = False  # 当前钱包走的是不是 nstproxy（出口掉线时可以换会话）
_W_RE = re.compile(r"^w(\d+)$")
_B_RE = re.compile(r"^b(\d+)(?:-(\d+))?$")   # 捐款地址 bNNN、bNNN-2、bNNN-3…：和主地址 wNNN 共用同一个代理 IP（同一个“组”）


def group_id(name):
    """w005 / b005 / b005-3 → "005"（同一个代理 IP 的组号）；别的名字返回 None。"""
    m = _W_RE.match(name or "") or _B_RE.match(name or "")
    return m.group(1) if m else None


def is_donor(name):
    return bool(_B_RE.match(name or ""))


def main_of(name):
    """组里的主地址名（wNNN）。"""
    g = group_id(name)
    return f"w{g}" if g else None


def backup_partner(name):
    """（兼容旧名字）w001 → b001，b001 / b001-2 → w001。"""
    m = _W_RE.match(name or "")
    if m:
        return f"b{m.group(1)}"
    return main_of(name) if is_donor(name) else None
_HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")


class ProxyError(Exception):
    pass


def proxy_file():
    return BASE_DIR / PROXY_FILE_NAME


def _hostport_ok(s):
    host, _, port = s.rpartition(":")
    return bool(host and _HOST_RE.match(host) and port.isdigit() and 1 <= int(port) <= 65535)


def parse_proxy(text):
    """解析一个代理。返回 {"url", "key", "show"}；写的是 - 表示这个位置故意留空，返回 None；写错抛 ProxyError。
    url  给 urllib 和 CLI 用（用户名密码已做 URL 编码）；key 用来判断两个钱包是不是用了同一个代理；show 用于显示。"""
    s = text.strip()
    if s == "-":
        return None
    if not s or any(c.isspace() for c in s):
        raise ProxyError("代理里不能有空格")
    low = s.lower()
    if low.startswith("socks") or (low.startswith("https://")):
        raise ProxyError("只支持 HTTP 代理（http://…），不支持 SOCKS 或 https:// 代理")
    user = pw = None
    if "://" in s:
        if not low.startswith("http://"):
            raise ProxyError("只支持 http:// 开头的代理地址")
        u = urllib.parse.urlsplit(s)
        if u.path not in ("", "/") or u.query or u.fragment:
            raise ProxyError("代理地址后面不能带路径或参数")
        if "@" in u.netloc:
            cred, hostport = u.netloc.rsplit("@", 1)
            user, _, pw = cred.partition(":")
            user, pw = urllib.parse.unquote(user), urllib.parse.unquote(pw)
        else:
            hostport = u.netloc
        host, _, port = hostport.rpartition(":")
    elif "@" in s and _hostport_ok(s.rsplit("@", 1)[1]):
        # 用户名:密码@IP:端口（只有最后一个 @ 后面确实是 IP:端口 才这样认，用户名或密码里带 @ 的走下面的冒号写法）
        cred, hostport = s.rsplit("@", 1)
        user, _, pw = cred.partition(":")
        host, _, port = hostport.rpartition(":")
    else:
        parts = s.split(":")
        if len(parts) == 2:
            host, port = parts
        elif len(parts) >= 4:
            host, port, user, pw = parts[0], parts[1], parts[2], ":".join(parts[3:])
        else:
            raise ProxyError("格式不对，应为 IP:端口 或 IP:端口:用户名:密码")
    if not host or not _HOST_RE.match(host):
        raise ProxyError(f"主机地址不对：{host or '（空）'}（IPv6 不支持）")
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ProxyError(f"端口不对：{port or '（空）'}")
    if user is not None and not user:
        raise ProxyError("写了 @ 或冒号分隔的用户名，但用户名是空的")
    port = str(int(port))
    auth = ""
    if user:
        auth = urllib.parse.quote(user, safe="") + ":" + urllib.parse.quote(pw or "", safe="") + "@"
    return {"url": f"http://{auth}{host}:{port}", "key": f"{user or ''}@{host.lower()}:{port}", "show": f"{host}:{port}"}


def load_proxy_table(path=None):
    """读 proxies.txt，返回 (按位置的列表, 按名字的字典, 文件级问题列表)。
    位置列表里每一项是 ("ok", 代理) / ("empty", None) / ("nst", None) / ("bad", 原因)；行写错也占住自己的位置，后面的钱包不会错位。
    "* nst" 这一行放在按名字的字典里，键是 "*"。
    文件不存在返回 None。"""
    path = path or proxy_file()
    try:
        raw = path.read_text("utf-8-sig")  # utf-8-sig：Windows 记事本保存的文件开头可能带 BOM
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise ProxyError(f"{path} 读不出来（{type(e).__name__}）")
    positional, named, problems = [], {}, []
    for no, line in enumerate(raw.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # 只有“钱包名 + 空格 + 代理”正好两段才算指定行；其它都按顺序占一个位置（写错了也占位，后面不会错位）
        tokens = line.split()
        name, rest = None, line
        if len(tokens) == 2 and (tokens[0] in MAIN_NAMES or tokens[0] == DEFAULT_LINE_NAME
                                 or WALLET_NAME_RE.match(tokens[0])):
            name, rest = ("main" if tokens[0] in MAIN_NAMES else tokens[0]), tokens[1]
        try:
            if len(tokens) > 1 and name is None:
                raise ProxyError("这一行有多余的空格（应为：代理，或者 钱包名 空格 代理）")
            if rest.strip().lower() == NST_WORD:
                entry = ("nst", None)
            elif name == DEFAULT_LINE_NAME:
                raise ProxyError("* 这一行只能写 nst（* nst = 没分到代理的子钱包都走 nstproxy）；固定 IP 代理要一个钱包一个")
            else:
                p = parse_proxy(rest)
                entry = ("ok", p) if p else ("empty", None)
        except ProxyError as e:
            entry = ("bad", f"proxies.txt 第 {no} 行：{e}")
        if name is None:
            positional.append(entry)
        elif name in named:
            problems.append(f"proxies.txt 第 {no} 行：{name} 前面已经指定过代理")
            named[name] = ("bad", f"proxies.txt 里 {name} 指定了不止一次（第 {no} 行重复）")
        else:
            named[name] = entry
    return positional, named, problems


def wallet_name(d):
    """钱包目录 → 在 proxies.txt 里用的名字：主钱包是 main，子钱包是目录名。"""
    return "main" if Path(d).resolve() == BASE_DIR.resolve() else Path(d).name


def _lookup(table, name):
    """这个钱包在 proxies.txt 里分到的条目。没分到的子钱包（不含主钱包）有 "* nst" 这一行时走 nstproxy。"""
    kind, val = _lookup_raw(table, name)
    if kind == "missing" and name != "main" and DEFAULT_LINE_NAME in table[1]:
        return table[1][DEFAULT_LINE_NAME]
    return kind, val


def _lookup_raw(table, name):
    positional, named, _ = table
    if name in named:
        return named[name]
    if _B_RE.match(name):            # 捐款地址没单独写代理：用同组主地址 wNNN 那一行
        return _lookup(table, main_of(name))
    m = _W_RE.match(name)
    if not m:
        return ("missing", None)
    i = int(m.group(1)) - 1
    # 按顺序分配的行里只要有一行写错，从那一行起后面按顺序分配的钱包都先不运行：
    # 那一行可能本来是想写成别的样子，后面的钱包有可能已经错位，宁可不跑也不能用错 IP
    first_bad = next((k for k, e in enumerate(positional) if e[0] == "bad"), None)
    if first_bad is not None and i >= first_bad:
        if i == first_bad:
            return positional[i]
        return ("bad", f"{positional[first_bad][1]}；为了不让排在后面的钱包用错 IP，"
                       f"w{first_bad + 1:03d} 之后按顺序分配的钱包都先不运行，改好这一行就恢复")
    if 0 <= i < len(positional):
        return positional[i]
    return ("missing", None)


def all_wallet_names():
    names = ["main"] if (BASE_DIR / "wallet.json").exists() else []
    return names + [d.name for d in wallet_dirs()]


def proxy_for(name, table=None, names=None):
    """这个钱包该用的代理。返回 (代理, None)；用不了时返回 (None, 原因)。不联网。"""
    try:
        table = load_proxy_table() if table is None else table
    except ProxyError as e:
        return None, str(e)
    if table is None:
        return None, f"没有代理清单 {proxy_file()}（每个钱包都要有自己的代理才会运行）"
    kind, val = _lookup(table, name)
    if kind == "bad":
        return None, val
    if kind == "empty":
        return None, f"proxies.txt 里 {name} 的位置写的是 -（没有代理）"
    if kind == "nst":
        return nst_proxy(name)   # 每个钱包自己的会话号，不会和别的钱包重复，不用查重
    if kind == "missing":
        if name == "main":
            return None, "proxies.txt 里没有给主钱包指定代理（要单独写一行：main IP:端口[:用户名:密码]）"
        if _W_RE.match(name):
            return None, (f"proxies.txt 里没有 {name} 的代理（只写代理的行有 {len(table[0])} 行，"
                          f"{name} 要第 {int(_W_RE.match(name).group(1))} 行；也可以写一行：{name} IP:端口 或 {name} nst，"
                          f"或者一行 * nst 让没分到代理的钱包都走 nstproxy）")
        return None, f"proxies.txt 里没有给 {name} 指定代理（自定义名字的钱包要写一行：{name} IP:端口）"
    sharers = []
    for other in (all_wallet_names() if names is None else names):
        if other != name and not (group_id(name) and group_id(other) == group_id(name)):   # 同组（wNNN/bNNN…）共用代理是故意的
            k2, v2 = _lookup(table, other)
            if k2 == "ok" and v2["key"] == val["key"]:
                sharers.append(other)
    # FLOP_PROXY_MAX_SHARE=2 时同一个代理最多 2 个组共用；默认 1 = 原行为
    if sharers and len(sharers) + 1 > PROXY_MAX_SHARE:
        if PROXY_MAX_SHARE <= 1:
            return None, f"{name} 的代理 {val['show']} 和 {sharers[0]} 的一样（每个钱包要用不同的代理），先改 proxies.txt"
        return None, (f"{name} 的代理 {val['show']} 已经被 {len(sharers)} 个别的钱包用了"
                      f"（同一个代理最多 {PROXY_MAX_SHARE} 个钱包共用，FLOP_PROXY_MAX_SHARE），先改 proxies.txt")
    return val, None


_NODE_OK = []


def node_proxy_ok():
    """Node 是否认 NODE_USE_ENV_PROXY（fetch 和 WebSocket 要 22.21+；24.x 要 24.5+ 连 http/https 模块也走代理）。
    返回 (True, 版本) / (False, 原因)。找不到 node 时返回 True（反正 CLI 也跑不起来，check_cli 会报错）。"""
    if _NODE_OK:
        return _NODE_OK[0]
    node = shutil.which("node")
    res = (True, "")
    if node:
        try:
            out = subprocess.run([node, "--version"], capture_output=True, **SP, timeout=60).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        m = re.search(r"v(\d+)\.(\d+)\.(\d+)", out or "")
        v = tuple(int(x) for x in m.groups()) if m else None
        if not v:
            res = (False, f"读不出 Node 版本（{node}）")
        elif not ((22, 21) <= v[:2] < (23, 0) or v[:2] >= (24, 5)):
            res = (False, f"Node {'.'.join(map(str, v))} 太旧：要 22.21 以上（22.x）或 24.5 以上，"
                          f"否则 CLI 不会走代理、会直接用本机 IP")
        else:
            res = (True, ".".join(map(str, v)))
    _NODE_OK.append(res)
    return res


def proxy_env(env, url):
    """给 flop CLI 等 Node 子进程设置代理环境变量（Node 需 NODE_USE_ENV_PROXY=1 才会读取）。
    同时去掉 NO_PROXY：里面要是碰巧写了这些域名，请求就会绕过代理。"""
    for k in ("NO_PROXY", "no_proxy"):
        env.pop(k, None)
    if url:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env[k] = url
        env["NODE_USE_ENV_PROXY"] = "1"
    return env


def stop_no_proxy(msg):
    """钱包没有可用代理：不运行，原因写进屏幕和这个钱包的 run.log，退出码 EXIT_NO_PROXY。"""
    print(f"[跳过] {msg}", file=sys.stderr)
    try:
        if LOG.parent.is_dir():
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(f"[{now().strftime('%Y-%m-%d %H:%M:%S')}] [跳过] 本轮不运行：{msg}\n\n")
    except OSError:
        pass
    sys.exit(EXIT_NO_PROXY)


def use_wallet_proxy():
    """当前钱包（WORKDIR）的所有网络请求——脚本自己发的和 CLI 发的——都走它在 proxies.txt 里的代理。
    没有可用代理就不运行（不会退回本机 IP）。"""
    name = wallet_name(WORKDIR)
    p, why = proxy_for(name)
    if not p:
        stop_no_proxy(why)
    ok, info = node_proxy_ok()
    if not ok:
        stop_no_proxy(info)
    _install_proxy(p)


def _install_proxy(p):
    """把代理 p 装成本进程的全局代理：urllib、连接复用池、CLI 子进程（run_flop 调用时读 PROXY_URL）都用它。"""
    global PROXY_URL, PROXY_SHOW, PROXY_NST
    _ka_close_all()
    PROXY_URL, PROXY_SHOW, PROXY_NST = p["url"], p["show"], bool(p.get("nst"))
    for k in ("NO_PROXY", "no_proxy"):  # urllib 也看 no_proxy，去掉免得请求绕过代理
        os.environ.pop(k, None)
    urllib.request.install_opener(urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": PROXY_URL, "https": PROXY_URL})))


# ---------------------------------------------------------------- nstdata（nstproxy）住宅代理（2026-12-10）
# 一个账号给所有钱包用：账号写在 BASE_DIR/nstproxy.txt，proxies.txt 里写 nst 的钱包走它。
# 用户名格式：<通道ID>-<产品>-country_<国家>-r_<会话时长>-s_<会话号>。会话号相同 = 会话时长内出口 IP 不变，
# 所以每个钱包用自己固定的会话号：sha256(通道ID | 钱包名 | 代数) 取 10 位；代数记在钱包目录的 nst-session.json，
# 出口掉线时代数 +1 就是换一个新出口。会话号由钱包名算出来，查询别的钱包的代理只读文件、不写文件，多进程不会互相踩。

NST_SID_LEN = 10
_B62 = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
_NST_CACHE = {}
_NST_URL_RE = re.compile(r"(?:https?://)?([A-Za-z0-9_-]+):([^\s@/'\"]+)@([A-Za-z0-9.-]+):(\d{1,5})(?!\d)")
_NST_COLON_RE = re.compile(r"^([A-Za-z0-9.-]+):(\d{1,5}):([A-Za-z0-9_-]+):(\S+)$")


def nst_file():
    return BASE_DIR / NST_FILE_NAME


def nst_config():
    """读 nstproxy.txt。返回 (配置, None) 或 (None, 原因)。文件没改过就用缓存。原因里不会带密码。"""
    path = nst_file()
    try:
        st = path.stat()
    except FileNotFoundError:
        return None, f"proxies.txt 里写了 nst，但没有 {path}（把 nstproxy 后台生成的代理粘贴进去）"
    except OSError as e:
        return None, f"{path} 读不出来（{type(e).__name__}）"
    key = (st.st_mtime_ns, st.st_size)
    c = _NST_CACHE.get(str(path))
    if c and c[0] == key:
        return c[1]
    res = _nst_parse(path)
    _NST_CACHE[str(path)] = (key, res)
    return res


def _nst_parse(path):
    try:
        raw = path.read_text("utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        return None, f"{path.name} 读不出来（{type(e).__name__}）"
    found = None
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _NST_COLON_RE.match(line)            # 主机:端口:用户名:密码
        if m:
            host, port, user, pw = m.groups()
            found = (user, pw, host, port)
            break
        m = _NST_URL_RE.search(line)             # http://用户名:密码@主机:端口（前后带 curl 命令也行）
        if m:
            found = m.groups()
            break
    if not found:
        return None, f"{path.name} 里没找到代理（应为 http://用户名:密码@代理网关:端口 这样的一行）"
    user, pw, host, port = found
    user, pw = urllib.parse.unquote(user), urllib.parse.unquote(pw)
    if not 1 <= int(port) <= 65535:
        return None, f"{path.name} 里的端口不对：{port}"
    segs = user.split("-")
    if len(segs) < 2 or not re.fullmatch(r"[A-Za-z0-9]+", segs[0]) or not all(segs):
        return None, f"{path.name} 里的用户名格式不对（应为 通道ID-residential_lite-country_ANY-r_1440m-s_xxx）"
    base = [x for x in segs if not x.startswith("s_")]   # s_ 换成每个钱包自己的会话号
    durs = [x for x in base if x.startswith("r_")]
    if len(durs) != 1:
        return None, (f"{path.name} 的用户名里{'没有' if not durs else '有多个'} r_（会话时长）："
                      f"不写的话每个请求都会换 IP。请写一个，例如 -r_1440m")
    m = re.fullmatch(r"r_(\d+)m", durs[0])
    if not m:
        return None, f"{path.name} 里的会话时长 {durs[0]} 看不懂（应为 r_<分钟>m，例如 r_1440m）"
    if int(m.group(1)) == 0:
        return None, f"{path.name} 里是 r_0m（每个请求换一个 IP）；钱包要固定 IP，请改成 r_60m 以上，例如 r_1440m"
    return {"host": host.lower(), "port": str(int(port)), "channel": segs[0], "base": base,
            "password": pw, "minutes": int(m.group(1))}, None


def nst_sid(cfg, name, gen):
    """钱包 name 第 gen 代的会话号（10 位字母数字，由通道 ID + 钱包名 + 代数决定）。"""
    n = int.from_bytes(hashlib.sha256(f"flop-nst|{cfg['channel']}|{name}|{gen}".encode()).digest(), "big")
    out = []
    for _ in range(NST_SID_LEN):
        n, r = divmod(n, 62)
        out.append(_B62[r])
    return "".join(out)


def _wallet_dir(name):
    return BASE_DIR if name == "main" else wallets_root() / name


def nst_gen(d):
    """钱包目录 d 当前的会话代数；没有 nst-session.json（或读不出来）= 0。"""
    try:
        rec = load_json(Path(d) / NST_SESSION_NAME, {})
    except (OSError, ValueError):
        return 0
    g = rec.get("gen") if isinstance(rec, dict) else 0
    return g if isinstance(g, int) and g >= 0 else 0


def nst_proxy(name, d=None):
    """钱包 name 的 nst 代理。返回 (代理, None) 或 (None, 原因)。只读文件，不联网。"""
    cfg, why = nst_config()
    if not cfg:
        return None, why
    d = Path(d) if d is not None else _wallet_dir(name)
    gen = nst_gen(d)
    sid = nst_sid(cfg, name, gen)
    user = "-".join(cfg["base"] + [f"s_{sid}"])
    q = lambda x: urllib.parse.quote(x, safe="")  # noqa: E731
    return {"url": f"http://{q(user)}:{q(cfg['password'])}@{cfg['host']}:{cfg['port']}",
            "key": f"{user}@{cfg['host']}:{cfg['port']}", "show": f"nst:{sid}", "nst": True, "gen": gen}, None


def nst_bump(d, reason, old=""):
    """钱包目录 d 的会话代数 +1（下次算出来的就是一个新会话 = 新出口 IP），返回新代数。写不了抛 OSError。"""
    p = Path(d) / NST_SESSION_NAME
    try:
        rec = load_json(p, {})
    except (OSError, ValueError):
        rec = {}
    rec = rec if isinstance(rec, dict) else {}
    gen = nst_gen(d) + 1
    hist = [h for h in (rec.get("history") or []) if isinstance(h, dict)][-9:]
    hist.append({"at": iso(now()), "gen": gen, "from": old, "reason": reason})
    save_json(p, {"gen": gen, "rotated_at": iso(now()), "reason": reason, "history": hist})
    return gen


def nst_rotate(reason):
    """当前钱包换一个新的 nst 会话并马上装好。返回新会话的显示名；不是 nst 代理或换不了返回 None。"""
    if not PROXY_NST:
        return None
    try:
        nst_bump(WORKDIR, reason, PROXY_SHOW)
    except OSError:
        return None
    p, _ = nst_proxy(wallet_name(WORKDIR), WORKDIR)
    if not p:
        return None
    _install_proxy(p)
    return p["show"]


def _scrub(msg):
    return re.sub(r"//[^@\s/]+@", "//***@", str(msg))[:160]


def nst_auth_refused(err):
    """出口检查的错误是不是 nst 网关直接拒绝（407 密码不对 / 4xx 流量用完、通道停用等）：这种换会话没用。"""
    return bool(re.search(r"Tunnel connection failed: 4\d\d", err or ""))


def exit_ip(proxy_url, timeout=15):
    """经 proxy_url 访问 api.ipify.org。返回 (出口 IP, None) 或 (None, 原因)。不走连接复用，可以多线程各用各的代理。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    try:
        with opener.open(urllib.request.Request(IPIFY_URL, headers={"User-Agent": UA["User-Agent"]}),
                         timeout=timeout) as r:
            txt = r.read(100).decode("ascii", "replace").strip()
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001  网络错误、超时、代理拒绝
        return None, _scrub(f"{type(e).__name__}: {getattr(e, 'reason', None) or e}")
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}|[0-9A-Fa-f:]{2,39}", txt):
        return txt, None
    return None, "返回的不是 IP"


# ---------------------------------------------------------------- 钱包与 CLI

def read_password():
    try:
        st = PWFILE.stat()
    except FileNotFoundError:
        die(f"找不到密码文件 {PWFILE}，请先运行 init")
    if not IS_WIN and st.st_mode & 0o077:
        die(f"{PWFILE} 权限过宽，请执行 chmod 600 {PWFILE}")
    pw = PWFILE.read_text("utf-8").strip()
    if not pw:
        die("密码文件为空")
    return pw


_META_OFF = [False]   # 预加载出过问题：本进程里不再用


def _meta_preload_file():
    """把 META_PRELOAD_JS 写到 BASE_DIR（内容不同才写），返回路径；写不了返回 None。"""
    p = BASE_DIR / META_PRELOAD_NAME
    try:
        if not p.exists() or p.read_text(encoding="utf-8") != META_PRELOAD_JS:
            tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
            tmp.write_text(META_PRELOAD_JS, encoding="utf-8")
            os.replace(tmp, p)
        return p
    except OSError:
        return None


def meta_env(env, cli=False):
    """给 Node 子进程加链元数据缓存。我们自己的 Node 脚本直接读 FLOP_META_CACHE_FILE；
    cli=True 时再用 NODE_OPTIONS=--import 预加载一个小补丁（CLI 走 ESM 的 @polkadot/api，见 META_PRELOAD_JS）。"""
    if not META_CACHE or _META_OFF[0]:
        return env
    env["FLOP_META_CACHE_FILE"] = str(BASE_DIR / META_CACHE_NAME)
    if cli:
        pj, pre = cli_package_json(), _meta_preload_file()
        if pj and pre:
            env["FLOP_CLI_DIR"] = str(Path(pj).parent)
            env["NODE_OPTIONS"] = (env.get("NODE_OPTIONS", "") + " --import=" + pre.as_uri()).strip()
    return env


def run_flop(args, rpc=HTTP_RPC, keyed=False, timeout=240, proxy=None, bin=None):
    cmd = (bin or FLOP_BIN) + ["--network", "testnet", "--rpc", rpc, "--rpc-timeout", RPC_TIMEOUT_MS]
    env = meta_env(proxy_env(os.environ.copy(), proxy or PROXY_URL), cli=True)
    env.pop(PW_ENV, None)
    if keyed:
        cmd += ["--keystore", str(KEYSTORE), "--password-env", PW_ENV]
        env[PW_ENV] = read_password()
    cmd += args
    try:
        p = subprocess.run(cmd, capture_output=True, **SP, timeout=timeout, env=env, cwd=str(WORKDIR))
        if p.returncode != 0 and META_PRELOAD_NAME in (p.stderr or "") and "NODE_OPTIONS" in env:
            _META_OFF[0] = True        # 预加载文件本身出错（被删、权限等）：不用它，原样重跑一次
            env.pop("NODE_OPTIONS", None)
            env.pop("FLOP_META_CACHE_FILE", None)
            p = subprocess.run(cmd, capture_output=True, **SP, timeout=timeout, env=env, cwd=str(WORKDIR))
    except subprocess.TimeoutExpired:
        return {"rc": None, "timeout": True, "out": None, "err": None, "stderr": "CLI 超时"}
    except FileNotFoundError:
        die(f"找不到 CLI：{' '.join(FLOP_BIN)}。请先 npm i -g @flop-labs/cli@latest")
    if keyed and "incorrect password" in (p.stderr or ""):
        die("keystore 解密失败：密码文件与 wallet.json 不匹配或文件损坏。脚本已停止，请人工检查")
    return {"rc": p.returncode, "timeout": False, "out": parse_json(p.stdout),
            "err": parse_json(p.stderr), "stderr": (p.stderr or "")[-600:]}


def check_cli(rep):
    try:
        p = subprocess.run(FLOP_BIN + ["--version"], capture_output=True, **SP, timeout=180)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        die(f"无法运行 CLI：{' '.join(FLOP_BIN)}")
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", p.stdout or "")
    ver = tuple(int(x) for x in m.groups()) if m else None
    if not ver or ver < MIN_CLI:
        die(f"CLI 版本 {ver} 低于 0.10.5 或无法识别，请先 npm i -g @flop-labs/cli@latest")
    rep.add(f"CLI 版本：{'.'.join(map(str, ver))}")


# ---------------------------------------------------------------- 省流量：直接读 RPC 查余额（2026-12-09）
# CLI `flop balance` 每次都要先下载整条链的元数据（约 0.27 MB）；直接读 System.Account 这一条存储只要几百字节。
# 安全：第一次用之前先和 CLI 的结果核对，一致才信任（所有钱包共用这个结论，每 7 天重新核对一次）；
# 核对不一致就一直用 CLI；RPC 出错或返回看不懂时也退回 CLI。

RPC_BALANCE_TRUST_S = 7 * 86400   # 核对一致后，这么久之内直接用 RPC
RPC_BALANCE_RECHECK_S = 86400    # 核对不一致后，隔这么久再重新核对一次

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_SYSTEM_ACCOUNT = "26aa394eea5630e07c48ae0c9558cef7b99d880ec681799c0cf30e8886371da9"  # twox128("System") + twox128("Account")


def ss58_pubkey(addr):
    """SS58 地址 → 32 字节公钥；格式或校验和不对返回 None。"""
    try:
        n = 0
        for ch in str(addr):
            n = n * 58 + _B58.index(ch)
        raw = n.to_bytes(35, "big")  # 1 字节前缀 + 32 字节公钥 + 2 字节校验和
    except (ValueError, OverflowError):
        return None
    if raw[0] >= 64 or hashlib.blake2b(b"SS58PRE" + raw[:33], digest_size=64).digest()[:2] != raw[33:]:
        return None
    return raw[1:33]


def _rpc_post(payload, timeout=30, proxy=None):
    """向测试网 RPC 发一个 JSON-RPC 请求。proxy 给了就走这个代理；否则走当前钱包已装好的全局代理（没有代理就不发，
    不会用本机 IP）。返回 (HTTP 状态码, 解析后的 JSON)；网络错误时状态码为 None。"""
    if not proxy and not PROXY_URL:
        return None, None
    try:
        st, h, raw = _ka_request(HTTP_RPC, json.dumps(payload).encode(), {**UA, "Accept-Encoding": "gzip"}, timeout,
                                 proxy=proxy)
    except _KAFallback:
        pass
    except Exception:  # 网络错误、超时
        return None, None
    else:
        if st >= 400:
            return st, None
        try:
            raw = _gunzip_h(h, raw)
            return st, (json.loads(raw) if raw else None)
        except (ValueError, OSError, EOFError):
            return None, None
    req = urllib.request.Request(HTTP_RPC, data=json.dumps(payload).encode(),
                                 headers={**UA, "Accept-Encoding": "gzip"})
    try:
        if proxy:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
            resp = opener.open(req, timeout=timeout)
        else:
            resp = urllib.request.urlopen(req, timeout=timeout)
        with resp as r:
            raw = r.read()
            if raw and str(r.headers.get("Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:  # 网络错误、超时、非 JSON
        return None, None


def rpc_balance(addr, proxy=None):
    """直接向 RPC 读 System.Account，返回可用余额（FLOP）。账户不存在返回 0；
    请求失败或返回的结构不是预期的 80 字节 AccountInfo 时返回 None（调用方退回 CLI）。"""
    pk = ss58_pubkey(addr)
    if pk is None:
        return None
    key = "0x" + _SYSTEM_ACCOUNT + hashlib.blake2b(pk, digest_size=16).hexdigest() + pk.hex()
    for attempt in range(2):
        code, r = _rpc_post({"jsonrpc": "2.0", "id": 1, "method": "state_getStorage", "params": [key]}, 30, proxy)
        if code == 200 and isinstance(r, dict) and "result" in r and not r.get("error"):
            if r["result"] is None:
                return Decimal(0)
            try:
                raw = bytes.fromhex(str(r["result"])[2:])
            except ValueError:
                return None
            if len(raw) != 80:  # nonce/consumers/providers/sufficients 各 4 字节 + free/reserved/frozen/flags 各 16 字节
                return None
            return Decimal(int.from_bytes(raw[16:32], "little")) / UNIT
        if attempt == 0:
            time.sleep(2)  # RPC 偶尔限流（429/503），稍等再试一次
    return None


def _rpc_trust_path():
    return BASE_DIR / "rpc-balance-trust.json"


def _rpc_balance_mode():
    """ok = 直接读 RPC 的结果和 CLI 核对一致过，可以单独用；bad = 核对不一致，只用 CLI；new = 还没核对 / 到了重新核对的时间。"""
    d = _safe_json(_rpc_trust_path(), None)
    t = parse_time(d.get("at")) if isinstance(d, dict) else None
    if t is None:
        return "new"
    age = (now() - t).total_seconds()
    if age < 0:
        return "new"
    if d.get("ok"):
        return "ok" if age < RPC_BALANCE_TRUST_S else "new"
    return "bad" if age < RPC_BALANCE_RECHECK_S else "new"


def _rpc_trust_set(ok):
    try:
        save_json(_rpc_trust_path(), {"ok": bool(ok), "at": iso(now())})
    except OSError:
        pass  # 写不进去只是下次再核对一次，不影响功能


def cli_balance(addr, proxy=None, tries=3):
    """用 CLI 查余额：准，但 CLI 每次连链都要先下载整条链的元数据，费流量。
    测试网 RPC 偶尔回 429（Too Many Requests）导致一次读取失败：隔几秒再试，最多 tries 次（超时不重试）"""
    for i in range(tries):
        r = run_flop(["balance", addr, "--json"], timeout=150, proxy=proxy)
        if r["rc"] == 0 and isinstance(r["out"], dict) and "free" in r["out"]:
            return Decimal(str(r["out"]["free"])) / UNIT
        if r.get("timeout") or i == tries - 1:
            break
        time.sleep(3 * (i + 1) + random.random() * 2)
    return None


def get_balance(addr, proxy=None, tries=3):
    """可用余额（FLOP），读不到返回 None。
    省流量：已核对一致（mode=ok）时直接读 RPC（几百字节），RPC 失败才退回 CLI；
    还没核对（new）时两边都查、一致就记为 ok；核对不一致（bad）时只用 CLI。"""
    mode = _rpc_balance_mode()
    if mode == "ok":
        v = rpc_balance(addr, proxy)
        if v is not None:
            return v
        return cli_balance(addr, proxy, tries)
    if mode == "bad":
        return cli_balance(addr, proxy, tries)
    v = rpc_balance(addr, proxy)
    c = cli_balance(addr, proxy, tries)
    if c is None:
        return None
    if v is not None and c > 0:  # 余额为 0 时两边都是 0，核对不出什么，等有余额的钱包来核对
        if v != c:
            v = rpc_balance(addr, proxy)  # 两次读取之间余额可能刚好变了，再读一次确认
        _rpc_trust_set(v == c)
    return c


def known_channel_ids(extra=()):
    """本钱包开过的通道 ID（推理记录里都有），加上调用方额外给的。"""
    ids, seen = [], set()
    for i in [s.get("channel") for s in _safe_json(SETTLEMENTS, []) if isinstance(s, dict)] + list(extra):
        if i and str(i).lower() not in seen:
            seen.add(str(i).lower())
            ids.append(str(i))
    return ids


def list_channels(addr, include_closed, extra_ids=()):
    """本钱包的通道。依次尝试：区块浏览器（秒级）→ 到链上直接查推理记录里的通道（几秒）→ CLI 全链扫描（要好几分钟，最后手段）。"""
    rows = explorer_agent_channels(addr)
    if rows is not None:
        rows = rows + _chain_unlisted(rows, extra_ids)
    if rows is None:
        # 浏览器读不到：推理记录里已经确认结束的通道（settled / timedout / closed…）不会再变，不用到链上查。
        # 以前每次都把所有老通道交给 Node 脚本核对（光下载链元数据就约 250 KB），现在只核对状态还不确定的。
        local, unsure = _local_channel_states(extra_ids)
        res = chain_channels(unsure, False) if unsure else {}
        if res is not None and "_fatal" not in res:
            rows = local + [{"channel_id": r.get("id"), "state": str(r.get("state") or "").lower(),
                             "escrow": r.get("escrow"), "_src": "chain"} for r in res.values()]
            _remember_closed(res)
    if rows is not None:
        return rows if include_closed else [c for c in rows if not is_terminal(ch_state(c))]
    args = ["channel", "list", "--agent", addr, "--json"] + (["--include-closed"] if include_closed else [])
    r = run_flop(args, timeout=300)
    if r["rc"] == 0 and isinstance(r["out"], dict):
        chs = r["out"].get("channels", [])
        # CLI 只认 settled/expired/fraud，但链上结束的通道状态叫 Closed，必须自己再滤一遍
        return chs if include_closed else [c for c in chs if not is_terminal(ch_state(c))]
    return None


def _local_channel_states(extra=()):
    """本地已知的通道分两类：(已经确认结束的记录, 状态还不确定的通道 ID)。
    结束 = closed-channels.json 里有，或推理记录里的状态已是终态（settled / timedout / expired / closed…，终态不会再变）。
    extra（比如刚开的通道）一律算不确定。"""
    done = set(_safe_json(CLOSED_CH, []))
    st = {}
    for x in _safe_json(SETTLEMENTS, []):
        if isinstance(x, dict) and x.get("channel"):
            st[str(x["channel"]).lower()] = (str(x["channel"]), str(x.get("channel_state") or "").lower())
    extra_l = set()
    for i in extra:
        if i:
            extra_l.add(str(i).lower())
            st.setdefault(str(i).lower(), (str(i), ""))
    local, unsure = [], []
    for k, (cid, cs) in st.items():
        if k in extra_l:
            unsure.append(cid)
        elif cs and is_terminal(cs):
            local.append({"channel_id": cid, "state": cs, "_src": "local"})
        elif k in done:
            local.append({"channel_id": cid, "state": "closed", "_src": "local"})
        else:
            unsure.append(cid)
    return local, unsure


def _remember_closed(res):
    """链上已经 Closed / 不存在的通道记进 closed-channels.json，以后不再查。"""
    if not res:
        return
    done = set(_safe_json(CLOSED_CH, []))
    n = len(done)
    for r in res.values():
        if str(r.get("state") or "") in ("Closed", "missing"):
            done.add(str(r.get("id", "")).lower())
    if len(done) != n:
        save_json(CLOSED_CH, sorted(done))


def _chain_unlisted(rows, extra_ids=()):
    """浏览器不收录强开（forceOpen）的通道：推理记录里有、浏览器没列出、也还没确认结束的通道，到链上直接核对。
    链上已经 Closed / 不存在的记进 closed-channels.json，以后不再查；推理记录里已是终态的也不再查（省流量）。"""
    listed = {str(r.get("channel_id", "")).lower() for r in rows}
    done = set(_safe_json(CLOSED_CH, []))
    _, unsure = _local_channel_states(extra_ids)
    unsure = {i.lower() for i in unsure}
    ids = [i for i in known_channel_ids(extra_ids) if i.lower() not in listed and i.lower() not in done
           and i.lower() in unsure]
    if not ids:
        return []
    res = chain_channels(ids, False)
    if not res or "_fatal" in res:
        return []
    out = []
    for r in res.values():
        st = str(r.get("state") or "")
        if st in ("Closed", "missing"):
            done.add(str(r.get("id", "")).lower())
            continue
        out.append({"channel_id": r.get("id"), "state": st.lower(), "escrow": r.get("escrow"), "_src": "chain"})
    save_json(CLOSED_CH, sorted(done))
    return out


def ch_state(c):
    s = c.get("state")
    if isinstance(s, str):
        return s.lower()
    if isinstance(s, dict) and s:
        return next(iter(s)).lower()
    return "unknown"


def is_terminal(state):
    return any(t in (state or "").lower() for t in TERMINAL_WORDS)


# ---------------------------------------------------------------- 报告

class Report:
    def __init__(self):
        self.t = now()
        self.lines = []
        self.claimed = []       # 本轮领到的赠款
        self.sessions = []      # 本轮的推理记录

    def add(self, s):
        self.lines.append(s)

    def finish(self, balance, vouchers=None):
        spent = sum((to_dec(s.get("net_spent")) or Decimal(0)) for s in self.sessions)
        refunded = [s for s in self.sessions if s.get("refunded_est")]
        summary = [
            "",
            "—— 本轮小结 ——",
            "领水：" + ("、".join(f"{fmt_amount(c.get('amount'))} FLOP" for c in self.claimed) or "无"),
            f"推理净支出（托管+手续费，按余额差计）：{fmt(spent)} FLOP",
            "退回（通道 expired 时按全额托管推定）：" + ("、".join(f"{s['refunded_est']} FLOP（通道 {s['channel']}）" for s in refunded) or "无"),
            f"当前余额：{fmt(balance)} FLOP",
            "Agent 凭证累计：" + (f"{fmt(vouchers)}（按 finalized 区块统计，结算后几分钟才更新）"
                                if vouchers is not None else "浏览器读取失败"),
        ]
        text = "\n".join([f"===== FLOP 测试网 Agent 报告 {cst(self.t)}（北京时间）====="] + self.lines + summary)
        print(text)
        try:  # cron 每分钟跑，日志涨得快：超过上限就轮换，只留上一份
            if LOG.stat().st_size > LOG_MAX_BYTES:
                os.replace(LOG, LOG.with_name(LOG.name + ".1"))
        except OSError:
            pass
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(text + "\n\n")


# ---------------------------------------------------------------- 预检

def _doc_text(text):
    """只取正文文字再算哈希：<style>/<script>（例如 Cloudflare 每次随机排序的字体 CSS）不算文档变化。"""
    text = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1\s*>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def check_docs(state, rep):
    if WORKDIR != BASE_DIR:
        return _check_docs_shared(rep)
    last = parse_time(state.get("doc_checked_at"))
    if last and now() - last < timedelta(hours=DOC_CHECK_HOURS):
        return
    state["doc_checked_at"] = iso(now())
    state.pop("doc_hashes", None)  # 旧版按整页 HTML 算的哈希会误报，作废
    hashes = state.setdefault("doc_text_hashes", {})
    for url in DOCS:
        text = http_text(url)
        if text is None:
            rep.add(f"⚠ 官方文档读取失败：{url}")
            continue
        h = hashlib.sha256(_doc_text(text).encode()).hexdigest()
        if hashes.get(url) and hashes[url] != h:
            rep.add(f"⚠ 官方文档有变化：{url}。请人工阅读，规则冲突时以官方为准，必要时先停掉定时任务")
        hashes[url] = h


def _check_docs_shared(rep):
    """多钱包时：全队每 DOC_CHECK_HOURS 小时只由一个钱包抓一次官方文档（原来每个钱包各抓一次，每次约 60 KB）。
    有变化写进本轮报告和 BASE_DIR/doc-check.json 的 last_change。"""
    p = BASE_DIR / DOC_CHECK_SHARED
    d = _safe_json(p, {})
    d = d if isinstance(d, dict) else {}
    last = parse_time(d.get("checked_at"))
    if last and timedelta(0) <= now() - last < timedelta(hours=DOC_CHECK_HOURS):
        return
    try:
        f = open(BASE_DIR / ".doc-check.lock", "a")
    except OSError:
        return
    with f:
        if not _flock_nb(f):   # fcntl 之外用 msvcrt.locking
            return          # 别的钱包正在查
        d = _safe_json(p, {})
        d = d if isinstance(d, dict) else {}
        last = parse_time(d.get("checked_at"))
        if last and timedelta(0) <= now() - last < timedelta(hours=DOC_CHECK_HOURS):
            return
        hashes = d.get("hashes") if isinstance(d.get("hashes"), dict) else {}
        changed = []
        for url in DOCS:
            text = http_text(url)
            if text is None:
                rep.add(f"⚠ 官方文档读取失败：{url}")
                continue
            h = hashlib.sha256(_doc_text(text).encode()).hexdigest()
            if hashes.get(url) and hashes[url] != h:
                changed.append(url)
                rep.add(f"⚠ 官方文档有变化：{url}。请人工阅读，规则冲突时以官方为准，必要时先停掉定时任务")
            hashes[url] = h
        d.update(checked_at=iso(now()), hashes=hashes)
        if changed:
            d["last_change"] = {"at": iso(now()), "urls": changed, "by": wallet_name(WORKDIR)}
        try:
            save_json(p, d)
        except OSError:
            pass


def prechecks(rep, faucet=True, base=None):
    """预检。faucet=False：只查 RPC，不联系水龙头（本轮不会领水）；base 是之前只查了 RPC 的结果时，这次只补查水龙头。"""
    if isinstance(base, dict) and base.get("rpc_ok"):
        return _faucet_prechecks(base, rep)
    res = {"rpc_ok": False, "faucet_ok": False, "faucet_reason": "", "rollover": True}
    q = {"jsonrpc": "2.0", "id": 1, "method": "chain_getBlockHash", "params": [0]}
    code, rg = http_json_retry(HTTP_RPC, 60, q)
    rpc_gen = rg.get("result") if isinstance(rg, dict) else None
    if rpc_gen is None and code is None and PROXY_NST:
        # nst 住宅出口可能掉线了（会话卡在一个不通的出口上，不换会话会一直不通）。先用同一个会话查一下出口：
        # 出口也不通才换会话；出口是通的说明是 RPC 自己的问题，不白换 IP
        ip, err = exit_ip(PROXY_URL)
        if ip is not None:
            pass
        elif nst_auth_refused(err):
            rep.add(f"⚠ nstproxy 网关拒绝了这个钱包的请求（{err}）：多半是 nstproxy.txt 里的密码不对、通道停用或流量用完，"
                    f"换会话没用，请检查后台")
        else:
            old = PROXY_SHOW
            new = nst_rotate(f"连不上 RPC，出口也不通（{err}）")
            if new:
                rep.add(f"⚠ nst 会话 {old} 不通（{err}），已换成新会话 {new}（新的出口 IP），重试 RPC")
                code, rg = http_json_retry(HTTP_RPC, 60, q)
                rpc_gen = rg.get("result") if isinstance(rg, dict) else None
    if rpc_gen is None:
        if code == 429 or (code or 0) >= 500:
            rep.add(f"✗ 测试网 RPC 暂时不可用（HTTP {code}{'，限流' if code == 429 else ''}），重试 3 次仍失败，本轮停止，下一轮再试")
        else:  # 根本没连上：多半是网络或代理的问题，不是链不对
            why = rg if isinstance(rg, str) else f"HTTP {code}"
            rep.add(f"✗ 连不上测试网 RPC（{why}）。请检查网络和这个钱包的代理（{PROXY_SHOW or '未设置'}）能否正常使用，本轮停止")
        return res
    if str(rpc_gen).lower() != GENESIS:
        rep.add(f"✗ RPC 创世哈希不符：{rpc_gen}。可能不是测试网，本轮停止")
        return res
    res["rpc_ok"] = True
    if not faucet:
        res["faucet_reason"] = "本轮不领水，没查水龙头"
        return res
    return _faucet_prechecks(res, rep)


def save_faucet_rules(lim):
    """把 /limits 里的续领门槛记进全队共用的 faucet-rules.json（下一个启动的进程就按它算）。"""
    v = to_dec(find_key(lim, "minimumRefillSpendFlop")) if isinstance(lim, dict) else None
    if v is None or not (Decimal("0.05") <= v <= Decimal("10")):
        return
    try:
        save_json(BASE_DIR / FAUCET_RULES_NAME, {"minimumRefillSpendFlop": str(v), "at": iso(now())})
    except OSError:
        pass


def refresh_faucet_rules():
    """faucet-rules.json 超过 FAUCET_RULES_S 没更新时，由抢到锁的一个钱包读一次 /limits（约 3 KB）。"""
    p = BASE_DIR / FAUCET_RULES_NAME
    try:
        if time.time() - p.stat().st_mtime < FAUCET_RULES_S:
            return
    except OSError:
        pass
    try:
        f = open(BASE_DIR / ".faucet-rules.lock", "a")
    except OSError:
        return
    with f:
        if not _flock_nb(f):   # fcntl 之外用 msvcrt.locking
            return
        try:
            if time.time() - p.stat().st_mtime < FAUCET_RULES_S:
                return
        except OSError:
            pass
        code, lim = http_json(FAUCET + "/limits", 30)
        if code == 200:
            save_faucet_rules(lim)


def _faucet_prechecks(res, rep):
    """查水龙头 /chain 和 /limits——只有本轮可能领水时才查。"""
    res["faucet_checked"] = True
    px = res.get("faucet_px")
    c1, ch = http_json_retry(FAUCET + "/chain", 30, proxy=px)
    if c1 == 429 and not px and not PROXY_NST and claim_nst():
        px = res["faucet_px"] = claim_nst()["url"]
        rep.add(f"预检：水龙头对固定 IP 回了 429（按 IP 限流），读水龙头和领水改走 nstproxy（{claim_nst()['show']}）")
        c1, ch = http_json_retry(FAUCET + "/chain", 30, proxy=px)
    net = find_key(ch, "network")
    fgen = find_key(ch, "genesisHash") or find_key(ch, "genesis_hash") or find_key(ch, "genesis")
    if net != "testnet" or str(fgen).lower() != GENESIS:
        res["faucet_reason"] = f"水龙头 /chain 不符：network={net} genesis={fgen}"
        rep.add("✗ " + res["faucet_reason"])
        return res

    code, lim = http_json_retry(FAUCET + "/limits", 30, proxy=px)  # 超时 ≥ 20 秒
    if code == 429 and not px and not PROXY_NST and claim_nst():
        px = res["faucet_px"] = claim_nst()["url"]
        rep.add(f"预检：水龙头 /limits 对固定 IP 回了 429（按 IP 限流），读水龙头和领水改走 nstproxy（{claim_nst()['show']}）")
        code, lim = http_json_retry(FAUCET + "/limits", 30, proxy=px)
    if not isinstance(lim, dict):
        res["faucet_reason"] = f"/limits 读取失败（{code} {lim}）"
        rep.add("✗ " + res["faucet_reason"])
        return res
    fz = lim.get("faucet", lim)
    status = fz.get("status") if isinstance(fz, dict) else find_key(lim, "status")
    claim_path = find_key(fz, "claimPath")
    rollover = find_key(lim, "rolloverRequiresSpend")
    res["rollover"] = True if rollover is None else bool(rollover)  # 读不到就按需要先花后领处理
    save_faucet_rules(lim)
    rep.add(f"预检：RPC 与水龙头均为测试网；faucet.status={status}，claimPath={claim_path}，"
            f"rolloverRequiresSpend={rollover}")
    if status != "open":
        nf = find_key(lim, "nextFreeAt") or find_key(lim, "next_free_at")
        res["faucet_reason"] = f"水龙头状态 {status}" + (f"，额度释放时间 {nf}" if nf else "")
    elif claim_path != CLAIM_PATH:
        res["faucet_reason"] = f"claimPath 不是 {CLAIM_PATH}"
    else:
        res["faucet_ok"] = True
    return res


# ---------------------------------------------------------------- 领水

def spend_paid(s):
    """一笔推理算给水龙头的花费：矿工实得（浏览器读到的 minerPaid）；读不到就按托管 × 85% 估。没结算的算 0。"""
    if not isinstance(s, dict) or not s.get("counts_as_spend"):
        return Decimal(0)
    mp = to_dec(s.get("minerPaid"))
    if mp is None:
        esc = to_dec(s.get("escrow"))
        mp = esc * MINER_SHARE if esc is not None else Decimal(0)
    return max(mp, Decimal(0))


def opened_before(s, t):
    """这笔推理是不是在 t（上次领水）之前就开始了。12-23 用全网 24 万笔续领核对过：官方只算上次领水之后才开的通道，
    领水前就开着、领水后才结算的不算，续领金额也不按它算。记录里没有开始时间的照旧算。"""
    a = parse_time(s.get("started"))
    return bool(a and t and a <= t)


def qualifying_spend(settlements, since, opened=None):
    """since 之后结算、并且在 opened（默认 = since）之后才开的合格花费（矿工实得）合计，返回 (已确认的, 刚结算还没满 SPEND_CONFIRM_S 的)。"""
    t_ok = now() - timedelta(seconds=SPEND_CONFIRM_S)
    done, fresh = Decimal(0), Decimal(0)
    for s in settlements:
        t = parse_time(s.get("time")) if isinstance(s, dict) else None
        if not t or (since and t <= since) or opened_before(s, opened or since):
            continue
        p = spend_paid(s)
        if p <= 0:
            continue
        if t > t_ok:
            fresh += p
        else:
            done += p
    return done, fresh


def has_spend_since(settlements, since):
    """since 之后的已确认合格花费是否达到续领要求（矿工实得累计 ≥ REFILL_MIN_SPEND）。"""
    return qualifying_spend(settlements, since)[0] >= REFILL_MIN_SPEND


def spend_gap(claims, settlements):
    """离续领还差多少合格花费（矿工实得，FLOP）。没领过水、或者已经够了返回 0。刚结算还没确认的也算进去。
    规则：上次领水后累计 ≥ 0.5；如果水龙头已经拒绝过、并且判定它不累计（claims["refill_needs_fresh_spend"]），
    就只算被拒之后的新花费。"""
    last = claims.get("last_success") if isinstance(claims, dict) else None
    lt = parse_time(last.get("time")) if isinstance(last, dict) else None
    if not lt:
        return Decimal(0)
    since = lt
    sm = parse_time(claims.get("spend_missing_at"))
    if claims.get("refill_needs_fresh_spend") and sm and sm > lt:
        since = sm
    done, fresh = qualifying_spend(settlements, since, lt)
    gap = REFILL_MIN_SPEND - done - fresh
    if gap <= 0 and sm and sm > lt:
        nd, nf = qualifying_spend(settlements, sm, lt)
        if nd + nf <= 0:   # 被拒之后还没有任何新花费：至少要补一笔（金额按上面的累计口径）
            gap = max(REFILL_MIN_SPEND - done - fresh, Decimal("0.01"))
    return max(gap, Decimal(0))


def refill_ready(claims, settlements):
    """能不能去续领。返回 (True, "") 或 (False, 原因)。只看本地记录，不联网。"""
    last = claims.get("last_success") if isinstance(claims, dict) else None
    lt = parse_time(last.get("time")) if isinstance(last, dict) else None
    if not lt:
        return True, ""
    gap = spend_gap(claims, settlements)
    if gap > 0:
        hint = "（之前那笔托管太小：矿工实得只有托管的 85%）" if gap < REFILL_MIN_SPEND else ""
        return False, (f"先花后领——上次领水后合格花费（矿工实得）还差 {fmt(gap)} FLOP 才到 {fmt(REFILL_MIN_SPEND)}"
                       f"{hint}，暂不签名、不发新 nonce")
    since = lt
    sm = parse_time(claims.get("spend_missing_at"))
    if claims.get("refill_needs_fresh_spend") and sm and sm > lt:
        since = sm
    done, fresh = qualifying_spend(settlements, since, lt)
    if done < REFILL_MIN_SPEND:
        return False, f"最近一笔花费刚结算，等 {SPEND_CONFIRM_S // 60} 分钟确认（finalized）后再领"
    if sm and sm > lt:
        nd, _ = qualifying_spend(settlements, sm, lt)
        if nd <= 0:
            return False, "被水龙头以缺少花费拒绝后的新花费刚结算，等确认后再领"
    return True, ""


def next_nonce(claims):
    """新的领水 nonce：当前毫秒时间戳，并且严格大于这个钱包用过的所有 nonce。
    水龙头忙（faucet_busy）时要求换更大的 nonce 再领；系统时间往回调、或同一毫秒里发两次，都不能重复。"""
    used = [claims.get("last_nonce")] + [h.get("nonce") for h in claims.get("history", []) if isinstance(h, dict)]
    biggest = max((int(n) for n in used if str(n or "").isdigit()), default=0)
    n = max(int(time.time() * 1000), biggest + 1)
    claims["last_nonce"] = str(n)
    return str(n)


# 12-22（opt3）：水龙头九成时间回“容量已满”，但会一阵一阵地放（实测好的时候每小时成功率 5–8%，差的时候接近 0）。
# 全队共用 faucet-weather.json 记最近的成功时间：FAUCET_WINDOW_S 秒内成功过 FAUCET_WINDOW_MIN_OK 次以上 = “开闸”。
#   开闸：被“水龙头忙”挡着的钱包不再等，一轮里照旧最多试 FAUCET_BUSY_TRIES 次；
#   没开闸：一轮只试 1 次（不占着并发等）；从没领到过的新地址成功率只有续领的十分之一（Windows 0.26% 比 2.2%），隔 NEW_CLAIM_RETRY_S 再试。
FAUCET_WINDOW_S = int(os.environ.get("FLOP_FAUCET_WINDOW_S", "600"))
FAUCET_WINDOW_MIN_OK = int(os.environ.get("FLOP_FAUCET_WINDOW_MIN_OK", "2"))
NEW_CLAIM_RETRY_S = int(os.environ.get("FLOP_NEW_CLAIM_RETRY_S", "2700"))
RANGE_BACKOFF_MAX_H = int(os.environ.get("FLOP_RANGE_BACKOFF_MAX_H", "1"))    # 同一网段连续被“额度用完”拒：最多隔几小时再试。1 = 不拉长，照水龙头说的 1 小时（拉长会连带减少其它线路的首领，12-22 当天撤回）
_FAUCET_WIN = [0.0, False]


def _weather_path():
    return BASE_DIR / "faucet-weather.json"


def faucet_note_ok():
    """全队共用：记一次领水成功的时间（只有成功才写，写得少，不会互相覆盖）。"""
    d = read_cache_json(_weather_path(), {})
    t = time.time()
    oks = [x for x in (d.get("ok") or []) if isinstance(x, (int, float)) and 0 <= t - x < 3600][-60:] if isinstance(d, dict) else []
    oks.append(int(t))
    try:
        write_cache_json(_weather_path(), {"ok": oks})
    except OSError:
        pass
    _FAUCET_WIN[0] = 0.0


def faucet_window_open():
    """水龙头是不是在“开闸”：全队最近 FAUCET_WINDOW_S 秒内领到过 FAUCET_WINDOW_MIN_OK 次以上。结果在本进程里缓存 20 秒。"""
    t = time.time()
    if t - _FAUCET_WIN[0] < 20:
        return _FAUCET_WIN[1]
    d = read_cache_json(_weather_path(), {})
    n = sum(1 for x in (d.get("ok") or []) if isinstance(x, (int, float)) and -5 <= t - x < FAUCET_WINDOW_S) if isinstance(d, dict) else 0
    _FAUCET_WIN[0], _FAUCET_WIN[1] = t, n >= FAUCET_WINDOW_MIN_OK
    return _FAUCET_WIN[1]


def claim_cap():
    """官方每个钱包 24 小时最多能领多少（12-30 从 100 提到 10,000）。轻量领水程序从 /limits 读到就写进 claim-rules.json；没有文件按 100。"""
    d = read_cache_json(BASE_DIR / "claim-rules.json", {})
    v = d.get("cap") if isinstance(d, dict) else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 10 else 100.0


def cap_lifted(claims):
    """以前因为“24 小时领满了”在等的钱包：官方把上限提高以后就不用等了。"""
    if claims.get("next_claim_reason") != "agent_daily_cap":
        return False
    d = read_cache_json(BASE_DIR / "claim-rules.json", {})
    s, nb = (d.get("since") if isinstance(d, dict) else None), parse_time(claims.get("next_claim_after"))
    return bool(isinstance(s, (int, float)) and s > 0 and nb and nb.timestamp() <= s + 86400)


def _window_retry(claims, t):
    """被“水龙头忙”挡着在等的钱包：开闸了就不等了（离上次请求满 30 秒）。"""
    if cap_lifted(claims):
        return True
    if claims.get("next_claim_reason") != "faucet_busy" or not faucet_window_open():
        return False
    h = (claims.get("history") or [{}])[-1]
    lt = parse_time(h.get("time")) if isinstance(h, dict) else None
    return not lt or t >= lt + timedelta(seconds=30)


def is_renewal(claims):
    """领到过水的钱包（续领）。水龙头的 /24 网段每日额度只算第一次领水：实测过了排队那关的续领
    成功 2784 次、被网段额度拒 4 次；第一次领水成功 603 次、被拒 1448 次。"""
    return isinstance(claims, dict) and isinstance(claims.get("last_success"), dict)


LIGHT_CLAIM_S = 180          # light-claim.json 超过这么久没更新 = 轻量领水程序没在跑


def light_active():
    """这个钱包现在归轻量领水程序（flop_claimer.py）管：主脚本不再给它领水，免得两边各发一个 nonce。"""
    d = read_cache_json(BASE_DIR / "light-claim.json", {})
    try:
        return isinstance(d, dict) and 0 <= time.time() - float(d.get("at") or 0) < LIGHT_CLAIM_S and wallet_name(WORKDIR) in (d.get("wallets") or ())
    except (TypeError, ValueError):
        return False


# 12-23：官方查“上次领水”只往回看 21,600 个区块（约 10 小时）：上次领水比这更早的钱包，续领一律回“索引器不可用”。
# flop_claimer.py 把还在窗口里的钱包写进 refill-window.json；这里只用来排推理的先后。文件没有、过期、或限制已经解除 = 和以前一样。
REFILL_WINDOW_S = 900
URGENT = [False]             # 本轮：窗口里、还欠续领那一笔花费 → 推理名额最优先，而且只做普通小单


def refill_window(claims=None):
    """True = 这个钱包还在续领窗口里；False = 已经过线（花了也领不到）；None = 没有限制或不知道。"""
    d = read_cache_json(BASE_DIR / "refill-window.json", {})
    try:
        if not isinstance(d, dict) or not d.get("limit") or not 0 <= time.time() - float(d.get("at") or 0) < REFILL_WINDOW_S:
            return None
    except (TypeError, ValueError):
        return None
    e = (d.get("in") or {}).get(wallet_name(WORKDIR))
    if e:
        return True if not isinstance(e, dict) or e.get("need") is not False else 1      # 1 = 在窗口里，但按链上的到账时间算已经花够了
    ls = (claims or {}).get("last_success") or {}                # 主脚本自己刚领到、那边还没更新
    t = parse_time(ls.get("time"))
    return bool(t and not ls.get("reconcile") and timedelta(0) <= now() - t < timedelta(hours=3))


def light_merge(claims):
    """把轻量领水程序给这个钱包办的结果合并进 last-claim.json（只在拿着钱包锁的时候调用）。返回说明文字列表。"""
    name, notes = wallet_name(WORKDIR), []
    for f in sorted((BASE_DIR / "light-claims").glob(f"{name}.*.json")) if (BASE_DIR / "light-claims").is_dir() else []:
        d = _safe_json(f, {})
        rec = d.get("rec") if isinstance(d, dict) else None
        if not isinstance(rec, dict) or not rec.get("nonce") or f.name != f"{name}.{rec['nonce']}.json":
            continue
        if not d.get("final") and light_active():
            continue                                             # 还在排队等结果，归轻量程序
        nonce, pend = str(rec["nonce"]), claims.get("pending") if isinstance(claims.get("pending"), dict) else {}
        same = str(pend.get("nonce") or nonce) == nonce
        if rec.get("result") == "success":
            _ls = claims.get("last_success") or {}
            if _ls.get("nonce") == nonce and rec.get("fix_time"):
                claims["last_success"] = {**_ls, "time": rec["time"]}      # 只是把“什么时候领到的”改成链上的时间
            elif _ls.get("nonce") != nonce:
                claims["last_success"] = dict(rec)
                record_ip_grant(faucet_ip(), name)
                faucet_note_ok()
            claims.pop("spend_missing_at", None)
            claims.pop("refill_needs_fresh_spend", None)
            claims["next_claim_after"] = claims["next_claim_reason"] = None
            claims["pending"] = None if rec.get("finalized") else {"nonce": nonce, "created_at": rec.get("time"), "maybe_paid": True,
                                                                   "not_before": iso(later(now(), PENDING_RECHECK_S))}
            notes.append(f"轻量领水程序领到 {fmt_amount(rec.get('amount'))} FLOP（{rec.get('time')}）")
        elif rec.get("result") == "unknown":
            if same:
                claims["pending"] = {"nonce": nonce, "created_at": pend.get("created_at") or rec.get("time"), "maybe_paid": True, "not_before": iso(now())}
            notes.append(f"轻量领水程序的 nonce {nonce} 还没有结果，接着复查")
        else:
            if same:
                claims["pending"] = None
            if rec.get("reason") == "agent_spend_missing":
                claims["spend_missing_at"] = rec.get("time")
            elif str(rec.get("reason") or "").startswith("ip_") and parse_time(rec.get("until")):
                # 固定 IP / 网段的名额用完：记在 IP 上，主脚本接着按自己的办法领（和它自己被限流时一样）
                if rec["reason"] == "ip_range_daily_budget":
                    set_range_block(faucet_range(), parse_time(rec["until"]))
                else:
                    set_ip_cooldown(faucet_ip(), parse_time(rec["until"]))
            elif rec.get("until"):
                claims["next_claim_after"], claims["next_claim_reason"] = rec["until"], rec.get("reason") or "limited"
            notes.append(f"轻量领水程序被拒：{rec.get('reason') or rec.get('message')}")
        claims["last_nonce"] = str(max(_int_or(claims.get("last_nonce")), _int_or(nonce)))
        claims["history"] = ((claims.get("history") or []) + [rec])[-200:]
        save_json(CLAIMS, claims)
        try:
            f.unlink()
        except OSError:
            pass
    return notes


def chain_grant(name):
    """链上扫到的“这个钱包上次领到水”的时间；没有 = None。
    grant-chain.json 是可选文件，要自己扫链生成，格式 {"w": {"w001": {"b": 区块号, "t": "2026-12-24T12:00:00+08:00"}}}；没有这个文件就跳过。"""
    w = read_cache_json(BASE_DIR / "grant-chain.json", {})
    g = w.get("w") if isinstance(w, dict) else None
    g = g.get(name) if isinstance(g, dict) else None
    t = parse_time(g.get("t")) if isinstance(g, dict) else None
    return t if t and t < now() else None


def chain_merge(claims):
    """12-24：第一次的 5 FLOP 链上已经到账、本地却没有成功记录（请求断在半路，之后又被同 IP 的主力挤停，没人再去查）：按链上的时间补一条。
    只补“从来没有成功记录”的；有记录的一律不动。返回说明文字列表。"""
    if isinstance(claims.get("last_success"), dict):
        return []
    name = wallet_name(WORKDIR)
    t = chain_grant(name)
    if not t:
        return []
    pend = claims.get("pending") if isinstance(claims.get("pending"), dict) else {}
    old = 0 < _int_or(pend.get("nonce")) / 1000 < t.timestamp() + 5      # 到账之前发的那个 nonce，就是它领到的
    rec = {"time": iso(t), "nonce": str(pend["nonce"]) if old else str(int(t.timestamp() * 1000)), "reconcile": False, "via": "chain",
           "result": "success", "amount": 5, "transfer": "finalized", "finalized": True}
    claims["last_success"] = dict(rec)
    if old:
        claims["pending"] = None
    claims["next_claim_after"] = claims["next_claim_reason"] = None
    claims["history"] = ((claims.get("history") or []) + [rec])[-200:]
    save_json(CLAIMS, claims)
    if faucet_ip():
        r = _ip_rec(faucet_ip())
        r["grants"].append({"time": iso(t), "by": name})
        _ip_save(faucet_ip(), r)
    return [f"链上查到第一次领水已经领到 5 FLOP（{iso(t)}），补上记录"]


def claim_due(claims, settlements, state=None):
    """不联网判断：这一轮会不会联系水龙头（发新请求或复查 nonce）。返回 (True, "") 或 (False, 原因)。
    规则和 claim_flow 一样：待复查的 nonce 到期才复查；冷却、等待时间没过不领；领过水的钱包要先花够 0.5
    （已经领了第一次水、还没推理的钱包不会去试第二次）；同网段额度用完不领。"""
    t = now()
    if light_active():
        return False, "轻量领水程序正在替它排队，这里不重复领"
    pend = claims.get("pending")
    if isinstance(pend, dict) and pend:
        nb = parse_time(pend.get("not_before"))
        if nb and t < nb:
            return False, f"nonce {pend.get('nonce')} 结果待定，{cst(nb)} 后再用同一 nonce 复查"
        return True, ""
    nb = parse_time(claims.get("next_claim_after"))
    if nb and t < nb and not _window_retry(claims, t):
        return False, f"{cst(nb)} 之后再试（{claims.get('next_claim_reason', '')}）"
    last = claims.get("last_success") if isinstance(claims.get("last_success"), dict) else None
    lt = parse_time(last.get("time")) if last else None
    if lt and t < lt + timedelta(seconds=CLAIM_COOLDOWN_S + 120):
        return False, f"冷却中，上次成功 {cst(lt)}，{cst(lt + timedelta(seconds=CLAIM_COOLDOWN_S + 120))} 后可续领"
    if lt and (state or {}).get("faucet_rollover", True):
        ok, why = refill_ready(claims, settlements)
        if not ok:
            return False, why
    rng = faucet_range()
    rb = None if is_renewal(claims) else range_until(rng)      # 12-22：网段额度只挡第一次领水，续领照常
    ib, why = ip_claim_block(faucet_ip(), wallet_name(WORKDIR))
    if ((rb and t < rb and not _RANGE_LEARNED[0]) or (ib and t < ib)) and claim_nst():
        return True, ""                       # 固定 IP 被挡着：这次领水改走 nstproxy（查出来的网段除外：整段先停）
    if rb and t < rb:
        return False, f"同网段 {rng}.x 的水龙头当日额度刚用完，{cst(rb)} 后再试"
    if ib and t < ib:
        return False, f"{cst(ib)} 前先不领：{why}"
    return True, ""


def claim_flow(pre, claims, settlements, rep):
    """返回值：done / skipped / need_spend / retry。每次调用最多向水龙头发一次请求；
    retry 时要不要在本轮里等着重试，由 claim_until_ok 按水龙头给的等待时间决定。"""
    t = now()
    if light_active():
        rep.add("领水：轻量领水程序正在替它排队，这里不重复领")
        return "skipped"
    pending = claims.get("pending")
    if pending:
        nb = parse_time(pending.get("not_before"))
        if nb and t < nb:
            rep.add(f"领水：nonce {pending['nonce']} 结果待定，{cst(nb)} 后再用同一 nonce 复查")
            return "skipped"
        via_nst = (not PROXY_NST and claim_nst() is not None
                   and bool(pending.get("via_nst") or pre.get("faucet_px") or _last_ip_limited(claims, pending["nonce"])))
        rep.add(f"领水：用同一 nonce {pending['nonce']} 复查上次请求（不会重复付款）"
                + (f"，走 nstproxy（{claim_nst()['show']}）" if via_nst else ""))
        return send_claim(pending["nonce"], claims, rep, True, settlements, via_nst)

    if not pre.get("faucet_ok"):
        rep.add(f"领水：跳过（{pre.get('faucet_reason') or '预检未通过'}），留到下个时段")
        return "skipped"
    nb = parse_time(claims.get("next_claim_after"))
    if nb and t < nb and not _window_retry(claims, t):
        rep.add(f"领水：跳过，{cst(nb)} 之后再试（{claims.get('next_claim_reason', '')}）")
        return "skipped"

    last = claims.get("last_success")
    if last:
        lt = parse_time(last.get("time"))
        if lt and t < lt + timedelta(seconds=CLAIM_COOLDOWN_S + 120):
            rep.add(f"领水：冷却中，上次成功 {cst(lt)}，{cst(lt + timedelta(seconds=CLAIM_COOLDOWN_S + 120))} 后可续领")
            return "skipped"
    if last and pre.get("rollover", True):
        ok, why = refill_ready(claims, settlements)
        if not ok:
            rep.add("领水：" + why)
            return "need_spend"

    rng = faucet_range()
    rb = None if is_renewal(claims) else range_until(rng)      # 12-22：网段额度只挡第一次领水，续领照常
    ib, why = ip_claim_block(faucet_ip(), wallet_name(WORKDIR))
    nst = claim_nst() if not PROXY_NST else None
    blocked = None
    if rb and t < rb:
        if not nst or _RANGE_LEARNED[0]:      # 12-21：查出来的网段（域名代理）额度用完：整段先停，不改走 nstproxy
            rep.add(f"领水：同网段 {rng}.x 的水龙头当日额度刚用完（每个 /24 每 24 小时 20 次，同网段别的钱包刚被限流），"
                    f"{cst(rb)} 后再试")
            return "skipped"
        blocked = f"同网段 {rng}.x 当日额度用完，{cst(rb)} 才恢复"
    if ib and t < ib:
        if not nst:
            rep.add(f"领水：{cst(ib)} 前先不领（{why}），不发请求")
            return "skipped"
        blocked = blocked or f"{why}，{cst(ib)} 才恢复"
    via_nst = bool(nst and (blocked or pre.get("faucet_px")))
    nonce = next_nonce(claims)
    claims["pending"] = {"nonce": nonce, "created_at": iso(t)}  # 发请求前先落盘，崩溃也不丢 nonce
    save_json(CLAIMS, claims)
    rep.add(f"领水：发起新请求，nonce {nonce}"
            + (f"（固定 IP 被挡着：{blocked}；这次走 nstproxy {nst['show']}）" if blocked
               else f"（走 nstproxy {nst['show']}）" if via_nst else ""))
    return send_claim(nonce, claims, rep, False, settlements, via_nst)


def later(t, seconds):
    """t 往后 seconds 秒，再向上取整到整秒。记录里的时间只存到秒，不取整的话实际间隔会比要求的少不到 1 秒。"""
    dt = t + timedelta(seconds=seconds)
    return dt.replace(microsecond=0) + timedelta(seconds=1) if dt.microsecond else dt


KNOWN_CLAIM_CODES = ("FAUCET_REFUSED", "RATE_LIMITED", "FAUCET_OUTCOME_UNKNOWN", "FAUCET_NOT_OPEN", "FAUCET_UNAVAILABLE")


def nonce_maybe_paid(claims, nonce):
    """这个 nonce 是不是可能已经付了款：之前出现过结果未知、成功（未 finalized）或没见过的错误码。
    这样的 nonce 只有拿到水龙头对它的明确答复才能丢；入口满（faucet_busy）、请求没发出去都不算答复。"""
    pend = claims.get("pending")
    if isinstance(pend, dict) and str(pend.get("nonce")) == str(nonce) and pend.get("maybe_paid"):
        return True
    for h in claims.get("history") or []:
        if not isinstance(h, dict) or str(h.get("nonce")) != str(nonce):
            continue
        if h.get("result") in ("unknown", "success"):
            return True
        if h.get("result") == "refused" and h.get("code") not in KNOWN_CLAIM_CODES:
            return True
        if h.get("code") == "FAUCET_OUTCOME_UNKNOWN":
            return True
    return False


def do_claim(nonce, claims, rep, reconcile, settlements=None, via=None):
    """发一次领水请求。via 是 nst 代理时这一次请求走它（领水被按 IP 限流时），
    这时领到水不记到固定 IP 的次数里，被限流也不记到固定 IP / 网段上。"""
    t_cli = time.monotonic()
    r = run_flop(["faucet", "request", "--nonce", nonce, "--json"], keyed=True, timeout=240,
                 proxy=via["url"] if via else None)
    cli_s = time.monotonic() - t_cli   # CLI 一次领水要多久（启动 + 读 /chain、/limits + 发请求）：入口满时回得很快，几乎都花在发请求之前
    t = now()
    out = r["out"] if isinstance(r["out"], dict) else {}
    err = r["err"] if isinstance(r["err"], dict) else {}
    rec = {"time": iso(t), "nonce": nonce, "reconcile": reconcile, "via": via["show"] if via else PROXY_SHOW}
    pending = claims.get("pending") or {"nonce": nonce, "created_at": iso(t)}
    my_ip = None if via else faucet_ip()          # 这次请求的出口是不是固定 IP（nst 出口不记账）
    my_range = None if via else faucet_range()

    maybe_paid = nonce_maybe_paid(claims, nonce)   # 先算：本次结果还没写进 history

    def keep_pending(seconds, why, count=True, paid=False):
        pending["via_nst"] = bool(via) or PROXY_NST
        pending["not_before"] = iso(later(t, seconds))
        if paid or maybe_paid:
            pending["maybe_paid"] = True
        if count:                                  # 入口满 / 请求没发出去：水龙头没看到这个 nonce，不算一次复查
            pending["checks"] = pending.get("checks", 0) + 1
        claims["pending"] = pending
        rep.add(f"  → {why}；保留 nonce {nonce}，{cst(later(t, seconds))} 后复查")
        if pending.get("checks", 0) >= 12:
            rep.add("  ⚠ 这个 nonce 已复查 12 次仍无定论，请人工核对链上余额和水龙头记录")

    def after(ra, default):
        """按水龙头给的 retryAfter 等（多留 1 秒余量）；没给就用保守的默认值。"""
        return max(ra, CLAIM_RETRY_S) + 1 if ra is not None else default

    status = "done"
    if r["rc"] == 0 and out.get("tx_hash"):
        if not reconcile or not claims.get("last_success") or claims["last_success"].get("nonce") != nonce:
            record_ip_grant(my_ip, wallet_name(WORKDIR))
            if is_donor(wallet_name(WORKDIR)):
                poke_wallet(main_of(wallet_name(WORKDIR)))   # 捐款地址领到水：叫醒主地址（可能要归集 / 建下一个捐款地址）
        fin = bool(out.get("finalized"))
        faucet_note_ok()
        if my_range and not is_renewal(claims):
            range_note_ok(my_range)
        rec.update(result="success", amount=out.get("amount"), tx_hash=out["tx_hash"],
                   transfer=out.get("transfer"), finalized=fin)
        prev = claims.get("last_success") or {}
        if prev.get("nonce") == nonce:
            prev.update(finalized=fin, transfer=out.get("transfer"))
        else:
            claims["last_success"] = dict(rec)
            claims.pop("spend_missing_at", None)
            rep.claimed.append(rec)
        rep.add(f"  → 领水成功：{fmt_amount(out.get('amount'))} FLOP，tx {tx_link(out['tx_hash'])}，"
                f"{'已 finalized' if fin else '尚未 finalized'}")
        if fin:
            claims["pending"] = None
            claims.pop("spend_missing_at", None)        # 新的一笔赠款：之前的“缺少花费”记录作废
            claims.pop("refill_needs_fresh_spend", None)
        else:
            keep_pending(PENDING_RECHECK_S, "转账尚未 finalized，finalized 后才能花", paid=True)
    elif r["timeout"] or not err:
        rec.update(result="unknown", detail=r["stderr"][-300:])
        keep_pending(PENDING_RECHECK_S, "CLI 超时或输出无法解析，结果未知，不签新 nonce", paid=True)
        status = "retry"
    else:
        code, reason, action = err.get("code"), err.get("reason"), err.get("action")
        ra = err.get("retry_after_seconds")
        ra = int(ra) if isinstance(ra, (int, float)) or str(ra).isdigit() else None
        rec.update(result="refused", code=code, reason=reason, action=action,
                   retry_after_seconds=ra, message=str(err.get("message", ""))[:300])
        rep.add(f"  → 水龙头返回：code={code} reason={reason} action={action} retryAfter={ra}")
        if code == "FAUCET_REFUSED" and action == "retry_later" and reason != "faucet_busy":
            # 官方规则：action=retry_later 时等 retryAfterSeconds 后原样重发同一个 nonce
            keep_pending(after(ra, 3600), f"水龙头要求稍后重试（{reason}），没有付款")
            status = "retry"
        elif code == "FAUCET_REFUSED" and maybe_paid and (not reason or reason == "faucet_busy"):
            # 这个 nonce 之前结果未知（可能已经付款）。这次复查没送到水龙头（入口满 = 边缘直接拒、没转发；
            # 没 reason = CLI 读 /chain 就失败了，什么都没发），对原来那笔没有任何结论：保留同一个 nonce，按同样的节奏再查。
            if reason == "faucet_busy":
                early = min(cli_s, (ra or 0) / 2)
                wait = max(after(ra, 600) - early, FAUCET_BUSY_MIN_S) + RNG.uniform(1, 6)
                why = "水龙头入口满，这次复查没送到水龙头"
            else:
                wait = after(ra, 60)
                why = f"复查请求没发到水龙头（{rec['message'][:80]}）"
            keep_pending(wait, why + "；上次的结果仍不知道（可能已经付款），不换新 nonce", count=False)
            status = "retry"
        elif code == "FAUCET_REFUSED" and not reason:
            # CLI 在发请求之前就失败了（比如读水龙头 /chain 时网络断了），水龙头没收到这个 nonce
            claims["pending"] = None
            nxt = later(t, after(ra, 60))
            claims["next_claim_after"], claims["next_claim_reason"] = iso(nxt), "request_not_sent"
            rep.add(f"  → 请求没有发到水龙头（{rec['message'][:120]}），没有付款；{cst(nxt)} 后换新的 nonce 再领")
            status = "retry"
        elif code == "FAUCET_REFUSED":
            # 这个 nonce 已有最终结果，没有付款
            claims["pending"] = None
            if reason == "agent_spend_missing" or action == "fix_request":
                last = claims.get("last_success") or {}
                lt = parse_time(last.get("time"))
                recent = [s for s in (settlements or []) if spend_paid(s) > 0 and lt
                          and (parse_time(s.get("time")) or lt) > lt
                          and t - (parse_time(s.get("time")) or t) < timedelta(seconds=SPEND_LAG_S)]
                done, fresh = qualifying_spend(settlements or [], lt) if lt else (Decimal(0), Decimal(0))
                if recent and done + fresh >= REFILL_MIN_SPEND:
                    # 我们记录里花费已经够了，而且最近一笔刚结算：多半是水龙头还没看到 finalized，过 15 分钟再领，不要求再花
                    nxt = later(t, 15 * 60)
                    claims["next_claim_after"], claims["next_claim_reason"] = iso(nxt), "spend_not_finalized"
                    rep.add(f"  → 水龙头还没看到刚结算的花费（多半是还没 finalized），{cst(nxt)} 后再领，不用再花一笔")
                    status = "retry"
                else:
                    if lt and done >= REFILL_MIN_SPEND:
                        # 记录里累计已经够、也不是刚结算，水龙头仍然拒绝：说明它不按累计算，以后要一笔被拒之后的新花费
                        claims["refill_needs_fresh_spend"] = True
                    claims["spend_missing_at"] = iso(t)
                    claims["next_claim_after"] = None
                    rep.add(f"  → 被判定缺少已结算花费（{rec['message'][:100]}），该 nonce 作废；"
                            f"补够合格花费（矿工实得 ≥ {fmt(REFILL_MIN_SPEND)}）后再领")
                    status = "need_spend"
            elif reason == "faucet_busy":
                # 让下一次请求正好在水龙头说的 Retry-After 之后到：提前把 CLI 发请求前要花的时间（最多 Retry-After 的一半）扣掉
                early = min(cli_s, (ra or 0) / 2)
                nxt = later(t, max(after(ra, 600) - early, FAUCET_BUSY_MIN_S) + RNG.uniform(1, 6))
                slow = not isinstance(claims.get("last_success"), dict) and not faucet_window_open() and not range_fresh(my_range)
                if slow:
                    nxt = later(t, NEW_CLAIM_RETRY_S + RNG.uniform(0, 600))
                claims["next_claim_after"], claims["next_claim_reason"] = iso(nxt), "faucet_busy"
                rep.add(f"  → 水龙头忙，没有付款；{cst(nxt)} 后换新的 nonce 再领"
                        + ("（没领到过的新地址：水龙头没开闸时隔久一点再试；全队有人领到时会马上再试）" if slow else ""))
                status = "retry"
            else:
                nxt = later(t, after(ra, 3600))
                claims["next_claim_after"], claims["next_claim_reason"] = iso(nxt), reason or code
                rep.add(f"  → 该 nonce 已作废，没有付款；{cst(nxt)} 后换新的 nonce 再领")
                status = "retry"
        elif code == "RATE_LIMITED":
            nxt = parse_time(err.get("next_eligible_at") or err.get("next_free_at"))
            dflt = IP_COOLDOWN_S if reason == "ip_cooldown" else 3600
            secs = max(60, int((nxt - t).total_seconds()) + 10) if nxt else after(ra, dflt)
            keep_pending(secs, f"限流（{reason}），没有付款")
            if reason == "ip_range_daily_budget":
                _u = set_range_block(my_range, later(t, secs))
                if not is_renewal(claims) and isinstance(claims.get("pending"), dict) and _u and _u > later(t, secs):
                    claims["pending"]["not_before"] = iso(_u)      # 这个钱包自己也按网段的时间等
            elif reason in ("ip_cooldown", "ip_daily_budget"):   # ip_daily_budget：这个 IP 24 小时 3 次用满
                set_ip_cooldown(my_ip, later(t, secs))
            status = "retry"
        elif code == "FAUCET_OUTCOME_UNKNOWN":
            keep_pending(after(ra, PENDING_RECHECK_S), "水龙头那边结果未知（可能已经在付款），不签新 nonce，稍后用同一个 nonce 复查",
                         paid=True)
            status = "retry"
        elif code == "FAUCET_NOT_OPEN":
            keep_pending(after(ra, 3600), "水龙头未开放，这次没有发出请求")
        elif code == "FAUCET_UNAVAILABLE":
            keep_pending(after(ra, FAUCET_UNAVAILABLE_S), "水龙头 /limits 读取失败（多半是网络超时），这次没有发出请求")
            status = "retry"
        else:
            keep_pending(after(ra, PENDING_RECHECK_S), f"未识别的结果（{code}），按结果未知处理", paid=True)
            status = "retry"
    hist = claims.setdefault("history", [])
    hist.append(rec)
    claims["history"] = hist[-200:]
    save_json(CLAIMS, claims)
    return status


def claim_nst():
    """领水限流时该走的 nst 代理（本钱包自己的会话）：开着 FLOP_NST_FALLBACK、nstproxy.txt 能用才有，否则 None。
    本钱包平时就走 nst 时返回的就是它现在用的会话。只读文件，不联网。"""
    if not NST_FALLBACK:
        return None
    p, _ = nst_proxy(wallet_name(WORKDIR), WORKDIR)
    return p


def ip_limited(code, reason, message=""):
    """水龙头这次拒绝是不是按 IP 限流：reason 是 ip_cooldown / ip_range_daily_budget，
    或者 RATE_LIMITED 没有 reason、消息里是 HTTP 429（水龙头前面的 CDN 按 IP 限流，回的是一个网页）。"""
    if code != "RATE_LIMITED":
        return False
    if reason in IP_LIMIT_REASONS or str(reason or "").startswith("ip_"):
        return True
    return not reason and "429" in str(message or "")


def _last_rec(claims, nonce):
    return next((h for h in reversed(claims.get("history") or [])
                 if isinstance(h, dict) and str(h.get("nonce")) == str(nonce)), None)


def _last_ip_limited(claims, nonce):
    h = _last_rec(claims, nonce)
    return bool(h) and ip_limited(h.get("code"), h.get("reason"), h.get("message"))


def _last_nst_unreachable(claims, nonce):
    """上一次经 nst 的请求是 FAUCET_UNAVAILABLE（CLI 读 /limits 失败，什么都没发给水龙头）：住宅出口慢或掉线，换出口就行。"""
    h = _last_rec(claims, nonce)
    return bool(h) and h.get("code") == "FAUCET_UNAVAILABLE"


def send_claim(nonce, claims, rep, reconcile, settlements, via_nst=False):
    """发领水请求（新的或复查）。via_nst=True：这次直接走本钱包的 nst 会话。
    被按 IP 限流、又能用 nstproxy 时：用同一个 nonce 马上换 nst 出口重发（同一个 nonce 不会重复付款）；
    nst 出口也被限流就换一个新会话，最多用 NST_FALLBACK_TRIES 个 nst 出口，都不行就 NST_IP_RETRY_S 秒后换新出口再试。"""
    via = claim_nst() if via_nst and not PROXY_NST else None
    status = do_claim(nonce, claims, rep, reconcile, settlements, via=via)
    used = 1 if (via or PROXY_NST) else 0          # 已经用掉的 nst 出口个数
    while status == "retry" and (_last_ip_limited(claims, nonce)
                                 or ((bool(via) or PROXY_NST) and _last_nst_unreachable(claims, nonce))):
        nst = claim_nst()
        if nst is None:
            return status                           # 没开 nstproxy：按水龙头给的时间等（原来的做法）
        on_nst = bool(via) or PROXY_NST
        limited = _last_ip_limited(claims, nonce)
        if used >= NST_FALLBACK_TRIES:
            if limited:
                _defer_ip_limited(claims, nonce, rep, on_nst)
            return status
        if on_nst:                                  # 刚才已经是 nst 出口被限流：换一个新会话（新出口）
            old = via["show"] if via else PROXY_SHOW
            try:
                nst_bump(WORKDIR, "领水时这个 nst 出口被水龙头按 IP 限流", old)
            except OSError:
                return status
            nst = claim_nst()
            if nst is None:
                return status
        if PROXY_NST:
            _install_proxy(nst)                     # 平时就走 nst 的钱包：整个进程换到新会话
            via = None
        else:
            via = nst
        used += 1
        rep.add(f"领水：{'这个 nst 出口被' if on_nst else '固定 IP 被'}水龙头按 IP 限流，换 nstproxy 出口 {nst['show']}，"
                f"用同一个 nonce {nonce} 马上重发" if limited else
                f"领水：经 nst 出口读水龙头 /limits 失败（请求没发出去），换出口 {nst['show']}，用同一个 nonce {nonce} 马上重发")
        status = do_claim(nonce, claims, rep, True, settlements, via=via)
    if via and status == "retry":
        _check_nst_exit(via, claims, nonce, rep)
    return status


def _defer_ip_limited(claims, nonce, rep, on_nst):
    """这一轮用过的 nst 出口都被按 IP 限流：不等水龙头给的时间（可能好几个小时），NST_IP_RETRY_S 秒后换新出口再试。"""
    pend = claims.get("pending")
    if not isinstance(pend, dict) or str(pend.get("nonce")) != str(nonce):
        return
    t2 = later(now(), NST_IP_RETRY_S)
    nb = parse_time(pend.get("not_before"))
    if not nb or t2 < nb:
        pend["not_before"] = iso(t2)
    pend["via_nst"] = True
    if on_nst and not PROXY_NST:
        try:
            nst_bump(WORKDIR, "领水时这个 nst 出口被水龙头按 IP 限流", (claim_nst() or {}).get("show", ""))
        except OSError:
            pass
    save_json(CLAIMS, claims)
    rep.add(f"领水：这一轮用过的 {NST_FALLBACK_TRIES} 个 nst 出口都被按 IP 限流，{cst(parse_time(pend['not_before']))} "
            f"后换新出口、用同一个 nonce 再试")


def _check_nst_exit(via, claims, nonce, rep):
    """经 nst 的领水请求没发出去 / 结果未知：看看是不是这个住宅出口掉线了，掉线就换会话（下次用新出口）。"""
    h = _last_rec(claims, nonce) or {}
    if not (h.get("result") == "unknown" or h.get("code") == "FAUCET_UNAVAILABLE"
            or (h.get("code") == "FAUCET_REFUSED" and not h.get("reason"))):
        return
    ip, err = exit_ip(via["url"])
    if ip is None and not nst_auth_refused(err):
        try:
            nst_bump(WORKDIR, f"领水时 nst 出口不通（{err}）", via["show"])
            rep.add(f"领水：nst 出口 {via['show']} 不通（{err}），已换新会话，下次领水用新出口")
        except OSError:
            pass
    elif ip is None:
        rep.add(f"⚠ nstproxy 网关拒绝了请求（{err}）：检查 nstproxy.txt 的密码、通道状态和剩余流量")


def nst_wake_ip_limited(claims):
    """上一次领水被按 IP 限流、nonce 正挂着等水龙头给的时间（可能好几个小时）的：能走 nstproxy 就不用等了，
    让这一轮马上经 nst 重发同一个 nonce。只改本钱包自己的 last-claim.json。"""
    pend = claims.get("pending")
    if not isinstance(pend, dict) or not pend.get("nonce") or pend.get("via_nst") or PROXY_NST:
        return
    nb = parse_time(pend.get("not_before"))
    if not nb or nb <= now() or not _last_ip_limited(claims, pend["nonce"]) or not claim_nst():
        return
    pend["not_before"], pend["via_nst"] = iso(now()), True
    try:
        save_json(CLAIMS, claims)
    except OSError:
        pass


def claim_until_ok(pre, claims, settlements, rep):
    """领水。水龙头让稍后重试时，按它给的时间等：要等的时间在本轮上限（CLAIM_RETRY_BUDGET_S）以内就等完再试，
    否则留给到点后的轮次（cron 每分钟一轮），本轮直接往下走推理，不会卡住。"""
    deadline = time.monotonic() + CLAIM_RETRY_BUDGET_S
    res = claim_flow(pre, claims, settlements, rep)

    def busy_now():
        h = (claims.get("history") or [{}])[-1]
        return res == "retry" and isinstance(h, dict) and h.get("reason") == "faucet_busy"
    busy = 1 if busy_now() else 0
    while res == "retry":
        if busy >= (FAUCET_BUSY_TRIES if faucet_window_open() else 1):
            rep.add(f"领水：这一轮已经 {busy} 次碰上水龙头入口满（faucet_busy），交给之后的轮次"
                    + ("" if faucet_window_open() else "（全队最近没人领到，不在这里干等）"))
            return "skipped"
        nb = parse_time((claims.get("pending") or {}).get("not_before")) or parse_time(claims.get("next_claim_after"))
        wait = max(CLAIM_RETRY_S, (nb - now()).total_seconds() if nb else 0)
        if time.monotonic() + wait > deadline:
            rep.add(f"领水：要等到 {cst(nb) if nb else '稍后'} 才能再试，超过本轮的等待上限"
                    f"（{CLAIM_RETRY_BUDGET_S} 秒），交给之后的轮次")
            return "skipped"
        time.sleep(wait + 0.2)
        res = claim_flow(pre, claims, settlements, rep)
        busy += 1 if busy_now() else 0
    return res


# ---------------------------------------------------------------- 矿工检索（discover）

SS58_RE = re.compile(r"^5[1-9A-HJ-NP-Za-km-z]{46,47}$")
ADDR_KEYS = ("miner", "address", "ss58", "account", "minerAddress", "miner_address")
EP_KEYS = ("endpoint", "url", "sessionEndpoint", "session_endpoint")
MODEL_KEYS = ("slug", "model", "latestModel", "modelSlug", "model_slug")
ESCROW_KEYS = ("minEscrowFlop", "min_escrow_flop", "minEscrow", "min_escrow", "minDepositFlop", "min_deposit_flop")


def load_sources():
    if not SOURCES.exists():
        save_json(SOURCES, DEFAULT_SOURCES)
    cfg = load_json(SOURCES, DEFAULT_SOURCES)
    for k, v in DEFAULT_SOURCES.items():
        cfg.setdefault(k, v if k != "sources" else [])
    # 后来新加的默认来源（各钱包目录里的 miner-sources.json 是早先写的）：按 url 补进去
    have = {str(x.get("url")) for x in cfg["sources"] if isinstance(x, dict)}
    for x in DEFAULT_SOURCES["sources"]:
        if x["url"] not in have:
            cfg["sources"].append(dict(x))
    return cfg


def host_blocked(endpoint, cfg):
    e = str(endpoint).lower()
    return any(b in e for b in ALWAYS_BLOCKED) or any(b.lower() in e for b in cfg.get("blocked_hosts", []))


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _first(d, keys, pred=lambda v: v not in (None, "")):
    for k in keys:
        if k in d and pred(d[k]):
            return d[k]
    return None


def extract_miners(doc, source, all_=False):
    """通用解析：在任意 JSON 里找“有 SS58 地址 + https 端点”的对象。新加的索引源一般不用改代码。"""
    terms = doc.get("terms") if isinstance(doc, dict) else None
    top_escrow = to_dec(_first(terms, ESCROW_KEYS)) if isinstance(terms, dict) else None
    found = []
    for d in _walk(doc):
        addr = _first(d, ADDR_KEYS, lambda v: isinstance(v, str) and bool(SS58_RE.match(v)))
        ep = _first(d, EP_KEYS, lambda v: isinstance(v, str) and v.startswith("https://"))
        if not (addr and ep):
            continue
        if not all_ and (d.get("ready") is False or d.get("gasPaused") is True or (d.get("offerOnly") is True and SESSION_VIA == "force")):
            continue  # 索引自己标了不可用；测试网没有 offer 索引，offerOnly 矿工开不了通道（miners 命令 all_=True 全部列出）
        model = _first(d, MODEL_KEYS, lambda v: isinstance(v, str) and "/" in v)
        if not model and isinstance(d.get("models"), list) and d["models"]:
            m0 = d["models"][0]  # 有的索引给字符串数组，也可能给对象数组
            model = m0 if isinstance(m0, str) else (
                _first(m0, MODEL_KEYS, lambda v: isinstance(v, str) and "/" in v) if isinstance(m0, dict) else None)
        r24 = d.get("reussite24") if isinstance(d.get("reussite24"), dict) else {}
        found.append({
            "miner": addr,
            "endpoint": ep.rstrip("/"),
            "model": model,
            "name": d.get("name") or ep.split("//")[-1].split(".")[0],
            "min_escrow": to_dec(_first(d, ESCROW_KEYS)) or top_escrow,
            "settled24h": d.get("settled24h", r24.get("regles")),
            "success_rate": d.get("successRate24h", r24.get("taux")),
            "last_settled_min": d.get("lastSettledMin", d.get("derniere_session_min")),
            "latency_ms": d.get("latencyMs"),
            "accept_rate": d.get("acceptRate24h"), "done_rate": d.get("doneRate24h"),
            "accepting_now": d.get("acceptingNow"), "free_slots": d.get("capacity_free_slots"),
            "waiting": d.get("waiting"), "ready": d.get("ready"), "gas_paused": d.get("gasPaused"),
            "recommended_escrow": d.get("recommendedEscrowFlop"), "max_turns": d.get("maxTurns"),
            "source": source,
        })
    return found


def merge_miners(entries):
    merged = {}
    for e in entries:
        m = merged.setdefault(e["miner"], {"miner": e["miner"], "sources": []})
        m["sources"].append(e["source"])
        for k in ("endpoint", "model", "name", "settled24h", "success_rate", "last_settled_min", "latency_ms",
                   "accept_rate", "done_rate", "accepting_now", "free_slots", "waiting", "ready", "gas_paused",
                   "recommended_escrow", "max_turns"):
            if m.get(k) is None and e.get(k) is not None:
                m[k] = e[k]
        if e.get("min_escrow") is not None:  # 各索引公布的最低押金取最高的，保守
            m["min_escrow"] = max(to_dec(m.get("min_escrow")) or Decimal(0), e["min_escrow"])
    for m in merged.values():
        if not m.get("name"):  # 手动加的矿工没写名字：用地址前几位，报告里才显示得出来
            m["name"] = str(m["miner"])[:8]
    return list(merged.values())


def discover(rep=None):
    say = rep.add if rep else print
    cfg = load_sources()
    entries, src_report = [], []
    for src in cfg["sources"]:
        code, doc = http_json(src["url"], 30)
        got = extract_miners(doc, src["name"]) if isinstance(doc, (dict, list)) else []
        row = {"name": src["name"], "url": src["url"], "http": code, "count": len(got)}
        if not got:   # pre-minerfix 补丁：记下失败原因；经钱包代理拉不到时有 nst 就经 nst 再拉一次
            row["error"] = (_scrub(doc) if isinstance(doc, str) else f"HTTP {code}，解析出 0 个矿工")[:160]
            try:
                nst = claim_nst()
            except Exception:  # noqa: BLE001
                nst = None
            if nst and not PROXY_NST:
                code2, doc2 = http_json(src["url"], 30, proxy=nst["url"])
                got2 = extract_miners(doc2, src["name"]) if isinstance(doc2, (dict, list)) else []
                if got2:
                    got, row["count"], row["http"], row["via"] = got2, len(got2), code2, nst["show"]
                else:
                    row["error_nst"] = (_scrub(doc2) if isinstance(doc2, str) else f"HTTP {code2}")[:160]
        src_report.append(row)
        entries += got
    for mm in cfg.get("manual_miners", []):
        entries.append({**mm, "min_escrow": to_dec(mm.get("min_escrow")), "source": "manual"})
    miners = [m for m in merge_miners(entries) if m.get("model") and not host_blocked(m["endpoint"], cfg)]

    with ThreadPoolExecutor(max_workers=16) as ex:
        results = list(ex.map(lambda m: probe(m["endpoint"]), miners))
    for m, (alive, why) in zip(miners, results):
        m["online"], m["probe"] = alive, why
        if m.get("min_escrow") is not None:
            m["min_escrow"] = str(m["min_escrow"])

    data = {"updated_at": iso(now()), "sources": src_report, "miners": miners}
    save_json(MINERS, data)
    online = sum(1 for m in miners if m["online"])
    say("矿工检索：" + "，".join(f"{r['name']} {r['count']} 个" + ("" if r["http"] == 200 else f"(HTTP {r['http']})")
                                for r in src_report)
        + f"；去重后 {len(miners)} 个，探活在线 {online} 个，已写入 {MINERS.name}")
    return data


def _load_own_miners(rep):
    """单钱包（或共用列表拿不到时）：用本钱包自己的 miners.json，超过 DISCOVER_MAX_AGE_H 小时就重新检索。"""
    data = load_json(MINERS, None)
    ts = parse_time(data.get("updated_at")) if isinstance(data, dict) else None
    if not ts or now() - ts > timedelta(hours=DISCOVER_MAX_AGE_H):
        rep.add(f"矿工列表{'不存在' if not ts else '已超过 %g 小时' % DISCOVER_MAX_AGE_H}，先重新检索")
        data = discover(rep)
    return data


def _miners_age(data):
    """矿工列表多旧（timedelta）；没有列表、没有矿工或时间读不出来返回 None。"""
    if not isinstance(data, dict) or not data.get("miners"):
        return None
    ts = parse_time(data.get("updated_at"))
    return (now() - ts) if ts else None


def list_thin(fresh, cur):
    """12-31：断网那会儿拉的名单只有一小半（有成功率的 428 个，平时 1,800），存下来以后三小时都找不到好矿工。
    比原来少四成以上、原来那份又没超过一天的，算没拉全。"""
    n = lambda d: sum(1 for m in (d.get("miners") or []) if isinstance(m, dict) and m.get("success_rate") is not None) if isinstance(d, dict) else 0  # noqa: E731
    t = parse_time((cur or {}).get("orig_updated_at") or (cur or {}).get("updated_at")) if isinstance(cur, dict) else None
    return bool(t and now() - t < timedelta(hours=24) and n(fresh) < 0.6 * n(cur))


def load_miners(rep):
    """矿工列表。多钱包（--wallet）时所有钱包共用 BASE_DIR/miners-shared.json，超过 DISCOVER_SHARED_MIN 分钟就由
    抢到锁的那个钱包重新检索并写回；别的钱包同时发现过期时先用旧的，不重复检索。共用列表还不存在时等别人检索完
    （最多 SHARED_MINERS_WAIT_S 秒），还拿不到就退回本钱包自己的 miners.json。单钱包模式不变。"""
    if WORKDIR == BASE_DIR:
        return _load_own_miners(rep)
    shared = BASE_DIR / SHARED_MINERS_NAME
    max_age = timedelta(minutes=DISCOVER_SHARED_MIN)
    data = _safe_json(shared, None)
    age = _miners_age(data)
    if age is not None and age <= max_age:
        return data
    deadline = time.time() + (0 if age is not None else SHARED_MINERS_WAIT_S)
    while True:
        try:
            f = open(BASE_DIR / SHARED_MINERS_LOCK, "a")
        except OSError:
            break
        with f:
            got = _flock_nb(f)   # fcntl 之外用 msvcrt.locking
            if got:   # 抢到锁：先再读一次（别的钱包可能刚写完），还是旧的才检索
                cur = _safe_json(shared, None)
                a2 = _miners_age(cur)
                if a2 is not None and a2 <= max_age:
                    return cur
                rep.add(f"共用矿工列表{'不存在' if a2 is None else '已超过 %g 分钟' % DISCOVER_SHARED_MIN}，由本钱包重新检索")
                fresh = discover(rep)
                got_src = sum(int(r.get("count") or 0) for r in ((fresh or {}).get("sources") or []) if isinstance(r, dict)) \
                    if isinstance(fresh, dict) else 0
                thin = a2 is not None and list_thin(fresh, cur)
                if isinstance(fresh, dict) and fresh.get("miners") and got_src > 0 and not thin:
                    save_json(shared, fresh)
                    return fresh
                if isinstance(fresh, dict):   # pre-minerfix 补丁：索引源全部拉空——不覆盖旧列表，10 分钟后再试
                    errs = "；".join(f"{r.get('name')}: {r.get('error') or r.get('http')}" for r in fresh.get("sources") or []
                                    if isinstance(r, dict))
                    rep.add("  ⚠ 这次只拉到一小部分矿工（网络不好？），不覆盖原来的" if thin else f"  ⚠ 矿工索引源全部拉空（{errs[:300]}）")
                    keep = cur if a2 is not None else fresh
                    keep = dict(keep)
                    keep.setdefault("orig_updated_at", keep.get("updated_at"))
                    keep["updated_at"] = iso(now() - timedelta(minutes=DISCOVER_SHARED_MIN) + timedelta(minutes=10))
                    keep["discover_failed"] = {"at": iso(now()), "sources": fresh.get("sources")}
                    try:
                        save_json(shared, keep)
                    except OSError:
                        pass
                    rep.add("  " + ("保留旧的共用矿工列表（" + str(len(keep.get("miners") or [])) + " 个矿工）"
                                    if a2 is not None else "还没有旧列表，先用只剩手动矿工的列表") + "，10 分钟后再试")
                    return keep
                rep.add("  检索没拿到矿工" + ("，本轮先用旧的共用列表" if a2 is not None else ""))
                return cur if a2 is not None else fresh
        # 锁在别的钱包手里：它正在检索
        if age is not None:
            rep.add(f"别的钱包正在刷新共用矿工列表，本轮先用 {int(age.total_seconds() // 60)} 分钟前的")
            return data
        if time.time() >= deadline:
            break
        time.sleep(3)
        data = _safe_json(shared, None)
        age = _miners_age(data)
        if age is not None and age <= max_age:
            return data
    rep.add("共用矿工列表暂时拿不到，改用本钱包自己的列表")
    return _load_own_miners(rep)


_MODEL_SLUGS = {}
_MINER_PRICE = {}   # (矿工地址, 模型名) → (prompt 单价, completion 单价)，单位 FLOP / 1000 token


def model_slugs():
    """模型哈希 → 模型名（gateway 的 /v1/models）。目录里写的模型常常和矿工实际签报价的模型不一样，以报价为准。
    顺便记下每个矿工在 gateway 登记的推理单价（price_sources）。"""
    if _MODEL_SLUGS:
        return _MODEL_SLUGS
    with _MODEL_LOCK:   # 查报价是 8 个线程并行的：以前 8 个线程会同时各下载一次模型表
        if not _MODEL_SLUGS:
            _load_model_slugs()
    return _MODEL_SLUGS


_MODEL_LOCK = threading.Lock()


def _load_model_slugs():
    cp = BASE_DIR / GATEWAY_MODELS_CACHE
    c = _safe_json(cp, None)
    c = c if isinstance(c, dict) and isinstance(c.get("slugs"), dict) and c["slugs"] else None
    try:
        fresh = c is not None and 0 <= time.time() - float(c.get("at") or 0) < GATEWAY_MODELS_S
    except (TypeError, ValueError):
        fresh = False
    code, d = (None, None) if fresh else http_json(GATEWAY_MODELS, 20)
    for m in (d.get("data") or []) if code == 200 and isinstance(d, dict) else []:
        if not isinstance(m, dict):
            continue
        xf = m.get("x-flop") or {}
        h = (xf.get("model_hash") or "").lower()
        if h and m.get("id"):
            _MODEL_SLUGS[h] = m["id"]
        for p in xf.get("price_sources") or []:
            try:
                per_gn = Decimal(str(p["flop_per_gn"]))
                _MINER_PRICE[(p["miner_address"], m.get("id"))] = (
                    Decimal(str(p["gn_per_prompt_token"])) * per_gn * 1000,
                    Decimal(str(p["gn_per_completion_token"])) * per_gn * 1000)
            except (KeyError, InvalidOperation, TypeError):
                continue
    if _MODEL_SLUGS and not fresh:   # 刚下载的：存成全队共用缓存
        try:
            tmp = cp.with_name(f"{cp.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"at": time.time(), "slugs": _MODEL_SLUGS,
                                       "prices": [[k[0], k[1], str(v[0]), str(v[1])] for k, v in _MINER_PRICE.items()]},
                                      separators=(",", ":")), "utf-8")
            os.replace(tmp, cp)
        except OSError:
            pass
    elif not _MODEL_SLUGS and c is not None:   # 缓存还新鲜，或下载失败时退回旧缓存
        _MODEL_SLUGS.update(c["slugs"])
        for row in c.get("prices") or []:
            try:
                _MINER_PRICE[(row[0], row[1])] = (Decimal(row[2]), Decimal(row[3]))
            except (IndexError, InvalidOperation, TypeError):
                continue
    return _MODEL_SLUGS


def miner_price(miner, slug):
    """推理单价（FLOP / 1000 token，prompt 和 completion 取较大者）；gateway 没登记返回 None。"""
    model_slugs()
    pr = _MINER_PRICE.get((miner, slug))
    return max(pr) if pr else None


_GONE = {"t": 0.0, "at": {}}
OFFER_GONE_S = 180             # “问过了，没有报价”记多久


def offers_gone(miner=None):
    """12-31：某个钱包刚直接问过官方信箱、这家一份报价都没有了：那之前挂的都算用掉了，别的钱包 3 分钟内不用再去问同一份旧报价
    （以前一小时要白问两万多次，一轮 20 家常常全是没了的）；这家之后新挂的照样能选。
    给矿工地址 = 记一笔；不给 = 返回全队最近的记录 {矿工: 时间}。"""
    d = BASE_DIR / ".offer-gone"
    try:
        if miner:
            d.mkdir(exist_ok=True)
            p = d / miner
            p.touch()
            _GONE["at"][miner] = time.time()
        elif time.time() - _GONE["t"] > 10:
            t = time.time()
            _GONE["at"] = {e.name: e.stat().st_mtime for e in os.scandir(d) if t - e.stat().st_mtime < OFFER_GONE_S}
            _GONE["t"] = t
    except OSError:
        pass
    return _GONE["at"]


def best_offer(rows, miner, max_age_s, asked=False):
    """从报价记录里挑这个矿工 max_age_s 内发布的、最低押金的一条。返回
    {min_escrow(FLOP), model, age_s, published_ms, max_turns, fee_profile, expiry, rel, n_fresh}，没有返回 None。"""
    slugs = model_slugs()
    t_ms = time.time() * 1000
    best, n = None, 0
    gone = 0.0 if asked else offers_gone().get(miner, 0.0)       # asked = 这些记录就是刚问回来的
    for row in rows:
        o = row.get("offer") if isinstance(row, dict) else None
        if not isinstance(o, dict) or o.get("miner") != miner:
            continue
        pub = row.get("publishedAt")
        if gone and isinstance(pub, (int, float)) and pub < (gone - 3) * 1000:
            continue
        if isinstance(pub, (int, float)) and pub < t_ms - max_age_s * 1000:
            continue
        if row.get("capacity_fits") is False:
            continue      # 镜像实测这个矿工的容量已满：开通道会被拒、白付手续费
        if 0 < _int_or(o.get("maxDuration")) < MAX_DURATION_S:
            continue      # 12-31：报价时长不到我们要的 1200 块，官方程序一定说“没有对得上的报价”
        v = to_dec(o.get("minEscrow"))
        slug = slugs.get(str(o.get("modelHash") or "").lower())
        if v is None or not slug:
            continue
        exp = None if row.get("ondemand") else o.get("expiry")   # 按需报价：开通道时 CLI 去要一个新的，不看列表里的过期区块
        if _OFFER_HEAD[0] is not None and str(exp or "").isdigit() and int(exp) <= _OFFER_HEAD[0]:
            continue      # 已过期或快过期（报价约 15 分钟、600 个块过期；只看发布时间会选到过期的低价报价）
        n += 1
        cand = {"min_escrow": v / UNIT, "model": slug,
                "age_s": (t_ms - pub) / 1000 if isinstance(pub, (int, float)) else 0.0,
                "published_ms": pub, "max_turns": o.get("maxTurns"), "max_dur": o.get("maxDuration"), "fee_profile": o.get("feeProfile"),
                "expiry": exp, "rel": ((row.get("onChainFacts") or {}).get("reliability") or {}),
                "free_slots": row.get("capacity_free_slots")}
        if best is None or (cand["min_escrow"], cand["model"]) < (best["min_escrow"], best["model"]):
            best = cand
    if best:
        best["n_fresh"] = n
    return best


_OFFER_DIRECT = [False]   # build_candidates 设置：候选少时逐个矿工查报价（不下载整个报价信箱）
_OFFER_HEAD = [None]      # 报价的 expiry（区块号）要大于它才算还活着：当前区块估计 + OFFER_EXPIRY_MARGIN
_HEAD = {}
OFFER_EXPIRY_MARGIN = 60  # 报价至少还要活这么多个块才用（约 1 分钟多：从选中到 CLI 去信箱找报价的时间）
BLOCKS_PER_S_MAX = 0.6    # 12-31 实测约 0.48 块/秒（以前 0.8）；估当前区块时往大里估一点（宁可早一点当它过期）


def head_est():
    """当前区块高度的估计：每个进程最多读一次 RPC（chain_getHeader，不到 1 KB），之后按时间往前推。读不到返回 None。"""
    if "n" not in _HEAD:
        _HEAD["n"] = None
        _, r = _rpc_post({"jsonrpc": "2.0", "id": 1, "method": "chain_getHeader", "params": []}, 20)
        try:
            _HEAD["n"], _HEAD["t"] = int(r["result"]["number"], 16), time.time()
        except (TypeError, KeyError, ValueError):
            pass
    if _HEAD["n"] is None:
        return None
    return _HEAD["n"] + int((time.time() - _HEAD["t"]) * BLOCKS_PER_S_MAX)


def offer_still_live(m, rep):
    """轮到这个候选时它的报价还活着吗（选候选之后可能已经过了好几分钟）。快过期就重新看这个矿工现在的报价
    （全队缓存 3 分钟）：还有接受这次托管额、同一模型的就继续，没有就跳过（CLI 会报 no live signed offer）。"""
    ex = m.get("offer_expiry")
    if SESSION_VIA == "force" or not str(ex or "").isdigit():
        return True
    h = head_est()
    if h is None or int(ex) > h + OFFER_EXPIRY_MARGIN:
        return True
    _OFFER_HEAD[0] = h + OFFER_EXPIRY_MARGIN
    _FRESH_ONE[0] = True
    try:
        info = miner_offer_info(m["miner"])
    finally:
        _FRESH_ONE[0] = False
    if isinstance(info, dict) and info["min_escrow"] <= m["escrow"] and info["model"] == m["model"]:
        m["offer_expiry"] = info.get("expiry")
        m["indexer"] = info.get("indexer") or m.get("indexer")
        return True
    rep.add(f"  · {m['name']} 选中的报价已过期，现在没有接受托管 {fmt(m['escrow'])}、模型 {m['model']} 的报价，跳过，没开通道")
    return False


_AHEAD = {}                    # 矿工 → (问的时间, 返回)：一次并行问好几家，省得一家一家等
AHEAD_N, AHEAD_S = 6, 15.0


def ask_ahead(ms):
    """12-31：开通道前要问官方信箱“这家现在还有没有报价”，以前一家一家问，线路慢的电脑一轮 20 家要一分多钟，问完前面的后面的又没了。
    现在一次并行问接下来的 6 家；15 秒内的结果直接用。"""
    if SESSION_VIA == "force" or not _MBL.get("by") or not ms or time.time() - (_AHEAD.get(ms[0]["miner"]) or (0,))[0] < AHEAD_S:
        return
    if miner_busy(ms[0]["miner"]):
        return
    todo = [m["miner"] for m in ms if str(m.get("indexer") or OFFER_INDEXER) == OFFER_INDEXER and not miner_busy(m["miner"])
            and time.time() - (_AHEAD.get(m["miner"]) or (0,))[0] >= AHEAD_S / 2]
    if len(todo) < 2 or todo[0] != ms[0]["miner"]:
        return
    with ThreadPoolExecutor(max_workers=AHEAD_N) as ex:
        for a, r in zip(todo, ex.map(lambda a: http_json(f"{OFFER_INDEXER}/api/session-offers?limit=100&miner={urllib.parse.quote(a)}", 15), todo)):
            _AHEAD[a] = (time.time(), r)


def offer_ready_now(m, rep):
    """12-23：开通道前直接问官方信箱一次（1–2 秒）：这个矿工此刻还有没有能用的报价。热门矿工同时只挂 1–2 份，被人用掉后要等它补发，
    整份列表最多晚 4 分钟；不先问就启动 CLI，要白等十几秒再报 no live signed offer。按需报价的镜像、问不到时照旧。"""
    if SESSION_VIA == "force" or not _MBL.get("by") or str(m.get("indexer") or OFFER_INDEXER) != OFFER_INDEXER:
        return offer_still_live(m, rep)
    pre = _AHEAD.pop(m["miner"], None)
    code, x = pre[1] if pre and time.time() - pre[0] < AHEAD_S else \
        http_json(f"{OFFER_INDEXER}/api/session-offers?limit=100&miner={urllib.parse.quote(m['miner'])}", 15)
    if code != 200 or not isinstance(x, dict) or not isinstance(x.get("data"), list):
        return offer_still_live(m, rep)
    h = head_est()
    _OFFER_HEAD[0] = h + 90 if h is not None else None
    rows = [r for r in (_slim_offer_row(r) for r in x["data"]) if r and to_dec(r["offer"].get("minEscrow")) is not None
            and to_dec(r["offer"]["minEscrow"]) <= Decimal(m["escrow"]) * UNIT]
    rows = [r for r in rows if model_slugs().get(str(r["offer"].get("modelHash") or "").lower()) == m["model"]]
    info = best_offer(rows, m["miner"], offer_window_s(), asked=True)
    if info:
        m["offer_expiry"], m["offers_live"] = info.get("expiry"), info.get("n_fresh")
        if CUR_LAST[0] and (info.get("n_fresh") or 0) < 2:    # 余额只够开一次：抢输报价会白付手续费，只剩一份的不抢
            rep.add(f"  · {m['name']} 只剩一份报价，余额小先不抢，换下一个")
            return False
        return True
    if not x["data"]:
        offers_gone(m["miner"])
    rep.add(f"  · {m['name']} 现在没有能用的报价（刚被用掉，等它补发），换下一个")
    return False


_IDX_BAD = {}
_COVER = {}
_OFFER_SRC = {}   # 矿工 → 这次报价是从哪个索引查到的（开通道时 CLI 也用它）


def indexer_down(url):
    """这个报价索引最近 OFFER_IDX_BAD_S 秒内查询失败过（全队共用记录 BASE_DIR/offer-indexers.json）。"""
    if not _IDX_BAD:
        d = read_cache_json(BASE_DIR / "offer-indexers.json", {})
        _IDX_BAD.update(d if isinstance(d, dict) else {})
        _IDX_BAD.setdefault("_loaded", 1)
    try:
        return float(_IDX_BAD.get(url) or 0) > time.time()
    except (TypeError, ValueError):
        return False


def mark_indexer(url, ok):
    down = indexer_down(url)   # 先把全队记录读进来
    if ok and url not in _IDX_BAD:
        return
    if not ok and down:
        return                 # 已经记着不可用（还没到期）：不用再写，少一次全队文件的读写
    if ok:
        _IDX_BAD.pop(url, None)
    else:
        _IDX_BAD[url] = time.time() + (60 if url in OFFER_LIST_MIRRORS else OFFER_IDX_BAD_S)   # 整份列表的镜像：多半是这个钱包的代理问题，1 分钟后换别的钱包再拉
    path = BASE_DIR / "offer-indexers.json"
    d = read_cache_json(path, {})
    d = d if isinstance(d, dict) else {}
    if ok:
        d.pop(url, None)
    else:
        d[url] = _IDX_BAD[url]
    write_cache_json(path, d)


def mirror_cover(url):
    """镜像现在有哪些矿工的报价：返回矿工地址集合；列表可能不全（≥100 条）返回 None（那就直接按矿工查）；
    镜像查不了返回 False（并记为暂时不可用）。全队缓存 OFFER_COVER_S 秒（BASE_DIR/offer-mirrors.json）。"""
    if url in _COVER:
        return _COVER[url]
    path = BASE_DIR / "offer-mirrors.json"
    d = read_cache_json(path, {})
    d = d if isinstance(d, dict) else {}
    e = d.get(url)
    try:
        fresh = isinstance(e, dict) and 0 <= time.time() - float(e.get("at") or 0) <= OFFER_COVER_S
    except (TypeError, ValueError):
        fresh = False
    seen = e.get("seen") if isinstance(e, dict) and isinstance(e.get("seen"), dict) else {}
    if fresh:
        # 旧版本写的缓存只有 miners、没有 seen：两者合起来用
        _COVER[url] = (set(seen) | set(e.get("miners") or [])) if e.get("miners") is not None else None
        return _COVER[url]
    code, x = http_json(f"{url}/api/session-offers?limit=100", 20)
    if code != 200 or not isinstance(x, dict) or not isinstance(x.get("data"), list):
        mark_indexer(url, False)
        _COVER[url] = False
        return False
    rows = x["data"]
    cov = None if len(rows) >= 100 else sorted({r["offer"]["miner"] for r in rows if isinstance(r, dict)
                                              and isinstance(r.get("offer"), dict) and r["offer"].get("miner")})
    t = time.time()
    seen = {k: v for k, v in seen.items() if isinstance(v, (int, float)) and t - v <= OFFER_COVER_KEEP_S}
    for k in cov or []:
        seen[k] = t
    d[url] = {"at": t, "miners": cov, "seen": seen}
    write_cache_json(path, d)
    _COVER[url] = set(seen) if cov is not None else None
    return _COVER[url]


_LIST = {}


def list_mirror_rows(url):
    """整份列表模式镜像的报价：{矿工地址: [报价记录]}；拿不到返回 None。全队共用缓存 BASE_DIR/offer-list-cache.json，
    同一时间只让一个进程去刷新（锁 BASE_DIR/.offer-list.lock），其余进程用 OFFER_LIST_STALE_S 内的旧列表。"""
    if url in _LIST:
        return _LIST[url]
    path = BASE_DIR / "offer-list-cache.json"
    d = read_cache_json(path, {})
    d = d if isinstance(d, dict) else {}
    e = d.get(url) if isinstance(d.get(url), dict) else {}
    try:
        age = time.time() - float(e.get("at") or 0)
    except (TypeError, ValueError):
        age = 1e9
    by = e.get("by") if isinstance(e.get("by"), dict) else None
    if by is not None and 0 <= age <= OFFER_LIST_S:
        _LIST[url] = by
        return by
    if indexer_down(url):
        _LIST[url] = by if by is not None and age <= OFFER_LIST_STALE_S else None
        return _LIST[url]
    lockf = None
    try:
        lockf = open(BASE_DIR / ".offer-list.lock", "a+")
        if not _try_lock(lockf):
            lockf.close()
            _LIST[url] = by if by is not None and age <= OFFER_LIST_STALE_S else None
            return _LIST[url]
    except OSError:
        lockf = None
    try:
        rows, off = [], 0
        for _ in range(OFFER_LIST_PAGES):
            code, x = http_json(f"{url}/api/session-offers?limit=100&offset={off}", 25)
            if code != 200 or not isinstance(x, dict) or not isinstance(x.get("data"), list):
                mark_indexer(url, False)
                _LIST[url] = by if by is not None and age <= OFFER_LIST_STALE_S else None
                return _LIST[url]
            rows += x["data"]
            if not (x.get("pagination") or {}).get("hasMore"):
                break
            off += 100
        mark_indexer(url, True)
        new = {}
        for r in rows:
            sr = _slim_offer_row(r)
            if sr:
                # 整份列表里的报价多半已经过期：这类索引是买家按矿工查时才现签新报价（按需报价）。
                # 列表只用来判断“这个矿工能不能要到报价、押金多少、容量够不够”，不看里面的过期区块
                sr["ondemand"] = True
                new.setdefault(sr["offer"]["miner"], []).append(sr)
        d = read_cache_json(path, {})
        d = d if isinstance(d, dict) else {}
        d[url] = {"at": time.time(), "by": new}
        write_cache_json(path, d)
        _LIST[url] = new
        return new
    finally:
        if lockf is not None:
            try:
                lockf.close()
            except OSError:
                pass


def fetch_offer_rows(miner):
    """查这个矿工的签名报价，返回 (报价记录, 用的索引)；都查不了返回 (None, None)。
    先查主索引（OFFER_INDEXER）；它查不了、或者查到是空的（官方信箱时好时坏，好的时候也常常没有新报价），
    再依次查有这个矿工的镜像，第一个有报价的为准。"""
    for u in OFFER_LIST_MIRRORS:            # 整份列表模式的镜像（不按矿工查）：列表里有这个矿工就用它
        by = list_mirror_rows(u)
        if by and by.get(miner):
            return by[miner], u
    q = f"/api/session-offers?limit=100&miner={urllib.parse.quote(miner)}"
    urls = [OFFER_INDEXER] + [u for u in OFFER_MIRRORS if u not in OFFER_LIST_MIRRORS]
    live = [u for u in urls if not indexer_down(u)] or urls
    empty, reachable = None, False
    for u in live:
        if u != OFFER_INDEXER:
            cov = mirror_cover(u)
            if cov is False:
                continue
            reachable = True          # 镜像能查，只是可能没有这个矿工
            if cov is not None and miner not in cov:
                continue
        code, x = http_json(u + q, 20)
        if code != 200 or not isinstance(x, dict) or not isinstance(x.get("data"), list):
            mark_indexer(u, False)
            continue
        mark_indexer(u, True)
        if x["data"]:
            return x["data"], u
        empty = empty or u
    # 有索引能查、只是都没有这个矿工的报价 → 没有报价（不算查询失败）；一个都查不了才算失败
    return ([], empty) if (empty or reachable) else (None, None)


MAILBOX_LIST = os.environ.get("FLOP_MAILBOX_LIST", "1") != "0"
MAILBOX_LIST_S = 240          # 整份官方信箱全队缓存 4 分钟（只要还没过期的报价：约 47 页、压缩后 1.1 MB）
MAILBOX_LIST_STALE_S = 1200   # 别人正在刷新、或这次没拉成时，旧的最多用这么久（过期的报价按区块号另外剔除）
MAILBOX_QUICK_S = 15          # 隔这么久补一次最新发布的：隔得不久只补 1 页（100 份），隔了一分钟以上补 3 页。流量和以前 45 秒 3 页一样
_MBL = {}
_FRESH_ONE = [False]          # True = 这次要最新的：不看整份列表，直接到信箱查这一个矿工


def mailbox_list():
    """官方报价信箱里所有还没过期的报价：{矿工: [报价记录]}。全队共用 BASE_DIR/offer-mailbox.json，抢到锁的钱包刷新；
    拿不到返回 None（退回逐个矿工查）。12-23：以前逐个查 800 多个矿工，一个钱包要十几分钟，信箱一出错全队还停查 5 分钟。"""
    if not MAILBOX_LIST or WORKDIR == BASE_DIR:
        return None
    if "by" in _MBL and time.time() - _MBL["t"] < MAILBOX_LIST_S:
        return _MBL["by"]
    path = BASE_DIR / "offer-mailbox.json"

    def load():
        d = read_cache_json(path, {})
        d = d if isinstance(d, dict) and isinstance(d.get("by"), dict) else {}
        try:
            return d, time.time() - float(d.get("at") or 0)
        except (TypeError, ValueError):
            return d, 1e9
    d, age = load()
    try:
        tried = time.time() - float(d.get("tried") or 0)
    except (TypeError, ValueError):
        tried = 1e9
    if age > MAILBOX_LIST_S and not 0 <= tried < 60:
        try:
            lockf = open(BASE_DIR / ".offer-mailbox.lock", "a+")
        except OSError:
            lockf = None
        try:
            got = lockf is not None and _try_lock(lockf)
        except OSError:
            got = False
        if got:
            d, age = load()
            if age > MAILBOX_LIST_S:
                new = _fetch_mailbox(d.get("by") or {})
                if new is not None:
                    d, age = {"at": time.time(), "by": new}, 0.0
                else:
                    d = {**d, "tried": time.time()}
                write_cache_json(path, d)
        if lockf is not None:
            lockf.close()
    if d.get("by") and 0 <= age <= MAILBOX_LIST_S:
        d = _mailbox_quick(path, d, load)
    by = d.get("by") if d.get("by") and 0 <= age <= MAILBOX_LIST_STALE_S else None
    _MBL.update(by=by, t=time.time(), age=age)
    return by


def _mailbox_quick(path, d, load):
    """12-31：整份清单 4 分钟才拉一次，热门矿工的新报价 3 分钟就被用掉一半，等看到早没了。清单是新发布的排前面，
    所以每 MAILBOX_QUICK_S 秒只补最前面 3 页（约 70 KB），把新报价并进去。全队同一时间只有一个钱包补；没补成就用原来的。"""
    old = lambda x: time.time() - max(float(x.get("at") or 0), float(x.get("q") or 0)) > MAILBOX_QUICK_S  # noqa: E731
    try:
        if not old(d):
            return d
        lockf = open(BASE_DIR / ".offer-mailbox.lock", "a+")
    except (OSError, TypeError, ValueError):
        return d
    try:
        if not _try_lock(lockf):
            return d
        d2, age = load()
        if not d2.get("by") or not 0 <= age <= MAILBOX_LIST_S or not old(d2):
            return d2 if d2.get("by") else d
        d, base = d2, f"{OFFER_INDEXER}/api/session-offers?limit=100&offset="
        gap = time.time() - max(float(d.get("at") or 0), float(d.get("q") or 0))
        with ThreadPoolExecutor(max_workers=3) as ex:
            pages = [x["data"] for c, x in ex.map(lambda o: http_json(base + str(o), 12), (0, 100, 200) if gap > 60 else (0,)) if c == 200 and isinstance(x, dict) and isinstance(x.get("data"), list)]
        by, sig = d["by"], lambda r: (str(r["offer"].get("expiry")), str(r["offer"].get("minEscrow")), r.get("publishedAt"))  # noqa: E731
        for r in (_slim_offer_row(x) for p in pages for x in p):
            if r:
                have = by.setdefault(r["offer"]["miner"], [])
                if sig(r) not in {sig(x) for x in have}:
                    have.append(r)
                    have.sort(key=lambda x: (to_dec(x["offer"].get("minEscrow")) or Decimal(0), -_int_or(x["offer"].get("expiry"))))
                    del have[12:]
        d = {**d, "q": time.time() if pages else time.time() - MAILBOX_QUICK_S / 2}
        write_cache_json(path, d)
        return d
    except (OSError, TypeError, ValueError, KeyError):
        return d
    finally:
        lockf.close()


def _fetch_mailbox(old):
    """分页拉整份信箱（4 页并行）。缺几页没关系：没拉到的矿工沿用旧记录；第一页就失败、或缺了三成以上返回 None。"""
    h = head_est()
    base = f"{OFFER_INDEXER}/api/session-offers?limit=100" + (f"&minExpiry={h + OFFER_EXPIRY_MARGIN}" if h else "")
    code, d = http_json_retry(base + "&offset=0", 25, tries=2)
    if code != 200 or not isinstance(d, dict) or not isinstance(d.get("data"), list) or not d["data"]:
        return None
    rows = list(d["data"])
    try:
        total = int((d.get("pagination") or {}).get("total") or len(rows))
    except (TypeError, ValueError):
        total = len(rows)
    offs = list(range(100, min(total, 20000), 100))

    end = time.time() + 75          # 信箱很慢时最多花这么久，没拉到的页沿用旧记录

    def one(off):
        if time.time() > end:
            return None
        c, x = http_json_retry(f"{base}&offset={off}", 15, tries=2)
        return x["data"] if c == 200 and isinstance(x, dict) and isinstance(x.get("data"), list) else None
    bad = 0
    with ThreadPoolExecutor(max_workers=4) as ex:
        for part in ex.map(one, offs):
            if part is None:
                bad += 1
            else:
                rows += part
    if bad > (0.6 if old else 0.3) * max(len(offs), 1):
        return None
    new = {}
    for r in rows:
        sr = _slim_offer_row(r)
        if sr:
            new.setdefault(sr["offer"]["miner"], []).append(sr)

    def key(r):
        o = r["offer"]
        return (to_dec(o.get("minEscrow")) or Decimal(0), -_int_or(o.get("expiry")))
    for k in new:
        new[k] = sorted(new[k], key=key)[:12]          # 押金低的在前，同押金里还能活最久的在前
    for k, v in (old or {}).items():
        if k not in new and h:
            keep = [r for r in v if _int_or((r.get("offer") or {}).get("expiry")) > h + OFFER_EXPIRY_MARGIN]
            if keep:
                new[k] = keep
    return new


def _offer_from_list(miner):
    """从整份列表里拿这个矿工的报价。返回 (True, 记录) 或 (False, None)（没有整份列表，或只有别的镜像有它：要逐个查）。"""
    mb = mailbox_list()
    if mb is None:
        return False, None
    for u in OFFER_LIST_MIRRORS:
        by = list_mirror_rows(u)
        if by and by.get(miner):
            _OFFER_SRC[miner] = u
            return True, by[miner]
    if mb.get(miner):
        _OFFER_SRC[miner] = OFFER_INDEXER
        return True, mb[miner]
    for u in OFFER_MIRRORS:
        if u in OFFER_LIST_MIRRORS or indexer_down(u):
            continue
        cov = mirror_cover(u)
        if isinstance(cov, set) and miner in cov:
            return False, None
    _OFFER_SRC[miner] = OFFER_INDEXER
    return True, []


def _miner_offer_rows(miner):
    """这个矿工最近的报价记录：先看全队共用的单矿工缓存（OFFERS_MINER_S 秒内），过期才到报价信箱只查这一个矿工
    （约 25 KB；整个信箱要约 170 页、5 MB）。查询失败返回 None。"""
    if not _FRESH_ONE[0]:
        hit, lrows = _offer_from_list(miner)
        if hit:
            return lrows
    safe = re.sub(r"[^0-9A-Za-z]", "", str(miner))[:64]
    p = BASE_DIR / OFFERS_BY_MINER_DIR / f"{safe}.json"
    d = read_cache_json(p, None)
    if isinstance(d, dict) and isinstance(d.get("rows"), list):
        try:
            age = time.time() - float(d.get("fetched_at") or 0)
        except (TypeError, ValueError):
            age = -1
        if 0 <= age <= OFFERS_MINER_S:
            _OFFER_SRC[miner] = d.get("indexer") or OFFER_INDEXER
            return d["rows"]
    data, src = fetch_offer_rows(miner)
    if data is None:
        return None
    _OFFER_SRC[miner] = src
    rows = [r for r in (_slim_offer_row(r) for r in data) if r]
    write_cache_json(p, {"fetched_at": time.time(), "rows": rows, "indexer": src})
    return rows


def miner_offer_info(miner):
    """到报价信箱查这个矿工最近发布的签名报价，返回 best_offer 的字典；没有报价返回 None，查询失败返回 "err"。"""
    if not model_slugs():
        return "err"
    if _OFFER_DIRECT[0]:
        rows = _miner_offer_rows(miner)
        if rows is None:
            return "err"
        b = best_offer(rows, miner, offer_window_s())
        if b:
            b["indexer"] = _OFFER_SRC.get(miner) or OFFER_INDEXER
        return b
    by = shared_offer_rows()
    if by is not None:
        return best_offer(by.get(miner, []), miner, offer_window_s())
    data, src = fetch_offer_rows(miner)
    if data is None:
        return "err"
    b = best_offer(data, miner, offer_window_s())
    if b:
        b["indexer"] = src
    return b


def miner_offer_min(miner):
    """（旧接口）返回 (最低 minEscrow（FLOP）, 该报价的模型名)；没有报价 None，查询失败 "err"。"""
    info = miner_offer_info(miner)
    if info in (None, "err"):
        return info
    return info["min_escrow"], info["model"]


def is_tunnel(endpoint):
    e = str(endpoint or "").lower()
    return any(t in e for t in TUNNEL_MARKS)


def offer_window_s():
    """查报价时接受多旧的：要求新鲜就是 OFFER_MAX_AGE_S，不要求就放宽到 6 小时（过期报价大概率开不了通道）。"""
    return OFFER_MAX_AGE_S if REQUIRE_FRESH_OFFER else 6 * 3600


def miner_filter(rec, stage="all"):
    """按上面的筛选条件检查一个矿工，通过返回 None，否则返回淘汰原因（短句，方便汇总）。
    stage：pre = 只看名字/端点（不用联网）；post = 看报价、价格、成功率等；all = 两者都看。
    rec 的字段：name, miner, endpoint, escrow(FLOP), price(FLOP/1k token), success(0~1), settled, offer_age_s。
    条件已设置、但矿工这项数据读不到时，算不通过。"""
    if stage in ("all", "pre"):
        if MINER_ALLOW and rec.get("name") not in MINER_ALLOW:
            return "不在白名单"
        if rec.get("name") in MINER_DENY or rec.get("miner") in MINER_DENY:
            return "在黑名单"
        if EXCLUDE_TUNNELS and is_tunnel(rec.get("endpoint")):
            return "临时隧道端点"
    if stage in ("all", "post"):
        esc = rec.get("escrow")
        if MINER_MAX_ESCROW is not None and (esc is None or esc > MINER_MAX_ESCROW):
            return "押金超过上限"
        if MINER_MAX_PRICE is not None:
            p = rec.get("price")
            if p is None:
                return "没有价格数据"
            if p > MINER_MAX_PRICE:
                return "价格超过上限"
        if MINER_MIN_SUCCESS is not None:
            lim = float(MINER_MIN_SUCCESS)
            lim = lim / 100 if lim > 1 else lim
            s = rec.get("success")
            if s is None:
                return "没有成功率数据"
            if s < lim:
                return "成功率低于下限"
        if MINER_MIN_SETTLED is not None:
            n = rec.get("settled")
            if n is None:
                return "没有结算数据"
            if n < MINER_MIN_SETTLED:
                return "结算数低于下限"
        age = rec.get("offer_age_s")
        if REQUIRE_FRESH_OFFER and (age is None or age > OFFER_MAX_AGE_S):
            return "没有新鲜报价"
    return None


def rel_success(rel):
    """链上可靠性数据 → 成功率：结算 /（结算 + 超时 + 作废）；没有数据返回 None。"""
    if not isinstance(rel, dict):
        return None
    ok, bad = rel.get("settledCount"), (rel.get("timeoutCount") or 0) + (rel.get("voidedCount") or 0)
    if not isinstance(ok, (int, float)) or ok + bad <= 0:
        return None
    return ok / (ok + bad)


def make_rec(m, info, esc):
    """候选矿工（目录里的一条）+ 它的报价信息 → miner_filter 用的字段。"""
    rel = (info or {}).get("rel") or {}
    s = _rate01(m)
    if s is None:
        s = rel_success(rel)
    n = rel.get("settledCount") if isinstance(rel.get("settledCount"), (int, float)) else m.get("settled24h")
    return {"name": m.get("name"), "miner": m.get("miner"), "endpoint": m.get("endpoint"), "escrow": esc,
            "price": miner_price(m.get("miner"), (info or {}).get("model")), "success": s, "settled": n,
            "offer_age_s": (info or {}).get("age_s")}


def needs_first_spend(claims, settlements):
    """这个钱包是否还欠续领要求的合格花费（上次领水后矿工实得累计不到 0.5）：没有它领不到下一次 10 FLOP。"""
    return spend_gap(claims, settlements) > 0


def topup_enabled():
    """补差额推理是否打开：环境变量 FLOP_TOPUP_SPEND=1（全部钱包），或这个钱包目录里有 .topup-spend 文件。"""
    return os.environ.get("FLOP_TOPUP_SPEND", "1") != "0" or (WORKDIR / ".topup-spend").exists()


def min_escrow_for(claims, settlements):
    """本轮托管下限和说明。平时 MIN_ESCROW（0.6，矿工实得 0.51，单笔就够续领）；
    打开补差额、并且只差一部分（比如之前托管 0.5 已算 0.425）时，按差额补一笔：差额 ÷ 85% × 1.05。"""
    gap = spend_gap(claims, settlements)
    if topup_enabled() and Decimal(0) < gap < REFILL_MIN_SPEND:
        esc = min(need_escrow(gap), MIN_ESCROW)   # 2026-12-04 已验证：水龙头把多笔花费加起来算
        return esc, f"补差额：续领还差矿工实得 {fmt(gap)}，这笔托管至少 {fmt(esc)}"
    return MIN_ESCROW, ""


TIGHT_MAX_MULT = Decimal(os.environ.get("FLOP_TIGHT_MAX_MULT", "1.5"))  # 倍数不超过它时才用“按实测手续费”的紧预留
OPEN_FEE_TIGHT = Decimal("0.013")    # 倍数 1 时开通道实测约 0.0121（12-10 全队 net_spent − 托管）
REFUND_FEE_TIGHT = Decimal("0.02")   # 万一通道超时要自己付的退款手续费（约开通道的 1.6 倍，往大里估）
CUR_TIGHT = [False]


def tight_reserve(mult):
    """紧预留：开通道 + 万一退款的实测手续费 + 0.002，按倍数放大（倍数 < 1 按 1 算）。"""
    m = max(Decimal(mult) if mult else GAS_REF_MULT, Decimal(1))
    return ((OPEN_FEE_TIGHT + REFUND_FEE_TIGHT) * m + Decimal("0.002") + tip_reserve()).quantize(Decimal("0.001"), rounding=ROUND_UP)


def tight_ok(mult, balance, escrow, claims, settlements):
    """要不要用紧预留：还欠续领花费、费率平稳（≤ TIGHT_MAX_MULT）、平时的预留不够而紧预留够。"""
    if not mult or Decimal(mult) > TIGHT_MAX_MULT or balance is None or escrow is None:
        return False
    if spend_gap(claims, settlements) <= 0:
        return False
    return balance < escrow + fee_reserve(mult) and balance >= escrow + tight_reserve(mult)


def last_chance_reserve(mult):
    """只留开通道的手续费（加 25% 余量：官方程序自己也会先核对这么多），不留“万一退款”那份。"""
    return (OPEN_FEE_PER_MULT * Decimal(mult) * Decimal("1.25") + Decimal("0.02") + tip_reserve()).quantize(Decimal("0.001"), rounding=ROUND_UP)


def last_chance_ok(mult, balance, escrow, claims, settlements):
    """12-23：手续费一直 100 倍时，余额 2–3.4 FLOP 的钱包按平时的留法永远开不了通道、也就永远续不了领。
    还欠续领花费、平时的留法不够、但付得起一次“押金 + 开通道手续费”的，就开这一次：成了能续领 10 FLOP；
    不成也只是损失本来就用不出去的钱（这么小的押金，手续费 100 倍时退回来还不够付退款手续费）。只在开了 ip-plan 的 small_stop 时用。"""
    if small_stop() <= 0 or not mult or balance is None or escrow is None or spend_gap(claims, settlements) <= 0:
        return False
    return Decimal(escrow) + last_chance_reserve(mult) <= Decimal(balance) < Decimal(escrow) + fee_reserve(mult)


CUR_LAST = [False]
CUR_LIFE = [None]          # 12-30：还没花够续领的钱包，余额还够试几次（见 lives_left）；None = 不用管
LIFE_THIN = 3              # 只剩这么多次（含）以下：只挑靠谱的矿工，失败一次就歇


def life_cost(mult):
    """没做成一次最少亏多少：最低押金（这么小的押金，手续费高时退回来还不够付退款手续费）+ 开通道手续费（12-30 实测 0.0117 × 倍数）+ 小费。"""
    return MIN_ESCROW + Decimal("0.0117") * Decimal(mult) + tip_reserve()


def lives_left(claims, settlements, balance, mult):
    """12-30：领水本身不花手续费，但领完必须先花够一笔（矿工实得 0.425）才能再领。这一笔没做成也要付手续费，
    余额用光还没做成，这个钱包就再也领不了了。返回余额还够试几次；已经花够、没领过水、读不到数、或 mt-overrides.json 写了 "save_life": false 时返回 None。"""
    if not mult or balance is None or not isinstance(claims, dict) or not claims.get("last_success") or spend_gap(claims, settlements) <= 0:
        return None
    ov = read_cache_json(BASE_DIR / "mt-overrides.json", {})
    if isinstance(ov, dict) and ov.get("save_life") is False:
        return None
    one = MIN_ESCROW + last_chance_reserve(mult)          # 官方程序开通道前要核对的数（手续费多算 25%）
    return 0 if Decimal(balance) < one else 1 + int((Decimal(balance) - one) / life_cost(mult))


def life_survive(n):
    """还剩 n 次机会时，大约多大概率能把“续领那一笔”花出去（每次约七成）。"""
    return 1 - 0.3 ** max(int(n), 0)


def life_pick(cands, lives, claims, state, balance, mult):
    """机会不多的钱包怎么挑矿工。返回 (留下的候选, 说明)；一个不剩 = 这次先不开。
    只看我们自己最近 24 小时在这一家的结果 r = (成 + 1) ÷ (成 + 坏 + 2)，回放 12-28～30 的记录：r < 0.65 的开成后只做成 54–59%，0.65 以上 75–100%。
    领完水本来就要等 24 小时才能再领，前面这段时间等得起：越久越放宽，免得一直等。只剩 1 次：<12 小时 0.85、<24 小时 0.75、<48 小时 0.6；
    2–3 次：<12 小时 0.75、<24 小时 0.6；4–6 次：<12 小时 0.6；再久就不限。留下的里面，机会少的按“这次成、或没成但还能再试”的概率从高到低试。"""
    fleet_miner_stats()
    hd, g = _FLEET.get("hd") or {}, _grant_key(claims)
    if not hd:
        return cands, ""                         # 刚换新版、还没统计出来
    x = state.get("life") if isinstance(state.get("life"), dict) else {}
    k = 1 if lives <= 1 else 2 if lives <= LIFE_THIN else 3
    if x.get("g") != g or x.get("k", 9) > k:     # 新的一次领水，或机会又少了一档：重新开始等
        x = state["life"] = {"g": g, "k": k, "t": iso(now())}
        save_json(STATE, state)
    h = max((now() - (parse_time(x.get("t")) or now())).total_seconds() / 3600, 0)
    need = next((n for lim, n in {1: ((12, .85), (24, .75), (48, .6)), 2: ((12, .75), (24, .6)), 3: ((12, .6),)}[k] if h < lim), 0.0)

    def rel(c):
        bad, ok = (hd.get(house_key(c.get("endpoint"))) or [0, 0])[:2]
        return (ok + 1) / (ok + bad + 2)
    keep = [(rel(c), c) for c in cands]
    keep = [(r, c) for r, c in keep if r >= need]
    if k < 3:
        fee, cost, bal = float(life_cost(mult) - MIN_ESCROW), float(life_cost(mult)), float(balance)

        def score(r, c):                         # 开成的约九成；被拒只亏手续费，做坏了连押金一起亏
            after = [life_survive((bal - fee - e) // cost) for e in (0.0, float(c.get("escrow") or 0))]
            return 0.88 * r + 0.12 * after[0] + 0.88 * (1 - r) * after[1]
        keep.sort(key=lambda z: -score(*z) - RNG.random() * 0.02)
    return [c for _, c in keep], f"还没花够续领、余额只够再试 {lives} 次：只挑近 24 小时做成率 {need:.0%} 以上的矿工家（已等 {h:.1f} 小时，越久越放宽），候选 {len(cands)} → {len(keep)} 个"


def reserve_for(balance, claims, settlements):
    """返回 (这次推理后必须留下的余额, 说明)。平时 max(手续费预留, KEEP_BALANCE)；
    唯一的例外：钱包还欠“领水后的第一笔已结算花费”、并且按平时的留法连最低托管都开不起（典型：只领到 1 FLOP），
    这一笔只留手续费预留，花完以后再按 KEEP_BALANCE 留。"""
    fee = fee_reserve(_LAST_MULT[0])
    keep = max(fee, KEEP_BALANCE)
    CUR_TIGHT[0] = tight_ok(_LAST_MULT[0], balance, CUR_MIN_ESCROW or MIN_ESCROW, claims, settlements)
    CUR_LIFE[0] = lives_left(claims, settlements, balance, _LAST_MULT[0])
    CUR_LAST[0] = not CUR_TIGHT[0] and (last_chance_ok(_LAST_MULT[0], balance, CUR_MIN_ESCROW or MIN_ESCROW, claims, settlements)
                                        or (CUR_LIFE[0] is not None and 1 <= CUR_LIFE[0] <= LIFE_THIN and not CUR_SPEND_ALL
                                            and Decimal(balance) >= (CUR_MIN_ESCROW or MIN_ESCROW) + last_chance_reserve(_LAST_MULT[0])))      # 机会不多：退款那份预留用不上，多出来的用来够到更靠谱的矿工
    if DUE[0] and _LAST_MULT[0]:
        lr = last_chance_reserve(_LAST_MULT[0])
        return lr, f"已经花够续领、又花过 5 以上：接着花能多领 2 倍，只留开通道手续费 {fmt(lr)}"
    if CUR_LAST[0]:
        lr = last_chance_reserve(_LAST_MULT[0])
        return lr, f"余额小、还欠续领花费：只留开通道手续费 {fmt(lr)}，先把续领那笔花出去"
    if CUR_TIGHT[0]:
        tr = tight_reserve(_LAST_MULT[0])
        return tr, (f"余额只差一点：还欠续领花费，按实测手续费只留 {fmt(tr)}（倍数 {fmt(_LAST_MULT[0])}：开通道约 "
                    f"{fmt(OPEN_FEE_TIGHT)} + 万一退款 {fmt(REFUND_FEE_TIGHT)}），先完成续领花费")
    if needs_first_spend(claims, settlements) and balance < (CUR_MIN_ESCROW or MIN_ESCROW) + keep:
        return fee, (f"先花后领：这个钱包还欠领水后的花费，这一笔只留手续费预留 {fmt(fee)}"
                     f"（按倍数 {fmt(_LAST_MULT[0]) if _LAST_MULT[0] else fmt(GAS_REF_MULT) + '（平时）'} 算开通道 + 万一退款）")
    return keep, f"保留余额 {fmt(keep)}（手续费预留 {fmt(fee)}，FLOP_KEEP_BALANCE={fmt(KEEP_BALANCE)}）"


def escrow_for(m, balance):
    """托管 = min(余额 − 手续费预留, 单次上限, SESSION_ESCROW)，向下取到 0.01。
    矿工最低押金高于单次上限 → too_high；高于这次能托管的额度（或额度不到下限 0.5）→ too_poor。"""
    need = to_dec(m.get("min_escrow")) or Decimal(0)
    if SESSION_VIA != "force":
        need = Decimal(0)   # offer 模式：各索引公布的最低押金不可信，以矿工自己签的报价为准（build_candidates 里按报价定托管额）
    cap = min(MAX_ESCROW, SESSION_ESCROW)
    if need > cap:
        return None, "too_high"
    esc = min(balance - CUR_RESERVE, cap).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    if esc < max(need, CUR_MIN_ESCROW or MIN_ESCROW):
        return None, "too_poor"
    return esc, None


def _rank(c):
    """旧的可靠性排序键：24h 成功率 → 24h 结算数 → 延迟。"""
    sr = _rate01(c)
    n = c.get("settled24h")
    lat = c.get("latency_ms")
    return (sr if sr is not None else -1,
            n if isinstance(n, (int, float)) else -1,
            -(lat if isinstance(lat, (int, float)) else 10 ** 9))


def _rate01(c):
    """把 24h 成功率统一成 0~1（有的索引给百分数）。读不到返回 None。"""
    sr = c.get("success_rate")
    if isinstance(sr, bool) or not isinstance(sr, (int, float)):
        return None
    sr = sr / 100 if sr > 1 else sr
    return min(max(sr, 0.0), 1.0)


def order_candidates(cands, settlements):
    """决定本轮尝试矿工的顺序。返回 (排好序的列表, 说明文字)。"""
    if MINER_PICK == "rank":
        return sorted(cands, key=_rank, reverse=True), "按可靠性排序"
    if MINER_PICK == "uniform":
        out = list(cands)
        RNG.shuffle(out)
        return out, "完全随机"
    # 加权随机抽样（不放回）：权重 0.2~1.2，成功率越高越容易被抽到；读不到成功率按 0.5 算。
    # 最近几次用过的矿工权重乘 RECENT_PENALTY，尽量换着用，但候选少时仍可能抽到。
    recent = {s.get("miner") for s in settlements[-RECENT_MINERS:] if s.get("miner")}
    proven = {s.get("miner") for s in settlements if s.get("ok") and s.get("miner")}

    def weight(c):
        r = _rate01(c)
        w = 0.2 + (0.5 if r is None else r)
        if c["miner"] in proven:  # 给你结算成功过的矿工更容易被抽到
            w *= PROVEN_BONUS
        return w * (RECENT_PENALTY if c["miner"] in recent else 1.0)

    keyed = [(RNG.random() ** (1.0 / weight(c)), c) for c in cands]
    keyed.sort(key=lambda x: x[0], reverse=True)
    return [c for _, c in keyed], f"加权随机（结算成功过的矿工 ×{PROVEN_BONUS:g}，最近 {RECENT_MINERS} 次用过的降权）"


_AVAIL = {}


def available_miners():
    """flopscan 上 gateway 实时检测为可用的矿工地址集合（全队共用缓存 AVAIL_CACHE_S）；拿不到返回 None（不影响选矿工）。"""
    if "set" in _AVAIL:
        return _AVAIL["set"]
    p = BASE_DIR / AVAIL_CACHE_NAME

    def age(d):
        try:
            return time.time() - float(d.get("at")) if isinstance(d, dict) and isinstance(d.get("addresses"), list) else None
        except (TypeError, ValueError):
            return None

    d = _safe_json(p, None)
    a = age(d)
    if (a is None or not 0 <= a < AVAIL_CACHE_S) and WORKDIR != BASE_DIR:
        try:
            f = open(BASE_DIR / ".avail-refresh.lock", "a")
        except OSError:
            f = None
        if f:
            with f:
                got = _flock_nb(f)   # fcntl 之外用 msvcrt.locking
                if got:
                    cur = _safe_json(p, None)
                    if age(cur) is not None and 0 <= age(cur) < AVAIL_CACHE_S:
                        d, a = cur, age(cur)
                    else:
                        addrs, checked, off = [], None, 0
                        for _ in range(10):
                            code, x = http_json(f"{EXPLORER_API.rstrip('/')}/miners?availability=available&registration=registered"
                                                f"&limit=1000&offset={off}&sortBy=address&sortOrder=asc", 30)
                            rows = x.get("data") if code == 200 and isinstance(x, dict) else None
                            gw = (x.get("gateway") or {}) if isinstance(x, dict) else {}
                            if not isinstance(rows, list) or gw.get("status") != "checked":
                                addrs = None
                                break
                            checked = gw.get("checkedAt")
                            addrs += [r["address"] for r in rows if isinstance(r, dict) and r.get("address")]
                            if not rows or not (x.get("pagination") or {}).get("hasMore"):
                                break
                            off += len(rows)
                        if addrs:
                            d, a = {"at": time.time(), "checked_at": checked, "addresses": addrs}, 0.0
                            try:
                                tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
                                tmp.write_text(json.dumps(d, separators=(",", ":")), "utf-8")
                                os.replace(tmp, p)
                            except OSError:
                                pass
    _AVAIL["set"] = set(d["addresses"]) if a is not None and 0 <= a < 3 * AVAIL_CACHE_S else None
    return _AVAIL["set"]


_GAS_HIST = []
_FAIL_RESET = []


def failure_reset_at():
    """BASE_DIR/miner-failures-reset.txt 里的时间：这之前记下的“矿工失败”全不算（比如 CLI 太旧那段时间，全是 CLI 的问题）。"""
    if not _FAIL_RESET:
        try:
            _FAIL_RESET.append(parse_time((BASE_DIR / "miner-failures-reset.txt").read_text("utf-8").strip()))
        except OSError:
            _FAIL_RESET.append(None)
    return _FAIL_RESET[0]


def fee_ceiling_at(ts):
    """ts 前后链上倍数超过 CLI 上限吗：那时记下的“矿工失败”其实是 CLI 拒绝开通道，不算。"""
    t = parse_time(ts)
    if not t or CLI_FEE_CEILING <= 0:
        return False
    if not _GAS_HIST:
        _GAS_HIST.append(gas_samples(hours=MINER_COOLDOWN_S / 3600 + 1))
    u = t.timestamp()
    return any(u - 180 <= x <= u + 60 and m > CLI_FEE_CEILING for x, m in _GAS_HIST[0])


def build_candidates(state, balance, settlements, rep):
    """筛出可用矿工，再按 FLOP_MINER_PICK 决定尝试顺序。筛选条件见 miner_filter（白名单/黑名单/隧道/押金/价格/成功率/结算数/报价新鲜度）。"""
    data = load_miners(rep)
    arm = fast_test_arm(balance)
    BARE[0] = bare_arm(balance)
    if BARE[0]:
        arm = FAST[0] = "fast"
        FAST_CAP[0] = Decimal(BARE[0]["top"]).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        rep.add(f"  这一轮不带报价直接开长单：最长 {BARE[0]['window']} 块，押金最多 {fmt(FAST_CAP[0])}")
        if BARE[0]["seat"]:
            _s = seat_candidates(data, balance, state, rep)
            if _s:
                return _s
            BARE[0] = None                 # 这会儿没有快到期的位子：照旧找有空位、有报价的
            arm = fast_test_arm(balance)
    reset = failure_reset_at()
    fails = {k: v for k, v in (state.get("miner_failures") or {}).items()
             if not fee_ceiling_at(v) and not (reset and (parse_time(v) or reset) <= reset)}
    out, too_high, too_poor, cooling = [], 0, 0, 0
    rej = {}
    if SESSION_VIA != "force" and mt_bin():          # 先量一遍全网合适的矿工（速率够的，约 600 家）哪家有空位，全队共用
        _c = read_cache_json(BASE_DIR / "miner-caps.json", {})
        _c = _c if isinstance(_c, dict) else {}
        miner_rooms([m["miner"] for m in data.get("miners", []) if m.get("online") and isinstance(_c.get(m["miner"]), dict) and _int_or(_c[m["miner"]].get("eff")) >= FAST_MIN_RATE])
    for m in data.get("miners", []):
        if not m.get("online"):
            continue
        why = miner_filter(m, "pre")
        if why:
            rej[why] = rej.get(why, 0) + 1
            continue
        esc, why = escrow_for(m, balance)
        if why == "too_high":
            too_high += 1
            continue
        if why == "too_poor":
            too_poor += 1
            continue
        lf = parse_time(fails.get(m["miner"]))
        if lf and now() - lf < timedelta(seconds=MINER_COOLDOWN_S):
            cooling += 1
            continue
        busy_why = miner_busy(m["miner"])
        if busy_why:
            rej["暂时占满（" + {"MinerCapacityFullyReserved": "容量已满", "OfferNonceUsed": "报价被用掉", "CalibrationUnavailable": "校准失效"}.get(busy_why, "没有有效报价") + "）"] = \
                rej.get("暂时占满（" + {"MinerCapacityFullyReserved": "容量已满", "OfferNonceUsed": "报价被用掉", "CalibrationUnavailable": "校准失效"}.get(busy_why, "没有有效报价") + "）", 0) + 1
            continue
        out.append({**m, "escrow": esc})

    out, how = order_candidates(out, settlements)
    if SESSION_VIA != "force":
        # 只留在报价信箱里有新鲜签名报价、报价最低押金 ≤ 这次托管额、并且通过筛选条件的矿工
        # （按随机顺序每 8 个一批并行查报价，凑够 MAX_CANDIDATES 就停）
        picked, no_offer, offer_high, offer_err = [], 0, 0, 0
        i = 0
        # 候选不多（≤ OFFER_DIRECT_MAX）时逐个查这些矿工的报价（几百 KB），否则用整份共用报价缓存（约 5 MB）；
        # 两种方式都是把所有候选比较一遍再挑，结果一样
        _OFFER_DIRECT[0] = WORKDIR != BASE_DIR and len(out) <= OFFER_DIRECT_MAX
        _h = head_est()
        _OFFER_HEAD[0] = _h + OFFER_EXPIRY_MARGIN if _h is not None else None
        cached = _OFFER_DIRECT[0] or shared_offer_rows() is not None
        if _OFFER_DIRECT[0] and mailbox_list() is not None:   # 先在主线程里把共用列表都备好，免得 8 个线程各拉一次
            for u in OFFER_LIST_MIRRORS:
                list_mirror_rows(u)
            for u in OFFER_MIRRORS:
                if u not in OFFER_LIST_MIRRORS and not indexer_down(u):
                    mirror_cover(u)
        while i < len(out) and (cached or len(picked) < MAX_CANDIDATES) and offer_err < 5:
            chunk = out[i:i + 8]
            i += 8
            with ThreadPoolExecutor(max_workers=8) as ex:
                infos = list(ex.map(lambda c: miner_offer_info(c["miner"]), chunk))
            for c, info in zip(chunk, infos):
                if (not cached and len(picked) >= MAX_CANDIDATES) or offer_err >= 5:
                    break
                if info == "err":
                    offer_err += 1
                elif info is None:
                    no_offer += 1
                else:
                    # 托管额 = 报价的最低押金（至少 MIN_ESCROW），向上取到 0.01；余额扣掉必须留下的部分后不够就跳过这个矿工
                    esc = max(info["min_escrow"], CUR_MIN_ESCROW or MIN_ESCROW).quantize(Decimal("0.01"), rounding=ROUND_UP)
                    cap = min(MAX_ESCROW, SESSION_ESCROW)
                    if CUR_HIGH_ESCROW[0] and esc > cap:     # 12-22（opt2）：高押金档
                        cap = CUR_HIGH_ESCROW[0]
                    if FAST_CAP[0] and esc > cap:             # 12-23：高速矿工测试组
                        cap = FAST_CAP[0]
                    if CUR_SPEND_ALL:   # 把钱花掉：托管 = min(余额 − 预留, 每次上限)，不低于报价最低押金；剩下的下一轮接着花
                        spend_cap = min(cap, MT_ESCROW) if mt_bin() else cap   # 12-21 多轮：G_n 做不满的托管只是白付给矿工
                        esc = max(esc, min(balance - CUR_RESERVE, spend_cap).quantize(Decimal("0.01"), rounding=ROUND_DOWN))
                    if esc > cap or esc > balance - CUR_RESERVE:
                        offer_high += 1
                        continue
                    why = miner_filter(make_rec(c, info, esc), "post") or (fleet_excluded(c["miner"]) and "全队连续失败") or house_bad(c.get("endpoint"))
                    if why:
                        rej[why] = rej.get(why, 0) + 1
                        continue
                    picked.append({**c, "offer_min": info["min_escrow"], "model": info["model"], "escrow": esc,
                                   "p": p_success(c["miner"], info.get("rel")), "offer_expiry": info.get("expiry"),
                                   "indexer": info.get("indexer"), "free_slots": info.get("free_slots"),
                                   "max_dur": info.get("max_dur"), "offer_turns": info.get("max_turns"), "offer_age": info.get("age_s")})
        _src = {}
        for x in picked:
            h = str(x.get("indexer") or OFFER_INDEXER).split("//")[-1]
            _src[h] = _src.get(h, 0) + 1
        _src_txt = "、".join(f"{h} {n}" for h, n in _src.items()) or OFFER_INDEXER
        if _MBL.get("by"):
            _src_txt += f"；官方信箱整份 {len(_MBL['by'])} 个矿工、{max(_MBL.get('age') or 0, 0):.0f} 秒前的"
        elif indexer_down(OFFER_INDEXER):
            _src_txt = f"官方报价信箱查不了，改用镜像：{_src_txt}"
        rep.add(f"  报价筛选（{_src_txt}）：有报价、押金够且通过筛选的 {len(picked)} 个，没有报价 {no_offer} 个，"
                f"报价押金高于这次托管（或每次上限 {fmt(min(MAX_ESCROW, SESSION_ESCROW))}）{offer_high} 个" + (f"，查询失败 {offer_err} 次" if offer_err else ""))
        lt = long_test_arm(picked) if picked and mt_bin() else None      # 12-22：长通道小样本测试（默认关）
        if picked and mt_bin():
            picked, _cap_note = mt_apply_caps(picked, balance, lt == "long" or arm == "fast")
            rep.add("  " + _cap_note)
        out = rank_candidates(picked, settlements)
        how = ("按估计成功率加权随机（全队历史 + 链上记录；" +
               (f"花余额：每次托管最多 {fmt(SESSION_ESCROW)}，只看成功率）" if CUR_SPEND_ALL else "还欠续领花费：成功率优先、同样靠谱选押金低的）"))
    avail = available_miners()
    if avail and out:   # flopscan 显示可用的排前面，其余按原顺序跟在后面（不剔除）
        for c in out:
            c["avail"] = c["miner"] in avail
        n_av = sum(1 for c in out if c["avail"])
        out = [c for c in out if c["avail"]] + [c for c in out if not c["avail"]]
        rep.add(f"  flopscan 显示可用的矿工 {len(avail)} 个；候选里 {n_av} 个可用，排在前面先试")
    if SESSION_VIA != "force" and lt:
        if lt == "long":        # 抽中的：寿命长的矿工先试（各自内部顺序不变），都不行再试其余的
            out = [c for c in out if is_long_offer(c)] + [c for c in out if not is_long_offer(c)]
        out = [{**c, "lt": lt} for c in out]
        rep.add(f"  长通道测试：这次分在“{'长通道优先' if lt == 'long' else '照旧'}”组，候选里寿命长的 {sum(1 for c in out if is_long_offer(c))} 个")
    if SESSION_VIA != "force" and arm:
        nf = sum(1 for c in out if is_fast(c))
        if arm == "fast":
            out, nf = fast_order(out)
        out = [{**c, "arm": "bare" if c.get("bare") else "grow" if GROW[0] else arm} for c in out]
        rep.add(f"  高速矿工测试：这次分在“{'高速优先，押金最多 ' + fmt(FAST_CAP[0]) if arm == 'fast' else '照旧'}”组，候选里高速的 {nf} 个")
    rooms = _ROOMS["n"] if SESSION_VIA != "force" and mt_bin() and time.time() - _ROOMS["at"] < ROOM_STALE_S else {}
    if rooms:                  # 有空位的排前面；看着满的不试了（量不到的照旧试）
        full = [c for c in out if rooms.get(c["miner"], 1) < 1]
        out = [c for c in out if rooms.get(c["miner"], 1) >= 1]
        rep.add(f"  链上空位：候选里 {len(out)} 家还有空位，{len(full)} 家占满了，这轮不试")
        if full:
            rej["链上占满"] = len(full)
        ALL_FULL[0] = bool(full) and not out
    out = out[:MAX_CANDIDATES]
    rep.add(f"  候选矿工 {len(out)} 个（押金超过上限 {fmt(MAX_ESCROW)} 的 {too_high} 个，"
            f"余额不够的 {too_poor} 个，冷却中 {cooling} 个），选择方式：{how}")
    if rej:
        rep.add("  筛选条件淘汰：" + "，".join(f"{k} {v}" for k, v in sorted(rej.items(), key=lambda x: -x[1])))
    if out:
        rep.add("  本轮尝试顺序：" + " → ".join(c["name"] + (f"（{c['p']:.0%}，托管 {fmt(c['escrow'])}" + (f"，约 {c['v_est']:.3f} 凭证" if c.get("v_est") is not None else "")
                                                         + ("，可用" if c.get("avail") else "") + "）"
                                                       if "p" in c else ("（可用）" if c.get("avail") else "")) for c in out))
    return out


# ---------------------------------------------------------------- 推理

def refresh_settlements(addr, settlements, rep, state=None):
    """复查最近 7 天还没确认为有效花费的推理：链上已结算就补记（包括 CLI 当时报失败、其实已结算的），并补上凭证增量。"""
    cutoff = now() - timedelta(days=7)
    refund_words = ("expired", "timedout", "timed_out", "refunded", "fraud")
    todo = [s for s in settlements
            if s.get("channel") and not s.get("counts_as_spend")
            and (parse_time(s.get("time")) or cutoff) > cutoff
            and not any(w in str(s.get("channel_state") or "").lower() for w in refund_words)]
    cli_states, changed = None, False
    for s in todo:
        info = explorer_channel(s["channel"])
        if info is None:  # 浏览器读不到，退回 CLI（整轮只查一次）
            if cli_states is None:
                cli_states = {str(c.get("channel_id", "")).lower(): ch_state(c)
                              for c in (list_channels(addr, True) or [])}
            st = cli_states.get(s["channel"].lower())
            paid = bool(st and "settled" in st)
        else:
            st = str(info.get("status") or "").lower() or None
            paid = chan_paid(info)
            if st:
                s.pop("payment_unknown", None)
        if not st:
            continue
        s["channel_state"], changed = st, True
        if not paid:
            continue
        s["counts_as_spend"] = True
        if info:
            mp = to_dec(info.get("minerPaid"))
            if mp is not None:
                s["minerPaid"] = str(mp / UNIT)
            s["cooperative"] = bool(info.get("cooperative"))
            s["settle_tx"] = s.get("settle_tx") or (info.get("settlement") or {}).get("extrinsicHash")
        if s.get("ok"):
            rep.add(f"结算确认：通道 {s['channel']} 已 settled")
        else:
            s["ok"], s["settled_late"] = True, True
            if state is not None:
                state.get("miner_failures", {}).pop(s.get("miner"), None)
            rep.add(f"结算确认：通道 {s['channel']} 当时 CLI 报失败，链上其实已结算，补记为成功"
                    f"（矿工 {s.get('miner_name')} 不再冷却）")

    last = next((s for s in reversed(settlements) if s.get("ok")), None)  # 最近一笔成功的推理
    if last and last.get("ok") and last.get("voucher_delta") is None and last.get("voucher_before") is not None:
        v, before = voucher_total(addr), to_dec(last["voucher_before"])
        if v is not None and before is not None and v > before:
            last["voucher_delta"], changed = str(v - before), True
    if changed:
        save_json(SETTLEMENTS, settlements)


def count_today(settlements):
    """北京时间今天成功的推理次数（时间读不出的记录不算，避免崩溃）。"""
    today = now().date()
    n = 0
    for s in settlements:
        t = parse_time(s.get("time"))
        if s.get("ok") and t and t.astimezone(CST).date() == today:
            n += 1
    return n


def held_no_more(state, claims, settlements):
    """之前记着“余额小、已经花够，先攒着”，现在又欠续领花费了（= 新领到了水）：不用再等。"""
    return bool(state and "先攒着" in str(state.get("infer_retry_why") or "")
                and (spend_gap(claims, settlements) > 0 or refill_window(claims) is False))


def wait_for_slot(state, rep):
    """上一轮推理没成功时会记下“多久之后再试”；没到时间返回 False。其它时候有钱就推理，不等。"""
    ra = parse_time(state.get("infer_retry_after"))
    if ra and now() < ra:
        rep.add(f"推理：上一轮没推理成功（{state.get('infer_retry_why') or '原因见上一轮报告'}），{cst(ra)} 后再试")
        return False
    return True


PAID_REJECTS = ("MinerCapacityFullyReserved", "OfferNonceUsed", "CalibrationUnavailable")  # 开通道交易上链后才被拒：白付约 0.012 手续费
MINER_BUSY_WAIT = {"MinerCapacityFullyReserved": 30 * 60, "OfferNonceUsed": 5 * 60, "no live signed offer": 2 * 60,
                   "CalibrationUnavailable": 24 * 3600}   # 矿工校准失效（flopscan 显示 Invalidated）：结算不了，24 小时别选


OPEN_GONE = {"used": ("OfferNonceUsed", 2 * 60, "报价刚被别人用掉"), "full": ("MinerCapacityFullyReserved", 5 * 60, "矿工满了"),
             "no_cap": ("CalibrationUnavailable", 3600, "矿工的校准失效了"), "offer_expiring": (None, None, "报价快到期"),
             "seat_timeout": ("SeatGone", 90, "空位刚被别人占了，等不到"), "seat_no_cap": ("CalibrationUnavailable", 3600, "矿工的校准失效了"), "seat_policy": ("BareTooLong", 3600, "这家只接更短的单子"), "seat_rate": (None, None, "矿工的速率变高了，这笔押金不够"),
             "seat_unread": (None, None, "占位记录读不到"), "seat_no_key": (None, None, "不知道这家的公钥"), "seat_err": (None, None, "链上读不到")}


def _busy_file(miner):
    return BASE_DIR / ".miner-busy" / f"{re.sub(r'[^A-Za-z0-9]', '', str(miner))}.json"


def outsiders_full(msg):
    """12-31：矿工只给自己名单里的钱包留名额，名单外的满了：通道已经开了、手续费白付。一小时内全队都别再去这一台。"""
    return "outside the list" in str(msg or "")


def probe_pause(why):
    """12-31：探活没通过、而且是矿工那边的原因：全队多少秒内不用再去问。连不上、超时可能只是这个钱包的线路，不算（返回 0）。"""
    for k, sec in (("已退役", 6 * 3600), ("对不上", 3600), ("不是报价里的", 600), ("ready=false", 180)):
        if k in str(why or ""):
            return sec
    return 0


def mark_miner_busy(miner, kind, seconds=None):
    """记下“这个矿工暂时用不了”（所有钱包共享）：容量已满 30 分钟、报价 nonce 被用掉 5 分钟、没有有效报价 10 分钟。
    seconds 给了就按它（链上查到最早的预留什么时候到期时用）。"""
    try:
        p = _busy_file(miner)
        p.parent.mkdir(exist_ok=True)
        save_json(p, {"until": iso(later(now(), seconds or MINER_BUSY_WAIT.get(kind, 600))), "why": kind})
    except OSError:
        pass  # 只是为了少白付手续费，写不进去不影响功能


def miner_busy(miner):
    """这个矿工是否在“暂时用不了”的时间里。返回原因或 None。不联网。
    12-31：“容量已满”一标就是半小时，可位子几分钟就会空出来；标记之后又量过、量到有空位的，不算数。"""
    p = _busy_file(miner)
    d = _safe_json(p, None)
    until = parse_time(d.get("until")) if isinstance(d, dict) else None
    if not until or now() >= until:
        return None
    if d.get("why") == "MinerCapacityFullyReserved" and _ROOMS["n"].get(miner, 0) >= 1:
        try:
            if _ROOMS["at"] > p.stat().st_mtime + 2:
                return None
        except OSError:
            pass
    return d.get("why")


_ROOMS = {"at": 0.0, "n": {}}                 # 最近一次量到的空位（miner_rooms）


def try_miner_lock(miner, slots=1):
    """同一时间最多让 slots 个钱包对同一矿工开通道（默认 1 个），避免报价 nonce 撞车、矿工容量被占满。
    拿到锁返回 (打开的文件（关闭即释放）, 第几个名额)，拿不到返回 (None, 0)。"""
    d = BASE_DIR / ".miner-locks"
    d.mkdir(mode=0o700, exist_ok=True)
    base = re.sub(r"[^1-9A-HJ-NP-Za-km-z]", "_", str(miner))[:64]
    for i in range(max(1, slots)):
        f = open(d / (base if i == 0 else f"{base}.{i + 1}"), "a+")
        if _try_lock(f):
            return f, i + 1
        f.close()
    return None, 0


SEAT_RUN_MAX = 4               # 同一个矿工上，这台电脑最多几个钱包一起做长单


def seat_locks(m, n=1):
    """等位子要拿的锁：[(文件, 什么时候放)]；有一把拿不到返回 None。"open" = 通道开成就放，"end" = 这一单结束才放。"""
    a, _i = try_miner_lock(f"{m['miner']}_seat", n)
    if not a:
        return None
    h, out = house_key(m.get("endpoint")), [(a, "open")]
    ru = bare_rules().get(h) or {}
    gd = max(_int_or(ru.get("good")), _int_or(ru.get("full")))
    # 01-02：有的矿工让你做上百轮、最后不结算，第一条还没落账就又放进去好几条。
    #   没结算过的同时只放 1 条，结算过 1–2 条的放 2 条，3–5 条的放 4 条；占到这一单落账为止
    room = 1 if gd < 1 else 2 if gd < 3 else 4 if gd < 6 else 0
    if h and room:
        b, _i = try_miner_lock("house_" + re.sub(r"[^a-z]", "x", h)[:20] + hashlib.sha256(h.encode()).hexdigest()[:16].replace("0", "g"), room)
        if not b:
            for x in out:
                x[0].close()
            return None
        out.append((b, "end"))
    return out


def seat_ready(c):
    """这个候选现在去不去得了：把真正开单时要拿的锁（等位子、没做成过的家先派一个、同一矿工最多几个）都试拿一遍，马上放掉。"""
    w = seat_locks(c, max(1, _int_or(c.get("free"))))
    if w is None:
        return False
    f, _i = try_miner_lock(c["miner"], SEAT_RUN_MAX)
    for x in w:
        x[0].close()
    if f:
        f.close()
    return bool(f)


EMPTY_NEW_P = 0.1          # 没做成过的家的白空位，几成的机会去探一次


def seat_pick(rows, k=6):
    """从排好分的候选里挑这个钱包真去得了的，已经有人在等的不放进来。没做成过的家排最后：位子白白空着多半有原因，只在别的都去不了时十次放行一次去探路。"""
    ru = bare_rules()

    def unknown(c):
        r = ru.get(house_key(c.get("endpoint"))) or {}
        return not (_int_or(r.get("good")) + _int_or(r.get("full")) > _int_or(r.get("bad")))
    known = any(_int_or((r or {}).get("good")) for r in ru.values() if isinstance(r, dict))      # 刚开始用、还没有一家做成过：都可以去试（每家同时只放一条）
    out, try_new = [], RNG.random() < EMPTY_NEW_P
    for _s, c in sorted(rows, key=lambda z: (unknown(z[1]), -z[0])):
        if len(out) >= k or known and unknown(c) and (out or not try_new):
            break
        if seat_ready(c):
            out.append(c)
    return out


def seat_unlock(waits, path, t0):
    """后台看着：通道开成就把“等位子”的锁放掉。“这一家同时只放几条”的锁（end）不在这里放，这一单落账后主流程会全部关掉。"""
    left, opened = [x for x in waits if x[1] != "end"], None
    while left and time.time() - t0 < 6 * 3600:
        time.sleep(3)
        if all(x[0].closed for x in left):
            return
        try:
            if path.stat().st_mtime < t0:
                continue
            s = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if s.get("open_tx_ok") and opened is None:
            opened = time.time()
        for x in list(left):
            # 2027-01-01：有的矿工链上有空位、开了却不接（自己限了条数），几个钱包会接连撞上去。第 1 轮做完、或者开成 90 秒以后再放下一个来
            if opened is not None and (_int_or(s.get("turns")) >= 1 or time.time() - opened >= 90) if x[1] == "open" else x[1] == "turns" and _int_or(s.get("turns")) >= 5:
                x[0].close()
                left.remove(x)


def miner_lock_slots(m):
    """这个候选矿工同一时间能让几个钱包一起用。按需报价的镜像（hayesfloptribe）每次按矿工查都现签一个新 nonce，
    几个钱包同时用不会撞 nonce：最多 ONDEMAND_MINER_SLOTS 个，镜像报了空闲容量且更少的按空闲容量（至少 1 个）。
    其余报价（官方信箱、flopmesh 等是矿工自己发的同一批报价）同一时间只让一个钱包用。"""
    if m.get("indexer") not in OFFER_LIST_MIRRORS:
        return 1
    fs = m.get("free_slots")
    if isinstance(fs, int) and not isinstance(fs, bool) and fs < ONDEMAND_MINER_SLOTS:
        return max(1, fs)
    return max(1, ONDEMAND_MINER_SLOTS)


def fee_multiplier():
    """链上当前的手续费倍数（TransactionPayment.NextFeeMultiplier，FixedU128）；读不到返回 None。"""
    code, d = http_json_retry(HTTP_RPC, 30, {"jsonrpc": "2.0", "id": 1, "method": "state_getStorage", "params": [FEE_MULT_KEY]})
    v = d.get("result") if code == 200 and isinstance(d, dict) else None
    if not isinstance(v, str) or not v.startswith("0x") or len(v) != 34:
        return None
    try:
        return Decimal(int.from_bytes(bytes.fromhex(v[2:]), "little")) / Decimal(10 ** 18)
    except ValueError:
        return None


def fee_gate(state, rep, live=False):
    """开通道前查手续费倍数：超过 MAX_FEE_MULT → 记下 FEE_HIGH_WAIT_S 后再试，返回 None（本轮不开）；
    否则返回倍数。读不到时返回 0（按平时处理，只提示）——存储键将来如果变了，不至于让推理永远停住。"""
    if live:
        mult = fee_multiplier()
        gas_record(mult)
    else:
        mult = fee_multiplier_cached()
    if mult is None:
        rep.add("  ⚠ 读不到链上手续费倍数，按平时的费率继续")
        return Decimal(0)
    _LAST_MULT[0] = mult
    if CLI_FEE_CEILING > 0 and mult > CLI_FEE_CEILING:
        retry_later(state, rep, f"链上手续费倍数 {mult:.1f} 超过官方 CLI 的上限 {CLI_FEE_CEILING:g} 倍，CLI 会拒绝开通道；"
                                f"等倍数回到 {CLI_FEE_CEILING:g} 以下", FEE_CEILING_WAIT_S)
        return None
    if MAX_FEE_MULT > 0 and mult > MAX_FEE_MULT:
        retry_later(state, rep, f"链上手续费太高（费率倍数 {mult:.1f}，平时 4–6，上限 {MAX_FEE_MULT:g}；"
                                f"现在开一次通道光手续费约 {fmt((OPEN_FEE_PER_MULT * mult).quantize(Decimal('0.01')))} FLOP），先不开通道",
                    FEE_HIGH_WAIT_S)
        return None
    return mult


def retry_later(state, rep, why, wait=None):
    """这一轮没推理成功：过 INFER_RETRY_S 秒再试，免得每分钟都把同样失败的矿工再撞一遍（花零头时隔 LEFTOVER_RETRY_S）。"""
    if wait is None:
        wait = LEFTOVER_RETRY_S if CUR_LEFTOVER[0] else INFER_RETRY_S
    until = later(now(), wait)
    state["infer_retry_after"], state["infer_retry_why"] = iso(until), why
    save_json(STATE, state)
    rep.add(f"推理：{why}；{cst(until)} 后再试")


def infer_done(state):
    """推理成功：清掉“过一阵再试”，余额还够（比如超过了单次托管上限）下一轮就接着花。"""
    state.pop("infer_retry_after", None)
    state.pop("infer_retry_why", None)
    save_json(STATE, state)


CUR_LEFTOVER = [False]   # 本轮是不是在花续领之后剩下的零头


def _leftover_slot():
    """全队零头推理限速：最近 60 秒里开始的零头推理不到 LEFTOVER_PER_MIN 个才放行（记在 BASE_DIR/leftover-slots.json）。"""
    p = BASE_DIR / "leftover-slots.json"
    try:
        f = open(BASE_DIR / ".leftover-slots.lock", "a")
    except OSError:
        return True
    with f:
        _flock_block(f)   # fcntl 之外用 msvcrt.locking
        t = time.time()
        d = _safe_json(p, [])
        recent = [x for x in (d if isinstance(d, list) else []) if isinstance(x, (int, float)) and 0 <= t - x < 60]
        if len(recent) >= LEFTOVER_PER_MIN:
            return False
        try:
            p.write_text(json.dumps(recent + [t]), "utf-8")
        except OSError:
            pass
        return True


def _leftover_maybe(state, claims):
    """不联网的预判：上次状态里的余额还够再花一笔零头吗（读不到就当可能够，让后面联网再看）。"""
    if not SPEND_LEFTOVER or leftover_tries_left(state, claims) <= 0:
        return False
    st = _safe_json(BASE_DIR / "status" / f"{wallet_name(WORKDIR)}.json", None) if WORKDIR != BASE_DIR else None
    bal = to_dec(st.get("balance")) if isinstance(st, dict) else None
    if bal is None:
        return True
    g = gas_samples(hours=0.5)
    return leftover_possible(state, claims, bal, g[-1][1] if g else None)


_SLOT = [None]
_SLOT_YIELD = [0]   # 这次没抢名额是因为让给排队做续领花费的钱包：排队的个数

# 领水后那笔续领花费（矿工实得 ≥ 0.425）优先：还欠这笔的钱包抢不到推理名额时，在 BASE_DIR/.first-spend-wait/ 留个记号；
# 已经花够、在继续花的钱包看到有人排队，就给它们留出空名额，自己先不推理。
FIRST_WAIT_S = 300                                                   # 记号多久内算“还在排队”
EXTRA_MIN_SLOTS = max(0, int(os.environ.get("FLOP_EXTRA_MIN_SLOTS", "0")))  # 有人排队时，已花够的钱包最少还能占几个名额（0 = 全让）
FIRST_PRIORITY = os.environ.get("FLOP_FIRST_SPEND_PRIORITY", "1") != "0"


def first_spend_waiting(sub=".first-spend-wait"):
    """最近 FIRST_WAIT_S 秒里抢不到名额、排队等着做续领花费的钱包数（不算自己）。"""
    t, n, me = time.time(), 0, wallet_name(WORKDIR)
    try:
        for p in (BASE_DIR / sub).iterdir():
            try:
                if p.name != me and 0 <= t - p.stat().st_mtime < FIRST_WAIT_S:
                    n += 1
            except OSError:
                continue
    except OSError:
        return 0
    return n


def first_wait_mark(on):
    """排队记号：on=True 记上（刷新时间），False 去掉。窗口里的钱包另外在 .urgent-spend-wait/ 也记一份。"""
    for sub in ((".first-spend-wait", ".urgent-spend-wait") if URGENT[0] or not on else (".first-spend-wait",)):
        p = BASE_DIR / sub / wallet_name(WORKDIR)
        try:
            if on:
                p.parent.mkdir(mode=0o700, exist_ok=True)
                p.touch()
            elif p.exists():
                p.unlink()
        except OSError:
            pass


def slots_to_leave(first):
    """要给别人留几个空名额：窗口里的钱包不用留；其他还欠续领花费的给窗口里的留；其余的给所有排队的留。"""
    if URGENT[0] or not FIRST_PRIORITY:
        return 0
    return min(first_spend_waiting(".urgent-spend-wait" if first else ".first-spend-wait"), max(0, SESSION_SLOTS - EXTRA_MIN_SLOTS))


def first_affordable_maybe(claims, settlements):
    """不联网的预判：按上一轮记下的余额和最近的手续费倍数，这个钱包付得起续领那一笔吗（读不到就当付得起）。
    付不起的不排队，免得空占着让出来的名额。"""
    st = _safe_json(BASE_DIR / "status" / f"{wallet_name(WORKDIR)}.json", None) if WORKDIR != BASE_DIR else None
    bal = to_dec(st.get("balance")) if isinstance(st, dict) else None
    if bal is None:
        return True
    _lt, _ut = parse_time((claims.get("last_success") or {}).get("time")), parse_time(st.get("updated_at"))
    if _lt and (not _ut or _ut < _lt):
        return True                                              # 状态里的余额是领水之前的：钱已经到了
    g = gas_samples(hours=0.5)
    mult = g[-1][1] if g else None
    esc, _ = min_escrow_for(claims, settlements)
    res = tight_reserve(mult) if mult and Decimal(mult) <= TIGHT_MAX_MULT else fee_reserve(mult or GAS_REF_MULT)
    if mult and last_chance_ok(mult, bal, esc, claims, settlements):
        return True
    return bal >= esc + res


def session_slot(first=True):
    """抢一个全队推理名额（BASE_DIR/.session-slots/ 下的文件锁，进程退出自动释放）。不限名额或抢到返回 True。
    first=False（已经花够续领、在继续花的钱包）：空名额要比排队做续领花费的钱包数多，才拿一个。"""
    _SLOT_YIELD[0] = 0
    if SESSION_SLOTS <= 0 or WORKDIR == BASE_DIR:
        return True
    d = BASE_DIR / ".session-slots"
    try:
        d.mkdir(mode=0o700, exist_ok=True)
    except OSError:
        return True
    leave = slots_to_leave(first)
    got = []
    for i in RNG.sample(range(SESSION_SLOTS), SESSION_SLOTS):
        try:
            f = open(d / f"{i}.lock", "a+")
        except OSError:
            continue
        try:
            ok = _try_lock(f)
        except OSError:
            ok = False
        if not ok:
            f.close()
            continue
        got.append(f)
        if len(got) > leave:
            break
    if len(got) > leave:
        _SLOT[0] = got.pop()
        for f in got:          # 数空名额时临时锁住的，马上放掉
            f.close()
        return True
    for f in got:
        f.close()
    _SLOT_YIELD[0] = leave if got else 0   # 有空名额但都留给了排队的；一个空的都没有就是名额满了
    return False


_SCAN = [None]
CH_CHECK_S = 1800      # 名额满的时候，隔这么久才去读一次通道列表（回收到期的托管），其余时候直接结束本轮


def slots_free():
    """现在空着几个推理名额（逐个试着锁一下马上放掉）。不限名额返回 None。"""
    if SESSION_SLOTS <= 0 or WORKDIR == BASE_DIR:
        return None
    d, n = BASE_DIR / ".session-slots", 0
    try:
        d.mkdir(mode=0o700, exist_ok=True)          # 12-29：全新的电脑上还没有这个目录，不建的话会当成“名额已满”，永远不开始推理
    except OSError:
        return None
    for i in range(SESSION_SLOTS):
        try:
            f = open(d / f"{i}.lock", "a+")
        except OSError:
            continue
        try:
            n += bool(_try_lock(f))
        except OSError:
            pass
        finally:
            f.close()
    return n


def scan_ticket(first, take=True):
    """12-23：找矿工之前先看名额。以前名额满着也先花几分钟拉报价、筛矿工，最后才发现没名额，把留给领水的位置全占了。
    空名额（扣掉要让给排队钱包的）是 0 就返回 False；同时在找矿工的钱包也最多比空名额多 1 个。take=False 只看不占。"""
    n = slots_free()
    if n is None:
        return True
    leave = slots_to_leave(first)
    _SLOT_YIELD[0] = leave if n else 0
    if n <= leave:
        return False
    if not take or _SCAN[0] is not None:
        return True
    for i in range(n - leave + 1):
        try:
            f = open(BASE_DIR / ".session-slots" / f"scan-{i}.lock", "a+")
        except OSError:
            continue
        try:
            if _try_lock(f):
                _SCAN[0] = f
                return True
        except OSError:
            pass
        f.close()
    return False


def _scan_done():
    if _SCAN[0] is not None:
        try:
            _SCAN[0].close()
        except OSError:
            pass
        _SCAN[0] = None


def inference_flow(addr, state, settlements, rep):
    try:
        return _inference_flow(addr, state, settlements, rep)
    finally:
        _scan_done()
        if _SLOT[0] is not None:
            try:
                _SLOT[0].close()
            except OSError:
                pass
            _SLOT[0] = None


def _inference_flow(addr, state, settlements, rep):
    """有钱就推理：可用余额 ≥ 托管下限 + 必须留下的余额（见 reserve_for）时，按矿工报价的最低押金开一条通道。"""
    global CUR_RESERVE, CUR_MIN_ESCROW, CUR_SPEND_ALL
    CUR_SPEND_ALL = False
    CUR_HIGH_ESCROW[0] = None      # 每轮重算
    CUR_LEFTOVER[0] = False
    state.pop("next_infer_after", None)  # 旧版本的“2–4 小时随机间隔”，作废
    if INFER_PER_DAY == 0:
        rep.add("推理：已关闭（FLOP_INFER_PER_DAY=0），只领水")
        return False
    if INFER_PER_DAY is not None:
        done = count_today(settlements)
        if done >= INFER_PER_DAY:
            rep.add(f"推理：今天（北京时间）已成功 {done} 次，达到上限 {INFER_PER_DAY}，本轮不推理")
            return False

    try:   # 先看阶段（不联网）：还没领到水、或第一次领水后花费已够的钱包不用推理，也不用查手续费和通道
        _claims0 = load_json(CLAIMS, {})
    except ValueError:
        _claims0 = {}
    _stage0, _ = wallet_stage(_claims0, settlements, state)
    if _stage0 == "new":
        rep.add("推理：还没领到第一次水，先不推理")
        return False
    if _stage0 == "s1" and spend_gap(_claims0, settlements) <= 0 and not _leftover_maybe(state, _claims0):
        rep.add("推理：第一次领水后的花费已经够了，剩下的不够再开一笔（或这次领水后已试满），等冷却结束第二次领水")
        return False

    if held_no_more(state, _claims0, settlements):
        state.pop("infer_retry_after", None)
        state.pop("infer_retry_why", None)
    if not wait_for_slot(state, rep):
        return False
    _win, _owe = refill_window(_claims0), spend_gap(_claims0, settlements) > 0
    _afford = FIRST_PRIORITY and first_affordable_maybe(_claims0, settlements)
    URGENT[0] = bool(_afford and _owe and _win is True)
    first = _afford and ((_owe and _win is not False) or ip_hungry())      # 过线的钱包花了也领不到：不再占优先
    if URGENT[0]:
        rep.add("推理：还在续领窗口里、还欠续领那一笔：优先做，用普通矿工做一笔小单")
    have_slot = [False]

    no_slot = [False]

    def grab_slot():
        """开通道前一刻才占全队推理名额（12-20 改：以前一进来就占，找矿工那 20 秒也占着，实测 22 个名额里只有约 11 个真在推理）。"""
        if have_slot[0]:
            return True
        ok_ = not no_slot[0] and session_slot(first)
        if not ok_ and not no_slot[0]:      # 别的钱包数空名额时会锁住一瞬间：再试一次
            time.sleep(0.5)
            ok_ = session_slot(first)
        if not ok_:
            if first:
                first_wait_mark(True)
                retry_later(state, rep, f"全队同时在推理的已有 {SESSION_SLOTS} 个，排队等名额（空出的名额优先给还欠续领花费、或同 IP 一天没出凭证的钱包）",
                            RNG.randint(45, 90))
            elif _SLOT_YIELD[0]:
                retry_later(state, rep, f"有 {_SLOT_YIELD[0]} 个钱包在排队做领水后那笔续领花费（0.425），空出的名额先让给它们，这次先不推理",
                            RNG.randint(120, 240))
            else:
                retry_later(state, rep, f"全队同时在推理的已有 {SESSION_SLOTS} 个（留几个并发给领水和检查），这次先不推理",
                            RNG.randint(60, 150))
            return False
        have_slot[0] = True
        _scan_done()
        if first:
            first_wait_mark(False)
        return True

    def drop_slot():
        """12-31：这家没开成、要接着找下一家的时候先把名额放掉（真要开时再拿）。以前一直占着，线路慢的电脑一找就是几分钟，50 个名额里有近 20 个空占。"""
        if have_slot[0] and _SLOT[0] is not None:
            try:
                _SLOT[0].close()
            except OSError:
                pass
            _SLOT[0], have_slot[0] = None, False

    _full = not scan_ticket(first, take=False)
    _cc = parse_time(state.get("ch_checked"))
    _cc_new = bool(_cc) and timedelta(0) <= now() - _cc < timedelta(seconds=CH_CHECK_S)
    if _cc_new and small_hold(_claims0, settlements, _status_balance()):   # 通道列表刚看过（没有要回收的托管）：直接攒着
        retry_later(state, rep, SMALL_HOLD_WHY.format(fmt(_status_balance()), fmt(small_stop())), 3600)
        return False
    if _full and _cc_new:
        no_slot[0] = True
        return grab_slot()          # 只为了记下“没名额，过一会儿再试”
    open_ch = list_channels(addr, False)
    if open_ch is not None:
        state["ch_checked"] = iso(now())
    if open_ch is None:
        rep.add("推理：读不到通道列表，为避免同时开两条通道，本轮不推理")
        return False
    SIDE_IDS[0] = frozenset()
    if open_ch:
        open_ch = reclaim_channels(addr, open_ch, rep)
    stuck = [c for c in open_ch if channel_stuck(c)]
    live = [c for c in open_ch if not channel_stuck(c)]
    if live:
        ids = "、".join(f"{c.get('channel_id')}（{ch_state(c)}）" for c in live)
        if not side_ok(_status_balance(), len(live)):
            rep.add(f"推理：还有进行中的通道 {ids}，等它结算或退款后再开新通道")
            return False
        SIDE_IDS[0] = frozenset(str(c.get("channel_id") or "").lower() for c in live)
        rep.add(f"  上一单留下的通道 {ids} 还没到期，押金到期会自动退；余额还多，先接着开下一单")
    if stuck:
        locked = sum((raw_to_flop(c.get("_escrow_raw") or c.get("escrow")) or Decimal(0)) for c in stuck)
        rep.add(f"  ⚠ 有 {len(stuck)} 条通道已过期但还没回收（{'、'.join(str(c.get('channel_id')) for c in stuck)}），"
                f"锁住约 {fmt(locked)} FLOP 托管。可以手动运行 reclaim 命令重试（先加 --dry-run 看看）")
        if len([c for c in stuck if not c.get("_small")]) >= MAX_STUCK or len(stuck) >= MAX_STUCK + 8:
            rep.add(f"推理：卡住的通道已有 {len(stuck)} 条（上限 {MAX_STUCK}），先停止开新通道，避免继续锁钱")
            return False

    if not scan_ticket(first):
        no_slot[0] = True
        return grab_slot()
    balance = get_balance(addr)
    if balance is None:
        rep.add("推理：余额读取失败，本轮不推理")
        return False
    mult = fee_gate(state, rep)
    if mult is None:
        return False
    try:
        claims_now = load_json(CLAIMS, {})
    except ValueError:
        claims_now = {}
    stage, _done2 = wallet_stage(claims_now, settlements, state)
    if stage == "new":
        rep.add("推理：还没领到第一次水，先不推理")
        return False
    if small_hold(claims_now, settlements, balance):
        retry_later(state, rep, SMALL_HOLD_WHY.format(fmt(balance), fmt(small_stop())), 3600)
        return False
    CUR_LEFTOVER[0] = spend_gap(claims_now, settlements) <= 0 and not spend_all_rule(stage, balance)
    if CUR_LEFTOVER[0] and not leftover_possible(state, claims_now, balance, mult):
        CUR_LEFTOVER[0] = False
        rep.add(f"推理：续领条件已满足；余额 {fmt(balance)} 减去手续费预留不够再开一笔"
                + ("（这次领水后零头推理已试满）" if leftover_tries_left(state, claims_now) <= 0 else "")
                + "，等冷却结束续领")
        return False
    CUR_SPEND_ALL = spend_all_rule(stage, balance) and not (small_stop() > 0 and balance < small_stop() and grow_cap(balance) is None)   # 余额小：只押最低的
    CUR_MIN_ESCROW, floor_why = min_escrow_for(claims_now, settlements)
    CUR_RESERVE, reserve_why = reserve_for(balance, claims_now, settlements)
    if CUR_LEFTOVER[0] and not _leftover_slot():
        CUR_LEFTOVER[0] = False
        retry_later(state, rep, f"零头推理排队（全队每分钟最多 {LEFTOVER_PER_MIN} 个，避免一起抢同几个矿工），这次不算一轮",
                    RNG.randint(180, 1200))
        return False
    if CUR_LEFTOVER[0]:
        leftover_note_try(state, claims_now)
        save_json(STATE, state)
        CUR_SPEND_ALL, CUR_MIN_ESCROW = True, LEFTOVER_MIN_ESCROW
        CUR_RESERVE = fee_reserve(mult or GAS_REF_MULT)
        reserve_why = (f"续领条件已满足：剩下的也花掉（持有不算代金券），托管 = 余额 − 手续费预留 {fmt(CUR_RESERVE)}；"
                       f"这次领水后第 {LEFTOVER_MAX_TRIES - leftover_tries_left(state, claims_now)}/{LEFTOVER_MAX_TRIES} 轮")
    elif CUR_SPEND_ALL:
        reserve_why = (f"第二次领水后钱多：分几次花（每次托管最多 {fmt(SESSION_ESCROW)}，剩下的下一轮接着花），"
                       f"选成功率最高的矿工；" + reserve_why)
    CUR_HIGH_ESCROW[0] = high_escrow_cap(claims_now, settlements, balance) if (CUR_SPEND_ALL and mt_bin() and not URGENT[0]) else None
    if CUR_HIGH_ESCROW[0]:
        reserve_why += (f"；上次领水后托管累计 {fmt(cycle_escrow(claims_now, settlements))}，没到 {fmt(MT_CYCLE_ESCROW)}："
                        f"可以用最低押金到 {fmt(CUR_HIGH_ESCROW[0])} 的矿工（速率更高；续领 = 2 × 托管累计）")
    if floor_why and not CUR_LEFTOVER[0]:
        reserve_why = floor_why + "；" + reserve_why
    if balance < CUR_MIN_ESCROW + CUR_RESERVE and mult \
            and max_affordable_mult(balance, CUR_MIN_ESCROW) >= GAS_LOW_MULT:
        retry_later(state, rep, f"手续费倍数 {mult:.1f} 下这个钱包付不起（余额 {fmt(balance)}，托管 {fmt(CUR_MIN_ESCROW)}），"
                                f"要等倍数降到 {fmt(max_affordable_mult(balance, CUR_MIN_ESCROW))} 以下",
                    FEE_HIGH_WAIT_S)
        return False
    if balance < CUR_MIN_ESCROW + CUR_RESERVE:
        rep.add(f"推理：余额 {fmt(balance)} FLOP 不足（至少需要 {fmt(CUR_MIN_ESCROW + CUR_RESERVE)} = 托管下限 {fmt(CUR_MIN_ESCROW)} + 留下 {fmt(CUR_RESERVE)}）；{reserve_why}")
        return False

    _tw, _tf = tip_market()
    _tc = tip_cfg()
    _tcap = _tc["max"]
    if _tf is not None and _tf >= _tc["max"] and tip_look():
        _tw, _tf = tip_market()
    if _tf is not None and _tf >= _tcap:
        retry_later(state, rep, f"链上拥堵：现在开通道要付 {fmt(_tf)} 以上的小费才进得去，超过上限 {fmt(_tcap)}，先不开（没花钱）", RNG.randint(150, 400))
        return False
    _t_scan = time.time()
    cands = build_candidates(state, balance, settlements, rep)
    rep.add(f"  找矿工用时 {time.time() - _t_scan:.0f} 秒")
    _gb = grow_big_only(claims_now, settlements, balance)
    if _gb:
        cands = [c for c in cands if Decimal(str(c.get("escrow") or 0)) >= _gb]
        if not cands:
            state.pop("no_cand_since", None)
            retry_later(state, rep, f"养大：已经花够续领，这次没有押金 {fmt(_gb)} 以上的合适矿工，先攒着", RNG.randint(1500, 3000))
            return False
        rep.add(f"  养大：已经花够续领，只开押金 {fmt(_gb)} 以上的大单，候选 {len(cands)} 个")
    life = CUR_LIFE[0] if CUR_LIFE[0] is not None and CUR_LIFE[0] <= 6 else None
    if cands and life is not None:
        cands, _lw = life_pick(cands, life, claims_now, state, balance, mult)
        if _lw:
            rep.add("  保命：" + _lw)
        if not cands:
            state.pop("no_cand_since", None)
            retry_later(state, rep, f"保命：余额只够再试 {life} 次，这会儿没有够靠谱的矿工，先等等", RNG.randint(900, 1800))
            return False
    if not cands and ALL_FULL[0]:
        state.pop("no_cand_since", None)
        retry_later(state, rep, "合适的矿工现在都占满了，等空位", RNG.randint(100, 240))
        return False
    if not cands:
        state.setdefault("no_cand_since", iso(now()))
        retry_later(state, rep, "没有可用的候选矿工（索引不可用、都在冷却、押金过高或余额不够）")
        return False
    state.pop("no_cand_since", None)
    prompts = load_prompts(rep)
    rep.add(f"  可用余额 {fmt(balance)} FLOP，这次托管 {fmt(cands[0]['escrow'])} FLOP"
            f"（{'矿工报价的最低押金，余额另留 ' + fmt(CUR_RESERVE) + '：' + reserve_why if SESSION_VIA != 'force' else '余额 − ' + fmt(CUR_RESERVE)}）")

    fails, attempted, busy, paid = 0, False, 0, 0
    idx_err = 0
    # 余额紧、还欠续领花费的钱包：白付一次手续费（约 0.012）就可能再也开不起续领那一笔，开通道前先到链上看矿工算力预留满没满
    # （每次约十几个小 RPC 请求、几秒钟；钱多的钱包白付一次影响不大，不查，省流量）
    cap_tight = CAPACITY_CHECK == "all" or (CAPACITY_CHECK != "0" and spend_gap(claims_now, settlements) > 0
                                            and (CUR_LAST[0] or balance < CUR_MIN_ESCROW + CUR_RESERVE + Decimal("0.05")))
    # 手续费倍数高（> GAS_NORMAL_MAX）时被“容量已满”拒一次就白付约 0.0116 × 倍数 FLOP：所有钱包都先查；查不了照常开（余额紧的除外）
    cap_gas = CAPACITY_CHECK != "0" and bool(mult) and Decimal(mult) > GAS_NORMAL_MAX
    cap_check = cap_tight or cap_gas
    for _ci, m in enumerate(cands):
        if fails + paid >= (1 if life is not None and life <= LIFE_THIN else MAX_FAIL_PER_RUN):
            break           # 失败 + 白付手续费的拒绝，每轮合计最多 MAX_FAIL_PER_RUN 次
        if CUR_LEFTOVER[0] and fails + busy >= LEFTOVER_ATTEMPTS:
            break           # 零头推理每轮最多试 LEFTOVER_ATTEMPTS 个矿工
        seat = "seat" in m
        if seat and _ci >= 4:
            break
        bw = None if seat else miner_busy(m["miner"])
        if bw:              # 12-31：先看标记再去问报价、探活。以前问完才看，一轮要为十几家早就标记过的白等十几秒
            busy += 1
            rep.add(f"  · {m['name']} 刚被别的钱包标记为暂时用不了（{bw}），跳过")
            continue
        if not seat:
            ask_ahead(cands[_ci:_ci + AHEAD_N])
        if not seat and not offer_ready_now(m, rep):
            continue
        alive, why = probe_ready(m["endpoint"], m["miner"], m["model"])
        alive = alive or (seat and "ready=false" in str(why))      # 占满的矿工会报 ready=false，等的就是它空出来
        if not alive:
            sec = probe_pause(why)
            if sec:
                mark_miner_busy(m["miner"], "矿工自己说接不了单", sec)
            rep.add(f"  · {m['name']} 探活没通过（{why}），跳过，没开通道")
            continue
        nslot = max(1, _int_or(m.get("free"))) if seat else miner_lock_slots(m)       # 等一个位子的只派一个钱包去等
        waits = []
        if seat:
            # 12-31：长单一做几小时。以前谁在这家做着，别的钱包就不能来等下一个位子（一小时跳过上千次）。
            # 现在“等位子”单独一把锁，开成就放；同一个矿工上最多 SEAT_RUN_MAX 个钱包一起做。没做成过的家先只派一个去探，接上了再放
            waits = seat_locks(m, nslot)
            if waits is None:
                busy += 1
                rep.add(f"  · {m['name']} 已有其他钱包正在用，跳过（在等这个位子，或者这一家还没做成过、先看前一个的结果）")
                continue
            nslot = SEAT_RUN_MAX
        lockf, lslot = try_miner_lock(m["miner"], nslot)
        if not lockf:
            busy += 1
            for x in waits:
                x[0].close()
            rep.add(f"  · {m['name']} 已有{'其他钱包' if nslot == 1 else f' {nslot} 个钱包'}正在用，跳过（避免报价 nonce 撞车）")
            continue
        bw = None if seat else miner_busy(m["miner"])
        if bw:   # 选候选之后别的钱包刚标记它暂时用不了（容量满、校准失效…）：开通道会白付手续费
            lockf.close()
            busy += 1
            rep.add(f"  · {m['name']} 刚被别的钱包标记为暂时用不了（{bw}），跳过")
            continue
        fits, cwhy, lapse_s = miner_capacity(m["miner"]) if cap_check and not seat else (None, "" if not seat else "unsupported", None)
        if cap_tight and fits is None and cwhy != "unsupported":
            # 余额紧的钱包查不了（多半是这个 IP 的 RPC 正在限流 / 连不上）：白付一次手续费就可能再也开不起续领那一笔，这轮先不冒险
            lockf.close()
            retry_later(state, rep, f"余额紧：链上算力预留这次查不了（{cwhy or '没有结果'}），先不冒险开通道", RNG.randint(120, 300))
            return False
        if fits is False:   # 链上算力预留已满 / 校准租约过期：开通道交易会被拒，白付手续费
            kind = "CalibrationUnavailable" if cwhy == "no_cap" else "MinerCapacityFullyReserved"
            mark_miner_busy(m["miner"], kind, 3600 if cwhy == "no_cap" else min(max(lapse_s or 0, 120), 1800))
            lockf.close()
            busy += 1
            rep.add(f"  · {m['name']} 链上算力预留已满（{cwhy}），跳过，没开通道")
            continue
        try:
            m2 = fee_gate(state, rep, live=True)   # 开通道前实时再查一次
            if m2 is None:
                return False
            if m2 and (last_chance_reserve(m2) if CUR_LAST[0] or DUE[0] else tight_reserve(m2) if CUR_TIGHT[0] and Decimal(m2) <= TIGHT_MAX_MULT else fee_reserve(m2)) > balance - m["escrow"]:
                retry_later(state, rep, f"链上手续费倍数涨到 {m2:.1f}，托管 {fmt(m['escrow'])} 后剩下的余额不够付手续费，先不开通道",
                            FEE_HIGH_WAIT_S)
                return False
            if not grab_slot():
                return False
            rep.add(f"  · {m['name']} 在线（{why}），开通道：托管 {fmt(m['escrow'])} FLOP，模型 {m['model']}"
                    + (f"（按需报价，第 {lslot} 个同时用这个矿工的钱包）" if lslot > 1 else ""))
            if waits:
                threading.Thread(target=seat_unlock, args=(waits, WORKDIR / "mt-stats.json", time.time()), daemon=True).start()
            result = run_session(addr, m, settlements, rep, state, prompts)
        finally:
            lockf.close()
            for x in waits:
                x[0].close()
        if result != "ok":
            drop_slot()
        if result == "skip":
            # 余额读不到或不够，不是矿工的问题：不记失败、不冷却矿工，本轮停止
            rep.add("推理：余额异常，本轮停止，不计入矿工失败")
            return False
        if result in ("busy", "busy_paid"):
            # 报价被别人用掉或矿工容量已满：不冷却矿工，换下一个；开通道交易上链后才被拒的（白付了手续费）计入每轮上限
            busy += 1
            if result == "busy_paid":
                paid += 1
            continue
        if result == "cli_old":
            retry_later(state, rep, "CLI 版本太旧，不支持链上新的运行时（要升级 @flop-labs/cli）；没开通道、没花钱，不算矿工失败", 600)
            return False
        if result == "open_expired":
            retry_later(state, rep, "开通道没排进区块、已经作废（没花钱，不算矿工失败）", RNG.randint(60, 180))
            return False
        if result == "tip_high":
            retry_later(state, rep, "链上拥堵，这个钱包这次付得起的小费排不进区块（没开通道、没花钱，不算矿工失败）", RNG.randint(400, 900))
            return False
        if result == "fee_high":
            retry_later(state, rep, f"官方 CLI 因链上手续费倍数超过 {CLI_FEE_CEILING:g} 倍拒绝开通道（没开通道、没花钱，不算矿工失败）",
                        FEE_CEILING_WAIT_S)
            return False
        if result == "rpc_down":
            retry_later(state, rep, "CLI 连不上测试网 RPC（没开通道、没花钱，不算矿工失败）", RNG.randint(120, 300))
            return False
        if result == "index_err":
            idx_err += 1
            if idx_err >= 2:
                retry_later(state, rep, f"报价索引连续 {idx_err} 次没返回报价（HTTP 503，不算矿工失败）", RNG.randint(120, 300))
                return False
            continue
        attempted = True
        if result == "ok":
            infer_done(state)
            for k in ("no_cand_since", "rescue_since", "dryrun_replace_logged", "wait_gas_since"):
                state.pop(k, None)
            return True
        if result == "unknown":
            retry_later(state, rep, "这次结果未知（RPC 慢、交易可能稍后才上链，或浏览器读不到结算状态；不算矿工失败），"
                                    "先不开新通道，之后几轮会核对", RNG.randint(150, 270) if side_ok(_status_balance()) else None)
            return False
        fails += 1
        state.setdefault("miner_failures", {})[m["miner"]] = iso(now())
        if result == "channel_open":
            retry_later(state, rep, "失败后通道仍未关闭，先不开新通道", RNG.randint(60, 150) if side_ok(_status_balance()) else None)
            return False
    if life is not None and life <= LIFE_THIN and fails + paid:
        retry_later(state, rep, f"保命：余额不多，这次没做成（白付了手续费），歇一阵再试，免得赶上矿工或链上出问题时连着亏", RNG.randint(2700, 5400) if fails else RNG.randint(600, 1200))
    elif attempted:
        retry_later(state, rep, f"本轮失败 {fails} 次（失败的矿工 {MINER_COOLDOWN_S // 3600} 小时内不再选）")
    elif busy:
        retry_later(state, rep, "候选矿工正被其他钱包占用或报价刚被用掉", wait=180)
    else:
        retry_later(state, rep, "候选矿工这次都探活失败")
    return False


WSS_FALLBACKS = [u.strip() for u in os.environ.get("FLOP_WSS_FALLBACK", "wss://flop-test.corenodehq.xyz").split(",")
                 if u.strip() and u.strip() != WSS_RPC]   # 12-21：官方 wss 连不上时推理改走的备用 RPC（Core Node Team 公开节点）
WSS_DOWN_S = 300          # 某个 wss 连不上后，全队这么多秒内先用别的


def _wss_down_path():
    return BASE_DIR / "rpc-wss-down.json"


RPC_STATS_S = 2 * 3600     # 12-22（opt1）：按最近这么久“开了通道的会话”的结果比较各个 wss
RPC_STATS_MIN = 10         # 每条至少这么多样本才比较
_RPC_BAD = ("recovery failed", "outcome unknown", "disconnected from", "not connected", "rpc unreachable", "state already discarded")


def _rpc_stats_path():
    return BASE_DIR / "rpc-wss-stats.json"


def rpc_note(url, channel, ok, err):
    """记一次开了通道的会话在这条 wss 上的结果：成功，或 RPC 掉线一类的失败（回收失败 / 结果未知 / 断线）。矿工原因的失败不记。"""
    if not url or not channel:
        return
    msg = str((err or {}).get("message") or "").lower()
    if not ok and not any(k in msg for k in _RPC_BAD):
        return
    d = read_cache_json(_rpc_stats_path(), {})
    d = d if isinstance(d, dict) else {}
    t = time.time()
    rows = [x for x in (d.get(url) or []) if isinstance(x, list) and len(x) == 2 and 0 <= t - float(x[0]) < RPC_STATS_S][-300:]
    rows.append([int(t), 1 if ok else 0])
    d[url] = rows
    try:
        write_cache_json(_rpc_stats_path(), d)
    except OSError:
        pass


def rpc_rates():
    """{wss: 最近成功率}，样本不够的不在里面。"""
    d = read_cache_json(_rpc_stats_path(), {})
    t, out = time.time(), {}
    for u, rows in (d.items() if isinstance(d, dict) else ()):
        rows = [x for x in rows if isinstance(x, list) and len(x) == 2 and 0 <= t - float(x[0]) < RPC_STATS_S] if isinstance(rows, list) else []
        if len(rows) >= RPC_STATS_MIN:
            out[u] = sum(1 for x in rows if x[1]) / len(rows)
    return out


def wss_order():
    """这次 CLI 依次试哪些 wss：最近 WSS_DOWN_S 秒内连不上的排到最后；其余按最近成功率排（差 10 个点以上才换，
    留一成给另一条继续采样），都没有数据时官方在前。"""
    d = read_cache_json(_wss_down_path(), {})
    d = d if isinstance(d, dict) else {}
    t = time.time()

    def down(u):
        try:
            return 0 <= t - float(d.get(u) or 0) < WSS_DOWN_S
        except (TypeError, ValueError):
            return False
    urls = [WSS_RPC] + WSS_FALLBACKS
    up = [u for u in urls if not down(u)]
    if len(up) > 1:
        rates = rpc_rates()
        if all(u in rates for u in up):
            if max(rates[u] for u in up) - min(rates[u] for u in up) >= 0.1:
                up.sort(key=lambda u: -rates[u])
                if RNG.random() < 0.1:
                    up = up[1:] + up[:1]
        elif RNG.random() < 0.5:            # 有的还没数据：一半的会话先走它，攒样本
            up.sort(key=lambda u: u in rates)
    return up + [u for u in urls if down(u)]


def _mark_wss_down(url):
    d = read_cache_json(_wss_down_path(), {})
    d = d if isinstance(d, dict) else {}
    d[url] = time.time()
    try:
        write_cache_json(_wss_down_path(), d)
    except OSError:
        pass


def _wss_connect_failed(r):
    """CLI 在连 wss 这一步就失败了（RPC unreachable / could not connect），什么交易都还没提交、没有通道：换个 RPC 重跑是安全的。"""
    if r.get("rc") == 0:
        return False
    out = r["out"] if isinstance(r.get("out"), dict) else {}
    err = r["err"] if isinstance(r.get("err"), dict) else {}
    if out.get("channel") or err.get("channel"):
        return False
    msg = (f"{err.get('code') or ''} {err.get('message') or ''}" if err else str(r.get("stderr") or "")).lower()
    return "rpc_unreachable" in msg or "rpc unreachable" in msg or "could not connect to wss" in msg


def rpc_lag():
    """12-30：这个节点已确认的区块落后几块（flop_multiturn.mjs 发现落后太多、什么都没提交就退出时才写）；没有 = None。"""
    m = _safe_json(WORKDIR / "mt-stats.json", None)
    return m.get("rpc_lag") if isinstance(m, dict) else None


def run_flop_wss(args, **kw):
    """要用 WSS 的 CLI 命令：官方 wss 连不上（还没开通道、什么都没提交）就换备用 RPC 再跑一次。
    连不上的地址全队记 WSS_DOWN_S 秒，这段时间别的钱包直接先用能连上的。返回 run_flop 的结果，另加 r["rpc"]。"""
    r = None
    for url in wss_order():
        if r is not None and r.get("lag"):
            try:
                (WORKDIR / "mt-stats.json").unlink()        # 上一个节点留下的统计，免得看错
            except OSError:
                pass
        r = run_flop(args, rpc=url, **kw)
        r["rpc"] = url
        r["lag"] = rpc_lag() if kw.get("bin") else None
        if not r["lag"] and not _wss_connect_failed(r):
            return r
        _mark_wss_down(url)
    return r


_MT_BIN = []


def mt_bin():
    """多轮模式的启动命令 [node, flop_multiturn.mjs, CLI 的 cli.js]；关着、或找不到 node / CLI / 启动脚本时返回 None（照旧单轮）。"""
    if not MULTITURN or (BASE_DIR / "mt-off.txt").exists():   # mt-off.txt：CLI 自动升级后多轮接口还没适配时，先只做单轮
        return None
    if _MT_BIN:
        return _MT_BIN[0]
    out = None
    try:
        if len(FLOP_BIN) > 1 and FLOP_BIN[1].endswith(".js"):
            node, cli = FLOP_BIN[0], FLOP_BIN[1]
        else:
            pj, node = cli_package_json(), shutil.which("node")
            rel = json.loads(pj.read_text("utf-8")).get("bin", {}).get("flop") if pj else None
            cli = str((pj.parent / rel).resolve()) if pj and rel else None
        if node and cli and Path(cli).exists() and MT_LAUNCHER.exists():
            out = [node, str(MT_LAUNCHER), cli]
    except (OSError, ValueError, AttributeError):
        out = None
    _MT_BIN.append(out)
    return out


NODE_SLIM = ["--optimize-for-size", "--max-semi-space-size=2", "--expose-gc"]


def node_slim_arm():
    """12-31：让推理进程少占内存（默认关）。Node 看电脑内存大就不急着回收，一个推理占 290–330 MB，真正在用的不到一半；加上这几个参数就会及时回收。
    mt-overrides.json 写 "node_slim": 1.0 = 全部用，0.5 = 随机一半（分组记在 settlements 的 mt.slim），没写 = 和以前一样。"""
    ov = read_cache_json(BASE_DIR / "mt-overrides.json", {})
    try:
        share = float(ov.get("node_slim") or 0) if isinstance(ov, dict) else 0.0
    except (TypeError, ValueError):
        share = 0.0
    return share > 0 and RNG.random() < share


MT_QUESTIONS = [
    "第 {a} 条帖子说的主要是什么？用一句话回答。", "第 {a} 条和第 {b} 条帖子的情绪分别是正面、负面还是中性？",
    "从第 {a} 到第 {b} 条里，哪一条最像广告？只回答编号。", "把第 {a} 条帖子翻译成英文，一句话。",
    "第 {a} 条帖子里提到了哪些具体的东西？最多列 3 个。", "给第 {a} 条帖子写一句简短的回复。",
    "第 {a} 到第 {b} 条帖子里，哪几条和吃的有关？只回答编号。", "第 {a} 条帖子的作者大概是什么心情？",
    "Summarize post #{a} in one short sentence.", "Which of posts #{a}-#{b} sound negative? Answer with numbers only.",
    "Translate post #{b} into Chinese in one sentence.", "What is the main topic shared by posts #{a} and #{b}?",
]


CUR_FC = [None]            # 本轮首轮材料的分组：None = 没在测；[组, 字数]


def fast_first_arm(ov):
    """12-23 小样本测试（方案 D）：高速组里随机一部分，第一轮直接发长材料。mt-overrides.json 写
    {"fast_first_share": 0.5, "fast_first_chars": 30000, "fast_first_until": "…"}；没写、过期、不是高速组都返回 None。分组记在 settlements 的 mt.fc 里。"""
    CUR_FC[0] = None
    try:
        share, n = float(ov.get("fast_first_share") or 0), int(ov.get("fast_first_chars") or 0)
    except (TypeError, ValueError):
        return None
    until = parse_time(ov.get("fast_first_until"))
    if share <= 0 or n < 1000 or not until or now() >= until or FAST[0] != "fast":
        return None
    CUR_FC[0] = "long" if RNG.random() < share else "base"
    return n if CUR_FC[0] == "long" else None


def mt_build(prompts, m, stats_path):
    """多轮的材料：从推文题库里取一段连续的帖子拼成“社交媒体时间线”，每轮问一个关于它的短问题；材料每轮变长，直到上限。"""
    n = len(prompts)
    start = RNG.randrange(n) if n else 0
    items, total, k = [], 0, 0
    while n and total < MT_DOC_MAX_CHARS and k < n:
        t = " ".join(str(prompts[(start + k) % n]).split())
        items.append(f"[{k + 1}] {t}")
        total += len(items[-1]) + 1
        k += 1
    full = "\n".join(items) or "（没有材料）"
    ov = read_cache_json(BASE_DIR / "mt-overrides.json", {})
    ov = ov if isinstance(ov, dict) else {}
    try:
        fc = max(500, int(ov.get("first_chars") or MT_FIRST_CHARS))
    except (TypeError, ValueError):
        fc = MT_FIRST_CHARS
    fc = fast_first_arm(ov) or fc
    head = "下面是一批社交媒体帖子，按编号排列。请阅读后简短回答最后的问题。\n\n"
    doc = head + full[:fc]
    more = [full[i:i + MT_DOC_STEP] for i in range(fc, len(full), MT_DOC_STEP)]
    hi = max(2, min(k, 40))
    nt = " /no_think" if NO_THINK and "qwen3" in str(m["model"]).lower() else ""
    qs = []
    for _ in range(64):
        a = RNG.randint(1, hi - 1)
        qs.append(RNG.choice(MT_QUESTIONS).format(a=a, b=RNG.randint(a + 1, hi)) + nt)
    cfg = {"first": doc + "\n\n问题：" + qs[0], "doc": doc, "more": more, "questions": qs, "fill": MT_FILL,
           "settle_blocks": MT_SETTLE_BLOCKS, "close_margin_blocks": MT_CLOSE_MARGIN, "max_seconds": MT_MAX_SECONDS,
           "max_doc_chars": MT_DOC_MAX_CHARS, "max_turns": MT_MAX_TURNS, "stats": str(stats_path),
           "head": head, "full": full, "first_chars": fc, "max_blocks": MT_MAX_BLOCKS, "turn_budget_s": MT_TURN_BUDGET_S,
           "block_s": MT_BLOCK_S, "max_wall_s": MT_WALL_S, "h2_ping_s": MT_H2_PING_S}
    cfg.update({k: v for k, v in ov.items() if k in MT_OVERRIDABLE})
    try:   # 12-22：连接保活的对比试验。mt-overrides.json 写 {"h2_share": 0.25, "h2_ping_s": 15}：每次推理随机抽 25% 用保活，其余照旧；settlements 的 mt.ab 记分在哪组
        share = float(ov["h2_share"]) if ov.get("h2_share") is not None else None
    except (TypeError, ValueError):
        share = None
    if share is not None:
        on = RNG.random() < share and house_key(m.get("endpoint")) not in guard_lists()[1]      # 12-27：自检发现一开保活就连不上的那几家不用
        cfg["h2_ping_s"] = (cfg.get("h2_ping_s") or 15) if on else 0
        cfg["ab"] = "h2" if on else "base"
    try:   # 12-23 结算补救（启动器 v2.7）：按矿工登记证据的进度走走停停，结算没成就反复请求直到通道到期。mt-overrides.json 写
        # {"settle_share": 1.0}（可加 "settle_wallets": ["w001"] 只给这几个钱包）；没写 = 关，和以前一样。分组记在 settlements 的 mt.fix 里。
        fx = float(ov.get("settle_share") or 0)
    except (TypeError, ValueError):
        fx = 0.0
    only = ov.get("settle_wallets")
    cfg["settle_fix"] = 1 if fx > 0 and RNG.random() < fx and (not isinstance(only, list) or wallet_name(WORKDIR) in only) else 0
    cfg["hard_s"] = MT_SESSION_TIMEOUT_S
    nd = close_need(m)
    if nd and cfg["settle_fix"]:
        cfg["close_margin_blocks"] = max(_int_or(cfg.get("close_margin_blocks"), MT_CLOSE_MARGIN), nd + 60)
    return cfg


def close_need(m):
    """12-23：这家矿工要求通道至少剩多少个区块才肯结算（close-needs.json，从它拒绝结算时的报错里记下来的）；没记录是 0。"""
    d = read_cache_json(BASE_DIR / "close-needs.json", {})
    d = d if isinstance(d, dict) else {}
    return min(1500, max(_int_or(d.get(str(m.get("miner")))), _int_or(d.get(endpoint_owner(m.get("endpoint"))))))


def note_close_need(m, mts):
    c = (mts or {}).get("close")
    n = _int_or(c.get("needs")) if isinstance(c, dict) else 0
    if n <= 0:
        return
    try:
        p = BASE_DIR / "close-needs.json"
        d = read_cache_json(p, {})
        d = d if isinstance(d, dict) else {}
        for k in (str(m.get("miner")), endpoint_owner(m.get("endpoint"))):
            d[k] = n
        save_json(p, d)
    except OSError:
        pass


TIP_MAX = Decimal("0.2")        # 小费再高也不超过这个数


OPEN_ERA = int(os.environ.get("FLOP_OPEN_ERA", "16"))      # 开通道交易的有效期（区块，约 30 秒）；0 = 用官方默认的 512（约 17 分钟）。12-30：32 → 16，没进区块就在原地重交（flop_multiturn.mjs 的 open_tries）
TIP_HARD_MAX = Decimal("1.5")  # 自动跟价时，tip_max 写得再高也不超过这个数
TIP_DEF, TIP_MAX_DEF = Decimal("0.2"), Decimal("0.3")      # 没写 mt-overrides.json 也自动跟价；读不到行情时先付 0.2，最多 0.3
TIP_EVERY_S = 300              # 行情（最近区块里开通道付多少小费才进得去）多久看一次


def tip_cfg():
    """mt-overrides.json 里和小费有关的设置：{"tip": 0.2, "tip_share": 1.0, "tip_auto": true, "tip_max": 0.3, "tip_min": 0.03}。
    tip_auto = 自动跟价：按行情（不超过链上封顶线）在 tip_min 和 tip_max 之间定，没有行情时先付 tip。默认开；
    写 "tip_auto": false 就固定付 tip（不写 tip = 不付），写 "tip": 0 就完全不付。"""
    ov = read_cache_json(BASE_DIR / "mt-overrides.json", {})
    ov = ov if isinstance(ov, dict) else {}
    auto = ov.get("tip_auto", True) is True
    tip = to_dec(ov.get("tip"))
    tip = tip if tip is not None else TIP_DEF if auto else Decimal(0)
    top = min(to_dec(ov.get("tip_max")) or TIP_MAX_DEF, TIP_HARD_MAX)
    return {"tip": tip, "auto": auto and tip > 0, "max": top, "min": min(to_dec(ov.get("tip_min")) or Decimal("0.03"), top),
            "share": ov.get("tip_share", 1.0), "only": ov.get("tip_wallets")}


def tip_cap(d, kind="open"):
    """小费的封顶线（open = 开通道，timeout = 回收押金）；还不知道 = 0。"""
    v = (d.get("sat") or {}).get(kind) if isinstance(d, dict) and isinstance(d.get("sat"), dict) else None
    return float(v) if isinstance(v, (int, float)) and 0 < v < 1 else 0.0


def live_cap(d, now_ms):
    """12-31：封顶线现在算不算数（和 flop_multiturn.mjs 的 liveCap 一样）：最近满的区块里，连付得最少的那批都高过它 1.25 倍 = 封顶不存在，返回 0。"""
    cap = tip_cap(d)
    a = sorted(float(x[1]) for x in [x for x in d.get("s") or [] if x[2] and 0 <= now_ms - x[0] < 20 * 60000][-9:]) if cap else []
    return 0.0 if len(a) >= 2 and (a[(len(a) - 1) // 2] + a[len(a) // 2]) / 2 > cap * 1.25 else cap


def reclaim_tip():
    """回收押金付多少小费：封顶线不一样，按开通道的比例换算。没有封顶的时候不用抢先，够进块就行。"""
    t, d = tip_reserve(), read_cache_json(BASE_DIR / "tip-market.json", {})
    d = d if isinstance(d, dict) else {}
    fl = tip_market()[1] if t else None
    if t and fl and fl > 0 and tip_cap(d) and not live_cap(d, time.time() * 1000):
        t = min(t, fl * Decimal("1.5") + Decimal("0.005"))
    a, b = tip_cap(d), tip_cap(d, "timeout")
    return min(t * Decimal(str(round(b / a, 4) if a and b else 1.2)), tip_cfg()["max"], Decimal("0.3")).quantize(Decimal("0.0001"), rounding=ROUND_UP) if t else t


def tip_market():
    """最近 20 分钟的行情：(建议付多少, 现在的门槛)；没开自动跟价或没有行情返回 (None, None)。算法和 flop_multiturn.mjs 的 tipPrice 一样：
    按最近区块的行情付，最多付到链上的封顶线（开通道约 0.0575，再多付也不会更靠前）+ 3%。"""
    c = tip_cfg()
    d = read_cache_json(BASE_DIR / "tip-market.json", {}) if c["auto"] else None
    if not isinstance(d, dict):
        return None, None
    now_ = time.time() * 1000
    try:
        near_ = lambda k, m: [x for x in d.get(k) or [] if 0 <= now_ - x[0] < m * 60000]  # noqa: E731
        med = lambda a: float(sorted(a)[(len(a) - 1) // 2] + sorted(a)[len(a) // 2]) / 2  # noqa: E731
        s, n10, n20 = near_("s", 40), near_("s", 10), near_("s", 20)
        if not n20:
            return None, None
        a = sorted(x[1] for x in (n10 if len(n10) >= 3 else s))
        floor = float(a[(len(a) - 1) // 4])                      # 12-31：看偏低的四分之一（和 flop_multiturn.mjs 的 low 一样）：16 块内有几块进得去就行
        cap = live_cap(d, now_)
        floor = min(floor, cap) if cap else floor
        want = max(float(c["min"]), floor * 1.35 + 0.005)
        hi = [x[4] for x in n10 if len(x) > 4 and x[4] > 0] if not cap and tip_cap(d) else []
        if hi:
            want = max(want, med(hi) * 1.02)                 # 没有封顶：先到先得，跟多数抢到的人付一样多
        miss, hit = near_("miss", 8), near_("hit", 8)
        if len(miss) >= 3 and len(miss) > len(hit):
            want = max(want, med([x[1] for x in miss]) * 1.5)
        want = min(want, cap * 1.03) if cap else want
        return Decimal(str(round(want, 4))), Decimal(str(round(floor, 4)))
    except (TypeError, ValueError, IndexError, KeyError):
        return None, None


TIP_LOOK_S = 60                # 行情高过上限时，全队隔这么久看一次最新区块


def block_tips(xs):
    """一个区块里的签名交易各付了多少小费：(开通道的, 全部的, 总字节)。不用元数据：签名交易的格式固定，小费在序号后面。
    开通道 = 103 号模块的 52 号（openChannelWithProfiledOffer）；链升级后编号变了就认不出来，调用方改看全部交易。"""
    def num(b, i):
        m = b[i] & 3
        if m == 3:
            n = (b[i] >> 2) + 4
            return int.from_bytes(b[i + 1:i + 1 + n], "little"), i + 1 + n
        n = 1 << m
        return int.from_bytes(b[i:i + n], "little") >> 2, i + n
    opens, every, size = [], [], 0
    for x in xs:
        try:
            b = bytes.fromhex(x[2:])
            size += len(b)
            _, i = num(b, 0)
            if not b[i] & 0x80 or b[i + 1] != 0:
                continue
            i += 34                                       # 版本 1 + 地址 33
            i += 1 + (64 if b[i] < 2 else 65)             # 签名
            i += 2 if b[i] else 1                         # 有效期
            _, i = num(b, i)                              # 序号
            tip, i = num(b, i)
        except (ValueError, IndexError, TypeError):
            continue
        every.append(tip / 1e18)
        if b[i + 1:i + 3] == bytes((103, 52)):
            opens.append(tip / 1e18)
    return opens, every, size


def tip_look():
    """12-31：行情以前只在真去开通道时才更新。一高过上限，全队都停下来，就没人去更新，一阵子的高价会让整台电脑白停十分钟以上。
    现在停着的时候每分钟由一个钱包读一次最新区块（约 300 KB），记进行情。看过了返回 True，不用看或看不成返回 False。"""
    p = BASE_DIR / "tip-market.json"
    try:
        d = read_cache_json(p, {})
        if not isinstance(d, dict) or time.time() - float(d.get("at") or 0) / 1000 < TIP_LOOK_S:
            return False
        with open(BASE_DIR / ".tip-look.lock", "a+") as lockf:
            q = BASE_DIR / ".tip-look"
            if not _try_lock(lockf) or (q.exists() and 0 <= time.time() - q.stat().st_mtime < TIP_LOOK_S):
                return False
            q.touch()
            _, r = _rpc_post({"jsonrpc": "2.0", "id": 1, "method": "chain_getBlock", "params": []}, 25)
            opens, every, size = block_tips(r["result"]["block"]["extrinsics"])
            if not every:
                return False
            a, t = sorted(opens if len(opens) >= 3 else every), int(time.time() * 1000)
            full = size >= 80_000
            row = [t, round(a[1 if len(a) >= 8 else 0], 4) if full else 0, int(full), len(opens), round(a[int((len(a) - 1) * 0.7)], 4) if full and opens else 0]
            d = read_cache_json(p, {})
            d = d if isinstance(d, dict) else {}
            d["s"] = [x for x in d.get("s") or [] if t - x[0] < 3600_000][-59:] + [row]
            d["at"] = t
            write_cache_json(p, d)
            return True
    except (OSError, TypeError, ValueError, KeyError, IndexError, AttributeError):
        return False


def tip_reserve():
    """托管之外要给小费留多少（只在自动跟价时算；固定小费和以前一样，余额不够就不加）。"""
    c = tip_cfg()
    return min(tip_market()[0] or c["tip"], c["max"]) if c["auto"] else Decimal(0)


def mt_tip(balance, escrow):
    """12-23：链上拥堵时给“开通道”交易加一点小费，排在不带小费的前面。mt-overrides.json 写 {"tip": 0.03, "tip_share": 1.0,
    "tip_wallets": ["w001"]}（不写 tip_wallets = 全部钱包，不写 tip_share = 每次都加）。余额紧的不加。返回小费（FLOP），0 = 不加。"""
    c = tip_cfg()
    tip, only = c["tip"], c["only"]
    try:
        share = float(c["share"])
    except (TypeError, ValueError):
        share = 0.0
    if tip <= 0 or tip > (TIP_HARD_MAX if c["auto"] else TIP_MAX) or RNG.random() >= share or (isinstance(only, list) and wallet_name(WORKDIR) not in only):
        return 0.0
    return float(tip) if tip_left(balance, escrow) > tip else 0.0


def tip_left(balance, escrow):
    """付完押金和手续费以后，最多还拿得出多少付小费。"""
    if balance is None:
        return Decimal(0)
    return balance - Decimal(escrow) - OPEN_FEE_PER_MULT * Decimal(str(_LAST_MULT[0] or GAS_REF_MULT)) * Decimal("1.25") - Decimal("0.02")


def mt_tip_auto(balance, escrow):
    """给 flop_multiturn.mjs 的自动跟价参数；没开、或这次不加小费 = None。"""
    c = tip_cfg()
    if not c["auto"]:
        return None
    return {"file": str(BASE_DIR / "tip-market.json"), "base": float(c["tip"]), "min": float(c["min"]), "every_ms": TIP_EVERY_S * 1000,
            "max": float(max(Decimal(0), min(c["max"], tip_left(balance, escrow))).quantize(Decimal("0.0001"), rounding=ROUND_DOWN))}


def mt_summary(mts):
    """多轮统计里记进 settlements 的部分（每轮明细只留耗时的中位和最大）。"""
    if not mts:
        return None
    out = {k: mts.get(k) for k in ("turns", "gn", "target_gn", "cap", "stop", "error", "seconds")}
    for k in ("max_duration", "usable_blocks", "wait_s", "rpc_retries", "block_s", "v", "h2", "ack_retries", "busy_waits", "first_tries", "ab", "tip", "tip_floor", "era", "open_via", "open_dead", "open_s", "open_tx_ok", "open_tries", "slim", "mb", "seat", "paced_s", "reack", "offers_n", "offers_open", "offers_wait", "offers_net", "open_quit", "fix", "ev", "ev_pause", "close"):
        if mts.get(k) is not None:
            out[k] = mts.get(k)
    ts = sorted(float(x) for x in (mts.get("per_turn_s") or []) if isinstance(x, (int, float)))
    if ts:
        out["turn_s"] = [ts[len(ts) // 2], ts[-1]]
    if mts.get("first_retry"):
        out["first_retry"] = True
    if CUR_FC[0]:
        out["fc"] = CUR_FC[0]
    if mts.get("errors"):
        out["turn_errors"] = len(mts["errors"])
    return out


def miner_caps(miners, max_age=None):
    """每条通道能用的速率（每个区块多少 G_n）：{地址: 速率}。= min(矿工自己设的每通道速率 minerCapacityReservationRate, 校准总算力
    benchmarkBurstCaps)；没设速率的 = 总算力；校准过期或没有记录是 0。全队缓存 miner-caps.json 6 小时，没缓存的一次
    state_queryStorageAt 批量查（两个都是 Blake2_128Concat）。查不了返回 None。"""
    path = BASE_DIR / "miner-caps.json"
    d = read_cache_json(path, {})
    d = d if isinstance(d, dict) else {}
    t, out, keys = time.time(), {}, {}
    for m in set(miners):
        e = d.get(m)
        try:
            fresh = isinstance(e, dict) and "eff" in e and 0 <= t - float(e.get("at") or 0) < (max_age or MINER_CAPS_S)
        except (TypeError, ValueError):
            fresh = False
        if fresh:
            out[m] = int(e.get("eff") or 0)
            continue
        pk = ss58_pubkey(m)
        if pk:
            tail = hashlib.blake2b(pk, digest_size=16).hexdigest() + pk.hex()
            keys[m] = ("0x" + CAP_STORAGE_PREFIX + tail, "0x" + RATE_STORAGE_PREFIX + tail)
    if keys:
        allk = [k for pair in keys.values() for k in pair]
        got = {}
        for i in range(0, len(allk), 400):
            code, res = http_json_retry(HTTP_RPC, 30, {"jsonrpc": "2.0", "id": 1, "method": "state_queryStorageAt", "params": [allk[i:i + 400]]})
            if code != 200 or not isinstance(res, dict) or not isinstance(res.get("result"), list):
                return out or None
            for blk in res["result"]:
                for kv in (blk.get("changes") or []) if isinstance(blk, dict) else []:
                    if isinstance(kv, list) and len(kv) == 2:
                        got[str(kv[0]).lower()] = kv[1]
        head = head_est()
        for m, (kc, kr) in keys.items():
            v, cap, rate = got.get(kc.lower()), 0, None
            if isinstance(v, str) and v.startswith("0x") and len(v) >= 2 + 50:
                bb = bytes.fromhex(v[2:])
                c0, acc = int.from_bytes(bb[0:8], "little"), int.from_bytes(bb[21:25], "little")
                cap = c0 if head is None or head < acc + CAP_LEASE_BLOCKS else 0
            v = got.get(kr.lower())
            if isinstance(v, str) and v.startswith("0x") and len(v) >= 2 + 16:
                rate = int.from_bytes(bytes.fromhex(v[2:18]), "little")
            eff = min(cap, rate) if rate else cap
            out[m] = eff
            d[m] = {"cap": cap, "rate": rate, "eff": eff, "at": t}
        try:
            write_cache_json(path, d)
        except OSError:
            pass
    return out


def cycle_escrow(claims, settlements):
    """上次领到水之后已经结算的托管合计（水龙头下次续领 = 2 × 它，最少 10、最多 100）。"""
    last = claims.get("last_success") if isinstance(claims, dict) else None
    lt = parse_time(last.get("time")) if isinstance(last, dict) else None
    tot = Decimal(0)
    for x in settlements:
        if not isinstance(x, dict) or not x.get("counts_as_spend"):
            continue
        t = parse_time(x.get("time"))
        if t and (not lt or t > lt) and not opened_before(x, lt):
            tot += to_dec(x.get("escrow")) or Decimal(0)
    return tot


def high_escrow_cap(claims, settlements, balance):
    """这个钱包这一轮能用多高押金的矿工：两次领水之间托管累计不超过 MT_CYCLE_ESCROW，余额扣掉预留后也要付得起。不能用高档返回 None。"""
    if MT_HIGH_ESCROW <= SESSION_ESCROW:
        return None
    cap = min(MT_HIGH_ESCROW, MAX_ESCROW, MT_CYCLE_ESCROW - cycle_escrow(claims, settlements), balance - CUR_RESERVE)
    return cap.quantize(Decimal("0.01"), rounding=ROUND_DOWN) if cap > SESSION_ESCROW else None


LONG_MIN_BLOCKS = 2000      # 报价里的通道寿命（区块）到这么多才算“长通道”


def _int_or(x, d=0):
    try:
        return int(str(x))
    except (TypeError, ValueError):
        return d


def is_long_offer(c):
    """报价的通道寿命够长、而且允许跑很多轮。"""
    return _int_or(c.get("max_dur")) >= LONG_MIN_BLOCKS and _int_or(c.get("offer_turns")) >= 20


RESV_STORAGE_PREFIX = "130ba67ef498736437f36679a246a754b9293717e522de6a6ee9f47d28822524"   # twox128(ComputeChannel)+twox128(MinerCapacityReservations)
ALL_FULL = [False]             # 这一轮：有合适的矿工，但都占满了
ROOM_S, ROOM_STALE_S = 20, 90  # 全队隔这么久量一次矿工空位；别人正在量时，90 秒内的旧结果先用着


def miner_rooms(miners):
    """12-31：这些矿工大概还空着几个位子：{地址: 几个}。全网好一点的矿工 95% 的位子都占着（一占几小时），以前一家一家上链查，一轮下来十几家全是满的。
    每个位子在链上占 44 字节，所以只问“这家的占位记录有多大”，不用下载内容：100 家一次请求、回来不到 1 KB。总位子 = 总算力 ÷ 每通道速率。
    已经过期、还没清掉的也算在里面，所以偏保守；开通道前照旧上链细查。量不了返回 {}，和以前一样。"""
    path = BASE_DIR / "miner-rooms.json"

    def load():
        d = read_cache_json(path, {})
        try:
            return (d, time.time() - float(d["at"])) if isinstance(d.get("n"), dict) else ({}, 1e9)
        except (AttributeError, KeyError, TypeError, ValueError):
            return {}, 1e9
    try:
        d, age = load()
        if not 0 <= age < ROOM_S:
            with open(BASE_DIR / ".miner-rooms.lock", "a+") as lockf:
                if _try_lock(lockf):
                    d, age = load()
                    if not 0 <= age < ROOM_S:
                        n, L = {}, sorted(set(miners))
                        for i in range(0, len(L), 100):
                            ch = [(m, ss58_pubkey(m)) for m in L[i:i + 100]]
                            _, r = _rpc_post([{"jsonrpc": "2.0", "id": k, "method": "state_getStorageSize",
                                               "params": ["0x" + RESV_STORAGE_PREFIX + hashlib.blake2b(pk, digest_size=16).hexdigest() + pk.hex()]} for k, (_m, pk) in enumerate(ch) if pk], 25)
                            for e in r if isinstance(r, list) else []:
                                if isinstance(e, dict) and "error" not in e and isinstance(e.get("id"), int):
                                    n[ch[e["id"]][0]] = max(0, (_int_or(e.get("result")) - 1) // 44)
                        if len(n) >= 0.5 * len(L):
                            d, age = {"at": time.time(), "n": n}, 0.0
                            write_cache_json(path, d)
        if not d or not 0 <= age < ROOM_STALE_S:
            return {}
        caps = read_cache_json(BASE_DIR / "miner-caps.json", {})
        out = {}
        for m in miners:
            e = caps.get(m) if isinstance(caps, dict) else None
            if m in d["n"] and isinstance(e, dict) and _int_or(e.get("rate")) > 0:
                out[m] = min(64, _int_or(e.get("cap")) // _int_or(e.get("rate"))) - d["n"][m]
        _ROOMS.update(at=float(d["at"]), n=out)
        return out
    except (OSError, TypeError, ValueError, KeyError, IndexError):
        return {}


BARE = [None]                  # 这一轮不带报价直接开：{"window": 最长多少块, "top": 押金上限}；None = 照旧
BARE_TARIFF = 4.1336e-8        # 链上 unconsentedReservationTariff：不带报价时，每 G 最少押多少 FLOP（正常单价 2e-8 的两倍多）
BARE_MAX_BLOCKS = 14_388       # 链上 maxUnconsentedSessionBlocks 是 14,400，留一点
BARE_MIN_BLOCKS, BARE_MARGIN = 3600, 700   # 太短不划算；结尾留给结算的区块


def bare_arm(balance):
    """12-31：不带报价直接开长单（官方 SDK 的 bare open）。签名报价一挂出来就被抢，名额一多半空着；直接开只要矿工有空位，一单几小时、几个凭证。
    mt-overrides.json 写 {"bare_share": 0.1, "bare_window": 7200, "bare_escrow": 15, "bare_min": 20, "bare_wallets": ["w001"]}：余额到 bare_min（默认 20）的钱包按比例抽，
    bare_wallets 不写 = 都可以。单次押金不超过 MAX_ESCROW，也不超过余额的三分之一。没写、没抽中返回 None，和以前一样。"""
    ov = read_cache_json(BASE_DIR / "mt-overrides.json", {})
    ov = ov if isinstance(ov, dict) else {}
    try:
        win = ov.get("bare_window") or 7200              # 可以写几个时长，每次随机用一个
        least = Decimal(str(ov.get("bare_min") or 20))
        share, win, top = float(ov.get("bare_share") or 0), int(RNG.choice(win) if isinstance(win, list) and win else win), Decimal(str(ov.get("bare_escrow") or 15))
    except (TypeError, ValueError, InvalidOperation):
        return None
    only = ov.get("bare_wallets")
    if share <= 0 or balance is None or balance < least or URGENT[0] or CUR_LAST[0] or not CUR_SPEND_ALL or not mt_bin() or SESSION_VIA == "force" \
            or (isinstance(only, list) and wallet_name(WORKDIR) not in only) or RNG.random() >= share:
        return None
    return {"window": max(BARE_MIN_BLOCKS, min(win, BARE_MAX_BLOCKS)), "top": min(top, MAX_ESCROW, balance / 3), "seat": ov.get("bare_seat") is not False,
            "good": min(_int_or(ov.get("bare_window_good")), BARE_MAX_BLOCKS)}


LAPSE_S = 1500                 # 占位到期表多久重拉一次（每家几 KB，几百家约 2 MB；开了以后到期时间不会变，旧一点也能用）
SEAT_RATE = (11500, 65000)     # 只等这个速率的矿工
BARE_FLOOR = 6.0              # 不带报价时最少押多少：很多家自己定了 5–6 FLOP 的最低押金，低于它开了也不接
SEAT_ETA = 240                # 最多等几秒后到期的位子
SEAT_USED = 0.6               # 只等占用到六成以上的矿工（和同一家的中位数）
SEAT_BLOCK_S = 2.1             # 读不到实测值时按一块 2.1 秒（12-31 是 1.7，01-01 量到 2.1–2.2）
_BLOCK_S = {}
_TS_NOW_KEY = "0xf0c365c3cf59d671eb72da0e7a4113c49f1f0515f462cdcf84e0f1d6045dfcbb"      # timestamp.now


def block_s():
    """现在一块几秒：拿最近 600 块头尾两个区块的时间实测，全队共用一份、记 10 分钟（4 个小请求）。读不到用上次量的，都没有按 SEAT_BLOCK_S。
    01-01：以前写死 1.72，链慢到 2.1 以后，“还有多久空出来”都估早了两成：等位子的钱包到早了、没等到就超时，自己的单子要结束时也没人接。"""
    if "v" in _BLOCK_S:
        return _BLOCK_S["v"]
    path, t, v = BASE_DIR / "block-time.json", time.time(), None
    d = read_cache_json(path, {})
    d = d if isinstance(d, dict) else {}
    try:
        old = float(d.get("s") or 0)
        old = old if 1.0 <= old <= 6.0 and 0 <= t - float(d.get("at") or 0) < 6 * 3600 else None
        if old and t - float(d["at"]) < 600:
            v = old
    except (TypeError, ValueError):
        old = None
    if v is None:
        h = head_est()
        try:
            ts = []
            for n in (h - 30, h - 630):
                _, r = _rpc_post({"jsonrpc": "2.0", "id": 1, "method": "chain_getBlockHash", "params": [n]}, 15)
                _, r = _rpc_post({"jsonrpc": "2.0", "id": 1, "method": "state_getStorage", "params": [_TS_NOW_KEY, r["result"]]}, 15)
                ts.append(int.from_bytes(bytes.fromhex(r["result"][2:18]), "little"))
            x = (ts[0] - ts[1]) / 600 / 1000
            if 1.0 <= x <= 6.0:
                v = round(x, 3)
                write_cache_json(path, {"s": v, "at": t})
        except (TypeError, KeyError, ValueError, AttributeError):
            pass
    _BLOCK_S["v"] = v or old or SEAT_BLOCK_S
    return _BLOCK_S["v"]


def resv_fetch(L):
    """现在就去链上读这些矿工的占位：({地址: [[到期区块, 速率], …]}, 读成了几批)。"""
    new, okn = {}, 0
    for i in range(0, len(L), 60):
        ch = {}
        for m in L[i:i + 60]:
            pk = ss58_pubkey(m)
            if pk:
                ch["0x" + RESV_STORAGE_PREFIX + hashlib.blake2b(pk, digest_size=16).hexdigest() + pk.hex()] = m
        _, r = _rpc_post({"jsonrpc": "2.0", "id": 1, "method": "state_queryStorageAt", "params": [list(ch)]}, 40)
        blks = r.get("result") if isinstance(r, dict) else None
        if not isinstance(blks, list):
            continue
        okn += 1
        for b in blks:
            for kv in b.get("changes") or []:
                m = ch.get(str(kv[0]).lower())
                if m:
                    new[m] = resv_decode(kv[1])
    return new, okn


def miner_lapses(miners):
    """这些矿工现有的占位各在哪个区块到期：{地址: [(到期区块, 速率), …]}。全队共用一份；拉不到返回 {}（或者旧的）。"""
    path = BASE_DIR / "miner-lapses.json"

    def load():
        d = read_cache_json(path, {})
        try:
            return (d["by"], time.time() - float(d["at"])) if isinstance(d.get("by"), dict) else ({}, 1e9)
        except (AttributeError, KeyError, TypeError, ValueError):
            return {}, 1e9
    by, age = load()
    if 0 <= age < LAPSE_S:
        return by
    try:
        with open(BASE_DIR / ".miner-lapses.lock", "a+") as lockf:
            if not _try_lock(lockf):
                return by if 0 <= age < 4 * LAPSE_S else {}
            by, age = load()
            if 0 <= age < LAPSE_S:
                return by
            L = sorted(set(miners))
            new, okn = resv_fetch(L)
            if okn and len(new) >= 0.4 * len(L):
                write_cache_json(path, {"at": time.time(), "by": new})
                return new
            return by if 0 <= age < 4 * LAPSE_S else {}
    except (OSError, TypeError, ValueError, KeyError, IndexError, AttributeError):
        return by if 0 <= age < 4 * LAPSE_S else {}


def resv_decode(h):
    """Vec<{通道 32 字节, 速率 u64, 到期区块 u32}> → [[到期区块, 速率], …]，按到期先后。"""
    b = bytes.fromhex(h[2:]) if isinstance(h, str) and len(h) > 2 else b""
    if not b:
        return []
    k = b[0] & 3
    n, i = (b[0] >> 2, 1) if k == 0 else (int.from_bytes(b[:2], "little") >> 2, 2)
    out = []
    for _ in range(n):
        e = b[i:i + 44]
        if len(e) < 44:
            break
        out.append([int.from_bytes(e[40:44], "little"), int.from_bytes(e[32:40], "little")])
        i += 44
    return sorted(out)


def seat_eta(lap, cap, rate, head):
    """这家还要多少秒才有一个空位：现在就有 = 0；看不出来 = None。"""
    live = [x for x in lap if x[0] > head]
    used = sum(x[1] for x in live)
    if used + rate <= cap and len(live) < 64:
        return 0
    for x in live:                       # 按到期先后一个个放出来，直到放得下我们这一条
        used -= x[1]
        if used + rate <= cap:
            return max(0.0, (x[0] - head) * block_s())
    return None


def seat_candidates(data, balance, state, rep):
    """12-31：好矿工的位子 99% 被别人几小时的长单占着，短单根本轮不到。位子到期的区块是链上写明的：
    挑一家几分钟内有位子到期的好矿工，先把推理进程准备好，到点就开（flop_multiturn.mjs waitSeat），占住以后做几个小时。返回候选（按先后），没有返回 []。"""
    caps = read_cache_json(BASE_DIR / "miner-caps.json", {})
    caps = caps if isinstance(caps, dict) else {}
    fails, good = state.get("miner_failures") or {}, []
    for m in data.get("miners", []):
        a, e = m.get("miner"), caps.get(m.get("miner"))
        rate, cap = (_int_or(e.get("rate")), _int_or(e.get("cap"))) if isinstance(e, dict) else (0, 0)
        if not a or not m.get("endpoint") or not m.get("model") or not SEAT_RATE[0] <= rate <= SEAT_RATE[1] or cap < 2 * rate:
            continue
        if miner_filter(m, "pre") or house_bad(m["endpoint"]) or fleet_excluded(a) or miner_busy(a) not in (None, "MinerCapacityFullyReserved", "OfferNonceUsed", "no live signed offer"):
            continue
        if miner_busy("house" + house_key(m["endpoint"])):      # 整家后台不通，先歇着
            continue
        lf = parse_time(fails.get(a))
        if lf and now() - lf < timedelta(seconds=MINER_COOLDOWN_S):
            continue
        ok, bad = (fleet_miner_stats().get(endpoint_owner(m["endpoint"])) or [0, 0])[:2]
        p = (ok * 2 + float(m.get("success_rate") or 0.5) * 4 + 1) / ((ok + bad) * 2 + 4 + 2)
        if p < 0.35:                       # 12-31：以前要 0.6。这个数是按带报价的普通单算的，抢报价失败也算在里面；长单行不行另有名单（bare-rules）管，没做成过的每台只派一个去探
            continue
        st = fleet_miner_stats().get(endpoint_owner(m["endpoint"])) or []
        good.append({**m, "rate": rate, "cap_all": cap, "p": max(p, 0.6), "tried": ok >= 10 and ok >= 0.7 * bad and len(st) >= 4 and float(st[3] or 0) >= 0.15 * ok})
    if not good:
        return []
    rooms = miner_rooms([a for a, e in caps.items() if isinstance(e, dict) and _int_or(e.get("eff")) >= FAST_MIN_RATE])      # 20 秒量一次的空位
    lap, head = miner_lapses([g["miner"] for g in good]), head_est()
    if not lap or head is None:
        rep.add("  等位子：占位到期表或当前区块读不到，这轮照旧")
        return []
    out, soon, H, rules = [], 0, {}, bare_rules()
    for g in good:                      # 12-31：速率高、位子却空着的多半是别人试过不要的：只等别人抢着用的家
        g["used"] = sum(x[1] for x in lap.get(g["miner"], []) if x[0] > head) / g["cap_all"]
        H.setdefault(house_key(g["endpoint"]), []).append(g["used"])
    good = [g for g in good if g["miner"] in lap and (g["tried"] or g["used"] >= SEAT_USED and not (len(H[house_key(g["endpoint"])]) >= 4 and sorted(H[house_key(g["endpoint"])])[len(H[house_key(g["endpoint"])]) // 2] < SEAT_USED))]       # tried = 我们的普通单在这家做成过不少，位子空着也不是陷阱

    tcaps = bare_turn_caps()

    def one(g, lap, fresh=False):
        # 12-31 实测：盯 469 家三分钟，空出 34 个位子，12 块以后还有 85% 没人占，40 块以后 62%。所以先找现在就空着的；没有再等几分钟内到期的
        n = rooms.get(g["miner"])
        eta = seat_eta(lap[g["miner"]], g["cap_all"], g["rate"], head)
        if not fresh and n is not None:
            eta = 0 if n >= 1 else None if eta == 0 else eta
        if eta is None or eta > SEAT_ETA:
            return None
        ru = rules.get(house_key(g["endpoint"])) or {}
        if ru.get("max") is not None and ru["max"] < 3000:
            return None
        # 位子难抢：做得满的家，抢到一个就多占几个小时；没做成过的先开最短的
        want = max(BARE[0]["window"], BARE[0].get("good") or 0) if bare_proven(ru) else BARE[0]["window"] if _int_or(ru.get("good")) else BARE_MIN_BLOCKS
        # 各家都有最低押金（6 起）：速率两万的开 3600 块和 7000 块押的一样多，按押金够得着的最长时长开（以前一半的单子白白少做一半）
        want = max(want, min(int(max(BARE_FLOOR, float(ru.get("min") or 0)) / (g["rate"] * BARE_TARIFF * 1.031)), 10800))
        b = bare_plan({"offer_min": max(BARE_FLOOR, float(ru.get("min") or 0))}, g["rate"], {**BARE[0], "window": min(want, ru.get("max") or 10 ** 9)})
        b = bare_turn_fit(b, g, tcaps.get(g["miner"]) or tcaps.get("@" + house_key(g["endpoint"])), BARE[0], max(BARE_FLOOR, float(ru.get("min") or 0)))
        if not b or balance < b["escrow"] + CUR_RESERVE:
            return None
        real, _n = real_rate({**g, "cap": g["rate"]})
        w = (g["p"] * min(g["rate"], 30000) / 20000) ** 2 * max(0.3, min(real / 0.4, 1.8)) * (0.25 if 0 < eta < 40 else 1.0) / (1 + eta / 600)
        w *= 8.0 if bare_proven(ru) else 4.0 if _int_or(ru.get("good")) > _int_or(ru.get("bad")) else 0.5       # 12-31：一家行不行，基本每次都一样：做下来过的优先，没试过的少试
        free = 1 if eta else max(1, min(3, int((g["cap_all"] - sum(x[1] for x in lap[g["miner"]] if x[0] > head)) // g["rate"])))
        return (g["rnd"] ** (1 / max(w, 1e-6)), {**g, "free": free, "escrow": b["escrow"], "cap": g["rate"], "v_est": b["gn"] * float(MT_PRICE), "real": real, "arm": "bare", "max_dur": b["window"],
                                                 "offer_turns": b["turns"], "seat": round(eta), "bare": {"window": b["window"], "turns": b["turns"], "seat": True,
                                                 "wait_s": int(eta + 45), "block_s": block_s(), "losses": 2, "min_window": 3000}})
    for g in good:
        g["rnd"] = RNG.random()
    out = sorted((c for c in (one(g, lap) for g in good) if c), key=lambda z: -z[0])
    soon, out = len(out), [c for _k, c in out[:14]]
    if out:                             # 上面用的是全队共用的旧表（速率最久 6 小时、占位最久 25 分钟）：入围的十几家现查一遍，按现在的情况再排
        L = [c["miner"] for c in out]
        miner_caps(L, 900)
        c2, (now2, okn) = read_cache_json(BASE_DIR / "miner-caps.json", {}), resv_fetch(L)
        new = []
        for g in out:
            e = c2.get(g["miner"]) if isinstance(c2, dict) else None
            rate, cap = (_int_or(e.get("rate")), _int_or(e.get("cap"))) if isinstance(e, dict) else (0, 0)
            if SEAT_RATE[0] <= rate <= SEAT_RATE[1] and cap >= 2 * rate and (g["miner"] in now2 or not okn):
                new.append(one({**g, "rate": rate, "cap_all": cap}, now2 if okn else lap, bool(okn)))
        out = seat_pick([x for x in new if x])
    rep.add(f"  等位子开长单：合适的好矿工 {len(good)} 家，有空位或 {SEAT_ETA // 60} 分钟内到期的 {soon} 家" + ("；" + " → ".join(f"{c['name']}（{c['seat']} 秒后，押 {fmt(c['escrow'])}，约 {c['v_est']:.1f} 凭证）" for c in out) if out else ""))
    return out


BARE_TURN_G = 675_000         # 一轮最多大约做这么多 G_n（一轮的文字有上限；实测 30 条：48–49 轮做 0.66 凭证）


def bare_turn_caps(new=None):
    """矿工给“不带报价的单子”限的最多轮数：{矿工或 @家: 上限}，记一天。
    01-02：有的好矿工开始回 unsolicited_bare_open_max_turns_226_gt_39（最多 39–55 轮）。以前见到 unsolicited 就当“整家不接”，
    把好矿工停掉了；其实把轮数报小就接，一单还有 0.5–0.7 凭证。"""
    p, t = BASE_DIR / "bare-turns.json", time.time()
    d = read_cache_json(p, {})
    d = {k: v for k, v in d.items() if isinstance(v, list) and len(v) == 2 and isinstance(v[0], int) and 0 <= t - float(v[1]) < 86400} if isinstance(d, dict) else {}
    if new:
        d.update({k: [int(v), int(t)] for k, v in new.items()})
        try:
            write_cache_json(p, d)
        except OSError:
            pass
    return {k: v[0] for k, v in d.items()}


def bare_turn_fit(b, g, turns, bare, lo):
    """按矿工的轮数上限改这一单：轮数报小，押金和时长也跟着缩（轮数少，做不满那么久）。太少、不值手续费的返回 None。"""
    if not b or not turns or b["turns"] <= turns:
        return b
    per = g["rate"] * BARE_TARIFF * 1.031
    b = bare_plan({"offer_min": lo}, g["rate"], {**bare, "window": max(BARE_MIN_BLOCKS, min(b["window"], int(lo / per)))})
    if not b:
        return None
    b = {**b, "turns": min(b["turns"], turns), "gn": min(b["gn"], turns * BARE_TURN_G)}
    return b if b["gn"] * 2e-8 >= 0.25 else None


def bare_rules():
    """各家对“不带报价的单子”自己的规矩（矿工开了以后才说，那时手续费已经付了）：{家: {"max": 最长几块, "min": 最低押金, "at": 时间}}，记一天。"""
    d = read_cache_json(BASE_DIR / "bare-rules.json", {})
    t = time.time()
    out = {}
    for k, v in d.items() if isinstance(d, dict) else []:
        if isinstance(v, dict) and 0 <= t - float(v.get("at") or 0) < 86400:
            if v.get("max") == 0 and _int_or(v.get("bad")) == 1 and t - float(v["at"]) > 3 * 3600:
                v = {a: b for a, b in v.items() if a != "max"}      # 只坏过一次的：停 3 小时再试
            elif v.get("max") == 0 and _int_or(v.get("streak")) >= 3 and _int_or(v.get("good")) > _int_or(v.get("bad")) and t - float(v["at"]) > 3 * 3600:
                v = {**{a: b for a, b in v.items() if a != "max"}, "streak": 2}      # 平时不错、连着坏 3 次停下来的：歇 3 小时再试一条
            out[k] = v
    return out


def note_bare_rule(m, mts, rep):
    """从矿工拒绝的原话里记下规矩；看不懂的“不接不带报价的单子”= 这家先不等（max = 0）。"""
    e, h = " ".join([str(mts.get("error") or "")] + [str(x.get("msg") or "") for x in mts.get("errors") or [] if isinstance(x, dict)]), house_key(m.get("endpoint"))
    new = {}
    if re.search(r"inference_cap_\d+_ge_\d+", e):      # 这台同时做的条数满了（有的最多 10 条）：一时没空，不算这家坏；这台会歇半小时
        rep.add(f"    {m.get('name')} 同时做的条数满了，不算这家不好")
        return
    a = re.search(r"max_turns_\d+_gt_(\d+)", e)
    if a and int(a.group(1)) > 0:             # 只是嫌轮数多：记下上限，下次按它开，不算这家不好
        n = int(a.group(1))
        old = bare_turn_caps().get("@" + h)
        bare_turn_caps({str(m.get("miner")): n, **({"@" + h: min(n, old or n)} if h else {})})
        rep.add(f"    记下 {m.get('name')} 的规矩：不带报价最多 {n} 轮，下次按这个开")
        return
    a = re.search(r"max_duration_\d+_gt_(\d+)", e)
    if a:
        new["max"] = int(a.group(1))
    elif "unsolicited" in e or "single_turn_required" in e:
        new["max"] = 0
    elif not _int_or(mts.get("turns")) and mts.get("open_tx_ok") and re.search(r"handshake|first turn did not start|turn_queue_timeout|→ [45]\d\d", e) and "minimum of" not in e:
        # 通道开了却没接上（不让进、不理人、连不上）。一家没接上，下一次多半还是接不上：没做成过的一次就先停 3 小时，两次停一天
        ru = bare_rules().get(h) or {}
        new["bad"], new["streak"] = _int_or(ru.get("bad")) + 1, _int_or(ru.get("streak")) + 1
        if new["bad"] > _int_or(ru.get("good")) or new["streak"] >= 3:
            new["max"] = 0
    a = re.search(r"minimum of ([\d.]+)", e)
    if a:
        new["min"] = float(a.group(1).rstrip("."))
    if not new or not h:
        return
    d = bare_rules()
    d[h] = {**(d.get(h) or {}), **new, "at": time.time()}
    try:
        write_cache_json(BASE_DIR / "bare-rules.json", d)
    except OSError:
        pass
    rep.add(f"    记下 {h} 的规矩：" + "，".join(x for x in (("不接不带报价的单子" if new.get("max") == 0 else f"不带报价最长 {new['max']} 块") if "max" in new else "", f"最低押 {new['min']} FLOP" if "min" in new else "", f"没接上第 {new['bad']} 次" if "bad" in new else "", f"长单做下来 {new['good']} 次" if "good" in new else "") if x))


def note_bare_result(m, mts, ok, rep):
    """一条长单落账以后记这一家：结算了、凭证也像样 = good，做满目标九成 = full，不到一半 = low；做了没结、或者结了也没几个凭证 = bad。
    12-31：以前只看“做没做下来”，15 条一条没结、7 条一共 0.2 凭证的，一直没停。"""
    h, v, t = house_key(m.get("endpoint")), _int_or(mts.get("gn")) * 2e-8, _int_or(mts.get("target_gn")) * 2e-8
    if not h or not mts.get("open_tx_ok") or not _int_or(mts.get("turns")):
        return                                        # 没接上的由 note_bare_rule 记
    d = bare_rules()
    ru = dict(d.get(h) or {})
    if ok and v >= 0.1:
        ks = ["good"] + (["full"] if t > 0 and v >= 0.9 * t else ["low"] if v < 0.5 * t else [])
    else:
        ks = ["bad"]
    for k in ks:
        ru[k] = _int_or(ru.get(k)) + 1
    ru["streak"] = _int_or(ru.get("streak")) + 1 if ks == ["bad"] else 0
    if ru["streak"] >= 3 or ru.get("bad") and _int_or(ru["bad"]) > _int_or(ru.get("good")):
        ru["max"] = 0
    d[h] = {**ru, "at": time.time()}
    try:
        write_cache_json(BASE_DIR / "bare-rules.json", d)
    except OSError:
        pass
    if ks == ["bad"]:
        rep.add(f"    记下 {h}：这条{'没结算' if not ok else f'只有 {v:.2f} 凭证'}，累计不好 {ru['bad']} 次、好 {_int_or(ru.get('good'))} 次" + ("，先不选" if ru.get("max") == 0 else ""))


def bare_margin(win):
    """结尾留给结算的区块：160 轮登记要两三分钟，几百轮的多留一点。"""
    return BARE_MARGIN if win <= 7200 else BARE_MARGIN + 400


def bare_proven(ru):
    """这一家的长单基本都能做满（最少 5 条，做满的是不好的 3 倍以上）：可以一次开得更久。"""
    f = _int_or(ru.get("full"))
    return f >= 5 and f >= 3 * (_int_or(ru.get("low")) + _int_or(ru.get("bad")))


def bare_plan(c, cap, bare):
    """这家不带报价能开多长、押多少、做几轮：{"window", "turns", "escrow", "gn"}；开不了返回 None。
    押金取“链上最低”和“这家报价的最低押金”里大的（官方程序核对报价时要求押金不低于它）；超过上限就缩短时长。"""
    if cap < FAST_MIN_RATE:
        return None
    per = cap * BARE_TARIFF * 1.03                        # 多押 3%：提交前速率可能变一点
    win = min(bare["window"], int(float(bare["top"]) / per))
    if win < BARE_MIN_BLOCKS:
        return None
    esc = max(Decimal(str(win * per)), Decimal(c.get("offer_min") or 0)).quantize(Decimal("0.01"), rounding=ROUND_UP)
    if esc > bare["top"]:
        return None
    mg = bare_margin(win)
    g = min(cap * (win - mg), int(float(esc) * MT_FILL / float(MT_PRICE)))
    return {"window": win, "turns": min(1000, g // G_PER_TURN + 12), "escrow": esc, "gn": g}


def long_test_arm(picked):
    """12-22 长通道小样本测试。mt-overrides.json 写 {"long_share": 0.25, "long_until": "2026-12-23T00:30:00+08:00"}：
    钱多的钱包、候选里有长通道矿工时，随机抽 25% 先试长通道（"long"），其余照旧（"base"）；过了 long_until 自动停。
    没写 long_share、过期、不符合条件都返回 None，行为和以前完全一样。分组记在 settlements 的 lt 里。"""
    ov = read_cache_json(BASE_DIR / "mt-overrides.json", {})
    ov = ov if isinstance(ov, dict) else {}
    if URGENT[0]:
        return None
    try:
        share = float(ov.get("long_share") or 0)
    except (TypeError, ValueError):
        return None
    until = parse_time(ov.get("long_until"))
    if share <= 0 or not until or now() >= until or not CUR_SPEND_ALL or CUR_HIGH_ESCROW[0] or not any(is_long_offer(c) for c in picked):
        return None
    return "long" if RNG.random() < share else "base"


FAST = [None]              # 本轮分到的组：None = 没在测；"base" = 照旧；"fast" = 高速矿工优先
FAST_CAP = [None]          # fast 组这一轮的押金上限
FAST_MIN_RATE = 12000      # 每通道速率（G/块）到这么多才算高速
DUE = [False]              # 这一轮是“已经花够、花过 5 以上，接着花”（due_more，small_hold 里定）
GROW = [False]             # 这一轮是不是按“小钱包养大”的办法做的（记在 settlements 的 arm = grow）


SIDE_IDS = [frozenset()]   # 这一轮开始前就在链上的旧通道（失败后还没到期的），开新单时不算它


def side_ok(balance, n=1):
    """12-30：失败的单子，通道要等到期（几十分钟到一个多小时）才退押金，以前这段时间钱包一直干等：余额 20 以上的钱包有两成时间耗在这上面。
    mt-overrides.json 写 "side_min": 20 = 余额到 20、旧通道不超过 2 条的，不等它，接着开下一单；旧押金到期照样自动退。
    同一个钱包同一时间只有一个进程（单实例锁），所以开轮时看到的通道都没人在用。没写、写坏了：和以前一样等。"""
    ov = read_cache_json(BASE_DIR / "mt-overrides.json", {})
    v = ov.get("side_min") if isinstance(ov, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 10 or balance is None or n > 2:
        return False
    return Decimal(balance) >= Decimal(str(v))


def due_more(claims, settlements, balance):
    """12-30 官方把每个钱包 24 小时的上限从 100 提到 10,000 以后：续领 = 上次领水后花掉的 2 倍（最少 10），花过 5 以上，再花多少就多领多少的 2 倍，攒着不花没有好处。
    mt-overrides.json 写 "due_min": 4.5 = 已经花够续领、上次领水后花掉 5 以上、余额到 4.5 的，接着开押金 grow_big_min 以上的单（和“养大”一样挑矿工）。
    领水不花手续费，所以不留“万一退款”那份钱。没写、写坏了、还没花够，都和以前一样（先攒着）。"""
    ov = read_cache_json(BASE_DIR / "mt-overrides.json", {})
    v = ov.get("due_min") if isinstance(ov, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 3 or balance is None or Decimal(balance) < Decimal(str(v)):
        return False
    lt = parse_time((claims.get("last_success") or {}).get("time")) if isinstance(claims, dict) else None
    if not lt or spend_gap(claims, settlements) > 0:
        return False
    p = sum(float(to_dec(x.get("minerPaid")) or 0) for x in settlements[-80:] if (parse_time(x.get("time")) or lt) > lt)
    return p / 0.85 >= 4.9


def grow_cap(balance):
    """小钱包养大（默认关，说明见 docs/growing.md）。mt-overrides.json 写
    {"grow_wallets": "all" 或 ["w001"], "grow_escrow": 6.5, "grow_min": 10, "grow_big_min": 3, "grow_until": "2027-01-31T00:00:00+08:00"}：
    名单里（"all" = 全部）的钱包余额到 grow_min 就不再“花够续领就停”，每次押金放宽到 grow_escrow、优先找高速矿工。续领给的是“到账那一刻已花押金 × 2”，
    排队等水时接着花，领回来的更多。返回押金上限；没写、不在名单、过期、余额不够返回 None，和以前一样。"""
    ov = read_cache_json(BASE_DIR / "mt-overrides.json", {})
    names = ov.get("grow_wallets") if isinstance(ov, dict) else None
    if balance is None or not (names == "all" or isinstance(names, list) and wallet_name(WORKDIR) in names):
        return None
    until = parse_time(ov.get("grow_until"))
    try:
        top, low = Decimal(str(ov.get("grow_escrow") or 6.5)), Decimal(str(ov.get("grow_min") or 10))
    except (TypeError, ValueError, InvalidOperation):
        return None
    if not until or now() >= until or (Decimal(balance) < low and not DUE[0]):
        return None
    return min(top, MAX_ESCROW)


def grow_big_only(claims, settlements, balance):
    """养大的钱包余额还不到 small_stop、又已经花够续领：再花只值得花在大单上。返回最低押金，其他情况返回 None。
    12-26 试验里 10–15 FLOP 的钱包抢不到大单时会退回去开 1 FLOP 左右的小单，开 7 次成 1 次，白占名额。"""
    if not GROW[0] or balance is None or not (small_stop() > 0 and balance < small_stop()) or spend_gap(claims, settlements) > 0:
        return None
    ov = read_cache_json(BASE_DIR / "mt-overrides.json", {})
    try:
        return Decimal(str(ov.get("grow_big_min", 3))) or None
    except (AttributeError, TypeError, ValueError, InvalidOperation):
        return Decimal(3)


def fast_test_arm(balance):
    """12-23 高速矿工小样本测试。mt-overrides.json 写 {"fast_share": 0.25, "fast_until": "…", "fast_escrow": 15}：钱多的钱包随机抽 25%，
    押金上限放宽到 fast_escrow（另外不超过余额的三分之一、并至少留 4 FLOP），按“成功率 × 速率”挑矿工；其余照旧。分组记在 settlements 的 arm 里。"""
    FAST[0] = FAST_CAP[0] = None
    GROW[0] = False
    if URGENT[0]:
        return None
    ov = read_cache_json(BASE_DIR / "mt-overrides.json", {})
    ov = ov if isinstance(ov, dict) else {}
    g = grow_cap(balance) if CUR_SPEND_ALL and mt_bin() else None
    if g:
        try:
            top = Decimal(str(ov.get("fast_escrow") or 15))      # 钱多的照样按余额的三分之一放宽，但不超过 fast_escrow
        except InvalidOperation:
            top = Decimal(15)
        cap = min(max(g, min(balance / 3, top)), MAX_ESCROW, balance - (CUR_RESERVE if DUE[0] else max(CUR_RESERVE, Decimal(4))))
        FAST[0], GROW[0] = "fast", True
        FAST_CAP[0] = max(cap, min(MAX_ESCROW, SESSION_ESCROW)).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        return "fast"
    try:
        share, top = float(ov.get("fast_share") or 0), Decimal(str(ov.get("fast_escrow") or 15))
    except (TypeError, ValueError, InvalidOperation):
        return None
    until = parse_time(ov.get("fast_until"))
    if share <= 0 or not until or now() >= until or not CUR_SPEND_ALL or not mt_bin():
        return None
    FAST[0] = "fast" if RNG.random() < share else "base"
    if FAST[0] == "fast":
        cap = min(top, MAX_ESCROW, balance / 3, balance - max(CUR_RESERVE, Decimal(4)))
        FAST_CAP[0] = max(cap, min(MAX_ESCROW, SESSION_ESCROW)).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    return FAST[0]


def is_fast(c):
    return (c.get("cap") or 0) >= FAST_MIN_RATE and _int_or(c.get("offer_turns")) >= 20 and (c.get("real") is None or c["real"] >= 0.05)


def fast_order(cands):
    """fast 组的尝试顺序：高速矿工在前，按“估计每小时凭证”² 加权随机（见 real_rate）；都不行再用其余的。
    12-31：每小时凭证里摊进找矿工的时间（hold，一单做得长的占便宜）；两分钟内刚挂的报价多半还在、矿工也真有空位，优先。"""
    def w(c):
        return max((float(c.get("real") or 0) * 10 * (1.3 if c.get("avail") else 1.0) * float(c.get("hold") or 0.6) / 0.6) ** 2
                   * (1.5 if (c.get("offer_age") or 1e9) < 120 else 1.0) * flop_factor(c), 1e-9)
    f = [c for c in cands if is_fast(c)]
    f.sort(key=lambda c: RNG.random() ** (1.0 / w(c)), reverse=True)
    ids = {id(c) for c in f}
    return f + [c for c in cands if id(c) not in ids and c["escrow"] <= SESSION_ESCROW], len(f)


G_PER_TURN = 600_000           # 一轮最多做约 60 万 G（3 万字的材料；实测 57–62 万，约 0.012 凭证）
SHORT_LIFE, SHORT_MARGIN = 3000, 600       # 时长不到 3000 块的通道，结算要多留时间（和 flop_multiturn.mjs 的 short_life / short_margin 一致）
OPEN_COST_H = 2.0              # 开成一单要付出的代价，折成名额小时：名额经常空着、缺的是“开成一单”的机会，所以往大里算，每单能拿得多的优先。mt-overrides.json 的 open_cost_h 可以改
RICH = [None]                  # 这个钱包的余额（mt_apply_caps 里记）：FLOP 不能在钱包之间挪，钱多的钱包不用省着花


def session_plan(c, cap):
    """12-31：这份报价最多能做多少 G、大约占名额几小时。以前只按“速率 × 时长”估，没看报价的轮数上限：只让做 20 轮的（一单约 0.24 凭证）
    被估成 1.3–2.4，排到能做 45 轮的（一单约 0.54）前面，六七成的单子都开成了 20 轮的。"""
    dur, turns = _int_or(c.get("max_dur")) or MAX_DURATION_S, _int_or(c.get("offer_turns")) or 45
    use = max(0, min(dur - (SHORT_MARGIN if dur < SHORT_LIFE else MT_CLOSE_MARGIN), MT_MAX_BLOCKS))
    speed = min(cap, 25000)      # 标称更高的，实际也很少跑得到
    g = min(speed * use, min(turns, 45) * G_PER_TURN)
    return g, g / max(speed, 1) * 2.1 / 3600 + 0.08


def mt_apply_caps(picked, balance, use_life=False):
    """多轮模式：按矿工校准算力定每个候选的托管额和预计凭证。结算要求 G_n ≤ 算力 × 已过区块，
    所以一条通道最多做到 算力 × MT_SETTLE_BLOCKS 个 G_n（× 2e-8 就是凭证）；托管多了做不满，多出来的只是白付给矿工。
    校准过期的（算力 0）去掉：SDK 结算时会当成没算力去退款，白付开通道手续费。返回 (候选, 报告里的一句话)。"""
    RICH[0] = float(balance) if balance is not None else None
    try:
        wait_h = min(10.0, max(0.0, float(read_cache_json(BASE_DIR / "mt-overrides.json", {}).get("open_cost_h", OPEN_COST_H))))
    except (AttributeError, TypeError, ValueError):
        wait_h = OPEN_COST_H
    caps = miner_caps([c["miner"] for c in picked])
    if caps is None:
        return picked, "多轮：这次读不到矿工校准算力，托管和排序照旧"
    mult = _LAST_MULT[0] or GAS_REF_MULT
    fee = float(OPEN_FEE_PER_MULT * Decimal(str(mult)))
    out, dropped = [], 0
    for c in picked:
        cap = caps.get(c["miner"])
        if cap is None:
            out.append(c)
            continue
        if cap <= 0:
            dropped += 1
            continue
        blocks = MT_EST_BLOCKS
        if use_life and is_long_offer(c):      # 长通道测试：按这个矿工报价里的真实寿命估（和 flop_multiturn.mjs 的算法一样）
            blocks = max(blocks, min(_int_or(c.get("max_dur")) - MT_CLOSE_MARGIN, MT_MAX_BLOCKS))
        v_cap = Decimal(cap * blocks) * MT_PRICE
        esc = Decimal(c["escrow"])
        if CUR_SPEND_ALL:
            want = (v_cap / Decimal(str(MT_FILL))).quantize(Decimal("0.01"), rounding=ROUND_UP)
            hi = min(max(MT_ESCROW, min(FAST_CAP[0], Decimal(3))) if FAST_CAP[0] and is_fast({**c, "cap": cap}) else MT_ESCROW,
                     MAX_ESCROW, FAST_CAP[0] or SESSION_ESCROW, (balance - CUR_RESERVE).quantize(Decimal("0.01"), rounding=ROUND_DOWN))
            lo = max(Decimal(c.get("offer_min") or 0), CUR_MIN_ESCROW or MIN_ESCROW).quantize(Decimal("0.01"), rounding=ROUND_UP)
            esc = max(lo, min(want, hi))
        g, hours = session_plan(c, cap)
        v = min(float(esc) * MT_FILL, g * float(MT_PRICE))
        real, nominal = real_rate({**c, "cap": cap})
        v = v * max(0.02, min(real / max(nominal, 1e-6), 2.0))      # 12-23：标称打个实测的折扣
        if BARE[0]:
            b = bare_plan(c, cap, BARE[0])
            if not b:
                continue
            hours = b["window"] * 2.1 / 3600
            out.append({**c, "cap": cap, "escrow": b["escrow"], "v_est": b["gn"] * float(MT_PRICE) * max(0.02, min(real / max(nominal, 1e-6), 2.0)), "fee_est": fee, "real": real,
                        "hold": hours / (hours + wait_h), "bare": {"window": b["window"], "turns": b["turns"]}})
            continue
        out.append({**c, "cap": cap, "escrow": esc, "v_est": v, "fee_est": fee, "real": real, "hold": hours / (hours + wait_h)})
    ok = [c for c in out if c.get("cap")]
    caps_s = sorted(c["cap"] for c in ok)
    note = (f"多轮：按每通道速率定托管和排序（速率中位 {caps_s[len(caps_s) // 2]:,} G/块" if caps_s else "多轮：按每通道速率定托管（")
    if CUR_HIGH_ESCROW[0]:
        note += f"，这个钱包可以用押金到 {fmt(CUR_HIGH_ESCROW[0])} 的矿工：候选里 {sum(1 for c in ok if c['escrow'] > SESSION_ESCROW)} 个"
    note += (f"，校准过期去掉 {dropped} 个" if dropped else "") + "）"
    return out, note


def run_session(addr, m, settlements, rep, agent_state, prompts):
    bal_before = get_balance(addr)
    if bal_before is None or bal_before < m["escrow"] + CUR_RESERVE:
        rep.add("    余额读取失败或不足，跳过")
        return "skip"
    v_before = voucher_total(addr)
    pid, prompt = next_prompt(agent_state, prompts, rep)
    rep.add(f"    推理问题 #{pid + 1}/{len(prompts)}：{prompt.replace(chr(10), ' ｜ ')[:60]}")
    sent = prompt + (" /no_think" if NO_THINK and "qwen3" in str(m["model"]).lower() else "")
    mt = mt_bin()
    mt_stats = WORKDIR / "mt-stats.json"
    if mt:
        try:
            mt_stats.unlink()
        except OSError:
            pass
        _cfg = mt_build(prompts, m, mt_stats)
        _cfg["tip_flop"] = mt_tip(bal_before, m["escrow"])
        _cfg["tip_auto"] = mt_tip_auto(bal_before, m["escrow"])
        _cfg["open_era"] = OPEN_ERA
        _cfg["escrow_raw"], _cfg["min_dur"] = str(int(Decimal(str(m["escrow"])) * UNIT)), MAX_DURATION_S      # 等报价时知道什么样的合适（waitOffers）
        if m.get("bare"):
            w = m["bare"]["window"] + int(m["bare"].get("wait_s", 0) / 2.6)
            _cfg.update(bare=m["bare"], seat_at=m["miner"], max_blocks=m["bare"]["window"] - bare_margin(m["bare"]["window"]), close_margin_blocks=bare_margin(m["bare"]["window"]), max_turns=m["bare"]["turns"],
                        max_wall_s=int(w * 2.6) + 300, hard_s=int(w * 2.9) + 1500)
        _slim = node_slim_arm()
        if _slim:
            _cfg["slim"] = True
            mt = mt[:1] + NODE_SLIM + mt[1:]
        save_json(WORKDIR / "mt-cfg.json", _cfg)
        sent = "@@MT@@"
        rep.add(f"    多轮长上下文：同一通道连续多轮，目标把 G_n 做到托管 {fmt(m['escrow'])} 的 {MT_FILL:.0%}（凭证 = G_n × 2e-8）")
    started = now()
    r = run_flop_wss(["session", "run", "--miner", m["miner"], "--endpoint", m["endpoint"], "--model", m["model"],
                  "--prompt", sent, "--max-flop", str(m["escrow"]), "--max-tokens", MT_MAX_TOKENS if mt else MAX_TOKENS,
                  "--max-duration", str(MAX_DURATION_S), "--via", "force" if "seat" in m else SESSION_VIA, "--json"]
                 + (["--indexer", m.get("indexer") or OFFER_INDEXER] if SESSION_VIA != "force" and "seat" not in m else []),
                 keyed=True, timeout=(int(m["bare"]["window"] * 2.9) + 1500 + int(m["bare"].get("wait_s", 0)) if m.get("bare") else MT_SESSION_TIMEOUT_S) if mt else SESSION_TIMEOUT_S,
                 bin=(mt + [str(WORKDIR / "mt-cfg.json")]) if mt else None)
    mts = _safe_json(mt_stats, None) if mt else None
    mts = mts if isinstance(mts, dict) else None
    note_close_need(m, mts)
    if mts and mts.get("tip_skip"):
        rep.add(f"    没开通道：现在开通道要付约 {mts.get('tip_floor')} FLOP 小费才进得去，这次最多能付 {mts.get('tip')}（上限 {fmt(tip_cfg()['max'])}，也看余额够不够）；没提交、没花钱")
        return "tip_high"
    if mts and mts.get("rpc_lag"):
        rep.add(f"    没开通道：两个节点的已确认区块都落后（{mts['rpc_lag']} 块），交了也等不到结论；没提交、没花钱，过一会儿再试")
        return "rpc_down"
    if mts and str(mts.get("open_gone") or "").startswith("seat_") and _int_or((mts.get("seat") or {}).get("lost")):       # 抢输过、后来又等不到的也算：手续费已经付了。12-31：空位被别人抢先，进了块才被拒：白付了手续费，没开成
        rep.add(f"    没开通道：空位被别人抢先 {(mts.get('seat') or {}).get('lost')} 次（白付了手续费），换一家等")
        note_race_loss(mts)
        return "busy_paid"
    if mts and mts.get("open_gone"):       # 12-30：提交前就查到开不成：没提交、没花钱，换矿工
        kind, wait, why = OPEN_GONE.get(mts["open_gone"], (None, None, str(mts["open_gone"])))
        if kind:
            mark_miner_busy(m["miner"], kind, wait)
        rep.add(f"    没开通道：提交前查到{why}；没提交、没花钱，换一个矿工")
        return "busy"
    if mts and mts.get("tip_floor") is not None:
        rep.add(f"    小费：付了 {mts.get('tip')} FLOP（现在的门槛约 {mts['tip_floor']}），{'进了区块' if mts.get('open_tx_ok') else '没成功'}，用时 {mts.get('open_s')} 秒"
                + (f"，交了 {mts['open_tries']} 次" if (mts.get("open_tries") or 1) > 1 else "")
                + ("；通知没收到，是自己到链上查到通道已经开成的" if mts.get("open_via") == "poll" else ""))
    if mts and isinstance(mts.get("close"), dict):
        _c = mts["close"]
        rep.add(f"    结算：请求矿工 {_c.get('asks')} 次，等了 {_c.get('wait_s')} 秒，矿工登记证据 {_c.get('ev', '?')}/{mts.get('turns')} 笔"
                + (f"；放手原因 {_c['quit']}" if _c.get("quit") else "") + (f"（这家要求至少剩 {_c['needs']} 个区块才肯结算，记下了）" if _c.get("needs") else ""))
    if mts and mts.get("turns"):
        gn = int(mts.get("gn") or 0)
        rep.add(f"    多轮：{mts['turns']} 轮，用时 {mts.get('seconds')} 秒，通道 G_n {gn:,}（目标 {int(mts.get('target_gn') or 0):,}，"
                f"矿工算力 {mts.get('cap') or '?'} G/秒，停止原因 {mts.get('stop')}"
                + (f"，{mts['error'][:60]}" if mts.get("error") else "") + f"）；按 G_n×2e-8 约 {gn * 2e-8:.4f} 凭证")
    if mts and m.get("bare"):
        note_bare_rule(m, mts, rep)
    if mts and m.get("bare") and mts.get("open_tx_ok") and not _int_or(mts.get("turns")) and not re.search(r"max_turns_\d+_gt_\d+", json.dumps(mts.get("errors") or "") + str(mts.get("error") or "")):
        mark_miner_busy(m["miner"], "NoStart", 1800)        # 整家好不好另算；这一台刚开了没接，全队先歇半小时
        rep.add(f"    {m['name']} 开了没接上：全队半小时内不去这台")
        _e = " ".join([str(mts.get("error") or "")] + [str(x.get("msg") or "") for x in mts.get("errors") or [] if isinstance(x, dict)])
        if "backend_unavailable" in _e and house_key(m.get("endpoint")):
            # 整家后台不通：再去开手续费白付、押金锁到过期。这种是整家的事：这台电脑 45 分钟内不去这一家
            mark_miner_busy("house" + house_key(m["endpoint"]), "HouseDown", 2700)
            rep.add(f"    {house_key(m['endpoint'])} 的后台不通（miner_backend_unavailable）：45 分钟内不去这一家")
    if mts and re.search(r"gas budget|turn budget used", str(mts.get("error") or "")) and _int_or(mts.get("turns")) < 12 and house_key(m.get("endpoint")):
        # 12-31：有几家每轮扣 2 FLOP 多的链上手续费，5 FLOP 押金 1 轮都做不了，12 FLOP 做 4 轮就收走 10 FLOP：整家停两天
        mark_miner_busy("house " + house_key(m["endpoint"]), "GasBudget", 48 * 3600)
        rep.add(f"    {house_key(m['endpoint'])} 每轮都从押金里扣链上手续费：全队两天内不选这一家")
    if mts and not mts.get("turns") and mts.get("stop") == "first_fail":
        rep.add(f"    多轮：第 1 轮就失败（{str(mts.get('error') or '')[:80]}），已立刻退出，不占着名额等通道到期；通道到期后再回收")
        try:
            slow = float(mts.get("seconds") or 0) >= 40 and "fetch failed" in str(mts.get("error") or "").lower() \
                and not str(mts.get("error")).startswith("handshake")      # 12-27：握手没接上，不是第 1 轮太慢
        except (TypeError, ValueError):
            slow = False
        if slow:   # 等了 40 秒以上连接被掐断：这个矿工第 1 轮太慢，这台电脑的代理等不了（Windows 的代理约 53 秒就断）
            _ss = min(1800, MT_SLOW_MINER_S) if mts.get("ab") == "h2" or isinstance(mts.get("h2"), dict) else MT_SLOW_MINER_S   # 开着保活还断，多半是矿工临时问题
            mark_miner_busy(m["miner"], "FirstTurnTimeout", _ss)
            rep.add(f"    {m['name']} 第 1 轮等了 {mts.get('seconds')} 秒被掐断：全队 {_ss // 60} 分钟内不再选它")
        elif re.search(r"queue.{0,3}full|gpu.{0,20}busy|overload|queue deadline|deadline exceeded", str(mts.get("error") or ""), re.I):
            mark_miner_busy(m["miner"], "GpuQueueFull", MT_QUEUE_FULL_S)
            rep.add(f"    {m['name']} 显卡排队满（等了几次还是满）：全队 {MT_QUEUE_FULL_S // 60} 分钟内不再选它")
    if mts and mts.get("stop") == "busy":   # 12-22：跑到一半矿工一直忙（launcher 已经等了约 5 分钟）：用已验证的轮次结算，全队先别再选它
        mark_miner_busy(m["miner"], "GpuQueueFull", MT_QUEUE_FULL_S)
        rep.add(f"    {m['name']} 一直显卡忙：全队 {MT_QUEUE_FULL_S // 60} 分钟内不再选它")
    if mts and (mts.get("wait_s") or mts.get("rpc_retries")):
        rep.add(f"    多轮：本地等结算条件 {mts.get('wait_s') or 0} 秒，RPC 断线重试 {mts.get('rpc_retries') or 0} 次")
    if r.get("rpc") and r["rpc"] != WSS_RPC:
        rep.add(f"    这次推理走备用 RPC {str(r['rpc']).split('//')[-1]}（官方连不上，或最近成功率比它低）")
    out = r["out"] if isinstance(r["out"], dict) else {}
    err = r["err"] if isinstance(r["err"], dict) else {}
    channel = out.get("channel") or err.get("channel")
    cli_ok = r["rc"] == 0 and bool(out.get("settle_tx"))

    # 不论 CLI 怎么说都到链上核对：CLI 常在“合作结算结果未知”时报 SESSION_FAILED，其实已经结算
    info = explorer_channel(channel)
    if channel and not cli_ok and not chan_paid(info):
        time.sleep(20)  # 浏览器索引可能慢几个区块，再看一次
        info = explorer_channel(channel) or info
    state = str(info.get("status") or "").lower() or None if info else None
    still_open = False
    chs = list_channels(addr, True, [channel] if channel else ())
    if chs is not None:
        for c in chs:
            if channel and str(c.get("channel_id", "")).lower() == channel.lower() and not state:
                state = ch_state(c)
            if not is_terminal(ch_state(c)) and not channel_stuck(c) and str(c.get("channel_id") or "").lower() not in SIDE_IDS[0]:
                still_open = True
    paid = chan_paid(info) or bool(state and "settled" in state)
    ok = cli_ok or paid
    # 链上结束的通道一律是 Closed（结算和退款都是），只有浏览器记录能区分；浏览器读不到时不能当成失败
    pay_unknown = not ok and info is None and state == "closed"
    coop = bool(out.get("cooperative")) if cli_ok else bool(info and info.get("cooperative"))
    bal_after = get_balance(addr)
    spent = (bal_before - bal_after) if bal_after is not None else None
    mp = to_dec((info or {}).get("minerPaid"))
    v_after = voucher_total(addr) if ok else None
    v_delta = (v_after - v_before) if (v_after is not None and v_before is not None and v_after > v_before) else None

    diag = err.get("diagnostics") or {}
    rec = {
        "time": iso(now()), "started": iso(started), "ok": ok, "cli_ok": cli_ok,
        "miner_name": m["name"], "miner": m["miner"], "endpoint": m["endpoint"], "model": m["model"],
        "prompt_id": pid + 1, "prompt": prompt, "escrow": str(m["escrow"]), "channel": channel,
        "open_tx": None,  # CLI 0.10.5 的输出不含开通道交易哈希，可在区块浏览器按通道查
        "settle_tx": (out.get("settle_tx") or ((info or {}).get("settlement") or {}).get("extrinsicHash")) if ok else None,
        "cooperative": coop, "channel_state": state,
        "minerPaid": str(mp / UNIT) if mp is not None else None,  # 链上实际付给矿工的（约为托管的 85%）
        "balance_before": str(bal_before), "balance_after": str(bal_after) if bal_after is not None else None,
        "net_spent": str(spent) if spent is not None else None,
        "fees_est": str(spent - m["escrow"]) if ok and spent is not None else None,  # 托管会全部花掉，余额差减托管≈手续费
        "refunded_est": str(m["escrow"]) if (not ok and state and any(w in state for w in ("expired", "timedout", "refunded"))) else None,
        "counts_as_spend": bool(ok and (coop or paid)),
        "payment_unknown": pay_unknown,  # 之后几轮由 refresh_settlements 到浏览器复查补记
        "voucher_before": str(v_before) if v_before is not None else None,
        "voucher_delta": str(v_delta) if v_delta is not None else None,  # 凭证按 finalized 区块铸造，没赶上的下一轮补
        "finish_reason": out.get("finish_reason"), "completion_tokens": out.get("completion_tokens"), "rpc": r.get("rpc"),
        "mt": mt_summary(mts), "offer_dur": m.get("max_dur"), "offer_turns": m.get("offer_turns"), **({"bare": m["bare"]["window"]} if m.get("bare") else {}), **({"lt": m["lt"]} if m.get("lt") else {}),
        **({"arm": m["arm"], "cap": m.get("cap"), "v_est": m.get("v_est")} if m.get("arm") else {}),
        "error": None if cli_ok else {
            "code": err.get("code") or ("CLI_TIMEOUT" if r["timeout"] else None),
            "message": str(err.get("message") or r["stderr"])[:300],
            "failure": diag.get("failure"), "recovery": diag.get("recovery"),
        },
    }
    settlements.append(rec)
    save_json(SETTLEMENTS, settlements)
    rep.sessions.append(rec)
    if mts and m.get("bare"):
        note_bare_result(m, mts, ok, rep)
    if not (mts or {}).get("open_dead"):        # 12-30：没排进区块、被链上拒绝，不是节点的错，不拿来比较节点
        rpc_note(r.get("rpc"), channel, ok, rec["error"])

    if ok:
        rep.add(f"    ✓ 推理成功并{'协作结算' if coop else '结算上链'}：通道 {channel}，结算 tx {tx_link(rec['settle_tx'])}")
        if not cli_ok:
            rep.add(f"      （CLI 报 {rec['error']['code']}：{rec['error']['message'][:80]}；但链上通道已是 {state}，以链上为准）")
        rep.add(f"      minerPaid={rec['minerPaid'] or '待浏览器确认'} FLOP，余额差 {fmt(spent)} FLOP，"
                f"估算手续费 {rec['fees_est'] or '?'} FLOP，"
                f"凭证 {('+' + fmt(v_delta)) if v_delta is not None else '稍后确认（按 finalized 区块铸造）'}")
        return "ok"
    e = rec["error"]
    rep.add(f"    ✗ 推理失败：{e['code']} {e['message'][:160]}")
    if outsiders_full(e.get("message")):
        mark_miner_busy(m["miner"], "名单外的名额满了", 3600)
        rep.add("      这台矿工只给自己名单里的钱包留名额，一小时内全队先不选它")
    if "no active calibration" in str(e.get("message") or ""):
        # 01-01 18 点：校准失效的矿工看着有空位，每个钱包都去试一次（没花钱，但白占一轮）：一小时内全队先不选它
        mark_miner_busy(m["miner"], "CalibrationUnavailable", 3600)
        rep.add("      这台矿工的校准失效了，一小时内全队先不选它")
    if e.get("failure") or e.get("recovery"):
        rep.add(f"      诊断：failure={e['failure']} recovery={e['recovery']}")
    rep.add(f"      通道 {channel or '未创建/未知'}，链上状态 {state or '未查到'}，余额差 {fmt(spent)} FLOP")
    dead = (mts or {}).get("open_dead")
    if dead == "expired" and not state:
        rep.add("      到链上查过：这笔开通道在有效期内没进区块，已经作废，没花钱")
        return "open_expired"
    if dead == "rejected" and not state:
        rep.add("      到链上查过：这笔开通道进了区块但被拒绝（报价被抢先用掉、或矿工容量满），白付了一次手续费；不算矿工失败")
        return "busy_paid"
    if pay_unknown:
        rep.add("      通道已在链上关闭，但区块浏览器读不到，判断不了有没有结算；先不算矿工失败，之后几轮会自动复查补记")
        return "unknown"
    msg = str(e.get("message") or "")
    low = msg.lower()
    if e.get("code") == "CLI_TIMEOUT" or "outcome unknown" in low or "outcome unconfirmed" in low:
        return "unknown"  # 多半是 RPC 慢：开通道/结算交易可能稍后才上链，不怪矿工，也不能马上再开一条
    if still_open or chs is None:
        return "channel_open"
    if "unsupported runtime spec version" in low:
        return "cli_old"     # 链上升级了运行时，CLI 还不认识：连不上链，没开通道，不怪矿工
    if "exceeds ceiling" in low or e.get("code") == "FEE_MULTIPLIER_EXCEEDED":
        return "fee_high"    # CLI 开通道前就拒了（链上倍数超过它的上限）：没开通道、没花钱，不怪矿工
    if "session offer discovery http" in low:
        return "index_err"   # 报价索引这次没返回报价（HTTP 503）：各个矿工都会碰到，没开通道，不怪矿工
    if "rpc unreachable" in low and not channel and spent is not None and abs(spent) < Decimal("0.001"):
        return "rpc_down"    # 12-20：CLI 连不上测试网 RPC（wss）：没开通道、没花钱，换哪个矿工都一样，不怪矿工
    # 多钱包同时抢同一个矿工的报价或容量：不是这个矿工坏了，不算失败；但标记一段时间别再选它
    # （容量已满、报价 nonce 被用掉都是开通道交易上链后才被拒，每次白付约 0.05 手续费）
    for k in MINER_BUSY_WAIT:
        if k in msg:
            mark_miner_busy(m["miner"], k)
            return "busy_paid" if k in PAID_REJECTS else "busy"
    return "failed"


# ---------------------------------------------------------------- 推文题库

# 生成规则：每个类别有若干句式模板，模板里的 {槽位} 从词库里随机取，组合数远大于 3000，去重后保存。
# 每条推文再随机配一个简短任务（回复 / 判断情绪 / 概括 / 翻译……），拼成发给矿工的问题。
TW_COMMON = {
    "time": ["今天", "刚刚", "周末", "昨晚", "早上", "下午", "晚上", "今天中午", "这周末", "前两天"],
    "end": ["", "", "", "有人和我一样吗？", "记录一下。", "就这样吧。", "大家怎么看？",
            "明天继续。", "开心。", "有点累。", "先睡了。", "冲！"],
    "emoji": ["", "", "", "😂", "🙃", "☕", "🔥", "😮‍💨", "👀", "🎉", "🥲", "✨", "👍", "🤔"],
    "n": [str(i) for i in range(2, 121)],
}

TW_CATEGORIES = {
    "life": {
        "lang": "zh", "weight": 12,
        "templates": ["{time}{event}，{feel}。{end}", "{event}这件事，{feel}。{end}",
                      "说个小事：{event}，{feel}{emoji}", "{time}{event}{emoji} {feel}。"],
        "event": ["楼下新开了一家面包店", "快递终于到了", "阳台上的绿萝冒了新芽", "把房间彻底收拾了一遍",
                  "手机屏幕摔裂了", "第一次自己换了灯泡", "在小区里迷路了五分钟", "邻居送了一袋橘子",
                  "雨伞又落在公司了", "关了闹钟又睡过头", "洗衣机突然不转了", "在旧书里翻到一张十年前的车票",
                  "外卖比我先到楼下", "电梯里遇到了小学同学", "发现冰箱里还有半个西瓜", "给家里换了新窗帘",
                  "学会了用洗碗机", "楼下的猫又来蹭饭", "地铁坐过了两站", "收到朋友寄来的明信片"],
        "feel": ["心情一下子好了", "有点哭笑不得", "感觉生活还是挺有意思的", "整个人都清醒了", "小确幸本幸",
                 "也算是成长了吧", "真的服了自己", "莫名有点感动", "今天值了", "希望明天顺一点"],
    },
    "food": {
        "lang": "zh", "weight": 12,
        "templates": ["{time}吃了{dish}，{taste}。{end}", "强烈推荐{dish}，{taste}{emoji}",
                      "试着在家做{dish}，结果{result}。{end}", "{dish}到底要不要放{ingredient}？",
                      "{time}的{dish}{taste}{emoji}"],
        "dish": ["番茄炒蛋", "牛肉面", "麻辣香锅", "煎饺", "酸菜鱼", "皮蛋瘦肉粥", "烤红薯", "葱油拌面",
                 "鸡蛋灌饼", "寿司", "咖喱饭", "凉皮", "小笼包", "酸辣粉", "炸鸡", "冬阴功汤", "提拉米苏",
                 "煲仔饭", "卤肉饭", "红烧肉", "拿铁", "抹茶蛋糕", "热干面", "担担面", "煎饼果子"],
        "taste": ["汤头很浓", "辣得我直冒汗", "甜度刚刚好", "比上次那家强多了", "分量有点少",
                  "有点咸但能接受", "一口下去就满足了", "价格也很良心", "排队半小时也值得", "吃完有点后悔"],
        "result": ["厨房像打过仗", "意外地好吃", "糊了一半", "家里人全吃光了", "卖相一般味道还行", "盐放多了"],
        "ingredient": ["糖", "香菜", "葱", "醋", "辣椒", "蒜", "番茄酱", "芝士"],
    },
    "work": {
        "lang": "zh", "weight": 11,
        "templates": ["{time}{work_event}，{work_feel}。{end}", "打工人日常：{work_event}{emoji}",
                      "今天学到一件事：{lesson}。{end}", "{work_event}，{work_feel}{emoji}"],
        "work_event": ["开了三个小时的会", "需求又改到了第五版", "终于把周报写完了", "代码一次跑通了",
                       "被临时拉去救火", "和同事一起吃了顿火锅", "电脑突然蓝屏", "PPT 改到了凌晨",
                       "项目顺利上线", "被老板夸了一句", "收到一封特别长的邮件", "工位换到了窗边",
                       "第一次在组里做分享", "帮新人排查了一下午问题", "远程开会网络卡成幻灯片"],
        "work_feel": ["脑子已经停转了", "成就感拉满", "只想下班", "还好有咖啡续命", "心累但值得",
                      "突然觉得自己很专业", "先摸会儿鱼", "明天还得接着干"],
        "lesson": ["写文档比写代码更重要", "会前先发议程能省一半时间", "不要周五下午上线",
                   "提前说不比事后补救轻松", "备份永远不嫌多", "问清楚需求再动手", "休息好效率才高"],
    },
    "tech": {
        "lang": "zh", "weight": 11,
        "templates": ["{time}试了一下{tech}，{tech_feel}。{end}", "关于{tech}，我的看法是：{opinion}。",
                      "{tech}真的{tech_q}吗？", "折腾了一晚上{tech}，{tech_result}{emoji}"],
        "tech": ["本地跑大模型", "新的代码补全工具", "智能手表的睡眠监测", "家里的 NAS", "开源笔记软件",
                 "语音转文字", "自动化脚本", "机械键盘", "AI 绘图", "Linux 桌面", "智能音箱",
                 "降噪耳机", "树莓派", "浏览器插件", "云服务器"],
        "tech_feel": ["比想象中好用", "配置有点麻烦", "速度挺快", "还是有不少 bug", "已经离不开了",
                      "体验很一般", "上手很简单"],
        "opinion": ["工具只是辅助，关键还是用的人", "隐私问题需要认真对待", "门槛越来越低是好事",
                    "别为了新而新", "稳定比功能多更重要", "文档写清楚就赢了一半"],
        "tech_q": ["能提高效率", "值得买", "适合普通人", "能代替人工"],
        "tech_result": ["终于跑起来了", "最后还是放弃了", "学到了不少东西", "明天再战", "把系统搞崩了一次"],
    },
    "chain": {
        "lang": "zh", "weight": 10,
        "templates": ["{time}{chain_event}，{chain_feel}。{end}", "测试网日记：{chain_event}{emoji}",
                      "新手问一下：{chain_q}？", "{chain_event}，{chain_feel}{tag}"],
        "chain_event": ["第一次在测试网开了支付通道", "节点同步了一整晚", "研究了一下 Ed25519 和 sr25519 的区别",
                        "看了半天区块浏览器", "领到了测试币", "给本地钱包换了更强的密码", "读完了项目文档",
                        "跑通了第一笔链上结算", "把 RPC 换成了 WSS", "学会了看交易哈希"],
        "chain_feel": ["原理终于搞懂了一点", "比想象中简单", "还有好多概念不明白", "感觉挺好玩",
                       "记得备份好钱包", "慢慢来"],
        "chain_q": ["支付通道和普通转账有什么区别", "挑战期一般设多长合适", "测试网的币有价值吗",
                    "为什么要等 finalized", "keystore 应该怎么备份", "去中心化推理是怎么计费的"],
        "tag": ["", " #测试网", " #Web3", " #学习笔记"],
    },
    "study": {
        "lang": "zh", "weight": 10,
        "templates": ["{time}读完了{book}，{book_feel}。{end}", "最近在学{skill}，{study_feel}。{end}",
                      "今日打卡：{skill} {study_amount}{emoji}", "分享一句最近的感悟：{quote}。"],
        "book": ["一本讲时间管理的书", "一本科普宇宙的书", "一本推理小说", "一本讲城市历史的书",
                 "一本心理学入门书", "一本散文集", "一本讲写作的书", "一本经济学通识书", "一本游记",
                 "一本讲设计的书"],
        "book_feel": ["后劲很大", "有几章特别打动我", "有点难读但值得", "适合睡前看", "想推荐给所有人",
                      "看完想立刻行动"],
        "skill": ["英语口语", "Python", "吉他", "摄影", "日语", "画画", "做饭", "理财知识", "游泳", "写作"],
        "study_feel": ["进步很慢但很开心", "卡在瓶颈期了", "终于找到点感觉", "每天坚持二十分钟",
                       "发现基础真的很重要"],
        "study_amount": ["30 分钟", "一小时", "两节课", "十页笔记", "第 21 天", "第 {n} 天"],
        "quote": ["慢慢来，比较快", "完成比完美更重要", "只和昨天的自己比", "每天进步一点点就够了",
                  "能把一件小事做好就不简单", "休息也是计划的一部分"],
    },
    "sport": {
        "lang": "zh", "weight": 9,
        "templates": ["{time}{sport}，{sport_feel}。{end}", "运动打卡：{sport}{emoji}",
                      "坚持运动第 {n} 天，{sport_feel}。", "有没有人一起{sport_short}？"],
        "sport": ["跑了五公里", "去游了泳", "练了半小时瑜伽", "打了一场羽毛球", "骑车上班", "爬了一座小山",
                  "做了一组俯卧撑", "去健身房练腿", "走了一万步", "跳了一会儿绳"],
        "sport_short": ["夜跑", "打羽毛球", "游泳", "爬山", "骑车", "打篮球"],
        "sport_feel": ["腿已经不是自己的了", "出了一身汗特别爽", "配速比上周快了", "坚持就是胜利",
                       "明天肯定酸痛", "心情好多了"],
    },
    "travel": {
        "lang": "zh", "weight": 9,
        "templates": ["{time}{weather}，{weather_feel}。{end}", "在{place}{travel_act}，{travel_feel}{emoji}",
                      "下次想去{place}看看。{end}", "{weather}的{place}，{travel_feel}。"],
        "weather": ["突然下起了大雨", "天气好得不像话", "风大得能把人吹走", "降温了十度", "出了大太阳",
                    "雾很大", "下了今年第一场雪", "晚霞特别好看"],
        "weather_feel": ["没带伞的我很狼狈", "适合出去走走", "赶紧把厚外套翻出来", "拍了好多照片",
                         "只想窝在家里"],
        "place": ["海边", "山里的小镇", "一座老城", "湖边", "古镇", "一个陌生的城市", "郊外的露营地", "大学校园"],
        "travel_act": ["走了一整天", "发现了一家小咖啡馆", "看了日出", "迷路了两次", "吃到了当地小吃",
                       "坐了很久的慢火车"],
        "travel_feel": ["整个人都放松了", "好想多待几天", "脚底磨出了泡", "风景比照片还好看",
                        "果然出来走走是对的"],
    },
    "hobby": {
        "lang": "zh", "weight": 7,
        "templates": ["{time}{hobby_act}，{hobby_feel}。{end}", "{hobby_act}，{hobby_feel}{emoji}"],
        "hobby_act": ["看了一部老电影", "单曲循环了一下午", "通关了一个独立游戏", "去听了一场小型现场",
                      "补完了一部纪录片", "和朋友玩了一晚上桌游", "拼完了一千片的拼图", "重看了小时候的动画"],
        "hobby_feel": ["结尾看哭了", "剧情反转太多了", "画面真的很美", "比预期好太多", "有点无聊但还行",
                       "想再来一遍"],
    },
    "pet": {
        "lang": "zh", "weight": 7,
        "templates": ["今天家里的{pet}{pet_act}，{pet_feel}。{end}", "{pet}日常：{pet_act}{emoji}",
                      "我家{pet}{pet_act}，{pet_feel}{emoji}"],
        "pet": ["猫", "狗", "仓鼠", "鹦鹉", "兔子", "乌龟"],
        "pet_act": ["把杯子推下了桌", "在我键盘上睡着了", "拆了一个快递盒", "对着窗外叫了半天",
                    "学会了握手", "偷吃了我的面包", "一直跟着我转圈"],
        "pet_feel": ["又气又好笑", "可爱到犯规", "拿它一点办法都没有", "今天也被治愈了"],
    },
    "english": {
        "lang": "en", "weight": 12,
        "templates": ["{en_time} {en_event}. {en_feel} {en_end}", "Hot take: {en_opinion}.",
                      "Quick question: {en_q}?", "Day {n} of {en_habit}. {en_feel}"],
        "en_time": ["Just", "Today I", "This morning I", "Finally", "Last night I", "Somehow I"],
        "en_event": ["finished my first 10k run", "tried a new ramen place", "fixed a bug that took three days",
                     "set up a home server", "read a great book about habits", "baked my first sourdough",
                     "opened my first payment channel on a testnet", "watched the sunrise from the rooftop",
                     "cleaned my entire desk", "played guitar for an hour"],
        "en_feel": ["Feeling great.", "Not bad at all.", "Totally worth it.", "Exhausted but happy.",
                    "Still can't believe it.", "10/10 would do again."],
        "en_end": ["", "", "Anyone else?", "#weekend", "☕", "🔥"],
        "en_opinion": ["documentation matters more than features", "coffee tastes better in the afternoon",
                       "small daily habits beat big plans", "most meetings could be emails",
                       "rest days are part of training", "simple tools win in the long run"],
        "en_q": ["what's your favorite productivity trick", "how do you stay focused when working from home",
                 "what's the best book you read this year", "how long should a testnet challenge period be",
                 "tea or coffee"],
        "en_habit": ["learning Spanish", "running every morning", "writing 500 words", "no social media",
                     "drawing something small"],
    },
}

TW_TASKS = {
    "zh": ["用一句话回复这条推文：", "判断这条推文的情绪（正面/负面/中性），只回答一个词：",
           "用不超过 15 个字概括这条推文：", "把这条推文翻译成英文：", "给这条推文配一个话题标签，只输出标签：",
           "作者现在可能是什么心情？用一个词回答：", "用一个 emoji 回应这条推文：", "给这条推文写一句简短的评论：",
           "这条推文属于什么话题（生活/美食/工作/科技/区块链/学习/运动/旅行/娱乐/宠物）？只回答类别：",
           "如果你是作者的朋友，会怎么回复？一句话："],
    "en": ["Reply to this tweet in one sentence:", "Is this tweet positive, negative or neutral? One word:",
           "Summarize this tweet in under 10 words:", "Translate this tweet into Chinese:",
           "Suggest one hashtag for this tweet:", "Reply to this tweet with a single emoji:"],
}


class _Pick(dict):
    """format_map 用：模板里的槽位从词库里随机取，槽位值里还能再嵌套槽位（如 第 {n} 天）。"""
    def __init__(self, pools, rng):
        super().__init__()
        self.pools, self.rng = pools, rng

    def __missing__(self, key):
        v = self.rng.choice(self.pools[key])
        return v.format_map(self) if "{" in v else v


def _clean_tweet(s):
    s = re.sub(r"[ \t]+", " ", s).strip()
    s = re.sub(r"[，、,]\s*$", "", s)
    return s.replace("。。", "。").replace("，。", "。").replace("  ", " ")


def generate_prompts(count=PROMPT_COUNT, seed=None):
    seed = secrets.randbits(32) if seed is None else seed
    rng = random.Random(seed)
    names = list(TW_CATEGORIES)
    weights = [TW_CATEGORIES[n]["weight"] for n in names]
    seen, items, tries = set(), [], 0
    while len(items) < count and tries < count * 60:
        tries += 1
        name = rng.choices(names, weights)[0]
        cat = TW_CATEGORIES[name]
        tweet = _clean_tweet(rng.choice(cat["templates"]).format_map(_Pick({**TW_COMMON, **cat}, rng)))
        if len(tweet) < 6 or tweet in seen:
            continue
        seen.add(tweet)
        task = rng.choice(TW_TASKS[cat["lang"]])
        items.append({"id": len(items) + 1, "lang": cat["lang"], "category": name,
                      "tweet": tweet, "task": task, "prompt": f"{task}\n{tweet}"})
    return {"generated_at": iso(now()), "seed": seed, "count": len(items), "prompts": items}


def load_prompts(rep):
    """读推文题库；不存在就先生成；读坏了退回内置备用问题（本轮仍能推理）。"""
    if not PROMPTS_FILE.exists():
        data = generate_prompts(PROMPT_COUNT)
        save_json(PROMPTS_FILE, data)
        rep.add(f"推文题库不存在，已随机生成 {data['count']} 条，写入 {PROMPTS_FILE.name}")
    try:
        data = json.loads(PROMPTS_FILE.read_text("utf-8"))
    except (OSError, ValueError) as e:
        rep.add(f"⚠ {PROMPTS_FILE.name} 读取失败（{type(e).__name__}），本轮改用内置的 {len(PROMPTS)} 条备用问题")
        return list(PROMPTS)
    items = data.get("prompts") if isinstance(data, dict) else data
    out = []
    for it in items if isinstance(items, list) else []:
        p = it.get("prompt") if isinstance(it, dict) else it
        if isinstance(p, str) and p.strip():
            out.append(p.strip())
    if not out:
        rep.add(f"⚠ {PROMPTS_FILE.name} 里没有可用的问题，本轮改用内置的 {len(PROMPTS)} 条备用问题")
        return list(PROMPTS)
    return out


def next_prompt(state, prompts, rep):
    """洗牌抽取：整副题库随机打乱后逐条取，全部用完再重新洗牌；题库内容变了也重新洗牌。"""
    sha = hashlib.sha256("\n".join(prompts).encode()).hexdigest()[:16]
    bag = state.get("prompt_bag")
    valid = isinstance(bag, list) and all(isinstance(i, int) and 0 <= i < len(prompts) for i in bag)
    if state.get("prompt_sha") != sha or not valid or not bag:
        if state.get("prompt_sha") == sha and valid:
            rep.add(f"    推文题库 {len(prompts)} 条已全部用过一轮，重新洗牌")
        elif state.get("prompt_sha"):
            rep.add(f"    推文题库有变化（现有 {len(prompts)} 条），重新洗牌")
        bag = list(range(len(prompts)))
        RNG.shuffle(bag)
        state["prompt_sha"] = sha
    idx = bag.pop()
    state["prompt_bag"] = bag
    save_json(STATE, state)  # 立即落盘，进程中途退出也不会重复抽到同一条
    return idx, prompts[idx]


# ---------------------------------------------------------------- 批量钱包

def wallets_root():
    return BASE_DIR / WALLETS_SUBDIR


def _natural(name):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]


def _safe_json(path, default):
    try:
        return load_json(path, default)
    except ValueError:
        return default


def wallet_dirs():
    """wallets/ 下所有已经有 wallet.json 的子钱包目录，按编号自然排序（w999 排在 w1000 前面）。"""
    root = wallets_root()
    if not root.is_dir():
        return []
    return sorted((d for d in root.iterdir()
                   if d.is_dir() and WALLET_NAME_RE.match(d.name) and (d / "wallet.json").exists()),
                  key=lambda d: _natural(d.name))


def set_workdir(path):
    """把所有按钱包区分的文件指向 path（--wallet 用）。各函数都在调用时才读这些全局变量。"""
    global WORKDIR, KEYSTORE, PWFILE, STATE, CLAIMS, SETTLEMENTS, CLOSED_CH, LOG, LOCK, SOURCES, MINERS, PROMPTS_FILE
    WORKDIR = Path(path).expanduser().resolve()
    KEYSTORE = WORKDIR / "wallet.json"
    PWFILE = WORKDIR / ".wallet-password"
    STATE = WORKDIR / "state.json"
    CLAIMS = WORKDIR / "last-claim.json"
    SETTLEMENTS = WORKDIR / "settlements.json"
    CLOSED_CH = WORKDIR / "closed-channels.json"
    LOG = WORKDIR / "run.log"
    LOCK = WORKDIR / ".lock"
    SOURCES = WORKDIR / "miner-sources.json"
    MINERS = WORKDIR / "miners.json"
    PROMPTS_FILE = WORKDIR / "prompts.json"


def create_wallet(d, label):
    """在目录 d 里新建一个加密 Ed25519 钱包：600 权限的随机密码文件 + wallet.json + state.json，返回地址。
    只用显式路径、不改全局变量，可以并发调用。已有 wallet.json 绝不覆盖。失败抛 RuntimeError。
    密码只经 --password-env 交给 CLI，不打印、不进日志。"""
    d = Path(d).resolve()
    if d == FORBIDDEN_DIR or FORBIDDEN_DIR in d.parents:
        raise RuntimeError(f"目录不能在 {FORBIDDEN_DIR} 里")
    ks, pwf, st = d / "wallet.json", d / ".wallet-password", d / "state.json"
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    if ks.exists():
        raise RuntimeError(f"{ks} 已存在，不会覆盖")
    if not pwf.exists():
        fd = os.open(str(pwf), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32))
    if not IS_WIN and pwf.stat().st_mode & 0o077:
        raise RuntimeError(f"{pwf} 权限过宽，请执行 chmod 600 {pwf}")
    pw = pwf.read_text("utf-8").strip()
    if not pw:
        raise RuntimeError(f"{pwf} 是空的")
    env = os.environ.copy()
    env[PW_ENV] = pw
    try:
        p = subprocess.run(FLOP_BIN + ["keys", "generate", "--type", "ed25519", "--name", label,
                                       "--out", str(ks), "--password-env", PW_ENV, "--json"],
                           capture_output=True, **SP, env=env, timeout=300)
    except subprocess.TimeoutExpired:
        raise RuntimeError("CLI 生成钱包超时")
    except FileNotFoundError:
        raise RuntimeError(f"找不到 CLI：{' '.join(FLOP_BIN)}。请先 npm i -g @flop-labs/cli@latest")
    out = parse_json(p.stdout)
    if p.returncode != 0 or not isinstance(out, dict) or not out.get("address"):
        raise RuntimeError((p.stderr or "").strip()[-300:] or f"CLI 退出码 {p.returncode}")
    os.chmod(ks, 0o600)
    state = _safe_json(st, {})
    state.update(address=out["address"], created_at=iso(now()), key_type="ed25519")
    save_json(st, state)
    return out["address"]


def seed_sources(d):
    """把主钱包的 miner-sources.json 复制给子钱包；主钱包还没有就跳过（run 时会用默认索引源）。"""
    src, dst = BASE_DIR / "miner-sources.json", Path(d) / "miner-sources.json"
    if src.exists() and not dst.exists():
        cfg = _safe_json(src, None)
        if isinstance(cfg, dict):
            save_json(dst, cfg)


def write_address_index():
    """重写 wallets/addresses.csv（名字、地址、创建时间）。只含公开地址，不含任何密钥。"""
    rows = []
    for d in wallet_dirs():
        st = _safe_json(d / "state.json", {})
        rows.append([d.name, st.get("address") or "", st.get("created_at") or ""])
    path = wallets_root() / "addresses.csv"
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["name", "address", "created_at"])
        w.writerows(rows)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path, rows


class _Print:
    """给 check_cli 之类只需要 rep.add 的函数用：直接打印。"""
    def add(self, s):
        print(s)


# ---------------------------------------------------------------- 命令

def ensure_workdir():
    if WORKDIR == FORBIDDEN_DIR or FORBIDDEN_DIR in WORKDIR.parents:
        die(f"工作目录不能在 {FORBIDDEN_DIR} 里")
    WORKDIR.mkdir(parents=True, exist_ok=True)
    os.chmod(WORKDIR, 0o700)
    if BASE_DIR in WORKDIR.parents:  # 子钱包：wallets/ 和主目录也收紧到 700
        os.chmod(WORKDIR.parent, 0o700)
        os.chmod(BASE_DIR, 0o700)


def _try_lock(f):
    """拿到锁返回 True，别的进程占着返回 False。进程退出时系统自动释放。"""
    try:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        return True
    except BlockingIOError:
        return False
    except OSError:
        if fcntl:
            raise
        return False  # Windows：锁被占用时 msvcrt 抛 OSError（errno 13/36）


def _flock_nb(f):
    """非阻塞排他锁：拿到返回 True，别人占着返回 False（macOS/Linux 用 fcntl.flock，Windows 用 msvcrt.locking）。关闭文件即释放。"""
    try:
        return _try_lock(f)
    except OSError:
        return False


def _flock_block(f, timeout=60):
    """阻塞式排他锁（最多等 timeout 秒；Windows 没有阻塞 flock，用非阻塞重试）。"""
    if fcntl:
        fcntl.flock(f, fcntl.LOCK_EX)
        return True
    end = time.time() + timeout
    while not _flock_nb(f):
        if time.time() > end:
            return False
        time.sleep(0.5)
    return True


def acquire_lock(path=None, busy_ok=False):
    f = open(LOCK if path is None else path, "a+")
    if not _try_lock(f):
        if busy_ok:  # cron 撞上还在等随机时间点或推理中的上一轮：正常跳过，不当错误
            print("另一个实例正在运行，本次跳过")
            sys.exit(0)
        die("另一个实例正在运行，本次退出")
    return f


def load_address():
    addr = load_json_or_die(STATE, {}).get("address")
    if not addr or not KEYSTORE.exists():
        die("还没有钱包，请先运行：python3 flop_agent.py init")
    return addr


def cmd_init(_):
    ensure_workdir()
    if KEYSTORE.exists():
        die(f"钱包已存在（{KEYSTORE}），init 不会覆盖。地址：{load_json(STATE, {}).get('address')}。"
            f"要再建新钱包请用 batch-init --count N")
    sub = WORKDIR.parent == wallets_root()
    try:
        addr = create_wallet(WORKDIR, f"flop-agent-{WORKDIR.name}" if sub else "flop-agent")
    except RuntimeError as e:
        die(f"生成钱包失败：{e}")
    if sub:
        seed_sources(WORKDIR)
        write_address_index()
    print("钱包已创建（加密 Ed25519 keystore，SS58 前缀 42）")
    print(f"地址：{addr}")
    print(f"keystore 和密码文件都在 {WORKDIR}（600 权限）。请自行离线备份，脚本不会输出它们的内容。")
    name = wallet_name(WORKDIR)
    hint = (f"第 {int(_W_RE.match(name).group(1))} 个只写代理的行，或一行 {name} nst" if _W_RE.match(name)
            else f"写一行：{name} IP:端口[:用户名:密码]，或 {name} nst")
    print(f"别忘了在 {proxy_file()} 里给它配代理（{hint}），没有代理不会运行。")


# ---------------------------------------------------------------- 费率监控（全队共用的费率记录）
#
# 每次读到链上手续费倍数就记一笔到 BASE_DIR/gas-log.jsonl（同一分钟只记一次，保留 48 小时）。
# fleet 命令和外部汇报程序 用它看趋势；每个钱包按“余额 − 这次要托管的钱”算出自己最高能承受的倍数。

_LAST_MULT = [None]   # 本进程最近一次读到的倍数


def fee_reserve(mult):
    """托管之外至少要留的钱：开通道手续费 + 万一超时要自己付的退款手续费 + 一点余量，向上取到 0.01。"""
    m = Decimal(mult) if mult else GAS_REF_MULT
    need = (OPEN_FEE_PER_MULT + REFUND_FEE_PER_MULT) * m + FEE_MARGIN + tip_reserve()
    return max(FEE_RESERVE_FLOOR, need).quantize(Decimal("0.01"), rounding=ROUND_UP)


def max_affordable_mult(balance, escrow):
    """余额付完这次托管后，最高还能承受多大的手续费倍数（开通道 + 万一退款）。付不起返回 0。"""
    if balance is None or escrow is None:
        return Decimal(0)
    left = Decimal(balance) - Decimal(escrow) - FEE_MARGIN - tip_reserve()
    if left <= 0:
        return Decimal(0)
    return (left / (OPEN_FEE_PER_MULT + REFUND_FEE_PER_MULT)).quantize(Decimal("0.1"), rounding=ROUND_DOWN)


def need_escrow(gap):
    """为了续领还要托管多少：矿工实得 = 托管 × 85% 要补上差额，再多 0.01 余量，至少 TOPUP_MIN_ESCROW。不欠返回 None。"""
    if gap is None or gap <= 0:
        return None
    esc = (Decimal(gap) / MINER_SHARE + Decimal("0.01")).quantize(Decimal("0.01"), rounding=ROUND_UP)
    return max(esc, TOPUP_MIN_ESCROW)


def gas_log_path():
    return BASE_DIR / GAS_LOG_NAME


def gas_samples(hours=24):
    """最近 hours 小时的倍数记录 [(unix 秒, Decimal)]，按时间排序；文件不存在或坏行跳过。"""
    cut = time.time() - hours * 3600
    out = []
    try:
        with open(gas_log_path(), encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) != 2:
                    continue
                try:
                    t, m = float(parts[0]), Decimal(parts[1])
                except (ValueError, InvalidOperation):
                    continue
                if t >= cut:
                    out.append((t, m))
    except OSError:
        return []
    out.sort(key=lambda x: x[0])
    return out


def gas_record(mult):
    """记一笔倍数（同一分钟内已有记录就不记）。文件超过约 400KB 时裁掉 48 小时以前的。出错静默。"""
    if mult is None:
        return
    p = gas_log_path()
    try:
        last = gas_samples(hours=0.05)
        if last and time.time() - last[-1][0] < GAS_SAMPLE_S:
            return
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"{int(time.time())} {Decimal(mult):.4f}\n")
        if p.stat().st_size > 400_000:
            keep = gas_samples(hours=GAS_KEEP_H)
            tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
            tmp.write_text("".join(f"{int(t)} {m:.4f}\n" for t, m in keep), "utf-8")
            os.replace(tmp, p)
    except OSError:
        pass


def gas_stats(hours=24):
    """{n, last, last_at, median, p25, min, max, high_since}：最近 hours 小时的倍数统计；记录太少时中位数等为 None。
    high_since = 倍数连续高于 GAS_NORMAL_MAX 的起始时间（unix 秒），现在不高为 None。"""
    rows = gas_samples(hours)
    st = {"n": len(rows), "last": None, "last_at": None, "median": None, "p25": None, "min": None, "max": None,
          "high_since": None}
    if not rows:
        return st
    st["last"], st["last_at"] = rows[-1][1], rows[-1][0]
    vals = sorted(m for _, m in rows)
    st["min"], st["max"] = vals[0], vals[-1]
    if len(vals) >= 10:
        st["median"] = vals[len(vals) // 2]
        st["p25"] = vals[len(vals) // 4]
    hs = None
    for t, m in reversed(rows):
        if m > GAS_NORMAL_MAX:
            hs = t
        else:
            break
    st["high_since"] = hs
    return st


# ---------------------------------------------------------------- 全队共用的报价缓存
#
# 以前每个钱包每轮要到报价信箱逐个矿工查几百次；现在由抢到锁的钱包每 3 分钟抓一次全部报价，
# 存成 BASE_DIR/offers-cache.json（只留选矿工要用的字段），其他钱包直接读——能一次比较所有矿工。

_OFFER_BY_MINER = {}


def _slim_offer_row(row):
    o = row.get("offer") if isinstance(row, dict) else None
    if not isinstance(o, dict) or not o.get("miner"):
        return None
    rel = ((row.get("onChainFacts") or {}).get("reliability") or {})
    return {"offer": {k: o.get(k) for k in ("miner", "minEscrow", "modelHash", "maxTurns", "maxDuration", "feeProfile", "expiry")},
            "publishedAt": row.get("publishedAt"), "capacity_fits": row.get("capacity_fits"), "ondemand": row.get("ondemand"),
            "capacity_free_slots": row.get("capacity_free_slots"),
            "onChainFacts": {"reliability": {k: rel.get(k) for k in ("settledCount", "timeoutCount", "voidedCount")}}}


def _offers_cache_age(d):
    if not isinstance(d, dict) or not isinstance(d.get("rows"), list) or not d["rows"]:
        return None
    try:
        return time.time() - float(d.get("fetched_at"))
    except (TypeError, ValueError):
        return None


def shared_offer_rows():
    """{矿工地址: [报价记录]}，来自共用缓存；缓存拿不到（单钱包、抓取失败、太旧）返回 None，调用方退回逐个查询。"""
    if "_by" in _OFFER_BY_MINER:
        return _OFFER_BY_MINER["_by"]
    by = None
    if WORKDIR != BASE_DIR:
        path = BASE_DIR / OFFERS_CACHE_NAME
        d = _safe_json(path, None)
        age = _offers_cache_age(d)
        if age is None or age > OFFERS_CACHE_S:
            try:
                f = open(BASE_DIR / ".offers-refresh.lock", "a")
            except OSError:
                f = None
            if f:
                with f:
                    got = _flock_nb(f)   # fcntl 之外用 msvcrt.locking
                    if got:
                        cur = _safe_json(path, None)
                        a2 = _offers_cache_age(cur)
                        if a2 is not None and a2 <= OFFERS_CACHE_S:
                            d, age = cur, a2
                        else:
                            rows, complete = fetch_all_offers()
                            slim = [x for x in (_slim_offer_row(r) for r in rows) if x]
                            if complete and slim:
                                d, age = {"fetched_at": time.time(), "rows": slim}, 0.0
                                tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
                                try:
                                    tmp.write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")), "utf-8")
                                    os.replace(tmp, path)
                                except OSError:
                                    pass
        if age is not None and age <= OFFERS_STALE_S:
            by = {}
            for r in d["rows"]:
                m = (r.get("offer") or {}).get("miner")
                if m:
                    by.setdefault(m, []).append(r)
    _OFFER_BY_MINER["_by"] = by
    return by


# ---------------------------------------------------------------- 全队矿工战绩 + 成功率估计

_FLEET = {}


def endpoint_owner(url):
    """端点属于哪一家（域名的主体部分），同一家的矿工实际快慢通常差不多。"""
    h = (urllib.parse.urlsplit(str(url or "")).hostname or "").lower().split(".")
    n = 3 if len(h) >= 3 and len(h[-1]) == 2 and h[-2] in ("com", "co", "net", "org", "gov") else 2
    return "@" + ".".join(h[-n:]) if len(h) >= 2 else ""


# 12-27：矿工会突然变差（做完不结算、或者通道开了却没接上），而 real_rate 看的是 72 小时，反应太慢。最近 house_h 小时里同一家坏了 ≥ house_min 次、
# 占比 ≥ house_rate，就先不选这一家；坏记录过了 house_h 小时自动恢复。用 48–72 小时的真实记录回放选的参数：会被挡掉的那些每名额小时
# 只出 0.10–0.14 凭证，其余 0.33–0.46。mt-overrides.json 可以改 {"house_h": 6, "house_min": 2, "house_rate": 0.5}；"house_h": 0 = 关。
SHARED_SUFFIX = ("sslip.io", "nip.io", "duckdns.org", "ts.net", "trycloudflare.com", "ngrok.io", "ngrok-free.app", "ngrok.app", "dedyn.io",
                 "ddns.net", "github.io", "gradio.live", "runpod.net", "vast.ai")      # 公用域名：下一级才是不同的人


def house_cfg():
    ov = read_cache_json(BASE_DIR / "mt-overrides.json", {})
    ov = ov if isinstance(ov, dict) else {}
    try:
        return float(ov.get("house_h", 6)), max(int(ov.get("house_min", 2)), 1), float(ov.get("house_rate", 0.5))
    except (TypeError, ValueError):
        return 6.0, 2, 0.5


def house_key(url):
    h = (urllib.parse.urlsplit(str(url or "")).hostname or "").lower().split(".")
    if len(h) < 2:
        return ""
    n = 3 if (len(h) >= 3 and len(h[-1]) == 2 and h[-2] in ("com", "co", "net", "org", "gov")) or ".".join(h[-2:]) in SHARED_SUFFIX else 2
    return ".".join(h[-n:])


def is_dud(s):
    """“做成”了、钱也付了，但几乎没有凭证（12-27：有的矿工每轮要从押金里扣 3 FLOP 手续费，做 1 轮就说预算不够，收走 5.5 FLOP，凭证 0.001）。"""
    if not s.get("ok"):
        return False
    m = s.get("mt") if isinstance(s.get("mt"), dict) else {}
    if m.get("gn") is None:
        return False
    return _int_or(m.get("gn")) * 2e-8 < 0.02 and (to_dec(s.get("net_spent")) or Decimal(0)) > Decimal("2.5")


def house_result(s):
    """这条推理记录对矿工那一家算什么：1 = 做成；-1 = 做完没结算 / 通道开了一轮都没做；0 = 不算（被拒、交易没进区块、我们这边超时等）。"""
    if s.get("ok"):
        return -1 if is_dud(s) else 1
    e = s.get("error")
    m = str(e.get("message") if isinstance(e, dict) else e or "")
    if any(k in m for k in ("OfferNonceUsed", "FullyReserved", "OfferExpired", "offer open outcome")):
        return 0
    if "cooperative settlement outcome" in m:
        return -1
    return -1 if "channel 0x" in m and not (s.get("mt") or {}).get("turns") else 0


GUARD_FRESH_S = 2400


def guard_lists():
    """12-27：自检程序（flop_guard.py）算好的名单：block = 先停用的矿工家，h2_skip = 不用连接保活的矿工家。40 分钟没更新的 block 不算数。"""
    d = read_cache_json(BASE_DIR / "guard-lists.json", {})
    if not isinstance(d, dict):
        return None, {}
    try:
        age = time.time() - float(d.get("at") or 0)
    except (TypeError, ValueError):
        return None, {}
    block = d.get("block") if isinstance(d.get("block"), dict) and 0 <= age < GUARD_FRESH_S else None
    return block, d.get("h2_skip") if isinstance(d.get("h2_skip"), dict) else {}


def house_bad(endpoint):
    """这一家最近老是不结算 / 接不上：返回说明，否则 None。"""
    if miner_busy("house " + house_key(endpoint)) == "GasBudget":
        return "这一家每轮都从押金里扣链上手续费，几轮就花完，不选"
    h, low, rate = house_cfg()
    if h <= 0:
        return None
    g = guard_lists()[0]
    if g is not None:                        # 自检程序在跑：听它的（它看的是“失败率高而且产出低”，不会误停产出好的大户）
        return "这一家最近老是不结算或接不上，先停用" if house_key(endpoint) in g else None
    fleet_miner_stats()
    x = (_FLEET.get("house") or {}).get(house_key(endpoint))
    if not (isinstance(x, list) and len(x) >= 2) or x[0] < low or x[0] / (x[0] + x[1]) < rate:
        return None
    return "这一家最近老是不结算或接不上，先停用"


def real_rate(c):
    """估这个矿工每占用 1 小时名额实际能出多少凭证（含失败）。返回 (估计, 标称)。12-23 实测：标称速率 4 万的一批矿工每小时只有 0.01–0.03，
    标称 2 万的有 0.3–0.8。先按标称打 45 折（速率最多按 2.5 万算），再用同一家的实测、最后用它自己的实测修正。"""
    nominal = max(float(c.get("p", 0.5)), 0.2) * min(c.get("cap") or 0, 25000) * 2400 * 2e-8 * 0.45
    st, r = fleet_miner_stats(), nominal
    for k in (endpoint_owner(c.get("endpoint")), c.get("miner")):
        x = st.get(k) if k else None
        if isinstance(x, list) and len(x) >= 4 and x[2] > 0:
            w = min(1.0, 3.0 / x[2])         # 最多顶 3 小时的样本，旧账不会一直压着
            r = (x[3] * w + 0.5 * r) / (x[2] * w + 0.5)
    return r, nominal


def flop_factor(c):
    """12-28：FLOP 不够花的时候，挑矿工还要看每 FLOP 换多少凭证：(这家 + 这台的实测 ÷ 全队平均) ^ flop_weight，限制在 0.02–4。
    mt-overrides.json 的 flop_weight：0 = 不看（只看每名额小时），默认 1，越大越省 FLOP。样本少的往平均值靠（先按花过 8 FLOP 的平均水平算）。"""
    if "fw" not in _FLEET:
        try:
            _FLEET["fw"] = min(4.0, max(0.0, float(read_cache_json(BASE_DIR / "mt-overrides.json", {}).get("flop_weight", 1))))
        except (AttributeError, TypeError, ValueError):
            _FLEET["fw"] = 1.0
        L = [x for k, x in fleet_miner_stats().items() if isinstance(x, list) and len(x) >= 5 and x[4] > 0 and not str(k).startswith("5")]      # 只加各家的（矿工地址都是 5 开头，免得重复算）
        sp = sum(x[4] for x in L)
        _FLEET["vpf"] = sum(x[3] for x in L) / sp if sp > 50 else 0.0
        g = read_cache_json(BASE_DIR / "guard-lists.json", {})       # 自检每 10 分钟算一次最近 6 小时的价钱：{家: [条数, 凭证, 花掉的 FLOP]}
        try:
            _FLEET["price"] = g["price"] if 0 <= time.time() - float(g["at"]) < GUARD_FRESH_S and isinstance(g["price"], dict) and float(g["vpf"]) > 0 and float(g["vses"]) > 0 else None
            _FLEET["pavg"] = (float(g["vpf"]), float(g["vses"])) if _FLEET["price"] is not None else None
        except (KeyError, TypeError, ValueError):
            _FLEET["price"] = None
    b, avg = _FLEET["fw"], _FLEET["vpf"]
    if RICH[0] is not None and RICH[0] >= 25:      # 12-31：放水以后很多钱包有上百 FLOP，还按“省 FLOP”挑，大家都去抢那几家便宜的、十次九次抢不到
        b *= 0.25 if RICH[0] >= 60 else 0.5
    if b <= 0:
        return 1.0
    if _FLEET["price"] is not None:          # 矿工会突然涨价、少给（实测有一家：以前 10 FLOP 换 0.4 凭证，突然变成 13 FLOP 换 0.25），72 小时的旧账反应太慢
        x = _FLEET["price"].get(house_key(c.get("endpoint")))
        if isinstance(x, list) and len(x) >= 3 and x[0] >= 3:
            (vpf, vses), n = _FLEET["pavg"], float(x[0])
            v = (float(x[1]) + 2 * vses) / (n + 2)                              # 这家每条通道平均出多少凭证（含失败；样本少往平均靠）
            est = v / (float(c.get("escrow") or 6) + 1.23)                      # 押金基本都会花完，再加开通道手续费
            return min(8.0, max(0.02, (est / vpf) ** b))
    if avg <= 0:
        return 1.0
    st, r = fleet_miner_stats(), avg
    for k, prior in ((endpoint_owner(c.get("endpoint")), 8.0), (c.get("miner"), 16.0)):
        x = st.get(k) if k else None
        if isinstance(x, list) and len(x) >= 5 and x[4] > 0:
            w = min(1.0, 120.0 / x[4])       # 最多顶 120 FLOP 的样本
            r = (x[3] * w + r * prior) / (x[4] * w + prior)
    return min(4.0, max(0.02, (r / avg) ** b))


def fleet_miner_stats():
    """全队（多钱包时是 BASE_DIR/wallets/*/settlements.json，单钱包只看自己）最近 FLEET_WINDOW_H 小时每个矿工的结果：
    {地址: [成功次数, 开了通道却失败的次数]}。缓存在 BASE_DIR/miner-stats.json，MINER_STATS_S 秒重算一次。"""
    if "stats" in _FLEET:
        return _FLEET["stats"]
    path = BASE_DIR / MINER_STATS_NAME
    d = _safe_json(path, None) if WORKDIR != BASE_DIR else None
    try:
        fresh = isinstance(d, dict) and isinstance(d.get("stats"), dict) and time.time() - float(d.get("at")) < MINER_STATS_S
    except (TypeError, ValueError):
        fresh = False
    if not fresh:
        cutoff = now() - timedelta(hours=FLEET_WINDOW_H)
        files = sorted(wallets_root().glob("*/settlements.json")) if WORKDIR != BASE_DIR else [SETTLEMENTS]
        stats, house, hd = {}, {}, {}
        d_cut = now() - timedelta(hours=24)
        h_cut = now() - timedelta(hours=max(house_cfg()[0], 0))
        fg = read_cache_json(BASE_DIR / "guard-lists.json", {})      # 12-27：自检认定是我们自己程序的问题：那一家这个时间以前的失败不算
        fg = fg.get("forget") if isinstance(fg, dict) and isinstance(fg.get("forget"), dict) else {}
        for fp in files:
            rows = _safe_json(fp, [])
            for s in rows if isinstance(rows, list) else []:
                if not isinstance(s, dict) or not s.get("miner"):
                    continue
                t = parse_time(s.get("time"))
                if not t or t < cutoff:
                    continue
                if fg and not s.get("ok"):
                    u = fg.get(house_key(s.get("endpoint")))
                    if isinstance(u, (int, float)) and t.timestamp() < u:
                        continue
                if t >= h_cut:
                    r, k = house_result(s), house_key(s.get("endpoint"))
                    if r and k:
                        house.setdefault(k, [0, 0])[0 if r < 0 else 1] += 1      # [坏, 成]
                if t >= d_cut:
                    r, k = house_result(s), house_key(s.get("endpoint"))
                    if r and k:
                        hd.setdefault(k, [0, 0])[0 if r < 0 else 1] += 1         # 12-30：24 小时的，余额快用光的钱包按它挑（见 life_pick）
                rec = stats.setdefault(s["miner"], [0, 0, 0.0, 0.0, 0.0])
                t1 = parse_time(s.get("started"))
                if s.get("channel") and t1 and t >= t1:      # 实际产出：占用小时数、做成的凭证（失败的算 0）
                    hv = ((t - t1).total_seconds() / 3600, _int_or((s.get("mt") or {}).get("gn")) * 2e-8 if s.get("ok") else 0.0)
                    own = endpoint_owner(s.get("endpoint"))
                    for q in (rec, stats.setdefault(own, [0, 0, 0.0, 0.0, 0.0]) if own else None):
                        if q is not None:
                            q[2], q[3] = round(q[2] + hv[0], 4), round(q[3] + hv[1], 5)
                            q[4] = round(q[4] + max(0.0, float(to_dec(s.get("net_spent")) or 0)), 3)      # 12-28：花掉的 FLOP，算“每 FLOP 换多少凭证”
                if is_dud(s):
                    rec[1] += 1
                elif s.get("ok") or s.get("counts_as_spend"):
                    rec[0] += 1
                elif s.get("channel") and not s.get("payment_unknown"):
                    if (s.get("mt") or {}).get("ab") != "h2" and "other side closed" in str((s.get("mt") or {}).get("error") or ""):
                        continue      # 12-22：没开保活时被自己的代理掐断（空闲约 50 秒），不是矿工的问题，不记它失败
                    rec[1] += 1
                elif not s.get("channel") and (to_dec(s.get("net_spent")) or Decimal(0)) > Decimal("0.001"):
                    rec[1] += 1   # 12-20：开通道交易上链后被拒（报价被抢 / 容量满），没建成通道但付了手续费，也算失败
        d = {"at": time.time(), "window_h": FLEET_WINDOW_H, "stats": stats, "house": house, "hd": hd}
        if WORKDIR != BASE_DIR:
            try:
                save_json(path, d)
            except OSError:
                pass
    _FLEET["stats"], _FLEET["house"] = d["stats"], d.get("house") if isinstance(d.get("house"), dict) else {}
    _FLEET["hd"] = d.get("hd") if isinstance(d.get("hd"), dict) else {}
    return _FLEET["stats"]


def p_success(miner, rel):
    """估这个矿工这次能成功的概率：我们自己全队的结果（一次顶 OWN_WEIGHT 次）+ 链上结算/超时记录（最多按 CHAIN_CAP 次算），
    加 1/2 的平滑。没有任何数据时是 0.5。"""
    ok, bad = (fleet_miner_stats().get(miner) or [0, 0])[:2]
    rel = rel if isinstance(rel, dict) else {}
    s = rel.get("settledCount") if isinstance(rel.get("settledCount"), (int, float)) else 0
    f = sum(v for v in (rel.get("timeoutCount"), rel.get("voidedCount")) if isinstance(v, (int, float)))
    n = s + f
    if n > CHAIN_CAP:
        s, f = s * CHAIN_CAP / n, f * CHAIN_CAP / n
    return (ok * OWN_WEIGHT + s + 1) / ((ok + bad) * OWN_WEIGHT + s + f + 2)


def fleet_excluded(miner):
    """全队最近开了通道却失败 ≥ FLEET_BAD_EXCLUDE 次、一次没成功：返回说明，否则 None。"""
    ok, bad = (fleet_miner_stats().get(miner) or [0, 0])[:2]
    if bad >= FLEET_BAD_EXCLUDE and ok == 0:
        return f"全队 {FLEET_WINDOW_H} 小时内失败 {bad} 次、0 成功"
    return None


def rank_candidates(cands, settlements):
    """按估计成功率排尝试顺序（加权随机，不放回，免得所有钱包同时挤同一个矿工）：
    还欠续领花费（第一次领水后）：权重 = p^3 ÷ 托管额——成功率优先，同样靠谱时选押金低的（性价比）；
    钱多（第二次领水后）/ 花零头：权重 = p^2——只看成功率（托管都是 min(余额 − 预留, SESSION_ESCROW)）。最近 3 次用过的再乘 RECENT_PENALTY。
    （12-20 从 p^6 / p^4 放宽：全队都偏向同几个矿工，经常被自己别的钱包占着）"""
    recent = {s.get("miner") for s in settlements[-RECENT_MINERS:] if isinstance(s, dict) and s.get("miner")}

    def weight(c):
        p = max(float(c.get("p", 0.5)), 0.01)
        w = p ** 2 if CUR_SPEND_ALL else p ** 3 / max(float(c.get("escrow") or 1), 0.05)
        if c.get("v_est") is not None:   # 12-21 多轮：按“预计凭证 ÷（托管 + 开通道手续费）”的性价比，再乘成功率²
            cost = float(c.get("fee_est") or 0) + (0.0 if CUR_HIGH_ESCROW[0] else float(c.get("escrow") or 1))
            w = p ** 2 * c["v_est"] / max(cost, 0.05) * flop_factor(c)
        return w * (RECENT_PENALTY if c.get("miner") in recent else 1.0)

    keyed = [(RNG.random() ** (1.0 / max(weight(c), 1e-12)), c) for c in cands]
    keyed.sort(key=lambda x: x[0], reverse=True)
    return [c for _, c in keyed]


# ---------------------------------------------------------------- 阶段规划：每个钱包走到“第二次领水 + 第二次推理”
#
# 阶段：new（还没领到水）→ s1（领到第一次 1 FLOP）→ 花费 ≥0.5（矿工实得）→ 第二次领水 10 FLOP（s2）→ 第二次推理。
# 每轮结束时评估：还差多少花费、要托管多少、按“平时的手续费”（GAS_REF_MULT）算余额够不够；
#   够、但现在手续费太高 → 等费率降下来；
#   不够（自己救不回来）→ 缺得少（≤ RESCUE_MAX_TOPUP）请富钱包补一次；缺得多 / 已经补过 / 等不到富钱包 → 换新地址（旧余额不动）。

STAGE_TEXT = {"new": "还没领到第一次水", "s1": "第一次领水后", "s2": "第二次领水后"}


def _amount(h):
    return to_dec(h.get("amount")) if isinstance(h, dict) else None


def wallet_stage(claims, settlements, state=None):
    """返回 (阶段, 第二次领水后是否已推理成功)。阶段见 STAGE_TEXT；领过 ≥5 FLOP 的赠款就算 s2（state['got_refill'] 记住，历史被裁也不丢）。"""
    claims = claims if isinstance(claims, dict) else {}
    grants = [h for h in (claims.get("history") or []) if isinstance(h, dict) and h.get("result") == "success"]
    last = claims.get("last_success") if isinstance(claims.get("last_success"), dict) else None
    if last:
        grants.append(last)
    big = [h for h in grants if (_amount(h) or 0) >= 5 and parse_time(h.get("time"))]
    if not grants and not (state or {}).get("got_refill"):
        return "new", False
    if not big and not (state or {}).get("got_refill"):
        return "s1", False
    if not big:
        return "s2", bool((state or {}).get("done2"))
    t10 = max(parse_time(h["time"]) for h in big)
    done2 = any(isinstance(s, dict) and s.get("ok") and spend_paid(s) > 0 and (parse_time(s.get("time")) or t10) > t10
                for s in settlements)
    return "s2", done2


def _grant_key(claims):
    last = (claims or {}).get("last_success")
    return str(last.get("time")) if isinstance(last, dict) else ""


def leftover_tries_left(state, claims):
    """这次领水后零头推理还能试几轮。"""
    lo = (state or {}).get("leftover") if isinstance((state or {}).get("leftover"), dict) else {}
    used = lo.get("tries", 0) if lo.get("grant") == _grant_key(claims) else 0
    return max(LEFTOVER_MAX_TRIES - int(used or 0), 0)


def leftover_note_try(state, claims):
    lo = state.get("leftover") if isinstance(state.get("leftover"), dict) else {}
    g = _grant_key(claims)
    state["leftover"] = {"grant": g, "tries": (int(lo.get("tries", 0)) if lo.get("grant") == g else 0) + 1}


def leftover_possible(state, claims, balance, mult):
    """续领条件已满足的钱包：剩下的余额还能不能再花一笔（只留手续费预留）。"""
    if not SPEND_LEFTOVER or balance is None or leftover_tries_left(state, claims) <= 0:
        return False
    return balance - fee_reserve(mult or GAS_REF_MULT) >= LEFTOVER_MIN_ESCROW


def assess(stage, done2, claims, settlements, balance, mult, state):
    """评估这个钱包现在该干什么。返回 dict：verdict 之一
    first_claim（等第一次领水）/ claim_ready（花费够了，等冷却后续领）/ can_spend（现在就能推理）/
    wait_gas（平时费率下够，现在费率太高，等）/ rescue（自己救不回来）/ unknown（余额读不到）。"""
    a = {"stage": stage, "done2": done2, "balance": balance, "mult": mult, "gap": Decimal(0), "need": None,
         "shortfall": None, "max_mult": None, "why": ""}
    if stage != "new":
        a["gap"] = spend_gap(claims, settlements)
    gap = a["gap"]
    ref = fee_reserve(GAS_REF_MULT)
    if balance is None:
        a["verdict"], a["text"] = "unknown", "余额读不到，本轮不评估"
        return a
    sw = (state or {}).get("swept")
    if isinstance(sw, dict):
        a["verdict"], a["text"] = "swept", f"捐款地址：已把钱归集给主地址 {sw.get('to')}（约 {sw.get('sent_est')} FLOP，{sw.get('time', '')[:16]}）"
        return a
    if stage == "new":
        a["verdict"], a["text"] = "first_claim", "等第一次领水（1 FLOP）"
        return a
    if gap <= 0:
        a["verdict"] = "claim_ready"
        if stage == "s1":
            a["text"] = f"第一次推理的花费已够 {fmt(REFILL_MIN_SPEND)}，等冷却结束第二次领水（10 FLOP）"
        else:
            a["text"] = ("第二次领水+推理已完成；" if done2 else "") + "花费已够，等冷却结束续领"
        if stage == "s2" and balance >= RICH_MIN:
            a["verdict"], a["text"] = "can_spend", f"钱多：分几次花完（每次托管最多 {fmt(SESSION_ESCROW)}，选成功率最高的矿工）"
        elif leftover_possible(state, claims, balance, mult):
            a["verdict"] = "can_spend"
            a["text"] += f"；剩下的 {fmt(balance)} 也花掉（持有不算代金券，只留手续费预留）"
        return a
    need = need_escrow(gap)
    a["need"] = need
    if spend_all_rule(stage, balance):
        need = max(need, MIN_ESCROW)
    a["max_mult"] = max_affordable_mult(balance, need)
    now_res = fee_reserve(mult) if mult else ref
    if tight_ok(mult, balance, need, claims, settlements):
        now_res = tight_reserve(mult)          # 余额只差一点：按实测手续费算（见 tight_reserve）
    elif last_chance_ok(mult, balance, need, claims, settlements):
        now_res = last_chance_reserve(mult)    # 余额小：只留开通道手续费（见 last_chance_ok）
    wgs = parse_time((state or {}).get("wait_gas_since"))
    if balance >= need + now_res and (not mult or MAX_FEE_MULT <= 0 or mult <= MAX_FEE_MULT):
        a["verdict"] = "can_spend"
        a["text"] = f"还差花费 {fmt(gap)}，托管 {fmt(need)} 就够；余额 {fmt(balance)} 现在就能推理"
    elif a["max_mult"] >= GAS_LOW_MULT and not (a["max_mult"] < GAS_REF_MULT and wgs
                                                 and now() - wgs > timedelta(hours=RESCUE_STUCK_H)):
        a["verdict"] = "wait_gas"
        a["text"] = (f"还差花费 {fmt(gap)}（托管 {fmt(need)}）；余额 {fmt(balance)} 要等手续费倍数降到 "
                     f"{fmt(a['max_mult'])} 以下才付得起（现在 {f'{mult:.1f}' if mult else '读不到'}），等费率降下来")
    elif a["max_mult"] >= GAS_LOW_MULT:
        a["verdict"] = "rescue"
        a["shortfall"] = max((need + ref - balance).quantize(Decimal("0.01"), rounding=ROUND_UP), Decimal("0.01"))
        a["why"] = f"等了 {RESCUE_STUCK_H:g} 小时手续费都没降到 {fmt(a['max_mult'])} 以下"
        a["text"] = f"自己救不回来：{a['why']}；补 {fmt(a['shortfall'])} 后平时费率下就能推理"
    else:
        a["verdict"] = "rescue"
        a["shortfall"] = (need + ref - balance).quantize(Decimal("0.01"), rounding=ROUND_UP)
        a["why"] = "余额不够托管 + 手续费"
        a["text"] = (f"自己救不回来：还差花费 {fmt(gap)}（要托管 {fmt(need)}），余额 {fmt(balance)} 连安静时段"
                     f"（倍数 {fmt(GAS_LOW_MULT)}）的手续费都付不起；按平时费率（预留 {fmt(ref)}）缺 {fmt(a['shortfall'])}")
    ncs = parse_time((state or {}).get("no_cand_since"))
    if a["verdict"] in ("can_spend", "wait_gas") and ncs and now() - ncs > timedelta(hours=RESCUE_STUCK_H):
        need_m = max(need, RESCUE_MARKET_FLOOR)
        if balance < need_m + ref:
            a["verdict"] = "rescue"
            a["shortfall"] = (need_m + ref - balance).quantize(Decimal("0.01"), rounding=ROUND_UP)
            a["why"] = f"{RESCUE_STUCK_H:g} 小时都找不到付得起的靠谱矿工"
            a["text"] = (f"自己救不回来：{a['why']}（按押金 {fmt(RESCUE_MARKET_FLOOR)} 的矿工算要 "
                         f"{fmt(need_m + ref)}），余额 {fmt(balance)}，缺 {fmt(a['shortfall'])}")
    return a


def spend_all_rule(stage, balance):
    """第二次领水后、余额 ≥ RICH_MIN：把钱花掉，每次托管 min(余额 − 预留, SESSION_ESCROW)，一轮一次，下一轮接着花。"""
    return stage == "s2" and balance is not None and balance >= RICH_MIN


# ---------------------------------------------------------------- 救援：富钱包补一次 / 换新地址

def rescue_dir(*parts):
    d = BASE_DIR / "rescue"
    for p in parts:
        d = d / p
    d.mkdir(parents=True, exist_ok=True)
    return d


def rescue_mode():
    """rescue/config.json 的 mode：live（执行）/ dryrun（只写会怎么做）/ off（只评估）。文件没有时默认 dryrun。"""
    if WORKDIR == BASE_DIR:
        return "off"
    return _rescue_cfg_mode()


def rescue_event(kind, **kw):
    """记一条救援事件到 rescue/events.jsonl（fleet 命令和外部汇报程序 读）。"""
    try:
        line = json.dumps({"time": iso(now()), "kind": kind, **{k: str(v) if isinstance(v, Decimal) else v
                                                                  for k, v in kw.items()}}, ensure_ascii=False)
        with open(rescue_dir() / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _file_age_h(p):
    try:
        return (time.time() - p.stat().st_mtime) / 3600
    except OSError:
        return 0.0


def rescue_pending(addr, claims, settlements):
    """有还没落地的事（结果可能改变缺口）就返回原因，先不救援；否则 None。"""
    if claims.get("pending"):
        return "领水 nonce 结果待定"
    cut = now() - timedelta(hours=6)
    for s in settlements[-20:]:
        t = parse_time(s.get("time")) if isinstance(s, dict) else None
        if t and t > cut and s.get("payment_unknown") and not s.get("counts_as_spend"):
            return "有一笔推理结果还在核对"
    last = claims.get("last_success")
    lt = parse_time(last.get("time")) if isinstance(last, dict) else None
    if lt and qualifying_spend(settlements, lt)[1] > 0:
        return "刚结算的花费还在确认"
    chans = list_channels(addr, False)
    if chans is None:
        return "读不到通道列表"
    if chans:
        return f"还有 {len(chans)} 条通道没结束（托管锁着，退回后余额会变）"
    return None


def _absorb_done(name, state, rep):
    """富钱包补款完成的回执：记进 state['rescued_by']（每个钱包只被补一次）。"""
    p = BASE_DIR / "rescue" / "done" / f"{name}.json"
    d = _safe_json(p, None)
    if isinstance(d, dict) and not state.get("rescued_by"):
        state["rescued_by"] = d
        rep.add(f"救援：已收到 {d.get('donor')} 补的 {d.get('amount')} FLOP（tx {d.get('tx_hash') or '-'}）")


def recipient_flow(addr, state, claims, settlements, a, rep):
    """自己救不回来的钱包：返回 "replace"（本轮结束后换新地址）或 None。"""
    name = wallet_name(WORKDIR)
    if is_donor(name):        # 捐款地址只负责领 1 FLOP 再归集给主地址，不请求补款、不换地址
        return None
    req = rescue_dir("requests") / f"{name}.json"
    _absorb_done(name, state, rep)
    if a["verdict"] != "rescue":
        state.pop("rescue_since", None)
        if req.exists() and a["verdict"] in ("can_spend", "claim_ready", "wait_gas"):
            try:
                req.unlink()
                rep.add("救援：已经不缺钱了，撤回补款请求")
            except OSError:
                pass
        return None
    mode = rescue_mode()
    if mode == "off":
        rep.add("救援：已关闭（rescue/config.json mode=off），只评估")
        return None
    why_wait = rescue_pending(addr, claims, settlements)
    if why_wait:
        rep.add(f"救援：缺 {fmt(a['shortfall'])}，但{why_wait}，先等")
        return None
    since = parse_time(state.get("rescue_since"))
    if not since:
        state["rescue_since"] = iso(now())
        rep.add(f"救援：缺 {fmt(a['shortfall'])}，开始观察，连续 {RESCUE_CONFIRM_MIN:g} 分钟都救不回来再处理")
        return None
    if now() - since < timedelta(minutes=RESCUE_CONFIRM_MIN):
        rep.add(f"救援：缺 {fmt(a['shortfall'])}，观察中（{cst(since)} 起）")
        return None
    claimed = sorted((BASE_DIR / "rescue" / "claimed").glob(f"{name}__*.json")) if (BASE_DIR / "rescue" / "claimed").exists() else []
    for c in claimed:
        if _file_age_h(c) < 2:
            rep.add(f"救援：富钱包 {c.stem.split('__')[-1]} 正在转账，等到账")
            return None
        try:   # 认领 2 小时还没回执：当失败处理（这个钱包算已经用掉补款机会）
            os.replace(c, rescue_dir("failed") / c.name)
        except OSError:
            pass
        state["rescued_by"] = {"failed": c.stem.split("__")[-1], "time": iso(now())}
    small = DONATE_ENABLED and a["shortfall"] <= RESCUE_MAX_TOPUP and not state.get("rescued_by")   # 补款已关闭：不再发补款请求
    if small:
        if not req.exists():
            amount = (a["shortfall"] + Decimal("0.02")).quantize(Decimal("0.01"), rounding=ROUND_UP)
            amount = min(amount, RESCUE_MAX_TOPUP)
            save_json(req, {"name": name, "address": addr, "amount": str(amount), "shortfall": str(a["shortfall"]),
                            "why": a.get("why"), "created": iso(now())})
            rescue_event("request", wallet=name, amount=amount, why=a.get("why"))
            rep.add(f"救援：缺 {fmt(a['shortfall'])}，已请富钱包补 {fmt(amount)}（每个富钱包只补一次），"
                    f"最多等 {RESCUE_WAIT_H:g} 小时")
            return None
        age = _file_age_h(req)
        eff = low_gas_hours_since(now() - timedelta(hours=age))
        if _rescue_cfg().get("replace", True) is False:
            rep.add(f"救援：等富钱包补款（已等 {int(age * 60)} 分钟）；换新地址已暂停（rescue/config.json replace=false），旧钱包保留")
            return None
        if eff < RESCUE_WAIT_H and age < RESCUE_MAX_WAIT_H:
            rep.add(f"救援：等富钱包补款（已等 {int(age * 60)} 分钟，其中手续费正常、富钱包转得了账的 {int(eff * 60)} 分钟；"
                    f"按这个时间满 {RESCUE_WAIT_H:g} 小时、或总共满 {RESCUE_MAX_WAIT_H:g} 小时没人补就换新地址）")
            return None
        try:
            req.unlink()
        except OSError:
            pass
        reason = (f"手续费正常的时间里等了 {RESCUE_WAIT_H:g} 小时没有富钱包来补" if eff >= RESCUE_WAIT_H
                  else f"等补款总共满 {RESCUE_MAX_WAIT_H:g} 小时没有富钱包来补")
    elif state.get("rescued_by"):
        reason = "已经被补过一次，还是救不回来"
    elif not DONATE_ENABLED:
        reason = f"缺 {fmt(a['shortfall'])}，钱包之间不再补款（别人转来的钱花了不算代金券）"
    else:
        reason = f"缺 {fmt(a['shortfall'])}，超过补款上限 {fmt(RESCUE_MAX_TOPUP)}"
    if _rescue_cfg().get("replace", True) is False:
        rep.add(f"救援：{reason}，但换新地址已暂停（rescue/config.json replace=false），旧钱包保留")
        return None
    if mode == "dryrun":
        rep.add(f"救援：（预演，未执行）会换新地址——{reason}；旧地址余额 {fmt(a['balance'])} 不动")
        if not state.get("dryrun_replace_logged"):
            rescue_event("replace_dryrun", wallet=name, reason=reason, balance=a["balance"])
            state["dryrun_replace_logged"] = iso(now())
        return None
    state["replace_reason"] = reason
    rep.add(f"救援：{reason} → 本轮结束后换新地址（旧地址余额 {fmt(a['balance'])} 不动）")
    return "replace"


TRANSFER_JS = r"""// 从本钱包给 dest 转 amount（最小单位），先估手续费，超过 maxFee 不转；提交后最多等 2 分钟看对方余额到账。
// 用法：node - <cli package.json> <keystore> <rpc> <密码环境变量名> <dest> <amount> <maxFee> [amount|all]
// all = transferAll（把本账户全部余额转走、账户关闭），amount 参数此时忽略；到账判断按“对方增加 ≥ 本账户原余额 − 手续费 − 0.01”。
const [pkg, keystore, rpc, pwEnv, dest, amountArg, maxFeeArg, modeArg] = process.argv.slice(2);
const res = {};
(async () => {
  try {
    const req = require("module").createRequire(pkg);
    const { ApiPromise, HttpProvider, WsProvider } = req("@polkadot/api");
    const { Keyring } = req("@polkadot/keyring");
    const { cryptoWaitReady } = req("@polkadot/util-crypto");
    await cryptoWaitReady();
    const fs0 = require("fs"), metaFile = process.env.FLOP_META_CACHE_FILE;
    let meta = {};
    try { if (metaFile) { const j = JSON.parse(fs0.readFileSync(metaFile, "utf8")); if (j && typeof j === "object" && !Array.isArray(j)) meta = j; } } catch (e) {}
    const api = await ApiPromise.create({ provider: rpc.startsWith("ws") ? new WsProvider(rpc) : new HttpProvider(rpc), noInitWarn: true, metadata: meta });
    try {
      const mk = `${api.genesisHash.toHex()}-${api.runtimeVersion.specVersion.toString()}`;
      if (metaFile && !meta[mk]) { const t = `${metaFile}.${process.pid}.tmp`; fs0.writeFileSync(t, JSON.stringify({ [mk]: api.runtimeMetadata.toHex() })); fs0.renameSync(t, metaFile); }
    } catch (e) {}
    const json = JSON.parse(require("fs").readFileSync(keystore, "utf8"));
    const type = (json.encoding && json.encoding.content && json.encoding.content[1]) || "sr25519";
    const pair = new Keyring({ type, ss58Format: 42 }).addFromJson(json);
    pair.decodePkcs8(process.env[pwEnv]);
    const all = modeArg === "all";
    let amount = BigInt(amountArg);
    const tx = all ? api.tx.balances.transferAll(dest, false) : api.tx.balances.transferKeepAlive(dest, amount);
    const info = await tx.paymentInfo(pair);
    res.fee = info.partialFee.toString();
    if (info.partialFee.toBigInt() > BigInt(maxFeeArg)) { res.result = "fee_too_high"; return; }
    if (all) {
      const mine = (await api.query.system.account(pair.address)).data.free.toBigInt();
      amount = mine - info.partialFee.toBigInt() - 10000000000000000n;
      res.sent_est = amount.toString();
      if (amount <= 0n) { res.result = "fee_too_high"; return; }
    }
    const before = (await api.query.system.account(dest)).data.free.toBigInt();
    await tx.signAsync(pair, { nonce: -1 });
    res.tx_hash = (await api.rpc.author.submitExtrinsic(tx)).toHex();
    res.result = "submitted";
    for (let i = 0; i < 40; i++) {
      await new Promise(r => setTimeout(r, 3000));
      const cur = (await api.query.system.account(dest)).data.free.toBigInt();
      if (cur >= before + amount) { res.result = "done"; break; }
    }
  } catch (e) {
    res.error = String((e && e.message) || e).slice(0, 300);
    if (!res.result) res.result = "error";
  } finally {
    process.stdout.write(JSON.stringify(res) + "\n");
    process.exit(0);
  }
})();
"""


def transfer_flop(dest, amount, mode="amount", max_fee=None):
    """本钱包给 dest 转 amount FLOP（mode="all" 时全部转走，amount 忽略）。
    返回 {result: done/submitted/fee_too_high/error, tx_hash?, fee?, sent_est?, error?}。"""
    pj, node = cli_package_json(), shutil.which("node")
    if not pj or not node:
        return {"result": "error", "error": "找不到 node 或 @flop-labs/cli 的依赖"}
    env = meta_env(proxy_env(os.environ.copy(), PROXY_URL))
    env[PW_ENV] = read_password()
    raw = int((Decimal(amount or 0) * UNIT).to_integral_value(rounding=ROUND_DOWN))
    cap = TRANSFER_MAX_FEE if max_fee is None else Decimal(max_fee)
    cmd = [node, "-", str(pj), str(KEYSTORE), HTTP_RPC, PW_ENV, str(dest), str(raw),
           str(int((cap * UNIT).to_integral_value(rounding=ROUND_DOWN))), mode]
    try:
        p = subprocess.run(cmd, input=TRANSFER_JS, capture_output=True, **SP, env=env, cwd=str(WORKDIR), timeout=300)
    except subprocess.TimeoutExpired:
        return {"result": "error", "error": "转账超时（可能已提交，按已提交处理）", "maybe_sent": True}
    out = parse_json(p.stdout)
    if not isinstance(out, dict) or not out.get("result"):
        return {"result": "error", "error": (p.stderr or "").strip()[-200:] or f"node 退出码 {p.returncode}"}
    return out


def donor_flow(addr, state, claims, settlements, rep):
    """富钱包（第二次领水后、余额 ≥ RICH_MIN、这辈子还没补过别人）在自己推理前，给最早排队的一个钱包补一次。"""
    if WORKDIR == BASE_DIR or state.get("donated") or not DONATE_ENABLED:
        return          # 补款已永久关闭（见 DONATE_ENABLED）
    mode = rescue_mode()
    reqdir = BASE_DIR / "rescue" / "requests"
    if mode == "off" or not reqdir.exists():
        return
    me = wallet_name(WORKDIR)
    reqs = sorted((r for r in reqdir.glob("*.json") if r.stem != me), key=_mtime_or_inf)
    if not reqs:
        return
    stage, _ = wallet_stage(claims, settlements, state)
    if stage != "s2":
        return
    bal = get_balance(addr)
    if bal is None or bal < RICH_MIN:
        return
    mult = fee_multiplier()
    if mult is None or mult > GAS_NORMAL_MAX:
        rep.add(f"救援：有 {len(reqs)} 个钱包在等补款，但手续费倍数 {fmt(mult) if mult is not None else '读不到'}，先不转账")
        return
    for r in reqs:
        d = _safe_json(r, None)
        try:
            amount = Decimal(str(d.get("amount")))
        except (AttributeError, InvalidOperation, TypeError):
            continue
        dest = d.get("address") if isinstance(d, dict) else None
        own = _safe_json(wallets_root() / r.stem / "state.json", {}).get("address")
        if d.get("name") != r.stem or not SS58_RE.match(str(dest or "")) or dest != own \
                or not (Decimal(0) < amount <= RESCUE_MAX_TOPUP):
            rep.add(f"  ⚠ 救援请求 {r.name} 内容不对（地址和钱包目录对不上或金额超限），跳过")
            continue
        if bal - amount - TRANSFER_MAX_FEE < MIN_ESCROW + fee_reserve(mult) + KEEP_BALANCE:
            continue
        dst = rescue_dir("claimed") / f"{r.stem}__{me}.json"
        try:
            os.rename(r, dst)            # 原子认领：别的富钱包不会再拿到这个请求
        except OSError:
            continue
        if mode == "dryrun":
            try:
                os.rename(dst, r)
            except OSError:
                pass
            rep.add(f"救援：（预演，未执行）会给 {r.stem} 转 {fmt(amount)} FLOP")
            return
        rep.add(f"救援：给 {r.stem}（{dest}）转 {fmt(amount)} FLOP（本钱包只补这一次）")
        res = transfer_flop(dest, amount)
        sent = res.get("result") in ("done", "submitted") or res.get("tx_hash") or res.get("maybe_sent")
        if sent:
            rec = {"donor": me, "donor_address": addr, "to": r.stem, "address": dest, "amount": str(amount),
                   "tx_hash": res.get("tx_hash"), "result": res.get("result"), "fee": res.get("fee"), "time": iso(now())}
            state["donated"] = rec
            save_json(STATE, state)
            save_json(rescue_dir("done") / f"{r.stem}.json", rec)
            try:
                dst.unlink()
            except OSError:
                pass
            rescue_event("donate", donor=me, wallet=r.stem, amount=amount, tx=res.get("tx_hash"), result=res.get("result"))
            poke_wallet(r.stem)          # 叫醒受助钱包，不用等它睡眠到期
            rep.add(f"  → 已{'到账' if res.get('result') == 'done' else '提交（2 分钟内没看到到账，之后核对）'}，tx {tx_link(res.get('tx_hash'))}")
        else:
            try:
                os.rename(dst, r)        # 没发出去：把请求放回去，别的富钱包还能接
            except OSError:
                pass
            why = "手续费太高" if res.get("result") == "fee_too_high" else (res.get("error") or res.get("result"))
            rep.add(f"  → 没转成（{why}），请求放回队列")
        return


def replace_wallet(addr, balance, state, rep):
    """把当前钱包目录归档到 BASE_DIR/retired/，在原名字下新建一个地址（沿用同一个代理行），旧地址余额不动。
    有每日上限 REPLACE_PER_DAY。成功返回新地址，否则 None。调用方在本轮最后调用（日志已经写完）。"""
    name = wallet_name(WORKDIR)
    if WORKDIR == BASE_DIR or not WALLET_NAME_RE.match(name):
        return None
    log = rescue_dir() / "replaced.jsonl"
    with open(rescue_dir() / ".replace.lock", "a") as lk:
        _flock_block(lk)   # fcntl 之外用 msvcrt.locking
        cut = now() - timedelta(hours=24)
        n, last_mine = 0, None
        try:
            for line in open(log, encoding="utf-8"):
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                et = parse_time(e.get("time"))
                if et and et > cut:
                    n += 1
                if et and e.get("wallet") == name and (last_mine is None or et > last_mine):
                    last_mine = et
        except OSError:
            pass
        if last_mine and now() - last_mine < timedelta(hours=REPLACE_MIN_GAP_H):
            rep.add(f"救援：{name} 在 {cst(last_mine)} 刚换过地址，{REPLACE_MIN_GAP_H:g} 小时内不再换（防止循环重建）")
            return None
        if REPLACE_PER_DAY > 0 and n >= REPLACE_PER_DAY:
            rep.add(f"救援：24 小时内已换了 {n} 个地址（上限 {REPLACE_PER_DAY}），这次先不换")
            rescue_event("replace_capped", wallet=name, count=n)
            return None
        old = WORKDIR
        tmp = rescue_dir("tmp") / f"{name}-{secrets.token_hex(3)}"
        try:
            new_addr = create_wallet(tmp, f"flop-agent-{name}")
        except RuntimeError as e:
            rep.add(f"救援：新建地址失败：{e}")
            rescue_event("replace_failed", wallet=name, error=str(e)[:200])
            return None
        for fn in ("miner-sources.json", "prompts.json"):
            if (old / fn).exists():
                try:
                    shutil.copy2(old / fn, tmp / fn)
                except OSError:
                    pass
        st = _safe_json(tmp / "state.json", {})
        st["replaced_from"] = {"address": addr, "balance": str(balance) if balance is not None else None,
                               "reason": state.get("replace_reason"), "time": iso(now())}
        save_json(tmp / "state.json", st)
        arch = BASE_DIR / "retired"
        arch.mkdir(parents=True, exist_ok=True)
        dest = arch / f"{name}-{addr[:8]}-{now().strftime('%Y%m%d%H%M%S')}"
        os.rename(old, dest)
        try:
            os.rename(tmp, old)
        except OSError as e:
            os.rename(dest, old)
            rep.add(f"救援：换地址失败，已恢复原钱包：{e}")
            return None
        rec = {"time": iso(now()), "wallet": name, "old_address": addr, "new_address": new_addr,
               "old_balance": str(balance) if balance is not None else None, "reason": state.get("replace_reason"),
               "archived": str(dest)}
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    rescue_event("replace", **{k: v for k, v in rec.items() if k != "time"})
    try:
        write_address_index()
    except OSError:
        pass
    for p in (BASE_DIR / "rescue" / "requests" / f"{name}.json", BASE_DIR / "rescue" / "done" / f"{name}.json"):
        try:
            p.unlink()
        except OSError:
            pass
    print(f"救援：已换新地址 {new_addr}（旧地址 {addr} 余额 {fmt(balance)} 不动，目录归档到 {dest}）")
    return new_addr


# ---------------------------------------------------------------- 状态文件（fleet 命令 / 外部汇报程序读）

def write_status(addr, a, state, claims, settlements, action=None):
    """每轮结束写 BASE_DIR/status/<钱包>.json：阶段、余额、缺口、判断、下一步、最近一次领水/推理。"""
    if WORKDIR == BASE_DIR:
        return
    last = claims.get("last_success") if isinstance(claims.get("last_success"), dict) else {}
    s_last = settlements[-1] if settlements and isinstance(settlements[-1], dict) else {}
    cl = (claims.get("history") or [{}])[-1] if claims.get("history") else {}
    d = {"name": wallet_name(WORKDIR), "address": addr, "updated_at": iso(now()), "alive_at": iso(now()), "next_check": None,
         "stage": a.get("stage"), "stage_text": STAGE_TEXT.get(a.get("stage"), a.get("stage")), "done2": a.get("done2"),
         "balance": a.get("balance"), "gap": a.get("gap"), "need_escrow": a.get("need"), "verdict": a.get("verdict"),
         "text": a.get("text"), "shortfall": a.get("shortfall"), "max_mult": a.get("max_mult"), "mult": a.get("mult"),
         "last_grant": {"time": last.get("time"), "amount": last.get("amount")},
         "last_claim_try": {"time": cl.get("time"), "result": cl.get("result"), "code": cl.get("code"), "reason": cl.get("reason")},
         "last_infer": {"time": s_last.get("time"), "ok": s_last.get("ok"), "miner": s_last.get("miner_name"),
                        "escrow": s_last.get("escrow"), "error": ((s_last.get("error") or {}).get("code"))},
         "claim_at": a.get("claim_at"), "claim_block": a.get("claim_block"),
         "proxy_range": faucet_range(), "backup_of": state.get("backup_of"), "group": group_id(wallet_name(WORKDIR)),
         "role": "donor" if is_donor(wallet_name(WORKDIR)) else "main", "swept": state.get("swept"),
         "infer_retry_after": state.get("infer_retry_after"), "infer_retry_why": state.get("infer_retry_why"),
         "no_cand_since": state.get("no_cand_since"),
         "rescue": {"since": state.get("rescue_since"), "rescued_by": state.get("rescued_by"), "donated": state.get("donated"),
                    "mode": rescue_mode()},
         "action": action}
    try:
        sd = BASE_DIR / "status"
        sd.mkdir(exist_ok=True)
        save_json(sd / f"{d['name']}.json", d)
    except OSError:
        pass


def _mtime_or_inf(p):
    try:
        return p.stat().st_mtime
    except OSError:
        return float("inf")


def fee_multiplier_cached(max_age=GAS_SAMPLE_S):
    """手续费倍数：全队费率记录里有 max_age 秒内的读数就直接用，否则实时读一次并记下。读不到返回 None。"""
    g = gas_samples(hours=0.05)
    if g and time.time() - g[-1][0] <= max_age:
        return g[-1][1]
    m = fee_multiplier()
    gas_record(m)
    return m


def low_gas_hours_since(t0):
    """t0 以来手续费倍数 ≤ GAS_NORMAL_MAX（富钱包能转账）的时长（小时），按费率记录的比例估；记录太少时按全部时间算。"""
    span_h = max((now() - t0).total_seconds() / 3600, 0.0)
    rows = [r for r in gas_samples(hours=span_h + 0.1) if r[0] >= t0.timestamp()]
    if len(rows) < 3:
        return span_h
    return span_h * sum(1 for _, m in rows if m <= GAS_NORMAL_MAX) / len(rows)


def faucet_ip():
    """本钱包代理出口的 IPv4 地址；不是 IPv4 时返回 None。"""
    host = (PROXY_SHOW or "").rsplit(":", 1)[0]
    return host if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", host) else None


def _ip_rec(ip):
    """BASE_DIR/faucet-ip/<IP>.json → {"grants": [{"time","by"}], "cooldown_until": iso}；兼容旧格式 {"until","by"}。"""
    d = _safe_json(BASE_DIR / "faucet-ip" / f"{ip}.json", {}) or {}
    if not isinstance(d, dict):
        return {"grants": []}
    if "grants" not in d and d.get("until"):
        u = parse_time(d.get("until"))
        if d.get("by") == "水龙头 IP 冷却":
            return {"grants": [], "cooldown_until": d["until"]}
        return {"grants": [{"time": iso(u - timedelta(seconds=IP_FUND_COOLDOWN_S)), "by": d.get("by")}] if u else []}
    d.setdefault("grants", [])
    return d


def _ip_save(ip, rec):
    try:
        d = BASE_DIR / "faucet-ip"
        d.mkdir(exist_ok=True)
        cut = now() - timedelta(seconds=IP_FUND_COOLDOWN_S)
        rec["grants"] = [g for g in rec.get("grants", []) if (parse_time(g.get("time")) or cut) > cut][-20:]
        save_json(d / f"{ip}.json", rec)
    except OSError:
        pass


def record_ip_grant(ip, by):
    """这个 IP 领到了一次水（我们自己的钱包）。"""
    if ip:
        rec = _ip_rec(ip)
        rec["grants"].append({"time": iso(now()), "by": by})
        _ip_save(ip, rec)


def set_ip_cooldown(ip, until):
    """水龙头说这个 IP 最近领过（ip_cooldown，多半是别人用同一个 IP 领的）：到 until 之前都不领。"""
    if ip:
        rec = _ip_rec(ip)
        cur = parse_time(rec.get("cooldown_until"))
        if not cur or until > cur:
            rec["cooldown_until"] = iso(until)
        _ip_save(ip, rec)


def ip_claim_block(ip, name):
    """(到什么时候不能领, 原因)；能领返回 (None, None)。主地址可以用满每 IP 每 24h 的 3 次，捐款地址最多用到第 2 次（留 1 次给主地址续领）。"""
    if not ip:
        return None, None
    t = now()
    rec = _ip_rec(ip)
    cd = parse_time(rec.get("cooldown_until"))
    if cd and cd > t:
        return cd, "这个代理 IP 最近有别人领过水（水龙头 IP 冷却）"
    grants = sorted(g for g in ((parse_time(x.get("time")), x.get("by")) for x in rec.get("grants", []))
                    if g[0] and t - g[0] < timedelta(seconds=IP_FUND_COOLDOWN_S))
    limit = IP_GRANTS_PER_DAY - 1 if is_donor(name) else IP_GRANTS_PER_DAY
    if len(grants) >= max(limit, 1):
        k = len(grants) - max(limit, 1)
        until = grants[k][0] + timedelta(seconds=IP_FUND_COOLDOWN_S)
        who = "、".join(b for _, b in grants if b)
        return until, (f"这个 IP 24 小时内已领 {len(grants)} 次（{who}）；水龙头每个 IP 每天 {IP_GRANTS_PER_DAY} 次，"
                       f"{'捐款地址最多用 ' + str(limit) + ' 次（留 1 次给主地址）' if is_donor(name) else '已用满'}")
    return None, None


def ip_block(ip):
    """（兼容旧调用）返回 (不能领到什么时候, 原因)，按本钱包身份算。"""
    return ip_claim_block(ip, wallet_name(WORKDIR))


PROXY_EXIT_S = 24 * 3600   # 域名代理查到的出口 IP 全队缓存多久
_EXIT = {}
_RANGE_LEARNED = [False]   # faucet_range 的网段是不是经代理查出来的（域名:端口代理）：这种网段额度用完时整段先停，不改走 nstproxy


def learned_exit_ip():
    """代理是“域名:端口”（比如 proxy.example.com:10001，每个端口一个固定出口 IP）时，经它自己查一次出口 IP（api.ipify.org，约 1 KB），
    全队缓存在 BASE_DIR/proxy-exit-ip.json 里 24 小时（查不到记 1 小时）。只用来按 /24 网段记账。nst 钱包出口会变，不查。"""
    if "ip" in _EXIT:
        return _EXIT["ip"]
    host = (PROXY_SHOW or "").rsplit(":", 1)[0]
    if PROXY_NST or not PROXY_URL or not host or re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", host):
        return None
    path = BASE_DIR / "proxy-exit-ip.json"
    d = read_cache_json(path, {})
    e = d.get(PROXY_SHOW) if isinstance(d, dict) else None
    if isinstance(e, dict):
        try:
            age = time.time() - float(e.get("at") or 0)
        except (TypeError, ValueError):
            age = -1
        if 0 <= age < (PROXY_EXIT_S if e.get("ip") else 3600):
            _EXIT["ip"] = e.get("ip")
            return _EXIT["ip"]
    ip, _ = exit_ip(PROXY_URL, 15)
    ip = ip if ip and re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip) else None
    d = read_cache_json(path, {})
    d = d if isinstance(d, dict) else {}
    d[PROXY_SHOW] = {"ip": ip, "at": time.time()}
    try:
        write_cache_json(path, d)
    except OSError:
        pass
    _EXIT["ip"] = ip
    return ip


def faucet_range():
    """本钱包代理出口所在的 IPv4 /24（水龙头每个 /24 每 24 小时最多发 20 次）。代理是 IPv4 地址就直接用；
    是域名:端口时用查到的出口 IP（12-21）；都没有返回 None。"""
    host = (PROXY_SHOW or "").rsplit(":", 1)[0]
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", host):
        return ".".join(host.split(".")[:3])
    ip = learned_exit_ip()
    if ip:
        _RANGE_LEARNED[0] = True
        return ".".join(ip.split(".")[:3])
    return None


def range_until(rng):
    """这个网段被水龙头限流到什么时候（同网段别的钱包写下的）；没有返回 None。"""
    if not rng:
        return None
    return parse_time((_safe_json(BASE_DIR / "faucet-range" / f"{rng}.json", {}) or {}).get("until"))


def _range_file(rng):
    return BASE_DIR / "faucet-range" / f"{rng}.json"


def set_range_block(rng, until):
    """记下这个网段的第一次领水额度用完了。水龙头每次只说“1 小时后再试”，但额度是滚动 24 小时、和同网段的外人共用的，
    常常一直满：连续被拒 3 次起逐步拉长到最多 RANGE_BACKOFF_MAX_H 小时，少发没用的请求。返回实际停到什么时候。"""
    if not rng:
        return until
    try:
        p = _range_file(rng)
        p.parent.mkdir(exist_ok=True)
        old = _safe_json(p, {}) or {}
        cur, last, t = parse_time(old.get("until")), parse_time(old.get("at")), now()
        n = int(old.get("n") or 0) if last and t - last < timedelta(hours=24) else 0
        if not (cur and t < cur):          # 同一批里几个钱包一起被拒只算一次
            n += 1
        if n >= 3:
            until = max(until, later(t, 3600 * min(n - 1, RANGE_BACKOFF_MAX_H)))
        if not cur or until > cur:
            save_json(p, {"until": iso(until), "set_by": wallet_name(WORKDIR), "at": iso(t), "n": n})
            return until
        return cur
    except (OSError, TypeError, ValueError):
        return until


def range_note_ok(rng):
    """有钱包用自己的代理在这个网段第一次领到了：连续被拒的次数清零。"""
    try:
        if rng and _range_file(rng).exists():
            d = _safe_json(_range_file(rng), {}) or {}
            save_json(_range_file(rng), {**d, "n": 0})
    except OSError:
        pass


def range_fresh(rng):
    """这个网段最近 6 小时没被“额度用完”拒过：第一次领水值得勤快一点试。"""
    if not rng:
        return False
    last = parse_time((_safe_json(_range_file(rng), {}) or {}).get("at"))
    return not last or now() - last > timedelta(hours=6)


def claim_info(claims):
    """(最早能领水的时间, 挡着的原因)。看 24 小时冷却、待复查的 nonce（含水龙头限流）、next_claim_after、网段限流，取最晚的。"""
    t = now()
    last = claims.get("last_success") if isinstance(claims.get("last_success"), dict) else None
    lt = parse_time(last.get("time")) if last else None
    at, why = (lt + timedelta(seconds=CLAIM_COOLDOWN_S + 120), "24 小时冷却") if lt else (t, "")
    hist = claims.get("history") or []
    lastrec = hist[-1] if hist and isinstance(hist[-1], dict) else {}
    nb = parse_time((claims.get("pending") or {}).get("not_before")) if isinstance(claims.get("pending"), dict) else None
    if nb and nb > at:
        at = nb
        why = {"ip_cooldown": "这个代理 IP 最近有别人领过水（水龙头 IP 冷却）",
               "ip_range_daily_budget": "同网段当日额度用完"}.get(lastrec.get("reason"), "nonce 待复查")
    nca = parse_time(claims.get("next_claim_after"))
    if nca and nca > at and not cap_lifted(claims):
        at, why = nca, {"faucet_busy": "水龙头排队已满"}.get(claims.get("next_claim_reason"), claims.get("next_claim_reason") or "稍后再试")
    rng = faucet_range()
    nst_ok = bool(claim_nst()) and not PROXY_NST
    if nst_ok and not _RANGE_LEARNED[0]:
        return at, why                  # 固定 IP 被挡着也能经 nstproxy 领，不用等
    rb = None if is_renewal(claims) else range_until(rng)
    if rb and rb > at:
        at, why = rb, "同网段当日额度用完"
    if nst_ok:
        return at, why                  # 查出来的网段：网段额度照算，单个 IP 的次数交给水龙头的应答
    ib, iwhy = ip_claim_block(faucet_ip(), wallet_name(WORKDIR))
    if ib and ib > at:
        at, why = ib, iwhy
    return at, why


def _env_sig():
    """FLOP_* 环境变量的指纹：start.sh 改了参数、重启运行器后，所有钱包都会马上完整检查一次。"""
    items = sorted((k, v) for k, v in os.environ.items() if k.startswith("FLOP_") and k != "FLOP_AGENT_DIR")
    return hashlib.sha256(repr(items).encode()).hexdigest()[:16]


def wake_path(name):
    return BASE_DIR / "wake" / str(name)


def poke_wallet(name):
    """叫醒某个钱包（刚给它转了钱、或它的捐款地址刚领到水）：它下一轮就做完整检查，不用等睡眠到期。只写本地文件。"""
    if not name:
        return
    try:
        p = wake_path(name)
        p.parent.mkdir(exist_ok=True)
        p.write_text(iso(now()), encoding="utf-8")
    except OSError:
        pass


def _changed_since(path, t):
    try:
        return Path(path).stat().st_mtime > t.timestamp()
    except (OSError, ValueError, OverflowError):
        return False


WAKE_SPREAD_S = 600   # 脚本 / 配置更新后，各钱包按名字分散在 10 分钟内醒（12-10 三次部署时 390 个钱包同时醒，公共 RPC 返回 429）


def _spread_s(name):
    return zlib.crc32(str(name).encode()) % WAKE_SPREAD_S


def _woken(state, last):
    """不联网就能看到的“可能有变化”的信号。返回 True（马上跑）、某个时间（到那时再跑）或 False。
    马上跑：FLOP_* 环境变量变了、有别的钱包写了这个钱包的唤醒标记（给它转了钱等）。
    分散醒：脚本或救援配置在上次完整检查之后改过——按钱包名错开 0–10 分钟，免得全队同一分钟涌向 RPC。"""
    if state.get("env_sig") and state["env_sig"] != _env_sig():
        return True
    if _changed_since(wake_path(wallet_name(WORKDIR)), last):
        return True
    changed = [Path(p).stat().st_mtime for p in (Path(__file__), BASE_DIR / "rescue" / "config.json")
               if _changed_since(p, last)]
    if not changed:
        return False
    due = max(changed) + _spread_s(wallet_name(WORKDIR))
    return True if time.time() >= due else datetime.fromtimestamp(due, CST)


def _needs_watch(state, settlements, v):
    """睡长觉前的例外：这些情况保持原来的 IDLE_MAX_S（10 分钟）完整检查一次。
    有还没确认的结算；救援开着且有人在等补款（富钱包要能接单）；归集开着时的捐款地址（要等低费率时段转出）。"""
    cutoff = now() - timedelta(days=7)
    refund_words = ("expired", "timedout", "timed_out", "refunded", "fraud")
    for x in settlements[-30:]:
        if (isinstance(x, dict) and x.get("channel") and not x.get("counts_as_spend")
                and (parse_time(x.get("time")) or cutoff) > cutoff
                and not any(w in str(x.get("channel_state") or "").lower() for w in refund_words)):
            return True
    if SWEEP_ENABLED and is_donor(wallet_name(WORKDIR)):
        return True
    if DONATE_ENABLED and v == "claim_ready" and rescue_mode() == "live":
        try:
            return any(rescue_dir("requests").glob("*.json"))
        except OSError:
            return True
    return False


def idle_until(state, claims, settlements):
    """不联网就能确定"这一轮什么都做不了"时，返回下次该做完整检查的时间；否则 None（照常跑）。
    只对上一轮判断是"等冷却续领 / 等第一次领水 / 等手续费 / 救不回来"的钱包生效：睡到下一次会有变化的时候
    （冷却结束、IP 不再被挡、等费率的重试时间），最长 IDLE_LONG_S / IDLE_STUCK_S；有本地唤醒信号（见 _woken）、
    或共用费率记录降到这个钱包付得起时提前醒。"""
    t = now()
    last = parse_time(state.get("last_full_run"))
    v = state.get("last_verdict")
    if not last or t < last:
        return None
    w = _woken(state, last)
    if w is True:
        return None
    if w:
        return w                                  # 脚本/配置刚更新：按钱包名错开几分钟再跑
    if v == "unknown" and t < last + timedelta(seconds=120 + _spread_s(wallet_name(WORKDIR)) % 180):
        return last + timedelta(seconds=120 + _spread_s(wallet_name(WORKDIR)) % 180)   # 上轮读不到余额（多半 RPC 限流）：隔 2–5 分钟
    if v == "swept" and t < last + timedelta(hours=6):
        return last + timedelta(hours=6)          # 已归集的捐款地址：6 小时看一次就行
    if v not in ("claim_ready", "rescue", "wait_gas", "first_claim", "can_spend"):
        return None
    if claims.get("pending"):
        nb = parse_time((claims["pending"] or {}).get("not_before"))
        if not nb or nb <= t:
            return None
    if v == "can_spend":   # 能推理的钱包照常每轮跑；只有上一轮说“过一阵再试”时睡到那时（续领时间到了先醒）
        ra = parse_time(state.get("infer_retry_after"))
        if not ra or ra <= t + timedelta(seconds=5):
            return None
        wake = min(ra, last + timedelta(seconds=max(IDLE_LONG_S, LEFTOVER_RETRY_S)))
        if _needs_watch(state, settlements, v):
            wake = min(wake, last + timedelta(seconds=IDLE_MAX_S))
        if spend_gap(claims, settlements) <= 0:
            wake = min(wake, claim_info(claims)[0])
        return wake if wake > t else None
    cap = IDLE_STUCK_S if v in ("rescue", "wait_gas") else IDLE_LONG_S
    cap = IDLE_MAX_S if _needs_watch(state, settlements, v) else max(cap, IDLE_MAX_S)
    wake = last + timedelta(seconds=cap)
    if wake <= t:
        return None
    if v in ("rescue", "wait_gas"):
        wm = to_dec(state.get("wake_mult"))
        try:
            age = time.time() - gas_log_path().stat().st_mtime
        except OSError:
            age = None
        if wm is not None and age is not None and age < 2 * GAS_IDLE_SAMPLE_S:
            g = gas_samples(hours=0.5)
            if g and g[-1][1] <= wm:
                return None                       # 费率降到这个钱包付得起了：马上完整检查
    stage, _ = wallet_stage(claims, settlements, state)
    if stage == "new":                            # 新地址：被 IP 次数/网段/排队挡着时睡到那时，否则照常每轮领
        cw = claim_info(claims)[0]
        if cw <= now() + timedelta(seconds=5):    # 现在就能领（claim_info 没挡着时返回的就是“现在”）→ 照常跑
            return None
        return min(wake, cw)                      # 被 IP 次数 / 网段 / 排队挡着：睡到那时（最长 IDLE_LONG_S）
    if spend_gap(claims, settlements) <= 0:
        wake = min(wake, claim_info(claims)[0])
    if v == "wait_gas":
        wake = min(wake, parse_time(state.get("infer_retry_after")) or t)
    return wake if wake > t else None


_SWEEP_WIN = {}


def sweep_window():
    """转账时段：最近 SWEEP_WINDOW_DAYS 天费率记录里，中位数最低的连续 SWEEP_WINDOW_H 小时（按 UTC 小时算）。
    返回 {"start": UTC 小时, "median": 倍数, "samples": n}；记录不到 20 小时返回 None。"""
    if "w" in _SWEEP_WIN:
        return _SWEEP_WIN["w"]
    rows = gas_samples(hours=SWEEP_WINDOW_DAYS * 24)
    best = None
    if rows and rows[-1][0] - rows[0][0] >= 20 * 3600:
        byh = defaultdict(list)
        for t, m in rows:
            byh[datetime.fromtimestamp(t, timezone.utc).hour].append(m)
        for h in range(24):
            v = sorted(sum((byh.get((h + k) % 24, []) for k in range(SWEEP_WINDOW_H)), []))
            if len(v) < 20:
                continue
            med, avg = v[len(v) // 2], sum(v) / len(v)
            if best is None or (med, avg) < (best["median"], best["mean"]):   # 中位数一样就比平均值
                best = {"start": h, "median": med, "mean": avg, "samples": len(v)}
    _SWEEP_WIN["w"] = best
    return best


def sweep_window_text(w):
    if not w:
        return "费率记录还不到 20 小时，暂时定不了转账时段"
    mad = [(w["start"] + 1 + k) % 24 for k in (0, SWEEP_WINDOW_H)]
    bj = [(w["start"] + 8 + k) % 24 for k in (0, SWEEP_WINDOW_H)]
    return (f"每天马德里 {mad[0]:02d}–{mad[1]:02d} 时（北京 {bj[0]:02d}–{bj[1]:02d} 时），"
            f"最近 {SWEEP_WINDOW_DAYS} 天这段时间的中位倍数 {w['median']:.0f}")


def in_sweep_window():
    """(现在是不是转账时段, 时段说明)。"""
    w = sweep_window()
    if not w:
        return False, sweep_window_text(w)
    return (datetime.now(timezone.utc).hour - w["start"]) % 24 < SWEEP_WINDOW_H, sweep_window_text(w)


def transfer_fee_est(mult):
    return (TRANSFER_FEE_PER_MULT * Decimal(mult)).quantize(Decimal("0.01"), rounding=ROUND_UP)


def main_need(main_status, mult):
    """主地址按 mult 安全推理一次要多少钱：托管（够续领要求的花费，至少 MIN_ESCROW 的需要量）+ 手续费预留（开通道 + 万一退款）。"""
    need = to_dec((main_status or {}).get("need_escrow")) or MIN_ESCROW
    return need + fee_reserve(mult)


def group_members(g):
    """组 g（如 "005"）里已有的钱包目录名：主地址在前，捐款地址按编号。"""
    out = [d.name for d in wallet_dirs() if group_id(d.name) == g]
    return sorted(out, key=lambda n: (0 if n.startswith("w") else 1, _natural(n)))


def group_ledger(g, mult):
    """组的账（按 status 文件里的余额，最多 10 分钟前的）：主地址余额、各捐款地址转完能到账多少、合计。"""
    st = {n: _safe_json(BASE_DIR / "status" / f"{n}.json", {}) or {} for n in group_members(g)}
    main = f"w{g}"
    ms = st.get(main, {})
    m_bal = to_dec(ms.get("balance")) or Decimal(0)
    m_t = parse_time(ms.get("updated_at"))
    fee = transfer_fee_est(mult)
    donors, incoming = [], Decimal(0)
    for n, s in st.items():
        if n == main:
            continue
        sw = _safe_json(wallets_root() / n / "state.json", {}).get("swept")
        if isinstance(sw, dict):     # 已转走的：主地址的状态还没更新到那之后，就把这笔算进去
            swt = parse_time(sw.get("time"))
            if swt and (not m_t or swt >= m_t):
                incoming += to_dec(sw.get("sent_est")) or Decimal(0)
            continue
        b = to_dec(s.get("balance")) or Decimal(0)
        net = b - fee - Decimal("0.01")
        donors.append({"name": n, "balance": b, "net": net, "stage": s.get("stage"),
                       "ok": b > 0 and fee <= b * SWEEP_MAX_FEE_RATIO and net > 0})
    projected = m_bal + incoming + sum(d["net"] for d in donors if d["ok"])
    return {"main": main, "main_status": ms, "main_balance": m_bal + incoming, "donors": donors, "fee": fee,
            "projected": projected, "need": main_need(ms, mult)}


def sweep_flow(addr, state, claims, settlements, rep):
    """捐款地址（bNNN…）：倍数低于 SWEEP_MAX_MULT（不限时段）、手续费不超过转出金额一半、并且转完后主地址够安全推理一次时，
    把全部余额转给同组主地址 wNNN。手续费回落到自己就付得起推理时不转（自己推理）。"""
    name = wallet_name(WORKDIR)
    if WORKDIR == BASE_DIR or not is_donor(name) or state.get("swept") or _rescue_cfg().get("backups") is not True:
        return
    if not SWEEP_ENABLED:
        return          # 归集已永久关闭（见 SWEEP_ENABLED）：捐款地址自己领、自己花
    stage, _ = wallet_stage(claims, settlements, state)
    if stage != "s1":
        return
    bal = get_balance(addr)
    if bal is None or bal <= Decimal("0.02"):
        return
    mult = fee_multiplier_cached()
    if mult is None:
        return
    need_self = need_escrow(spend_gap(claims, settlements)) or MIN_ESCROW
    if bal >= need_self + fee_reserve(mult):
        rep.add(f"归集：手续费倍数 {mult:.0f} 下自己就付得起推理，不归集，自己推理")
        return
    # 不限定转账时段，倍数低于 SWEEP_MAX_MULT 就归集
    if Decimal(mult) >= SWEEP_MAX_MULT:
        rep.add(f"归集：现在倍数 {mult:.0f}，不低于 {SWEEP_MAX_MULT:.0f}，先不转，等倍数降下来")
        return
    fee = transfer_fee_est(mult)
    if fee > bal * SWEEP_MAX_FEE_RATIO:
        rep.add(f"归集：现在倍数 {mult:.0f}，转一笔手续费约 {fmt(fee)}，超过余额 {fmt(bal)} 的一半，先不转")
        return
    g = group_id(name)
    led = group_ledger(g, mult)
    if led["main_balance"] >= led["need"]:
        rep.add(f"归集：主地址 {led['main']} 自己的钱（约 {fmt(led['main_balance'])}）已经够倍数 {mult:.0f} 下安全推理，不用归集")
        return
    if led["projected"] < led["need"]:
        rep.add(f"归集：同组转完后主地址约 {fmt(led['projected'].quantize(Decimal('0.01')))}，按倍数 {mult:.0f} 安全推理一次要 "
                f"{fmt(led['need'])}，还不够，继续攒")
        return
    maddr = _safe_json(wallets_root() / led["main"] / "state.json", {}).get("address")
    if not SS58_RE.match(str(maddr or "")):
        rep.add(f"归集：读不到主地址 {led['main']} 的地址，先不转")
        return
    rep.add(f"归集：把全部余额（约 {fmt(bal)}）转给主地址 {led['main']}（{maddr}），手续费约 {fmt(fee)}；"
            f"同组转完后主地址约 {fmt(led['projected'].quantize(Decimal('0.01')))}，够倍数 {mult:.0f} 下安全推理一次")
    res = transfer_flop(maddr, None, mode="all", max_fee=bal * SWEEP_MAX_FEE_RATIO)
    if res.get("result") in ("done", "submitted") or res.get("tx_hash") or res.get("maybe_sent"):
        sent = (Decimal(res["sent_est"]) / UNIT) if str(res.get("sent_est") or "").isdigit() else bal - fee
        state["swept"] = {"to": led["main"], "address": maddr, "sent_est": str(sent.quantize(Decimal("0.0001"))),
                          "fee": res.get("fee"), "tx_hash": res.get("tx_hash"), "result": res.get("result"), "time": iso(now())}
        save_json(STATE, state)
        rescue_event("sweep", wallet=name, to=led["main"], amount=sent.quantize(Decimal("0.0001")), tx=res.get("tx_hash"),
                     result=res.get("result"), mult=f"{mult:.0f}")
        poke_wallet(led["main"])         # 叫醒主地址，钱到了它就能推理
        rep.add(f"  → 已{'到账' if res.get('result') == 'done' else '提交'}，tx {tx_link(res.get('tx_hash'))}")
    else:
        why = "手续费太高" if res.get("result") == "fee_too_high" else (res.get("error") or res.get("result"))
        rep.add(f"  → 没转成（{why}），下次再试")


def backup_flow(addr, state, claims, settlements, a, rep):
    """主地址 wNNN 缺钱时，在同一个 IP 上建捐款地址（bNNN、bNNN-2…）去领 1 FLOP，攒够了归集回来。
    一次只建一个（上一个领到水再建下一个），每个 IP 最多 MAX_DONORS_PER_IP 个，要有 IP 次数（捐款地址每 IP 每 24h 最多 2 次）。
    rescue/config.json 里 backups=true 才做。返回新地址或 None。"""
    if WORKDIR == BASE_DIR or _rescue_cfg().get("backups") is not True:
        return None
    name = wallet_name(WORKDIR)
    if not _W_RE.match(name):
        return None
    if not a.get("gap") or a["gap"] <= 0 or a.get("verdict") in ("can_spend", "claim_ready", "first_claim", "unknown"):
        return None
    g = group_id(name)
    donors = [n for n in group_members(g) if n != name]
    if len(donors) >= MAX_DONORS_PER_IP:
        return None
    for n in donors:      # 还有捐款地址没领到水：先等它
        c = _safe_json(wallets_root() / n / "last-claim.json", {}) or {}
        if not c.get("last_success"):
            return None
    gm = gas_stats(24).get("median") or _LAST_MULT[0] or GAS_REF_MULT
    gm = min(gm, SWEEP_MAX_MULT)   # 按低于 150 时才能归集来算要攒多少
    led = group_ledger(g, gm)
    nets = [d["net"] for d in led["donors"]] + [Decimal(0)]
    if led["main_balance"] + sum(max(x, Decimal(0)) for x in nets) >= led["need"]:
        return None       # 现有的钱（按 24h 中位费率）已经够了，等归集
    ib, _ = ip_claim_block(faucet_ip(), f"b{g}")
    if ib and now() < ib:
        return None
    bn = f"b{g}" if not (wallets_root() / f"b{g}").exists() else next(
        f"b{g}-{k}" for k in range(2, 1000) if not (wallets_root() / f"b{g}-{k}").exists())
    tmp = rescue_dir("tmp") / f"{bn}-{secrets.token_hex(3)}"
    try:
        new_addr = create_wallet(tmp, f"flop-agent-{bn}")
    except RuntimeError as e:
        rep.add(f"捐款地址：新建 {bn} 失败：{e}")
        return None
    for fn in ("miner-sources.json", "prompts.json"):
        if (WORKDIR / fn).exists():
            try:
                shutil.copy2(WORKDIR / fn, tmp / fn)
            except OSError:
                pass
    st = _safe_json(tmp / "state.json", {})
    st["backup_of"] = name
    save_json(tmp / "state.json", st)
    try:
        os.rename(tmp, wallets_root() / bn)
    except OSError as e:
        rep.add(f"捐款地址：新建 {bn} 失败（{e}）")
        return None
    try:
        write_address_index()
    except OSError:
        pass
    rescue_event("backup_created", wallet=bn, of=name, address=new_addr)
    rep.add(f"捐款地址：主地址缺钱（按 24h 中位倍数 {gm:.0f} 安全推理一次要 {fmt(led['need'])}，同组现有约 "
            f"{fmt((led['main_balance'] + sum(max(x, Decimal(0)) for x in nets)).quantize(Decimal('0.01')))}），"
            f"新建 {bn}（{new_addr}），同一个代理 {PROXY_SHOW}，去领 1 FLOP")
    return new_addr


def plan_wallet(addr, state, claims, settlements, balance, rep):
    """本轮最后：评估阶段、写报告和状态文件，必要时发起救援。返回 "replace" 或 None。"""
    stage, done2 = wallet_stage(claims, settlements, state)
    if stage == "s2":
        state["got_refill"] = True
        if done2:
            state["done2"] = True
    mult = _LAST_MULT[0]
    if mult is None:
        g = gas_samples(hours=0.5)
        mult = g[-1][1] if g else None
    a = assess(stage, done2, claims, settlements, balance, mult, state)
    if a["verdict"] in ("claim_ready", "first_claim"):
        at, why = claim_info(claims)
        a["claim_at"], a["claim_block"] = iso(at), why
        a["text"] += ("；现在就能领（水龙头忙时每分钟重试）" if at <= now() else f"；{cst(at)} 后能领（{why}）")
    state["last_verdict"] = a["verdict"]
    if a["verdict"] in ("wait_gas", "rescue") and a.get("max_mult") is not None:
        state["wake_mult"] = str(a["max_mult"])     # 空转时共用费率降到这个以下就提前醒（idle_until）
    else:
        state.pop("wake_mult", None)
    if a["verdict"] == "wait_gas" and a.get("max_mult") is not None and a["max_mult"] < GAS_REF_MULT:
        state.setdefault("wait_gas_since", iso(now()))   # 要比平时还低的费率才付得起：开始计时，太久等不到就救援
    elif a["verdict"] != "wait_gas":
        state.pop("wait_gas_since", None)
    rep.add(f"阶段：{STAGE_TEXT.get(stage, stage)}{'（第二次推理已完成）' if done2 else ''}——{a['text']}")
    action = recipient_flow(addr, state, claims, settlements, a, rep)
    try:
        backup_flow(addr, state, claims, settlements, a, rep)
    except Exception as e:  # noqa: BLE001
        rep.add(f"  ⚠ 新建捐款地址出错：{e!r}")
    write_status(addr, a, state, claims, settlements, action)
    return action


# ---------------------------------------------------------------- fleet：全队状态汇总（只读本地文件，不联网、不动钱包）

def _rescue_cfg():
    cfg = _safe_json(BASE_DIR / "rescue" / "config.json", {})
    return cfg if isinstance(cfg, dict) else {}


def _rescue_cfg_mode():
    cfg = _safe_json(BASE_DIR / "rescue" / "config.json", {})
    m = str(cfg.get("mode", "dryrun") if isinstance(cfg, dict) else "dryrun").strip().lower()
    return m if m in ("live", "dryrun", "off") else "dryrun"


def _tail_lines(path, n=4000):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 600_000))
            return f.read().decode("utf-8", "replace").splitlines()[-n:]
    except OSError:
        return []


def fleet_summary():
    t = now()
    dirs = wallet_dirs()
    stage_c, verdict_c, by_verdict, stale = Counter(), Counter(), defaultdict(list), []
    done2 = 0
    stat = {}
    for d in dirs:
        s = _safe_json(BASE_DIR / "status" / f"{d.name}.json", None)
        stat[d.name] = s
        if not isinstance(s, dict):
            stale.append(d.name)
            verdict_c["no_status"] += 1
            continue
        ut = max([x for x in (parse_time(s.get("updated_at")), parse_time(s.get("alive_at"))) if x], default=None)
        if not ut or t - ut > timedelta(minutes=20):   # 空转跳过也会更新 alive_at，所以睡长觉的钱包不算“没更新”
            stale.append(d.name)
        stage_c[s.get("stage") or "?"] += 1
        verdict_c[s.get("verdict") or "?"] += 1
        by_verdict[s.get("verdict") or "?"].append(d.name)
        if s.get("done2"):
            done2 += 1
    inf = {"1h": [0, 0], "3h": [0, 0], "24h": [0, 0]}
    claims = {"1h": Counter(), "3h": Counter(), "24h": Counter()}
    spans = (("1h", 1), ("3h", 3), ("24h", 24))
    for d in dirs:
        rows = _safe_json(d / "settlements.json", [])
        for s in rows[-50:] if isinstance(rows, list) else []:
            tt = parse_time(s.get("time")) if isinstance(s, dict) else None
            if not tt:
                continue
            for k, h in spans:
                if t - tt <= timedelta(hours=h):
                    inf[k][0 if s.get("ok") else 1] += 1
        c = _safe_json(d / "last-claim.json", {})
        for h in (c.get("history") or [])[-80:] if isinstance(c, dict) else []:
            tt = parse_time(h.get("time")) if isinstance(h, dict) else None
            if not tt:
                continue
            key = "success" if h.get("result") == "success" else f"{h.get('code')}/{h.get('reason')}"
            for k, hh in spans:
                if t - tt <= timedelta(hours=hh):
                    claims[k][key] += 1
    g = gas_stats(24)
    rq = sorted((BASE_DIR / "rescue" / "requests").glob("*.json")) if (BASE_DIR / "rescue" / "requests").exists() else []
    ev = Counter()
    recent_ev = []
    for line in _tail_lines(BASE_DIR / "rescue" / "events.jsonl", 2000):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        et = parse_time(e.get("time"))
        if et and t - et <= timedelta(hours=24):
            ev[e.get("kind")] += 1
            recent_ev.append(e)
    tb = []
    for lp in sorted(BASE_DIR.parent.glob("run-all*.log")):
        lines = _tail_lines(lp, 3000)
        tb += [f"{lp.name}: {lines[i][:160]}" for i, l in enumerate(lines) if "Traceback" in l]
    alerts = []
    if dirs and len(stale) > len(dirs) / 2:
        alerts.append(f"运行器可能停了：{len(stale)}/{len(dirs)} 个钱包 20 分钟内没有更新状态")
    if g["last_at"] is None or time.time() - g["last_at"] > 1800:
        alerts.append("30 分钟没有新的手续费记录（可能没有钱包在跑推理流程）")
    if g["high_since"] and time.time() - g["high_since"] > 7200:
        alerts.append(f"手续费倍数已连续 {int((time.time() - g['high_since']) / 3600)} 小时高于 {GAS_NORMAL_MAX:g}（当前 {fmt(g['last'])}），只有余额够付手续费的钱包能推理")
    if tb:
        alerts.append(f"运行日志里有 {len(tb)} 处 Traceback（程序报错）")
    claimable = [n for n in by_verdict.get("claim_ready", []) + by_verdict.get("first_claim", [])
                 if isinstance(stat.get(n), dict) and (parse_time(stat[n].get("claim_at")) or t) <= t]
    if claims["3h"]["success"] == 0 and len(claimable) >= 5:
        top = ", ".join(f"{a} {b}" for a, b in claims["3h"].most_common(3))
        alerts.append(f"3 小时没领到水：{len(claimable)} 个钱包现在就能领，水龙头一直返回 {top or '无'}")
    if inf["3h"][0] == 0 and verdict_c["can_spend"] >= 3 and not g["high_since"]:
        alerts.append(f"3 小时没推理成功，但有 {verdict_c['can_spend']} 个钱包能推理（看失败原因）")
    if REPLACE_PER_DAY > 0 and (ev["replace"] >= REPLACE_PER_DAY or ev["replace_capped"]):
        alerts.append(f"24 小时内换地址 {ev['replace']} 次，已到上限 {REPLACE_PER_DAY}")
    old_rq = [r.stem for r in rq if low_gas_hours_since(t - timedelta(hours=_file_age_h(r))) > RESCUE_WAIT_H - 1
              or _file_age_h(r) > RESCUE_MAX_WAIT_H - 1]
    if old_rq and _rescue_cfg().get("replace", True) is not False:   # 换地址暂停时等满也不会发生什么，不报警
        alerts.append(f"{len(old_rq)} 个补款请求快等满 {RESCUE_WAIT_H:g} 小时还没有富钱包接：{' '.join(old_rq[:10])}")
    ipcd = sorted(n for n, s in stat.items() if isinstance(s, dict) and "IP 最近有别人领过水" in str(s.get("claim_block")))
    rblk = []
    if (BASE_DIR / "faucet-range").exists():
        for f in sorted((BASE_DIR / "faucet-range").glob("*.json")):
            u = parse_time((_safe_json(f, {}) or {}).get("until"))
            if u and u > t:
                rblk.append(f"{f.stem}.x 至 {cst(u)}")
    repl = []
    for line in _tail_lines(BASE_DIR / "rescue" / "replaced.jsonl", 5000):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        s = stat.get(e.get("wallet"))
        if isinstance(s, dict) and s.get("address") == e.get("new_address"):
            repl.append((e.get("wallet"), s.get("stage")))
    return {
        "generated_at": iso(t), "wallets": len(dirs),
        "claimable_now": claimable,
        "sweep_window": sweep_window_text(sweep_window()),
        "groups": _fleet_groups(stat),
        "backups": {"total": sum(1 for n in stat if _B_RE.match(n)),
                    "stages": dict(Counter((s or {}).get("stage") or "no_status" for n, s in stat.items() if _B_RE.match(n)))},
        "ip_cooldown_wallets": ipcd, "range_blocked": rblk,
        "replaced": {"total": len(repl), "got_first_grant": sum(1 for _, st in repl if st != "new"),
                     "waiting_first_grant": sorted(w for w, st in repl if st == "new")},
        "goal": {"done2": done2, "total": len(dirs)},
        "stages": dict(stage_c), "verdicts": dict(verdict_c),
        "by_verdict": {k: sorted(v) for k, v in by_verdict.items()},
        "stale_wallets": stale,
        "inference": {k: {"ok": v[0], "fail": v[1]} for k, v in inf.items()},
        "faucet": {k: dict(v.most_common(8)) for k, v in claims.items()},
        "gas": {k: (str(v) if isinstance(v, Decimal) else v) for k, v in g.items()},
        "gas_limit": str(GAS_NORMAL_MAX),
        "rescue": {"mode": _rescue_cfg_mode(), "requests": [r.stem for r in rq], "events_24h": dict(ev),
                   "recent": recent_ev[-15:]},
        "tracebacks": tb[-5:], "alerts": alerts,
    }


def _fleet_groups(stat):
    """每个 IP 组：主地址余额、捐款地址数（已领/已归集）、按当前费率的合计和需要量。"""
    g = gas_stats(1).get("last") or GAS_REF_MULT
    out = {"ready": [], "collecting": 0, "donors": 0, "donors_granted": 0, "donors_swept": 0}
    groups = sorted({group_id(n) for n in stat if group_id(n)})
    for gid in groups:
        led = group_ledger(gid, g)
        mem = [n for n in stat if group_id(n) == gid and is_donor(n)]
        out["donors"] += len(mem)
        out["donors_granted"] += sum(1 for n in mem if (stat.get(n) or {}).get("stage") not in (None, "new"))
        out["donors_swept"] += sum(1 for n in mem if (stat.get(n) or {}).get("swept"))
        if led["main_balance"] >= led["need"]:
            out["ready"].append(f"w{gid}")
        elif mem:
            out["collecting"] += 1
    out["mult"] = str(g)
    return out


def cmd_fleet(args):
    """全队状态汇总：阶段分布、每个钱包卡在哪、手续费、领水/推理成功率、救援记录、报警。
    只读本地文件，不联网、不动钱包；同时写 BASE_DIR/fleet-status.json。--json 输出 JSON（给外部汇报程序）。"""
    s = fleet_summary()
    try:
        save_json(BASE_DIR / "fleet-status.json", s)
    except OSError:
        pass
    if args.json:
        print(json.dumps(s, ensure_ascii=False, indent=2, default=str))
        return
    V = {"first_claim": "等第一次领水", "claim_ready": "花费够了、等冷却续领", "can_spend": "能推理", "swept": "捐款地址已归集",
         "wait_gas": "等手续费降", "rescue": "自己救不回来", "unknown": "余额读不到", "no_status": "还没有状态"}
    print(f"===== 全队状态 {cst(now())}（北京时间）=====")
    print(f"目标（第二次领水+第二次推理完成）：{s['goal']['done2']}/{s['goal']['total']}")
    print("阶段：" + "，".join(f"{STAGE_TEXT.get(k, k)} {v}" for k, v in sorted(s["stages"].items())))
    for k, v in sorted(s["verdicts"].items(), key=lambda x: -x[1]):
        names = s["by_verdict"].get(k, [])
        print(f"  {V.get(k, k)}：{v}" + (f"（{' '.join(names[:15])}{' …' if len(names) > 15 else ''}）" if k in ("rescue", "wait_gas", "unknown") and names else ""))
    g = {k: (f"{Decimal(v):.1f}" if v not in (None, "None") and k in ("last", "median", "min", "max", "p25") else v)
         for k, v in s["gas"].items()}
    print(f"手续费倍数：当前 {g['last']}，24h 中位 {g['median'] or '记录还不够'}，最低 {g['min']}，最高 {g['max']}"
          f"（上限 {s['gas_limit']}，平时 4–6）")
    for k in ("1h", "3h", "24h"):
        i = s["inference"][k]
        print(f"最近 {k}：推理成功 {i['ok']} / 失败 {i['fail']}；领水 " + (", ".join(f"{a} {b}" for a, b in s["faucet"][k].items()) or "无"))
    r = s["rescue"]
    print(f"救援：模式 {r['mode']}；排队等补款 {len(r['requests'])} 个；24h 事件 " + (", ".join(f"{a} {b}" for a, b in r["events_24h"].items()) or "无"))
    print(f"领水：现在就能领 {len(s['claimable_now'])} 个；被水龙头 IP 冷却挡住（代理 IP 最近有别人领过水）{len(s['ip_cooldown_wallets'])} 个"
          + (f"（{' '.join(s['ip_cooldown_wallets'][:12])}）" if s["ip_cooldown_wallets"] else "")
          + (f"；网段额度用完：{'，'.join(s['range_blocked'])}" if s["range_blocked"] else ""))
    gp = s["groups"]
    print(f"同 IP 归集：捐款地址 {gp['donors']} 个（已领到水 {gp['donors_granted']}，已归集 {gp['donors_swept']}）；"
          f"按当前倍数 {Decimal(gp['mult']):.0f} 主地址够安全推理的 {len(gp['ready'])} 个；还在攒钱的组 {gp['collecting']} 个")
    print(f"转账时段：{s['sweep_window']}")
    bk = s["backups"]
    if bk["total"]:
        print(f"备用地址 {bk['total']} 个（b 开头，和同号 w 钱包共用 IP）：" + "，".join(f"{STAGE_TEXT.get(k, k)} {v}" for k, v in bk["stages"].items()))
    rp = s["replaced"]
    if rp["total"]:
        print(f"换过地址的 {rp['total']} 个：已领到第一次水 {rp['got_first_grant']} 个，还在等 {len(rp['waiting_first_grant'])} 个")
    print("报警：" + ("无" if not s["alerts"] else ""))
    for a in s["alerts"]:
        print(f"  ⚠ {a}")


def cmd_run(args):
    os.umask(0o077)
    ensure_workdir()
    lock = acquire_lock(busy_ok=True)  # noqa: F841  持有到进程结束
    addr = load_address()
    state = load_json_or_die(STATE, {})
    claims = load_json_or_die(CLAIMS, {"history": []})
    _merged = light_merge(claims)
    try:
        _merged += chain_merge(claims)
    except Exception as e:  # noqa: BLE001  补不了就等领水程序自己查
        print(f"按链上记录补领水出错：{e!r}")
    for _n in _merged:
        print(_n)
    if any("领到" in x for x in _merged):      # 钱到了：之前因为余额小、付不起手续费之类记下的“过一阵再推理”作废
        state.pop("infer_retry_after", None)
        state.pop("infer_retry_why", None)
    settlements = load_json_or_die(SETTLEMENTS, [])
    try:
        refresh_ip_plan()
    except Exception as e:  # noqa: BLE001  分工算不出来就都照常跑
        print(f"IP 分工计算出错：{e!r}")
    if ip_paused() and not getattr(args, "force", False):
        print("本轮跳过：同一个 IP 已有能用的主力地址，这个地址先不领水（主力亏空时自动恢复）")
        return
    nst_wake_ip_limited(claims)          # 被按 IP 限流挂着的 nonce：能走 nstproxy 就不等了
    if not getattr(args, "force", False):
        try:
            until = idle_until(state, claims, settlements)
        except Exception:  # noqa: BLE001  判断出错就照常跑一轮
            until = None
        _ra = None if held_no_more(state, claims, settlements) else parse_time(state.get("infer_retry_after"))
        if until and (any("领到" in x for x in _merged) or (refill_window(claims) is True and spend_gap(claims, settlements) > 0 and (not _ra or _ra <= now()))):
            until = None                     # 刚领到水、或还在续领窗口里欠着花费：不睡，马上去推理
        if until:
            _idle_alive(until)
            sampled = _idle_gas_sample()
            print(f"本轮无事可做（{state.get('last_verdict')}），{cst(until)} 前不做完整检查"
                  + ("（全队费率记录过旧，顺手读了一次费率）" if sampled else "，不联网") + "；要强制跑一轮加 --force")
            return
    rep = Report()
    rep.add(f"钱包地址：{addr}")
    rep.add(f"代理：{PROXY_SHOW}（本钱包所有网络请求都走它）")

    check_cli(rep)
    check_docs(state, rep)
    pre = prechecks(rep, faucet=False)          # 先只查 RPC；确定这一轮要领水才联系水龙头
    if pre["rpc_ok"]:
        refresh_faucet_rules()
        refresh_settlements(addr, settlements, rep, state)
        due, why_not = claim_due(claims, settlements, state)
        if due:
            pre = prechecks(rep, base=pre)
            if pre.get("faucet_checked"):   # 记下水龙头是否要求先花后领（读不到 /limits 时默认要求），给以后的本地判断用
                state["faucet_rollover"] = pre.get("rollover", True)
            first = claim_until_ok(pre, claims, settlements, rep)
        else:
            rep.add("预检：RPC 正常（测试网）；本轮不会领水，没联系水龙头")
            rep.add(f"领水：{why_not}")
            first = "need_spend" if spend_gap(claims, settlements) > 0 else "skipped"
        try:
            sweep_flow(addr, state, claims, settlements, rep)
        except Exception as e:  # noqa: BLE001  归集出错不能影响本轮
            rep.add(f"  ⚠ 归集流程出错：{e!r}")
        try:
            donor_flow(addr, state, claims, settlements, rep)
        except Exception as e:  # noqa: BLE001  救援出错不能影响本轮推理
            rep.add(f"  ⚠ 补款流程出错：{e!r}")
        inferred = inference_flow(addr, state, settlements, rep)
        if inferred and first == "need_spend":
            rep.add("领水：刚完成一笔已结算花费，重新检查续领条件")
            if not pre.get("faucet_checked"):
                pre = prechecks(rep, base=pre)
            claim_until_ok(pre, claims, settlements, rep)
    save_json(STATE, state)
    bal = get_balance(addr)
    action = None
    try:
        action = plan_wallet(addr, state, claims, settlements, bal, rep)
    except Exception as e:  # noqa: BLE001  评估出错不能影响本轮
        rep.add(f"  ⚠ 阶段评估出错：{e!r}")
    state["last_full_run"] = iso(now())
    state["env_sig"] = _env_sig()
    vt = voucher_total_cached(addr, state, settlements)
    save_json(STATE, state)
    rep.finish(bal, vt)
    if action == "replace":
        try:
            replace_wallet(addr, bal, state, rep)
        except Exception as e:  # noqa: BLE001
            print(f"救援：换新地址出错：{e!r}")
            rescue_event("replace_failed", wallet=wallet_name(WORKDIR), error=repr(e)[:200])


def _idle_alive(until):
    """空转跳过时在状态文件里记 alive_at / next_check（最多每 ALIVE_EVERY_S 秒写一次），fleet 据此判断运行器还活着。"""
    if WORKDIR == BASE_DIR:
        return
    p = BASE_DIR / "status" / f"{wallet_name(WORKDIR)}.json"
    d = _safe_json(p, None)
    if not isinstance(d, dict):
        return
    t = parse_time(d.get("alive_at"))
    if t and timedelta(0) <= now() - t < timedelta(seconds=ALIVE_EVERY_S) and d.get("next_check") == iso(until):
        return
    d["alive_at"], d["next_check"] = iso(now()), iso(until)
    try:
        save_json(p, d)
    except OSError:
        pass


def _idle_gas_sample():
    """全队大多在睡时保持共用费率记录新鲜：记录文件超过 GAS_IDLE_SAMPLE_S 没更新，就由抢到锁的一个钱包读一次倍数。
    返回是否读了。"""
    try:
        if time.time() - gas_log_path().stat().st_mtime < GAS_IDLE_SAMPLE_S:
            return False
    except OSError:
        pass
    try:
        f = open(BASE_DIR / ".gas-sample.lock", "a")
    except OSError:
        return False
    with f:
        if not _flock_nb(f):   # fcntl 之外用 msvcrt.locking
            return False
        try:
            if time.time() - gas_log_path().stat().st_mtime < GAS_IDLE_SAMPLE_S:
                return False
        except OSError:
            pass
        try:
            gas_record(fee_multiplier())
            os.utime(gas_log_path(), None)   # 同一分钟已有记录时 gas_record 不写：也标记一下“刚看过”
        except Exception:  # noqa: BLE001  只是顺手采样，出错不影响
            return False
    return True


def cmd_reclaim(args):
    os.umask(0o077)
    ensure_workdir()
    lock = acquire_lock(busy_ok=True)  # noqa: F841  和 run 互斥
    addr = load_address()
    chans = list_channels(addr, False)
    if chans is None:
        die("读不到通道列表（区块浏览器和 CLI 都失败），稍后再试")
    print(f"钱包地址：{addr}")
    if not chans:
        print("没有未结束的通道，不需要回收")
        return
    print(f"未结束的通道 {len(chans)} 条：" + "、".join(f"{c.get('channel_id')}（{ch_state(c)}）" for c in chans))
    left = reclaim_channels(addr, chans, _Print(), apply=not args.dry_run)
    due = sum(1 for c in left if c.get("_stuck"))
    print(f"还剩 {len(left)} 条未结束：已过期待回收 {due} 条，其余还没到截止区块")


def cmd_status(_):
    ensure_workdir()
    addr = load_address()
    claims = load_json_or_die(CLAIMS, {})
    settlements = load_json_or_die(SETTLEMENTS, [])
    print(f"地址：{addr}")
    print(f"代理：{PROXY_SHOW}")
    print(f"余额：{fmt(get_balance(addr))} FLOP")
    v = voucher_total(addr)
    print("Agent 凭证累计：" + (fmt(v) if v is not None else "浏览器读取失败"))
    open_ch = list_channels(addr, False)
    print(f"未关闭通道：{'读取失败' if open_ch is None else (len(open_ch) or '无')}")
    for c in open_ch or []:
        print(f"  {c.get('channel_id')}  {ch_state(c)}" + ("  ⚠ 已超过寿命仍未终结（托管锁住，可运行 reclaim 回收）" if channel_stuck(c) else ""))
    last = claims.get("last_success")
    lt = parse_time(last.get("time")) if isinstance(last, dict) else None
    if last and not lt:
        print("上次领水：有记录但读不出时间（last-claim.json 里的 last_success.time）")
    elif lt:
        print(f"上次领水：{cst(lt)}（北京时间）{fmt_amount(last.get('amount'))} FLOP，tx {tx_link(last.get('tx_hash'))}")
        print(f"最早续领：{cst(lt + timedelta(seconds=CLAIM_COOLDOWN_S + 120))}（北京时间），"
              f"之后需有合格花费（矿工实得累计 ≥ {fmt(REFILL_MIN_SPEND)}）：" +
              ("已满足" if refill_ready(claims, settlements)[0] else f"未满足，还差 {fmt(spend_gap(claims, settlements))}"))
    else:
        print("上次领水：无（首次可领 1 FLOP）")
    if claims.get("pending"):
        print(f"待复查 nonce：{claims['pending']}")
    cap = "不限" if INFER_PER_DAY is None else ("已关闭" if INFER_PER_DAY == 0 else f"上限 {INFER_PER_DAY}")
    print(f"今日推理成功（北京时间）：{count_today(settlements)} 次（{cap}）")
    state = load_json_or_die(STATE, {})
    ra = parse_time(state.get("infer_retry_after"))
    when = (f"{cst(ra)}（北京时间）后再试，上一轮没成功：{state.get('infer_retry_why') or ''}"
            if ra and now() < ra else f"可用余额 ≥ {fmt(MIN_ESCROW + max(FEE_RESERVE, KEEP_BALANCE))} FLOP 的下一轮就推理")
    print(f"推理：{when}；每次托管 = 矿工报价的最低押金（至少 {fmt(MIN_ESCROW)}，上限 {fmt(MAX_ESCROW)}）；选矿工方式 {MINER_PICK}")
    nb = needs_first_spend(claims, settlements)
    print(f"保留余额：推理后至少留 {fmt(max(FEE_RESERVE, KEEP_BALANCE))} FLOP（FLOP_KEEP_BALANCE={fmt(KEEP_BALANCE)}，手续费预留 {fmt(FEE_RESERVE)}）；"
          + ("这个钱包还欠领水后的第一笔已结算花费：这一笔只留手续费预留" if nb else "第一笔已结算花费已满足，按保留余额算"))
    if PROMPTS_FILE.exists():
        bag = state.get("prompt_bag")
        left = f"，本轮洗牌还剩 {len(bag)} 条没用" if isinstance(bag, list) else ""
        print(f"推文题库：{PROMPTS_FILE}{left}")
    else:
        print(f"推文题库：还没生成（下次 run 会自动生成 {PROMPT_COUNT} 条）")
    for s in settlements[-5:]:
        print(f"  {s.get('time')}  {s.get('miner_name')}  {'成功' if s.get('ok') else '失败'}  "
              f"结算 tx {s.get('settle_tx') or '-'}  净支出 {s.get('net_spent')}  凭证 {s.get('voucher_delta') or '-'}")


# ---------------------------------------------------------------- 矿工目录（miners 命令）

def fetch_all_offers():
    """报价信箱里所有报价记录（分页，后面几页并行取）。返回 (记录列表, 是否完整)。"""
    base = f"{OFFER_INDEXER}/api/session-offers?limit=100"
    code, d = http_json_retry(base + "&offset=0", 30)
    if code != 200 or not isinstance(d, dict) or not isinstance(d.get("data"), list):
        return [], False
    rows = list(d["data"])
    total = ((d.get("pagination") or {}).get("total")) or len(rows)
    offsets = list(range(100, min(int(total), 30000), 100))
    complete = True

    def one(off):
        c, x = http_json_retry(f"{base}&offset={off}", 30)
        return x["data"] if c == 200 and isinstance(x, dict) and isinstance(x.get("data"), list) else None

    with ThreadPoolExecutor(max_workers=16) as ex:
        for part in ex.map(one, offsets):
            if part is None:
                complete = False
            else:
                rows += part
    return rows, complete


def local_history():
    """本机所有钱包的推理记录，按矿工地址汇总：{地址: {ok, fail, ok24h, fail24h}}。"""
    hist = {}
    cutoff = now() - timedelta(hours=24)
    files = [d / "settlements.json" for d in wallet_dirs()]
    if (BASE_DIR / "settlements.json").exists():
        files.append(BASE_DIR / "settlements.json")
    for f in files:
        for s in _safe_json(f, []):
            if not isinstance(s, dict) or not s.get("miner"):
                continue
            h = hist.setdefault(s["miner"], {"ok": 0, "fail": 0, "ok24h": 0, "fail24h": 0})
            k = "ok" if s.get("ok") else "fail"
            h[k] += 1
            t = parse_time(s.get("time"))
            if t and t > cutoff:
                h[k + "24h"] += 1
    return hist


def _catalog_sources():
    for p in [SOURCES] + [d / "miner-sources.json" for d in wallet_dirs()[:1]]:
        if p.exists():
            cfg = load_json(p, DEFAULT_SOURCES)
            break
    else:
        cfg = dict(DEFAULT_SOURCES)
    for k, v in DEFAULT_SOURCES.items():
        cfg.setdefault(k, v if k != "sources" else [])
    return cfg


def build_catalog(probe_online=True, for_balance=None):
    """汇总所有来源的矿工：各目录（discover 用的那几个）+ 报价信箱里签名报价 + gateway 价格 + 本机推理记录，
    并按当前筛选条件标出通过/淘汰原因。返回 (记录列表, 汇总信息)。"""
    cfg = _catalog_sources()
    entries, src_report = [], []
    for src in cfg["sources"]:
        code, doc = http_json(src["url"], 30)
        got = extract_miners(doc, src["name"], all_=True) if isinstance(doc, (dict, list)) else []
        src_report.append({"name": src["name"], "http": code, "count": len(got)})
        entries += got
    for mm in cfg.get("manual_miners", []):
        entries.append({**mm, "min_escrow": to_dec(mm.get("min_escrow")), "source": "manual"})
    dirm = {m["miner"]: m for m in merge_miners(entries)}

    rows, complete = fetch_all_offers()
    by_miner = {}
    for r in rows:
        o = r.get("offer") if isinstance(r, dict) else None
        if isinstance(o, dict) and o.get("miner"):
            by_miner.setdefault(o["miner"], []).append(r)
    # 分页期间新报价不断进来，页边界会漂移、漏掉一些行：目录里的矿工没在批量结果里出现的，再按矿工单独查一次
    missing = [a for a in dirm if a not in by_miner]

    def one_miner(a):
        c, x = http_json_retry(f"{OFFER_INDEXER}/api/session-offers?limit=100&miner={urllib.parse.quote(a)}", 20)
        return x["data"] if c == 200 and isinstance(x, dict) and isinstance(x.get("data"), list) else []
    with ThreadPoolExecutor(max_workers=16) as ex:
        for a, part in zip(missing, ex.map(one_miner, missing)):
            for r in part:
                o = r.get("offer") if isinstance(r, dict) else None
                if isinstance(o, dict) and o.get("miner") == a:
                    by_miner.setdefault(a, []).append(r)
    src_report.append({"name": "offers(" + OFFER_INDEXER.split("//")[-1] + ")", "http": 200 if rows else None,
                       "count": len(by_miner), "complete": complete})
    model_slugs()
    hist = local_history()

    addrs = list(dirm) + [a for a in by_miner if a not in dirm]
    recs = {}
    for a in addrs:
        m = dirm.get(a) or {"miner": a, "name": a[:8], "sources": []}
        best = best_offer(by_miner.get(a, []), a, 24 * 3600)
        rel = (best or {}).get("rel") or {}
        model = (best or {}).get("model") or m.get("model")
        esc_use = max(best["min_escrow"], MIN_ESCROW).quantize(Decimal("0.01"), rounding=ROUND_UP) if best else None
        pr = _MINER_PRICE.get((a, model))
        recs[a] = {
            "name": m.get("name"), "miner": a, "endpoint": m.get("endpoint"),
            "tunnel": is_tunnel(m.get("endpoint")),
            "blocked": bool(m.get("endpoint")) and host_blocked(m["endpoint"], cfg),
            "in_directory": a in dirm, "sources": m.get("sources", []),
            "online": None, "probe": None,
            "model": model, "dir_model": m.get("model"),
            "offer_min_escrow": best["min_escrow"] if best else None,
            "escrow": esc_use,
            "offer_age_s": best["age_s"] if best else None,
            "offer_fresh": bool(best) and best["age_s"] <= OFFER_MAX_AGE_S,
            "offers_seen": len(by_miner.get(a, [])), "offers_fresh": (best or {}).get("n_fresh", 0),
            "max_turns": (best or {}).get("max_turns", m.get("max_turns")),
            "fee_profile": (best or {}).get("fee_profile"),
            "price_prompt_per_1k": pr[0] if pr else None,
            "price_completion_per_1k": pr[1] if pr else None,
            "price": max(pr) if pr else None,
            "success": _rate01(m) if _rate01(m) is not None else rel_success(rel),
            "success_src": "24h目录" if _rate01(m) is not None else ("链上" if rel_success(rel) is not None else None),
            "settled24h": m.get("settled24h"),
            "settled": rel.get("settledCount") if isinstance(rel.get("settledCount"), (int, float)) else m.get("settled24h"),
            "onchain_settled": rel.get("settledCount"), "onchain_timeouts": rel.get("timeoutCount"),
            "onchain_voided": rel.get("voidedCount"),
            "latency_ms": m.get("latency_ms"), "last_settled_min": m.get("last_settled_min"),
            "accept_rate": m.get("accept_rate"), "done_rate": m.get("done_rate"),
            "accepting_now": m.get("accepting_now"), "free_slots": m.get("free_slots"),
            "waiting": m.get("waiting"), "ready": m.get("ready"), "gas_paused": m.get("gas_paused"),
            "dir_min_escrow": m.get("min_escrow"), "recommended_escrow": m.get("recommended_escrow"),
            "local": hist.get(a, {"ok": 0, "fail": 0, "ok24h": 0, "fail24h": 0}),
        }
    if probe_online:
        todo = [r for r in recs.values() if r["endpoint"] and not r["blocked"]]
        with ThreadPoolExecutor(max_workers=64) as ex:
            for r, (alive, why) in zip(todo, ex.map(lambda r: probe(r["endpoint"]), todo)):
                r["online"], r["probe"] = alive, why

    keep = max(FEE_RESERVE, KEEP_BALANCE)
    for r in recs.values():
        r["reject"] = None
        if not r["endpoint"]:
            r["reject"] = "没有端点（只有报价）" if r["offers_seen"] else "没有端点"
        elif r["blocked"]:
            r["reject"] = "端点在屏蔽名单"
        elif probe_online and not r["online"]:
            r["reject"] = "探活失败"
        elif not r["model"]:
            r["reject"] = "没有模型信息"
        elif r["ready"] is False or r["gas_paused"] is True:
            r["reject"] = "目录标记不可用"
        elif r["escrow"] is None:
            r["reject"] = "没有报价"
        else:
            r["reject"] = miner_filter(r, "pre")
            if not r["reject"] and r["escrow"] > MAX_ESCROW:
                r["reject"] = "押金超过 FLOP_MAX_ESCROW"
            if not r["reject"] and for_balance is not None and r["escrow"] + keep > for_balance:
                r["reject"] = f"余额 {fmt(for_balance)} 不够（押金 + 留 {fmt(keep)}）"
            if not r["reject"]:
                r["reject"] = miner_filter(r, "post")
        r["passes"] = r["reject"] is None

    out = list(recs.values())
    reasons = {}
    for r in out:
        if r["reject"]:
            reasons[r["reject"]] = reasons.get(r["reject"], 0) + 1

    def rng(vals):
        vals = sorted(v for v in vals if v is not None)
        return [vals[0], vals[len(vals) // 2], vals[-1]] if vals else None
    usable = [r for r in out if r["endpoint"] and r["escrow"] is not None and (r["online"] or not probe_online)]
    summary = {
        "updated_at": iso(now()), "sources": src_report,
        "total": len(out), "in_directory": sum(1 for r in out if r["in_directory"]),
        "offer_only": sum(1 for r in out if not r["in_directory"]),
        "with_fresh_offer": sum(1 for r in out if r["offer_fresh"]),
        "usable": len(usable), "passing": sum(1 for r in out if r["passes"]),
        "escrow_min_median_max": rng([r["escrow"] for r in usable]),
        "price_min_median_max": rng([r["price"] for r in usable]),
        "passing_names": [r["name"] for r in out if r["passes"]],
        "reject_reasons": reasons,
        "filters": filters_info(),
    }
    return out, summary


def filters_info():
    return {
        "allow": sorted(MINER_ALLOW), "deny": sorted(MINER_DENY),
        "max_escrow": MINER_MAX_ESCROW, "max_price_per_1k": MINER_MAX_PRICE,
        "min_success": MINER_MIN_SUCCESS, "min_settled": MINER_MIN_SETTLED,
        "exclude_tunnels": EXCLUDE_TUNNELS, "require_fresh_offer": REQUIRE_FRESH_OFFER,
        "offer_max_age_min": OFFER_MAX_AGE_S / 60, "keep_balance": KEEP_BALANCE,
        "fee_reserve": FEE_RESERVE, "min_escrow": MIN_ESCROW, "max_escrow": MAX_ESCROW, "pick": MINER_PICK,
    }


def _jsonable(o):
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, dict):
        return {k: _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_jsonable(v) for v in o]
    return o


def _dw(s):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in str(s))


def _pad(s, n):
    return str(s) + " " * max(0, n - _dw(s))


def _f(v, nd=2):
    if v is None:
        return "-"
    return f"{float(v):.{nd}f}".rstrip("0").rstrip(".") if isinstance(v, (int, float, Decimal)) else str(v)


def apply_filter_overrides(a):
    """命令行参数覆盖环境变量里的筛选条件（只影响这一次命令）。"""
    global MINER_ALLOW, MINER_DENY, MINER_MAX_ESCROW, MINER_MAX_PRICE, MINER_MIN_SUCCESS, MINER_MIN_SETTLED
    global EXCLUDE_TUNNELS, REQUIRE_FRESH_OFFER, KEEP_BALANCE

    def num(s):
        if s.strip().lower() in ("", "off", "none", "-"):
            return None
        try:
            return Decimal(s)
        except InvalidOperation:
            die(f"不是数字：{s}")
    if a.allow is not None:
        MINER_ALLOW = _names(a.allow)
    if a.deny is not None:
        MINER_DENY = _names(a.deny)
    if a.max_escrow is not None:
        MINER_MAX_ESCROW = num(a.max_escrow)
    if a.max_price is not None:
        MINER_MAX_PRICE = num(a.max_price)
    if a.min_success is not None:
        MINER_MIN_SUCCESS = num(a.min_success)
    if a.min_settled is not None:
        MINER_MIN_SETTLED = num(a.min_settled)
    if a.exclude_tunnels is not None:
        EXCLUDE_TUNNELS = a.exclude_tunnels != "0"
    if a.require_fresh is not None:
        REQUIRE_FRESH_OFFER = a.require_fresh != "0"
    if a.keep is not None:
        KEEP_BALANCE = num(a.keep) or Decimal(0)


def cmd_miners(args):
    """列出所有矿工的押金、价格、成功率等，并按筛选条件标出哪些会被选中；快照写到 miners-catalog.json。"""
    os.umask(0o077)
    apply_filter_overrides(args)
    bal = to_dec(args.for_balance) if args.for_balance is not None else None
    recs, sm = build_catalog(probe_online=not args.no_probe, for_balance=bal)
    key = {"escrow": lambda r: (r["escrow"] is None, r["escrow"] or 0),
           "price": lambda r: (r["price"] is None, r["price"] or 0),
           "success": lambda r: -(r["success"] if r["success"] is not None else -1),
           "settled": lambda r: -(r["settled"] if isinstance(r["settled"], (int, float)) else -1),
           "name": lambda r: str(r["name"])}[args.sort]
    recs.sort(key=lambda r: (not r["passes"], key(r)))
    shown = [r for r in recs if (args.all or r["in_directory"]) and (r["passes"] or not args.pass_only)]
    out = Path(args.out).expanduser() if args.out else BASE_DIR / "miners-catalog.json"
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    save_json(out, _jsonable({"summary": sm, "miners": recs}))
    if args.json:
        lim = shown[:args.limit] if args.limit else shown
        print(json.dumps(_jsonable({"summary": sm, "miners": lim}), ensure_ascii=False, indent=1, default=str))
        print(f"快照已写入 {out}", file=sys.stderr)
        return
    fi = sm["filters"]
    print(f"== 矿工目录 {cst(now())}（北京时间）==")
    print("来源：" + "；".join(f"{s['name']} {s['count']} 个" + ("" if s["http"] == 200 else f"(HTTP {s['http']})")
                              + ("" if s.get("complete", True) else "(不完整)") for s in sm["sources"]))
    print(f"矿工共 {sm['total']} 个：目录里有 {sm['in_directory']}，只有报价没有端点的 {sm['offer_only']}；"
          f"有新鲜报价 {sm['with_fresh_offer']}；可用（有端点、在线、有报价）{sm['usable']}；通过当前筛选 {sm['passing']}")
    e, p = sm["escrow_min_median_max"], sm["price_min_median_max"]
    if e:
        print(f"可用矿工的押金（FLOP）最小/中位/最大：{_f(e[0])} / {_f(e[1])} / {_f(e[2])}"
              + (f"；价格（FLOP/千 token）{_f(p[0], 5)} / {_f(p[1], 5)} / {_f(p[2], 5)}" if p else ""))
    print("当前筛选：" + f"白名单 {','.join(fi['allow']) or '不限'}；黑名单 {','.join(fi['deny']) or '无'}；"
          f"押金上限 {_f(fi['max_escrow']) if fi['max_escrow'] is not None else '不限'}（FLOP_MAX_ESCROW {_f(MAX_ESCROW)}）；"
          f"价格上限 {_f(fi['max_price_per_1k'], 5) if fi['max_price_per_1k'] is not None else '不限'}；"
          f"成功率下限 {_f(fi['min_success']) if fi['min_success'] is not None else '不限'}；"
          f"结算数下限 {_f(fi['min_settled']) if fi['min_settled'] is not None else '不限'}；"
          f"排除隧道 {'是' if fi['exclude_tunnels'] else '否'}；要新鲜报价 {'是' if fi['require_fresh_offer'] else '否'}"
          f"（{_f(fi['offer_max_age_min'])} 分钟内）；推理后保留 {_f(fi['keep_balance'])} FLOP")
    cols = [("", 2), ("名称", 22), ("地址", 7), ("在线", 5), ("模型", 24), ("押金", 7), ("单价/千tok", 10), ("报价(分)", 8),
            ("24h成功", 8), ("24h结算", 8), ("链上结/超", 10), ("延迟ms", 7), ("端点", 8), ("本机成/败(24h)", 14), ("淘汰原因", 20)]
    lim = shown[:args.limit] if args.limit else shown
    print()
    print(" ".join(_pad(c, w) for c, w in cols))
    for r in lim:
        lc = r["local"]
        row = ["✓" if r["passes"] else "✗", str(r["name"])[:22], r["miner"][:6],
               "是" if r["online"] else ("否" if r["online"] is False else "-"),
               str(r["model"] or "-").replace("qwen/", "")[:24], _f(r["escrow"]), _f(r["price"], 5),
               _f(r["offer_age_s"] / 60 if r["offer_age_s"] is not None else None, 1),
               (f"{r['success'] * 100:.0f}%" if r["success"] is not None else "-"),
               _f(r["settled24h"], 0),
               (f"{r['onchain_settled']}/{r['onchain_timeouts']}" if r["onchain_settled"] is not None else "-"),
               _f(r["latency_ms"], 0), "临时隧道" if r["tunnel"] else ("有" if r["endpoint"] else "无"),
               f"{lc['ok']}/{lc['fail']} ({lc['ok24h']}/{lc['fail24h']})", r["reject"] or ""]
        print(" ".join(_pad(v, w) for v, (_, w) in zip(row, cols)))
    if len(shown) > len(lim):
        print(f"…… 还有 {len(shown) - len(lim)} 个没显示（--limit 0 显示全部）")
    if not args.all and sm["offer_only"]:
        print(f"（另有 {sm['offer_only']} 个只在报价信箱里出现、没有端点的矿工没列出，加 --all 全部显示；它们没有端点，脚本用不了）")
    if sm["reject_reasons"]:
        print("淘汰原因汇总：" + "，".join(f"{k} {v}" for k, v in sorted(sm["reject_reasons"].items(), key=lambda x: -x[1])))
    if sm["passing_names"]:
        pn = sm["passing_names"]
        print(f"通过筛选（会从中随机选）共 {len(pn)} 个：" + "、".join(pn[:40]) + (f" …… 还有 {len(pn) - 40} 个" if len(pn) > 40 else ""))
    print(f"快照已写入 {out}")


def cmd_discover(_):
    os.umask(0o077)
    ensure_workdir()
    lock = acquire_lock()  # noqa: F841
    data = discover()
    rows = sorted(data["miners"], key=lambda m: (not m["online"], -(_rate01(m) if _rate01(m) is not None else -1)))
    for m in rows[:40]:
        print(f"  {'在线' if m['online'] else '离线'}({m['probe']})  {m['name']:<14} {m['miner'][:10]}…  "
              f"{str(m['model']):<26} 最低押金 {m.get('min_escrow') or '-':<5} 成功率 {m.get('success_rate') or '-'}  "
              f"来源 {','.join(m['sources'])}")


def cmd_add_source(args):
    ensure_workdir()
    if not (args.name and args.url and args.url.startswith("https://")):
        die("用法：add-source <名字> <https://...>")
    code, doc = http_json(args.url, 30)
    got = extract_miners(doc, args.name) if isinstance(doc, (dict, list)) else []
    if not got:
        die(f"从 {args.url} 解析不到任何矿工（HTTP {code}），没有保存。需要返回含 SS58 地址和 https 端点的 JSON")
    cfg = load_sources()
    cfg["sources"] = [x for x in cfg["sources"] if x["name"] != args.name] + [{"name": args.name, "url": args.url}]
    save_json(SOURCES, cfg)
    print(f"已添加索引源 {args.name}：解析出 {len(got)} 个矿工。下次 discover 生效")


def cmd_gen_prompts(args):
    os.umask(0o077)
    ensure_workdir()
    if PROMPTS_FILE.exists() and not args.force:
        die(f"{PROMPTS_FILE} 已存在。要重新生成请加 --force（会覆盖原文件，抽取顺序也会重新洗牌）")
    count = PROMPT_COUNT if args.count is None else args.count
    if count < 1:
        die("--count 至少为 1")
    data = generate_prompts(count)
    save_json(PROMPTS_FILE, data)
    print(f"已随机生成 {data['count']} 条推文题库（seed {data['seed']}），写入 {PROMPTS_FILE}")
    if data["count"] < count:
        print(f"⚠ 词库组合不够，只生成了 {data['count']} 条不重复的推文")
    for it in RNG.sample(data["prompts"], min(5, data["count"])):
        print("  · " + it["prompt"].replace("\n", " ｜ "))


def cmd_batch_init(args):
    os.umask(0o077)
    ensure_workdir()
    n = args.count
    if n is None or n < 1:
        die("用法：batch-init --count N（N ≥ 1）")
    if n > BATCH_MAX:
        die(f"一次最多新建 {BATCH_MAX} 个（防手滑）。确实需要更多可以分几次跑，或调大 FLOP_BATCH_MAX")
    root = wallets_root()
    root.mkdir(exist_ok=True)
    os.chmod(root, 0o700)
    lock = acquire_lock(root / ".batch.lock")  # noqa: F841  只防两个 batch-init 同时跑，不挡各钱包的 run
    check_cli(_Print())

    names, i = [], 0  # 从 w001 起找空位：已有 wallet.json 的跳过，上次失败留下的空目录会被补上
    while len(names) < n:
        i += 1
        name = f"w{i:03d}"
        if not (root / name / "wallet.json").exists():
            names.append(name)

    print(f"开始新建 {n} 个子钱包：" + ("、".join(names) if n <= 10 else f"{names[0]} … {names[-1]}"))
    ok, failed = [], []
    with ThreadPoolExecutor(max_workers=min(BATCH_JOBS, n)) as ex:
        jobs = [(name, ex.submit(create_wallet, root / name, f"flop-agent-{name}")) for name in names]
        for name, fut in jobs:
            try:
                addr = fut.result()
            except RuntimeError as e:
                failed.append(name)
                print(f"  ✗ {name}  失败：{e}")
                continue
            seed_sources(root / name)
            ok.append(name)
            print(f"  ✓ {name}  {addr}")

    path, rows = write_address_index()
    print(f"成功 {len(ok)} 个" + (f"，失败 {len(failed)} 个（{', '.join(failed)}；重跑 batch-init 会先补这些编号）"
                                if failed else "") + f"。现在共有 {len(rows)} 个子钱包，地址清单：{path}")
    print(f"每个钱包的 keystore 和密码文件都在 {root}/<名字>/（600 权限）。请自行离线备份，脚本不会输出它们的内容。")
    if ok:
        print(f"代理：在 {proxy_file()} 里按顺序每行写一个，第 N 行给 wN（例如 {ok[0]} 对应第 "
              f"{int(_W_RE.match(ok[0]).group(1))} 行；写 nst 或一行 * nst 走 nstproxy 住宅代理）；没有代理的钱包不会运行")
        me = Path(sys.argv[0]).name
        print(f"下一步：python3 {me} run --wallet {ok[0]}   或   python3 {me} status --wallet {ok[0]}")
    if failed:
        sys.exit(1)


def cmd_wallets(args):
    ensure_workdir()
    items = ([("主钱包", BASE_DIR)] if (BASE_DIR / "wallet.json").exists() else []) \
        + [(d.name, d) for d in wallet_dirs()]
    if not items:
        die("还没有任何钱包。主钱包用 init 新建，批量子钱包用 batch-init --count N")
    try:
        table = load_proxy_table()
    except ProxyError as e:
        table = None
        print(f"⚠ {e}")
    names = all_wallet_names()
    rows = []
    for name, d in items:
        st = _safe_json(d / "state.json", {})
        se = _safe_json(d / "settlements.json", [])
        p, why = proxy_for(wallet_name(d), table, names) if table is not None else (None, "没有 proxies.txt")
        rows.append({"name": name, "addr": st.get("address") or "", "dir": d, "proxy": p, "why": why,
                     "today": count_today(se) if isinstance(se, list) else 0})
    bals = [None] * len(rows)
    if args.balance:
        ok, info = node_proxy_ok()
        if not ok:
            die(info)
        with ThreadPoolExecutor(max_workers=8) as ex:  # 每个钱包只用自己的代理查；没有代理的不查，不会用本机 IP
            bals = list(ex.map(lambda r: get_balance(r["addr"], proxy=r["proxy"]["url"])
                               if r["addr"] and r["proxy"] else None, rows))
    for r, b in zip(rows, bals):
        line = (f"  {r['name']:<8} {r['addr'] or '（地址缺失，请检查该目录的 state.json）':<48}  "
                f"代理 {r['proxy']['show'] if r['proxy'] else '无（不会运行）':<21}  今日推理成功 {r['today']}")
        if args.balance:
            line += f"  余额 {fmt(b) if r['proxy'] else '-'} FLOP"
        print(line)
    for r in rows:
        if not r["proxy"]:
            print(f"  ⚠ {r['name']}：{r['why']}")
    n_sub = sum(1 for name, _ in items if name != "主钱包")
    summary = f"共 {len(rows)} 个钱包（子钱包 {n_sub} 个，目录 {wallets_root()}）"
    if args.balance:
        known = [b for b in bals if b is not None]
        summary += f"；余额合计 {fmt(sum(known, Decimal(0)))} FLOP"
        if len(known) < len(bals):
            summary += f"（{len(bals) - len(known)} 个查询失败，未计入）"
    no_proxy = sum(1 for r in rows if not r["proxy"])
    if no_proxy:
        summary += f"；{no_proxy} 个钱包没有可用代理，不会运行"
    print(summary)


def cmd_proxy_check(args):
    """经每个钱包自己的代理访问 api.ipify.org：出口通不通、出口 IP 是什么、有没有不同组的钱包撞到同一个 IP。
    --rotate-bad：nst 钱包不通或和别人撞 IP 的，换一个新会话（新出口）再测一次。每个钱包约 5 KB 代理流量。"""
    ensure_workdir()
    if args.wallet:
        items = [(args.wallet, wallets_root() / args.wallet)]
    else:
        items = ([("main", BASE_DIR)] if (BASE_DIR / "wallet.json").exists() else []) \
            + [(d.name, d) for d in wallet_dirs()]
    if not items:
        die("还没有任何钱包")
    try:
        table = load_proxy_table()
    except ProxyError as e:
        die(str(e))
    if table is None:
        die(f"没有代理清单 {proxy_file()}")
    names = all_wallet_names()
    rows = []
    for name, d in items:
        p, why = proxy_for(wallet_name(d), table, names)
        rows.append({"name": name, "dir": d, "proxy": p, "why": why, "ip": None, "err": None, "secs": 0.0, "old": None})

    def test(r):
        t0 = time.time()
        r["ip"], r["err"] = exit_ip(r["proxy"]["url"], 20)
        r["secs"] = time.time() - t0
        return r

    def rotate(r, reason):
        try:
            nst_bump(r["dir"], reason, r["proxy"]["show"])
        except OSError as e:
            r["err"] = f"{r['err'] or '撞 IP'}；换会话失败（{type(e).__name__}）"
            return r
        p2, why2 = nst_proxy(wallet_name(r["dir"]), r["dir"])
        if not p2:
            r["err"] = why2
            return r
        r["old"], r["proxy"] = r["proxy"]["show"], p2
        return test(r)

    live = [r for r in rows if r["proxy"]]
    print(f"经各自的代理查出口 IP：{len(live)} 个钱包（{IPIFY_URL}）……")
    with ThreadPoolExecutor(max_workers=16) as ex:
        list(ex.map(test, live))
    if args.rotate_bad:
        bad = [r for r in live if not r["ip"] and r["proxy"].get("nst") and not nst_auth_refused(r["err"])]
        seen, clash = {}, []
        for r in live:
            if r["ip"]:
                k = seen.setdefault(r["ip"], r)
                if k is not r and (group_id(k["name"]) or k["name"]) != (group_id(r["name"]) or r["name"]) \
                        and r["proxy"].get("nst"):
                    clash.append(r)
        with ThreadPoolExecutor(max_workers=16) as ex:
            list(ex.map(lambda r: rotate(r, f"proxy-check：出口不通（{r['err']}）"), bad))
            list(ex.map(lambda r: rotate(r, f"proxy-check：出口 IP {r['ip']} 和别的钱包撞了"), clash))
    for r in rows:
        show = r["proxy"]["show"] if r["proxy"] else "无"
        if not r["proxy"]:
            st = f"不会运行：{r['why']}"
        elif r["ip"]:
            st = f"出口 {r['ip']:<15}  {r['secs']:.1f}s" + (f"  （原会话 {r['old']} 已换掉）" if r["old"] else "")
        else:
            st = f"✗ 不通：{r['err']}" + ("（换了新会话也不通）" if r["old"] else
                                         ("（nst 网关拒绝：检查 nstproxy.txt 的密码、通道状态和剩余流量）"
                                          if r["proxy"].get("nst") and nst_auth_refused(r["err"]) else
                                          "（nst 钱包：加 --rotate-bad 换新会话）" if r["proxy"].get("nst") else ""))
        print(f"  {r['name']:<8} 代理 {show:<21}  {st}")
    by_ip = defaultdict(list)
    for r in rows:
        if r["ip"]:
            by_ip[r["ip"]].append(r["name"])
    clashes = {ip: ns for ip, ns in by_ip.items() if len({group_id(n) or n for n in ns}) > 1}
    for ip, ns in sorted(clashes.items()):
        print(f"  ⚠ 不同组的钱包撞到同一个出口 IP {ip}：{', '.join(ns)}")
    ok = sum(1 for r in live if r["ip"])
    summary = f"通 {ok} 个，不通 {len(live) - ok} 个，出口 IP 共 {len(by_ip)} 个"
    if len(rows) > len(live):
        summary += f"；没有可用代理 {len(rows) - len(live)} 个"
    if clashes:
        summary += f"；撞 IP {len(clashes)} 处" + ("（nst 钱包可以加 --rotate-bad 换会话）" if not args.rotate_bad else "")
    print(summary)


def _wallet_snapshot(d):
    """run-all 汇总用：该钱包当前最近一次领水的 nonce 和已有推理记录条数。"""
    cl = _safe_json(d / "last-claim.json", {})
    se = _safe_json(d / "settlements.json", [])
    last = cl.get("last_success") if isinstance(cl, dict) else None
    return (last or {}).get("nonce"), (len(se) if isinstance(se, list) else 0), se


def _run_one_wallet(name, d, cmd, env):
    """子进程跑一个钱包的完整 run，输出逐行加 [钱包名] 前缀。返回汇总 dict。"""
    nonce0, n0, _ = _wallet_snapshot(d)
    res = {"name": name, "rc": None, "claimed": False, "infer_ok": 0, "infer_fail": 0, "busy": False, "why": ""}
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, **SP)
    except OSError as e:
        print(f"[{name}] 无法启动子进程：{e}", flush=True)
        return res
    for line in p.stdout:
        line = line.rstrip("\n")
        if "另一个实例正在运行" in line:
            res["busy"] = True
        if line.startswith("[跳过] "):
            res["why"] = line[len("[跳过] "):]
        print(f"[{name}] {line}", flush=True)
    res["rc"] = p.wait()
    nonce1, n1, se = _wallet_snapshot(d)
    res["claimed"] = bool(nonce1) and nonce1 != nonce0
    new = [x for x in se[n0:] if isinstance(x, dict)]
    res["infer_ok"] = sum(1 for x in new if x.get("ok"))
    res["infer_fail"] = len(new) - res["infer_ok"]
    return res


def cmd_run_all(args):
    """每个钱包一个独立子进程跑完整的 run（python flop_agent.py run --wallet wNNN），互不等待：
    领到水的立刻往下推理；没领到的按水龙头给的时间在各自进程里重试，每轮最多等 CLAIM_RETRY_BUDGET_S 秒，
    所以一轮 run-all 不会被某个钱包拖上几个小时。默认最多同时跑 RUN_ALL_JOBS 个。"""
    os.umask(0o077)
    ensure_workdir()
    root = wallets_root()
    root.mkdir(exist_ok=True)
    lock = acquire_lock(root / ".run-all.lock", busy_ok=True)  # noqa: F841  防止两个 run-all 叠在一起
    items = [(d.name, d) for d in wallet_dirs()]
    if args.with_main and (BASE_DIR / "wallet.json").exists():
        items.insert(0, ("主钱包", BASE_DIR))
    if not items:
        die("还没有任何钱包。批量子钱包用 batch-init --count N 新建")
    try:
        jobs = int(os.environ.get("FLOP_RUN_ALL_JOBS") or min(len(items), RUN_ALL_JOBS))
    except ValueError:
        die("FLOP_RUN_ALL_JOBS 必须是整数")
    jobs = max(1, min(jobs, len(items)))
    base = [sys.executable, "-u", str(Path(__file__).resolve()), "run"] + (["--no-wait"] if args.no_wait else [])
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    print(f"run-all：{len(items)} 个钱包，并发 {jobs}（每个钱包一个独立进程；可用 FLOP_RUN_ALL_JOBS 调整）", flush=True)
    results = []
    ex = ThreadPoolExecutor(max_workers=jobs)
    try:
        futs = [ex.submit(_run_one_wallet, name, d, base if d == BASE_DIR else base + ["--wallet", d.name], env)
                for name, d in items]
        results = [f.result() for f in futs]
    except KeyboardInterrupt:
        ex.shutdown(wait=False, cancel_futures=True)
        print("已中断：各钱包子进程会随终端一起结束", flush=True)
        raise
    ex.shutdown()
    claimed = [r["name"] for r in results if r["claimed"]]
    inferred = [r["name"] for r in results if r["infer_ok"]]
    busy = [r["name"] for r in results if r["busy"]]
    no_proxy = [r for r in results if r["rc"] == EXIT_NO_PROXY]
    bad = [r["name"] for r in results if r["rc"] not in (0, EXIT_NO_PROXY) and not r["busy"]]
    print("---- run-all 汇总 ----")
    print(f"本轮领到水：{len(claimed)} 个" + (f"（{', '.join(claimed)}）" if claimed else ""))
    print(f"本轮推理成功：{len(inferred)} 个" + (f"（{', '.join(inferred)}）" if inferred else ""))
    if busy:
        print(f"已有实例在跑、本次跳过：{', '.join(busy)}")
    if no_proxy:
        print(f"没有可用代理、没运行：{len(no_proxy)} 个（{', '.join(r['name'] for r in no_proxy)}）")
        reasons = {}
        for r in no_proxy:
            reasons.setdefault(r["why"] or "原因见该钱包的 run.log", []).append(r["name"])
        for why, who in list(reasons.items())[:10]:
            print(f"  · {why}" + (f"（另有 {len(who) - 1} 个同类）" if len(who) > 1 else ""))
    if bad:
        print(f"异常退出：{', '.join(bad)}（看上面对应前缀的输出）")


def resolve_flop_bin():
    """Windows 上 npm 装的 flop 是 .cmd 包装，经过 cmd.exe 会弄坏带换行或特殊字符的参数（比如推理问题），
    所以没设 FLOP_BIN 时直接用 node 运行 CLI 的入口 JS。"""
    global FLOP_BIN
    if not IS_WIN or os.environ.get("FLOP_BIN"):
        return
    pj, node = cli_package_json(), shutil.which("node")
    if not pj or not node:
        return  # 后面 check_cli / run_flop 会提示找不到 CLI
    try:
        rel = json.loads(pj.read_text("utf-8")).get("bin", {}).get("flop") or "dist/cli.js"
    except (OSError, ValueError, AttributeError):
        rel = "dist/cli.js"
    FLOP_BIN = [node, str((pj.parent / rel).resolve())]


IP_PLAN_S = 600              # 每 10 分钟重算一次
IP_BROKE_S = 3 * 3600        # 主力亏空连续这么久，才让同 IP 的备用地址开始领水（正在推理时余额会暂时变少）
IP_VIABLE_BAL = Decimal("1.9")   # 够开一条押金约 0.5 的通道（手续费 100 倍时）
_IPP = {}
SMALL_HOLD_WHY = "余额 {} 不到 {}，这次领水后已经花够续领：先攒着，等续领后再花"


def ip_plan_config():
    """BASE_DIR/ip-plan-config.json：{"enabled": true, "hungry": true, "small_stop": 15}。没有这个文件 = 整个功能关着，和以前一样。"""
    if "cfg" not in _IPP:
        c = read_cache_json(BASE_DIR / "ip-plan-config.json", {})
        _IPP["cfg"] = c if isinstance(c, dict) and c.get("enabled") else {}
    return _IPP["cfg"]


def small_stop():
    """余额低于这个数的钱包“先稳后大”：每次领水后只花够续领的那一笔。0 = 关。"""
    return to_dec(ip_plan_config().get("small_stop")) or Decimal(0)


def small_hold(claims, settlements, balance):
    """余额小、已经花够续领：这一轮不再推理。读不到余额就照常。"""
    DUE[0] = False
    if grow_cap(balance) is None:
        DUE[0] = due_more(claims, settlements, balance)
    if refill_window(claims) is False:
        return False                 # 12-23：官方只查得到约 10 小时内的上次领水，过线的等不来续领，攒着没用：照常推理。官方恢复后自动变回先攒着
    if grow_cap(balance) is not None:
        return False                 # 养大的钱包：等水的时候接着花
    return bool(small_stop() > 0 and balance is not None and balance < small_stop()
                and isinstance(claims, dict) and claims.get("last_success") and spend_gap(claims, settlements) <= 0)


def _status_balance(name=None):
    st = _safe_json(BASE_DIR / "status" / f"{name or wallet_name(WORKDIR)}.json", None)
    return to_dec(st.get("balance")) if isinstance(st, dict) else None


def _known_balance(d):
    """这个钱包最后一次真读到的余额。status 里没有时（最后一轮正好连不上链）到 run.log 往前找。
    网络断一下，最后一轮没读到余额的钱包以前会被当成 0 停掉，停了就不再跑、也就永远读不到，钱一直闲着。"""
    b = _status_balance(d.name)
    if b is not None:
        return b
    try:
        with open(d / "run.log", "rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 60000))
            a = re.findall(r"当前余额：([\d.]+)", f.read().decode("utf-8", "replace"))
        return to_dec(a[-1]) if a else None
    except OSError:
        return None


def note_race_loss(mts):
    """抢位子没抢到、一条通道也没开成：白付的手续费记一笔到 race-loss.jsonl（不进 settlements），监控网页算花费时要加上。"""
    try:
        n, tip = _int_or((mts.get("seat") or {}).get("lost")), to_dec(mts.get("tip")) or Decimal(0)
        if n <= 0:
            return
        p = BASE_DIR / "race-loss.jsonl"
        if p.exists() and p.stat().st_size > 1_500_000:
            keep = p.read_text(encoding="utf-8", errors="replace").splitlines()[-6000:]
            p.write_text("\n".join(keep) + "\n", encoding="utf-8")
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": int(time.time()), "w": wallet_name(WORKDIR), "n": n, "fee": round(n * (1.24 + float(tip)), 3)}) + "\n")
    except (OSError, ValueError, TypeError, ArithmeticError):
        pass


def ip_plan():
    """现行的分工（ip-plan.json）；没开、没有或超过 3 小时没更新返回 {}（那就都照常跑）。"""
    if "plan" not in _IPP:
        d = read_cache_json(BASE_DIR / "ip-plan.json", {}) if ip_plan_config() else {}
        try:
            ok = isinstance(d, dict) and 0 <= time.time() - float(d.get("at") or 0) < 3 * 3600
        except (TypeError, ValueError):
            ok = False
        _IPP["plan"] = d if ok else {}
    return _IPP["plan"]


def ip_paused():
    return wallet_name(WORKDIR) in (ip_plan().get("paused") or ())


def ip_hungry():
    """这个 IP 24 小时没出过凭证、而且自己是它的主力：排名额时优先。"""
    return bool(ip_plan_config().get("hungry")) and wallet_name(WORKDIR) in (ip_plan().get("hungry") or ())


def _claim_in_flight(p):
    """这笔领水请求值不值得等它出结果再停：2 小时内刚发的，或 6 小时内、可能已经付款的。挂了更久的旧请求不等。"""
    if not isinstance(p, dict):
        return False
    t = parse_time(p.get("created_at"))
    return bool(t and now() - t < timedelta(hours=6 if p.get("maybe_paid") else 2))


def _refill_due(claims, settlements):
    """花够了的钱包下次大约能领多少：上次领水后付给矿工的 2 倍，最少 10，最多到官方的 24 小时上限（claim_cap）；没花够 = 0。"""
    lt = parse_time((claims.get("last_success") or {}).get("time")) if isinstance(claims, dict) else None
    if not lt or spend_gap(claims, settlements) > 0:
        return 0.0
    p = sum(float(to_dec(x.get("minerPaid")) or 0) for x in settlements[-80:] if (parse_time(x.get("time")) or lt) > lt)
    return min(claim_cap(), max(10.0, 2 * p))


def build_ip_plan(old=None):
    """按代理 IP 分组排分工（只读本地记录，不联网，不改代理清单）：
    每个 IP 里领过水、余额最多的当主力；主力还能用（余额够一条通道，或已花够在等续领）时，同 IP 没领过水的地址都停；
    整个 IP 都没领到过、或主力亏空满 3 小时，留一个没领过水的去领，其余停。
    12-29：ip-plan-config.json 写 "keep": 2 = 每个 IP 固定留两个地址在跑，其余全停当备用。先后：能开单或花够了在等续领的
    （余额 + 该领的多的在前）→ 没领过水的 → 亏空的。选中了就一直是它，亏空满 3 小时才换备用的上。"""
    old = old if isinstance(old, dict) else {}
    table, groups, t = load_proxy_table(), {}, time.time()
    if table is None:
        return None
    for d in wallet_dirs():
        kind, val = _lookup(table, d.name)
        if kind == "ok":
            groups.setdefault(val["key"], []).append(d)
    day = now() - timedelta(hours=24)
    chain = (read_cache_json(BASE_DIR / "grant-chain.json", {}) or {}).get("w") or {}
    inbox = {f.name.split(".")[0] for f in (BASE_DIR / "light-claims").glob("*.json") if (_safe_json(f, {}) or {}).get("final")
             and ((_safe_json(f, {}) or {}).get("rec") or {}).get("result") == "success"} if (BASE_DIR / "light-claims").is_dir() else set()
    out = {"at": t, "paused": [], "starter": [], "hungry": [], "main": {}, "broke": {}}
    keep_n, prev_keep, weak = max(0, _int_or(ip_plan_config().get("keep"))), set(old.get("keep") or ()), old.get("weak") if isinstance(old.get("weak"), dict) else {}
    if keep_n:
        out["keep"], out["weak"] = [], {}
    cnt = {"ips": len(groups), "ok": 0, "wait_refill": 0, "broke": 0, "empty": 0}
    prev_paused, prev_start = set(old.get("paused") or ()), set(old.get("starter") or ())
    for ds in groups.values():
        ds.sort(key=lambda d: _natural(d.name))
        gid = ds[0].name
        info = []
        for d in ds:
            c = _safe_json(d / "last-claim.json", {})
            c = c if isinstance(c, dict) else {}
            s = _safe_json(d / "settlements.json", [])
            s = [x for x in s if isinstance(x, dict)] if isinstance(s, list) else []
            got = bool(c.get("last_success")) or any(isinstance(h, dict) and h.get("result") == "success" for h in c.get("history") or [])
            got = got or d.name in inbox or d.name in chain      # 12-24：钱已经到了、只是本地还没记上：别停它，让它跑起来补记录
            info.append({"n": d.name, "got": got, "bal": _known_balance(d) or Decimal(0), "pending": _claim_in_flight(c.get("pending")),
                         "spent": got and spend_gap(c, s) <= 0, "due": _refill_due(c, s) if keep_n and got else 0.0, "dud": not got and bool(c.get("spend_missing_at")),
                         "fed": any(x.get("ok") and (parse_time(x.get("time")) or day) > day for x in s[-60:])})
        claimed, fresh = [x for x in info if x["got"]], [x for x in info if not x["got"]]
        starter = None
        if claimed:
            m = max(claimed, key=lambda x: x["bal"])
            out["main"][gid] = m["n"]
            if m["bal"] >= IP_VIABLE_BAL:
                cnt["ok"] += 1
                if not any(x["fed"] for x in info):
                    out["hungry"].append(m["n"])
            elif any(x["spent"] for x in claimed):
                cnt["wait_refill"] += 1
            else:
                since = float((old.get("broke") or {}).get(gid) or t)
                out["broke"][gid] = since
                cnt["broke"] += 1
                starter = t - since >= IP_BROKE_S
        else:
            cnt["empty"] += 1
            starter = True
        if starter and fresh and not keep_n:
            keep = next((x for x in fresh if x["n"] in prev_start), None) or next((x for x in fresh if x["pending"]), None) or fresh[0]
            out["starter"].append(keep["n"])
            fresh = [x for x in fresh if x is not keep]
        if keep_n:
            def tier(x):
                if not x["got"]:
                    return 0 if x["dud"] else 1             # dud：官方说它领过、没花够，本地却没记录（早期的 1 FLOP），开不起单也领不了
                if x["bal"] >= IP_VIABLE_BAL or x["spent"]:
                    return 3
                since = out["weak"][x["n"]] = float(weak.get(x["n"]) or t)       # 亏空：正在推理时余额会暂时变少，满 3 小时才算
                return 3 if x["n"] in prev_keep and t - since < IP_BROKE_S else 0
            def rich(x):                # 2027-01-02：开得起长单的（12 FLOP 以上）先留；正在跑的做单时押金在外面，少于 7 满 3 小时才算没钱
                v = float(x["bal"]) + x["due"]
                if not x["got"] or x["n"] not in prev_keep:
                    return x["got"] and v >= 12
                if v >= 7:
                    return True
                since = out.setdefault("poor", {})[x["n"]] = float((old.get("poor") or {}).get(x["n"]) or t)
                return t - since < IP_BROKE_S
            order = sorted(info, key=lambda x: (tier(x), rich(x), x["n"] in prev_keep, not x["got"] and bool(x["pending"] or x["n"] in prev_start), float(x["bal"]) + x["due"]), reverse=True)
            out["keep"] += [x["n"] for x in order[:keep_n]]
            out["starter"] += [x["n"] for x in order[:keep_n] if not x["got"] and x["n"] not in out["starter"]]
            out["paused"] += [x["n"] for x in order[keep_n:] if x["n"] not in inbox]       # 刚领到、还没记上账的：先跑一趟记上，下次再停
            continue
        # 还有领水请求没出结果的先跑完再停；已经停下的不再因为旧请求恢复
        out["paused"] += [x["n"] for x in fresh if not x["pending"] or x["n"] in prev_paused]
    out["ips"] = sorted(([d.name for d in ds] for ds in groups.values()), key=lambda ns: _natural(ns[0]))   # 给监控网页的 IP 矩阵用
    out["count"] = {**cnt, "paused": len(out["paused"]), "starter": len(out["starter"]), "hungry": len(out["hungry"])}
    return out


def refresh_ip_plan(force=False):
    """到点了就重算分工（抢到锁的那个进程算，大约几秒）。"""
    if not ip_plan_config():
        return None
    path = BASE_DIR / "ip-plan.json"
    old = read_cache_json(path, {})
    try:
        age = time.time() - float((old or {}).get("at") or 0)
    except (TypeError, ValueError, AttributeError):
        age = 1e9
    if 0 <= age < IP_PLAN_S and not force:
        return None
    try:
        with open(BASE_DIR / ".ip-plan.lock", "a+") as f:
            if not _try_lock(f):
                return None
            new = build_ip_plan(old)
            if new:
                write_cache_json(path, new)
                _IPP.pop("plan", None)
            return new
    except (OSError, ProxyError):
        return None


def cmd_ip_plan(_):
    new = refresh_ip_plan(force=True)
    print(json.dumps((new or {}).get("count") or "没开（没有 ip-plan-config.json）或正在被别的进程计算", ensure_ascii=False))


CLI_UPDATER = Path(__file__).resolve().parent / "cli-upgrade" / "cli_autoupdate.py"
CLI_UPDATE_EVERY_S = int(os.environ.get("FLOP_CLI_UPDATE_EVERY_S", "1200"))   # 每 20 分钟看一次官方有没有新版；0 = 关


def kick_cli_update():
    """12-22：CLI 自动升级。每 20 分钟由碰巧在跑的那个钱包在后台拉起一次 cli_autoupdate.py（独立进程，不等它），不用另外装定时任务。
    等官方发新版的时候（链已经升级、现在的 CLI 不能用）改成每 10 分钟一次。"""
    if CLI_UPDATE_EVERY_S <= 0 or not CLI_UPDATER.exists():
        return
    tick = BASE_DIR / ".cli-update-tick"
    try:
        age = time.time() - tick.stat().st_mtime
    except OSError:
        age = 1e9
    if 0 <= age < min(600, CLI_UPDATE_EVERY_S):
        return
    if 0 <= age < CLI_UPDATE_EVERY_S:
        st = read_cache_json(BASE_DIR / "cli-update-status.json", {})
        if not isinstance(st, dict) or st.get("supported") is not False:
            return
    try:
        tick.touch()
        os.utime(tick)
        env = {k: v for k, v in os.environ.items() if not re.search(r"proxy|password|passphrase|keystore|secret|token|mnemonic", k, re.I)}
        env["FLOP_AGENT_DIR"] = str(BASE_DIR)
        kw = {"creationflags": 0x08000000 | 0x00000200} if IS_WIN else {"start_new_session": True}
        subprocess.Popen([sys.executable, str(CLI_UPDATER)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         cwd=str(CLI_UPDATER.parent), env=env, **kw)
    except OSError:
        pass


def kick_dash_push():
    """12-23：监控网页的数据由脚本自己定时推（以前每小时靠汇报时顺带推一次）。agent100/dash-push.json 写
    {"url": "http://…/api/push", "token_file": "push_token.txt", "name": "PC-A", "every_s": 600}；没有这个文件 = 不推。"""
    c = read_cache_json(BASE_DIR / "dash-push.json", {})
    if not isinstance(c, dict) or not c.get("url") or not c.get("token_file"):
        return
    here, tick = Path(__file__).resolve().parent, BASE_DIR / ".dash-push-tick"
    rep = here / "flop_hourly_report.py"
    try:
        age = time.time() - tick.stat().st_mtime
    except OSError:
        age = 1e9
    if not rep.exists() or 0 <= age < max(120, _int_or(c.get("every_s"), 600)):
        return
    try:
        tick.touch()
        os.utime(tick)
        env = {k: v for k, v in os.environ.items() if not re.search(r"proxy|password|passphrase|keystore|secret|token|mnemonic", k, re.I)}
        kw = {"creationflags": 0x08000000 | 0x00000200} if IS_WIN else {"start_new_session": True}
        subprocess.Popen([sys.executable, str(rep), str(BASE_DIR), "--name", str(c.get("name") or "PC-A"), "--nosnap", "--json", "--push", str(c["url"]),
                          "--token-file", str(here / str(c["token_file"]))], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, cwd=str(here), env=env, **kw)
    except OSError:
        pass


def kick_guard():
    """12-27：自检自修程序（flop_guard.py）没在跑就拉起来。guard-config.json 的 enabled 不是 true = 不用。"""
    c, prog = read_cache_json(BASE_DIR / "guard-config.json", {}), Path(__file__).resolve().parent / "flop_guard.py"
    if not isinstance(c, dict) or not c.get("enabled") or not prog.exists():
        return

    def age(n):
        try:
            return time.time() - (BASE_DIR / n).stat().st_mtime
        except OSError:
            return 1e9
    if 0 <= age(".guard-tick") < max(300, _int_or(c.get("every_s"), 600)) + 120 and mtime_or(prog) <= time.time() - age(".guard-tick") or 0 <= age(".guard-kick") < 120:
        return
    try:
        (BASE_DIR / ".guard-kick").touch()
        os.utime(BASE_DIR / ".guard-kick")
        env = {k: v for k, v in os.environ.items() if k == "FLOP_PROXY_MAX_SHARE" or not re.search(r"proxy|password|passphrase|keystore|secret|token|mnemonic", k, re.I)}
        kw = {"creationflags": 0x08000000 | 0x00000200} if IS_WIN else {"start_new_session": True}
        subprocess.Popen([sys.executable, str(prog), str(BASE_DIR)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         cwd=str(prog.parent), env=env, **kw)
    except OSError:
        pass


def mtime_or(p, d=0.0):
    try:
        return os.path.getmtime(p)
    except OSError:
        return d


def kick_light_claim():
    """12-23：轻量领水程序（flop_claimer.py）没在跑就拉起来。light-claim-config.json 的 enabled 不是 true = 不用。"""
    c = read_cache_json(BASE_DIR / "light-claim-config.json", {})
    prog, tick = Path(__file__).resolve().parent / "flop_claimer.py", BASE_DIR / ".light-claim-tick"
    if not isinstance(c, dict) or not c.get("enabled") or not prog.exists():
        return
    u, d = parse_time(c.get("until")), read_cache_json(BASE_DIR / "light-claim.json", {})
    try:
        age = time.time() - tick.stat().st_mtime
    except OSError:
        age = 1e9
    if (u and now() >= u) or 0 <= age < 120 or (isinstance(d, dict) and time.time() - float(d.get("at") or 0) < 120):
        return
    try:
        tick.touch()
        os.utime(tick)
        env = {k: v for k, v in os.environ.items() if not re.search(r"proxy|password|passphrase|keystore|secret|token|mnemonic", k, re.I)}
        env["FLOP_AGENT_DIR"] = str(BASE_DIR)
        kw = {"creationflags": 0x08000000 | 0x00000200} if IS_WIN else {"start_new_session": True}
        subprocess.Popen([sys.executable, str(prog)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         cwd=str(prog.parent), env=env, **kw)
    except OSError:
        pass


class _SafeOut:
    """包一层标准输出：写不出去（管道另一头没了）就当写成功，别抛异常。"""
    def __init__(self, s):
        self._s = s

    def write(self, x):
        try:
            return self._s.write(x)
        except (OSError, ValueError):
            return len(x)

    def flush(self):
        try:
            self._s.flush()
        except (OSError, ValueError):
            pass

    def __getattr__(self, k):
        return getattr(self._s, k)


def main():
    for stream in (sys.stdout, sys.stderr):  # Windows 计划任务 / 重定向时默认不是 UTF-8，中文和 emoji 会报错
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass  # pythonw 下没有控制台（stream 为 None），print 会自动忽略
    # 12-22：读我们输出的 loop_runner 被重启后，往它的管道里打印会报 BrokenPipe；不能因为打印失败就跳过后面的记账和 run.log
    sys.stdout, sys.stderr = (_SafeOut(sys.stdout) if sys.stdout else sys.stdout), (_SafeOut(sys.stderr) if sys.stderr else sys.stderr)
    resolve_flop_bin()
    ap = argparse.ArgumentParser(description="FLOP 测试网 Agent（主钱包 + 批量子钱包）")
    ap.add_argument("command", nargs="?", default="run",
                    choices=["init", "run", "status", "discover", "add-source", "gen-prompts",
                             "batch-init", "wallets", "reclaim", "run-all", "miners", "fleet", "proxy-check", "ip-plan"])
    ap.add_argument("name", nargs="?")
    ap.add_argument("url", nargs="?")
    ap.add_argument("--no-wait", action="store_true", help="run：旧参数，保留兼容，现在没有作用")
    ap.add_argument("--count", type=int, default=None,
                    help="gen-prompts：生成条数，默认 3000；batch-init：新建钱包个数（必填）")
    ap.add_argument("--force", action="store_true", help="gen-prompts：覆盖已有的 prompts.json")
    ap.add_argument("--wallet", help="作用在 wallets/ 下的某个子钱包上（如 w001）；不写就是主钱包")
    ap.add_argument("--balance", action="store_true", help="wallets：顺带查询每个钱包的余额（较慢）")
    ap.add_argument("--with-main", action="store_true", help="run-all：连主钱包一起跑（默认只跑 wallets/ 下的子钱包）")
    ap.add_argument("--dry-run", action="store_true", help="reclaim：只查看能回收哪些通道，不提交交易")
    ap.add_argument("--rotate-bad", action="store_true",
                    help="proxy-check：nst 钱包出口不通或和别的钱包撞 IP 时，换一个新会话（新 IP）再测")
    mg = ap.add_argument_group("miners：矿工目录与筛选（筛选参数只覆盖这一次命令；不写就用环境变量 FLOP_MINER_* / FLOP_KEEP_BALANCE）")
    mg.add_argument("--all", action="store_true", help="miners：连只在报价信箱出现、没有端点的矿工也列出（默认只列目录里的）")
    mg.add_argument("--json", action="store_true", help="miners：输出 JSON")
    mg.add_argument("--pass-only", action="store_true", help="miners：只列通过筛选的矿工")
    mg.add_argument("--sort", choices=["escrow", "price", "success", "settled", "name"], default="escrow", help="miners：排序（通过的排前面）")
    mg.add_argument("--limit", type=int, default=0, help="miners：最多显示多少行（0 = 全部）")
    mg.add_argument("--out", help="miners：快照文件，默认 <FLOP_AGENT_DIR>/miners-catalog.json")
    mg.add_argument("--no-probe", action="store_true", help="miners：不探活端点（快很多）")
    mg.add_argument("--for-balance", help="miners：假设钱包余额为这个数，只算付得起（押金 + 保留余额）的")
    mg.add_argument("--allow", help="白名单（逗号分隔，空字符串 = 不限）")
    mg.add_argument("--deny", help="黑名单（矿工名或地址）")
    mg.add_argument("--max-escrow", help="押金上限（FLOP）")
    mg.add_argument("--max-price", help="单价上限（FLOP / 1000 token）")
    mg.add_argument("--min-success", help="成功率下限（0~1 或百分数）")
    mg.add_argument("--min-settled", help="结算次数下限")
    mg.add_argument("--exclude-tunnels", choices=["0", "1"], help="排除临时隧道端点（1 是 0 否）")
    mg.add_argument("--require-fresh", choices=["0", "1"], help="只认新鲜报价（1 是 0 否）")
    mg.add_argument("--keep", help="推理后保留的 FLOP（FLOP_KEEP_BALANCE）")
    args = ap.parse_args()
    if args.wallet:
        if args.command in ("batch-init", "wallets", "run-all", "miners", "fleet", "ip-plan"):
            die(f"{args.command} 不需要 --wallet")
        if not WALLET_NAME_RE.match(args.wallet):
            die("--wallet 只能包含字母、数字、- 和 _（最长 40 个字符）")
        if args.wallet in MAIN_NAMES:
            die("main 是 proxies.txt 里主钱包用的名字，子钱包请换一个名字")
        d = wallets_root() / args.wallet
        if args.command != "init" and not (d / "wallet.json").exists():
            die(f"找不到子钱包 {args.wallet}（{d}）。用 wallets 查看已有钱包，或用 batch-init / init --wallet 新建")
        set_workdir(d)
    if args.command in ("run", "status", "reclaim") and not KEYSTORE.exists():
        die(f"还没有钱包（{KEYSTORE}），请先运行 init")
    if args.command == "run":
        kick_cli_update()
        kick_dash_push()
        kick_light_claim()
        kick_guard()
    if args.command in ("run", "status", "discover", "add-source", "reclaim"):
        use_wallet_proxy()  # 这些命令要联网：该钱包所有外网请求都走它在 proxies.txt 里的代理，没有就不运行
    {"init": cmd_init, "run": cmd_run, "status": cmd_status, "discover": cmd_discover,
     "add-source": cmd_add_source, "gen-prompts": cmd_gen_prompts,
     "batch-init": cmd_batch_init, "wallets": cmd_wallets, "reclaim": cmd_reclaim,
     "run-all": cmd_run_all, "miners": cmd_miners, "fleet": cmd_fleet,
     "proxy-check": cmd_proxy_check, "ip-plan": cmd_ip_plan}[args.command](args)


if __name__ == "__main__":
    main()
