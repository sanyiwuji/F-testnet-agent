#!/bin/bash
# 启动（或确认已在运行）flop 钱包持续运行器 —— macOS / Linux 版
# 运行器在后台跑，caffeinate 在它运行期间阻止 Mac 空闲睡眠（合盖/手动睡眠仍会暂停）
cd "$(dirname "$0")" || exit 1
D="$PWD"
export FLOP_AGENT_DIR="$D/agent100"
export PATH="$D/runtime/node/bin:$D/runtime/npm-global/bin:$PATH:/usr/bin:/bin:/usr/sbin:/sbin"
# 默认打开推理（不限次数）。暂停：FLOP_INFER_PER_DAY=0 ./start.sh
export FLOP_INFER_PER_DAY="${FLOP_INFER_PER_DAY-}"
# 白名单默认不设（不限），靠下面的筛选条件选矿工。只用某几个矿工：FLOP_MINER_ALLOW=名字1,名字2 ./start.sh
export FLOP_MINER_ALLOW="${FLOP_MINER_ALLOW-}"
# 选矿工的筛选条件（都可用同名环境变量覆盖；数字条件写 off = 关闭；`python3 flop_agent.py miners` 用同一套条件预览）
export FLOP_MINER_DENY="${FLOP_MINER_DENY-}"                          # 黑名单：矿工名或地址
export FLOP_MINER_MAX_ESCROW="${FLOP_MINER_MAX_ESCROW-}"              # 报价押金上限（FLOP），空 = 不另设（总上限 FLOP_MAX_ESCROW=20）
export FLOP_MINER_MAX_PRICE="${FLOP_MINER_MAX_PRICE-}"                # 推理单价上限（FLOP/千 token），空 = 不限
export FLOP_MINER_MIN_SUCCESS="${FLOP_MINER_MIN_SUCCESS-0.5}"         # 24h 成功率下限
export FLOP_MINER_MIN_SETTLED="${FLOP_MINER_MIN_SETTLED-5}"           # 结算次数下限
export FLOP_MINER_EXCLUDE_TUNNELS="${FLOP_MINER_EXCLUDE_TUNNELS-1}"   # 排除 trycloudflare / ngrok 等临时隧道
export FLOP_MINER_REQUIRE_FRESH_OFFER="${FLOP_MINER_REQUIRE_FRESH_OFFER-1}"
# 推理后保留的 FLOP（领水后的第一笔已结算花费除外，那一笔只留 0.2 手续费预留）
export FLOP_KEEP_BALANCE="${FLOP_KEEP_BALANCE-0.2}"
# 同时处理几个钱包。同时推理的名额 = LOOP_JOBS − 8，所以要大于 8。
# 每个正在跑的推理约占 350 MB 内存：20 约要 5.5 GB 空闲内存，40 约要 13 GB。
export LOOP_JOBS="${LOOP_JOBS:-20}" LOOP_INTERVAL_S="${LOOP_INTERVAL_S:-60}"
if [ -f loop_runner.pid ] && kill -0 "$(cat loop_runner.pid)" 2>/dev/null; then
  echo "已在运行：pid $(cat loop_runner.pid)"; exit 0
fi
PY=/usr/bin/python3; [ -x "$PY" ] || PY="$(command -v python3)"
nohup "$PY" -u loop_runner.py >> loop_runner.out 2>&1 < /dev/null &
PID=$!
echo $PID > loop_runner.pid
if [ -x /usr/bin/caffeinate ]; then   # 只有 macOS 有：运行期间不让电脑空闲睡眠
  nohup /usr/bin/caffeinate -i -w "$PID" > /dev/null 2>&1 < /dev/null &
fi
sleep 1; echo "已启动：pid ${PID}"
