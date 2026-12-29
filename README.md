# FLOP 测试网自动脚本

在自己的电脑上批量运行 FLOP 测试网钱包：自动领水、向矿工买推理、结算拿凭证、回收过期的托管。支持 macOS、Windows 和 Linux。

这是个人写的非官方脚本，只用于 FLOP 测试网。

想知道脚本有哪些功能、为什么这样做，看 [docs/features.md](docs/features.md)。

## 最近更新

- **2026-12-29**：修复领水卡住：排队失效后 1 分钟左右就换新编号重排；开通道被官方节点拒收时，换入口再交一次；修掉自检的一个误报。
- **2026-12-28**：新增自检自修，每 10 分钟查一次，发现问题自己修，说明见 [docs/self-check.md](docs/self-check.md)；开通道的有效期改成 16 个区块；修复连接保活和“最多 45 轮”的两个错误。
- **2026-12-26**：新增养号逻辑（小钱包先攒、长大后开大单），说明见 [docs/growing.md](docs/growing.md)。
- **2026-12-25**：小费自动跟价、每次最多 45 轮改成默认开；修复领水程序同 IP 互相顶。
- **2026-12-24**：链上拥堵时小费自动跟价，开通道自查。

每次更新的完整内容按日期记在 [CHANGELOG.md](CHANGELOG.md)。

## 最简单的用法：交给 agent

把下面这段发给能操作你电脑的 agent（Claude Code、Codex、Cursor 等）：

