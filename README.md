# FLOP 测试网自动脚本

在自己的电脑上批量运行 FLOP 测试网钱包：自动领水、向矿工买推理、结算拿凭证、回收过期的托管。支持 macOS、Windows 和 Linux。

这是个人写的非官方脚本，只用于 FLOP 测试网。

## 最简单的用法：交给 agent

把下面这段发给能操作你电脑的 agent（Claude Code、Codex、Cursor 等）：

```
请阅读这个仓库的 AGENTS.md，然后按里面的步骤在我的电脑上部署并运行：
https://github.com/sanyiwuji/flop-testnet-agent

要求：
- 先把仓库下载到一个固定的文件夹。
- 开始之前，先问我第 0 步里的几个问题。
- 先用 1 个钱包跑通，再批量运行。
- 不要打印或外发任何钱包文件、密码、私钥和代理账号。
- 每一步做完告诉我结果，出错就停下来问我。
```

## 开始前要准备

- **HTTP 代理**：一个钱包一个，不支持 SOCKS。没有代理的钱包不会运行。
- **Python 3.8 以上**，不需要装别的包。
- **Node.js**：22.21 以上（22.x），或 24.5 以上。
- **内存**：每个同时进行的推理约占 350 MB。

## 自己动手（macOS / Linux）

```bash
git clone https://github.com/sanyiwuji/flop-testnet-agent.git
cd flop-testnet-agent

# 1. 装官方 CLI，设好环境
npm i -g --prefix ./runtime/npm-global @flop-labs/cli@latest
export FLOP_AGENT_DIR="$PWD/agent100"
export PATH="$PWD/runtime/npm-global/bin:$PATH"

# 2. 手续费补丁（见下面的说明）
python3 patch-cli-fee-ceiling.py --cli-dir runtime/npm-global/lib/node_modules/@flop-labs/cli

# 3. 建 3 个钱包
python3 flop_agent.py batch-init --count 3

# 4. 照着 proxies.example.txt 写好 agent100/proxies.txt，再检查
python3 flop_agent.py proxy-check

# 5. 先跑一个钱包
python3 flop_agent.py run --wallet w001

# 6. 没问题了再批量运行
LOOP_JOBS=20 ./start.sh
```

停止：`kill $(cat loop_runner.pid)`。Windows 的命令、每一步应该看到什么、出错怎么办，都在 [AGENTS.md](AGENTS.md)。

## 使用前请知道

- **备份钱包**：钱包和密码都在 `agent100/wallets`，只存在你自己的电脑上，丢了找不回来。不要把 `agent100` 发给别人或传到网上。
- **手续费补丁**：官方 CLI 在链上手续费超过 50 倍时会拒绝推理，补丁把上限改成 110 倍，会自动备份原文件，也能还原。手续费低于 50 倍时不需要打。
- **会花掉测试网 FLOP**：默认领到水就推理。只想领水，启动前设 `FLOP_INFER_PER_DAY=0`。
- **会访问第三方网站**：除了 FLOP 官方的服务，还会读几个社区维护的矿工列表、报价镜像和备用 RPC，地址都写在 `flop_agent.py` 开头附近。
- **多钱包规则**：能不能用多个钱包参加，请以 FLOP 官方规则为准，后果自负。
- 测试网经常升级，脚本可能突然不能用。

## 文件说明

| 文件 | 作用 |
|---|---|
| `AGENTS.md` | 给 agent 看的完整部署说明，人也能看 |
| `flop_agent.py` | 主脚本。开头有全部命令和可调设置 |
| `flop_multiturn.mjs` | 让一条通道连续推理多轮，多拿凭证 |
| `loop_runner.py` | 轮流运行所有钱包 |
| `flop_hourly_report.py` | 汇报运行情况，只读 |
| `dashboard/` | 监控网页模板和数据服务，字段和算法见 [dashboard/README.md](dashboard/README.md) |
| `patch-cli-fee-ceiling.py` | 手续费补丁 |
| `start.sh` / `start.ps1` | 启动（macOS、Linux / Windows） |
| `_launch_detached.py`、`keep_awake.py` | Windows 启动时用 |
| `proxies.example.txt` | 代理清单的写法示例 |