```
请阅读这个仓库的 AGENTS.md，然后按里面的步骤在我的电脑上部署并运行：
https://github.com/sanyiwuji/F-testnet-agent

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
git clone https://github.com/sanyiwuji/F-testnet-agent.git
cd F-testnet-agent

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

停止：`kill $(cat loop_runner.pid)`（Windows 看 AGENTS.md 第 7 步）。运行后可以用配置文件打开更多功能，见下面的“可选功能”。Windows 的命令、每一步应该看到什么、出错怎么办，都在 [AGENTS.md](AGENTS.md)。

## 使用前请知道

- **备份钱包**：钱包和密码都在 `agent100/wallets`，只存在你自己的电脑上，丢了找不回来。不要把 `agent100` 发给别人或传到网上。
- **手续费补丁**：官方 CLI 在链上手续费超过 50 倍时会拒绝推理，补丁把上限改成 110 倍，会自动备份原文件，也能还原。手续费低于 50 倍时不需要打。
- **CLI 会自动升级**：脚本每 20 分钟看一次官方有没有新版。新版支持当前的链、检查全部通过才会换，不对就自动换回旧版。只从 npm 装官方的包。你打过手续费补丁，新版也会打上；没打过就不打。不想要就在启动前设 `FLOP_CLI_UPDATE_EVERY_S=0`。
- **会花掉测试网 FLOP**：默认领到水就推理。只想领水，启动前设 `FLOP_INFER_PER_DAY=0`。
- **会访问第三方网站**：除了 FLOP 官方的服务，还会读几个社区维护的矿工列表、报价镜像和备用 RPC，地址都写在 `flop_agent.py` 开头附近。
- **多钱包规则**：能不能用多个钱包参加，请以 FLOP 官方规则为准，后果自负。
- 测试网经常升级，脚本可能突然不能用。

## 可选功能

小费自动跟价和“每次最多 45 轮”默认就开着，不用设。其余可选功能默认全关，要开就在 `agent100` 里放配置文件，`config-examples/` 有现成的例子。改完不用重启，下一次推理就生效；删掉文件就恢复原样。

**`agent100/mt-overrides.json`：推理的设置**（只留要用的几行）

| 键 | 作用 |
|---|---|
| `h2_share`、`h2_ping_s` | 连接保活。代理会掐断空闲连接时打开，`1.0` 和 `15` 是全部推理每 15 秒保活一次 |
| `tip_auto`、`tip`、`tip_share`、`tip_max`、`tip_min` | 开通道的小费。默认自动跟价：按最近区块的行情付，最多付到链上的封顶线（约 0.06）；读不到行情时先付 `tip`；任何时候不超过 `tip_max`（默认 0.2）。不想自动跟价就写 `"tip_auto": false`，完全不付就写 `"tip": 0`。原理和每一项的意思见 [docs/tips.md](docs/tips.md) |
| `fast_share`、`fast_until`、`fast_escrow` | 优先找高速矿工开大单，`1.0` 是全部、`0.5` 是随机一半。单次押金最多放宽到 `fast_escrow`，不超过余额的三分之一。余额够的话建议写 `1.0`：实测每个名额每小时的凭证是小单的 3 倍。到 `fast_until` 自动停，日期自己改 |
| `grow_wallets`、`grow_escrow`、`grow_min`、`grow_big_min`、`grow_until` | 小钱包养大：让余额 10–15 的钱包也能开大单。默认关，还在观察。养号的完整做法和每一项的意思见 [docs/growing.md](docs/growing.md) |
| `long_share`、`long_until` | 让一部分推理优先走长通道：单条时间更长，占名额更久。24 小时对比下来，每个名额每小时的凭证比短通道少，不建议开 |
| `house_h`、`house_min`、`house_rate` | 差矿工先停用（默认开）：最近 `house_h` 小时（默认 6）里，同一家坏了 `house_min` 次以上（默认 2）、占比到 `house_rate`（默认 0.5），先不选它，过后自动恢复。`"house_h": 0` 是关。打开自检后改用自检的名单 |
| `flop_weight` | 挑矿工时多看重“每 FLOP 换多少凭证”。默认 1，`0` 是不看，FLOP 不够花时可以写 `2` |
| `open_fail_fast` | 通道开好后矿工没接上，重试约 70 秒就退出，押金到期自动退（默认开）。写 `false` 是恢复成一直等 |
| `first_chars` | 第一轮发多长的文本（字符）。网络慢的电脑调小一点，第一轮更不容易超时 |
| `max_turns` | 一次推理最多做几轮，默认 45。矿工每轮都要登记一笔上链，轮数太多来不及登记完，整条通道就白做。不建议调高 |
| `settle_share` | 让一部分推理在结算前先等矿工把每一轮的记录登记上链，矿工没结算就反复请它结算。**不建议开**：有些好矿工等到结算时才一次登记完，脚本会误以为它跟不上，中途停下来等，凭证反而少很多 |

**`agent100/light-claim-config.json`：轻量领水程序（建议打开）**

内容写 `{"enabled": true, "max": 2000}`。打开后，领水交给一个单独的小程序 `flop_claimer.py`：一个进程管全部钱包，每个钱包只签一次名，队伍开门时按水龙头要求的间隔原样重发，比每次都启动官方 CLI 省得多。它由 `flop_agent.py` 自动拉起，不用另外启动；把 `enabled` 改成 `false`，半分钟内停下，领水交回主脚本。每个钱包仍然只走自己的固定代理。

它还会处理“续领窗口”：官方有时查“上次领水”只往回看 21,600 个区块（约 10 小时），更早的续领都回“索引器不可用”。2026-12-23 下午有过约 9 小时，当晚放开了，官方没有公告，随时可能再来。

- 还在窗口里、花够了的钱包最先领，越快过线越靠前；还没花够的，推理名额也优先给它们，先做一笔小单。
- 过线的钱包只留 8 个轮流试。有两个能排进队伍，就当官方恢复了，自动全部放开；以后又连续不行，再自动收回来。

**`agent100/guard-config.json`：自检自修（建议打开）**

照抄 `config-examples/guard-config.json`。打开后，`flop_guard.py` 每 10 分钟按标准查一次，发现问题自己修：配置写坏了换回来，新脚本出错换回上一版，调度意外退出就重启，差矿工先停用，小费跟不上就抬一点。修不了的记下来等人查。它不碰钱包和代理，不转 FLOP，不结束进程。标准线怎么定、每一项怎么修，见 [docs/self-check.md](docs/self-check.md)。

**`agent100/ip-plan-config.json`：几个钱包共用一个代理 IP 时的分工**

每个 IP 固定一个余额最多的钱包当主力，主力正常时，同 IP 上还没领到过水的钱包先停下，不再抢这个 IP 的领水机会。不会换 IP，也不会转钱。`hungry` 让 24 小时没出过凭证的 IP 优先排队；`small_stop` 让余额低于这个数的钱包花够续领就停，`0` 是关；想养号就写 15，见 [docs/growing.md](docs/growing.md)。监控网页的“每个 IP”那一页也要靠它。

目前的实测都是小样本，仅供参考：
- 高速矿工：同一批钱包随机一半开大单、一半开小单，48 小时里每个推理名额每小时的凭证是 0.33 对 0.11。2026-12-25 一台电脑全部改成开大单，每小时的凭证从 14.7 升到约 23。余额少的钱包用不上，要先养，见 [docs/growing.md](docs/growing.md)。
- 轻量领水程序：加上续领窗口的处理以后，领水流量降到原来的四分之一左右；头十几分钟里，窗口里的钱包被放行 20 次，领到 19 次。
- 小费：2026-12-24 早上区块全满，固定付 0.03 的几乎全部开不了通道；换成自动跟价后，两台电脑中位 11–16 秒进区块。详见 [docs/tips.md](docs/tips.md)。
- 每次最多 45 轮：2026-12-25 一台电脑只改了这一项，头 4 小时里，做完却没结算成的凭证从 20% 降到 6%，每个推理名额每小时的凭证从 0.45 升到 0.57。

## 文件说明

| 文件 | 作用 |
|---|---|
| `AGENTS.md` | 给 agent 看的完整部署说明，人也能看 |
| `flop_agent.py` | 主脚本。开头有全部命令和可调设置 |
| `flop_multiturn.mjs` | 让一条通道连续推理多轮，多拿凭证 |
| `flop_claimer.py`、`claim_sign.mjs` | 轻量领水程序和它用的签名工具（可选） |
| `loop_runner.py` | 轮流运行所有钱包 |
| `flop_guard.py` | 自检自修（可选），由主脚本自动拉起 |
| `flop_hourly_report.py` | 汇报运行情况，只读 |
| `dashboard/` | 监控网页模板和数据服务，字段和算法见 [dashboard/README.md](dashboard/README.md) |
| `patch-cli-fee-ceiling.py` | 手续费补丁 |
| `cli-upgrade/` | CLI 自动升级 |
| `config-examples/` | 可选功能的配置示例 |
| `docs/features.md` | 全部功能，以及每个功能为什么这样做 |
| `docs/tips.md` | 小费说明：付多少、为什么、怎么设 |
| `docs/self-check.md` | 自检自修说明：标准是什么、会自己修什么、怎么开关 |
| `docs/growing.md` | 养号说明：小钱包怎么养大、怎么打开、实测结果 |
| `CHANGELOG.md` | 更新记录，按日期写，最新的在最上面 |
| `start.sh` / `start.ps1` | 启动（macOS、Linux / Windows） |
| `_launch_detached.py`、`keep_awake.py` | Windows 启动时用 |
| `proxies.example.txt` | 代理清单的写法示例 |
