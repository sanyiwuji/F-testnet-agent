# 给 agent 的部署说明

你要在用户的电脑上部署并运行这个 FLOP 测试网脚本。脚本会替每个钱包自动做四件事：领水、向矿工买推理、结算拿凭证、回收过期的托管。

按下面的顺序做。每一步做完先核对“应该看到”，对不上就停下来告诉用户，不要自己改脚本绕过去。

## 必须遵守

1. 不要打印、复制、上传或外发这些文件的内容：`wallet.json`、`.wallet-password`、`proxies.txt`、`nstproxy.txt`，以及任何私钥、助记词、代理账号密码。
2. 不要强行结束 `flop_agent.py run` 进程，也不要用“结束所有 python”的命令。推理做到一半被杀，FLOP 会锁在通道里，要等到期才能退。要停只停 `loop_runner`（见第 7 步）。
3. 每个钱包用自己固定的代理。没有代理的钱包脚本会跳过，这是故意的，不要改成走本机 IP。
4. 先用 1 个钱包跑通，再批量。
5. 不要删除或覆盖 `agent100/wallets`。钱包丢了就找不回来。
6. 不要把 `agent100` 文件夹提交到任何仓库。

## 第 0 步：先问用户

- 要建几个钱包？请用户自己确认官方规则允许这样做。
- 有没有 HTTP 代理？一个钱包一个，不支持 SOCKS。没有代理就跑不起来。
- 是否同意给官方 CLI 打手续费补丁（第 3 步说明了为什么）？
- 是否同意 CLI 自动升级（第 2 步说明了怎么做）？
- 小费上限写多少？现在行情中位 0.7–1.5。默认的 0.3 大部分时间开不出来，省 FLOP；写 1.5 开得出，但每单成本高。

## 第 1 步：检查环境

| 需要 | 版本 |
|---|---|
| Python | 3.8 以上，不需要装别的包 |
| Node.js | 22.x 要 22.21 以上；24.x 要 24.5 以上 |
| 空闲内存 | 每个同时进行的推理约 350 MB |

Node 太旧时脚本会拒绝运行，因为旧版 Node 不走代理。Node 可以用系统里装好的，也可以放进本目录：macOS / Linux 是 `runtime/node/bin/node`，Windows 是 `runtime\node\node.exe`。

下面所有命令都在仓库根目录执行。Windows 上把 `python3` 换成 `python`。

## 第 2 步：装官方 CLI，设好环境

macOS / Linux：

```bash
npm i -g --prefix ./runtime/npm-global @flop-labs/cli@latest
export FLOP_AGENT_DIR="$PWD/agent100"
export PATH="$PWD/runtime/node/bin:$PWD/runtime/npm-global/bin:$PATH"
flop --version
```

Windows PowerShell：

```powershell
npm i -g --prefix .\runtime\npm-global "@flop-labs/cli@latest"
$env:FLOP_AGENT_DIR = "$PWD\agent100"
$env:PATH = "$PWD\runtime\node;$PWD\runtime\npm-global;$env:PATH"
$env:PYTHONIOENCODING = "utf-8"
flop --version
```

应该看到一个版本号，0.15.1 或更新。环境变量只在当前终端有效，每次新开终端都要重新设。

**以后 CLI 会自动升级。** 脚本每 20 分钟查一次官方有没有新版，装到 `runtime/cli-versions/`，检查通过才切换，旧版留着，出问题自动换回。所以装好以后不要再手动 `npm i -g`。用户不同意自动升级，就在启动前设 `FLOP_CLI_UPDATE_EVERY_S=0`。

```bash
python3 cli-upgrade/cli_autoupdate.py --check      # 只看，不改
python3 cli-upgrade/cli_autoupdate.py              # 现在就查，需要就升级
python3 cli-upgrade/cli_autoupdate.py --rollback   # 换回上一个版本
```

## 第 3 步：手续费补丁

官方 CLI 在链上手续费超过 50 倍时会拒绝开通道。2026 年 12 月 22 日链上是 100 倍，不打补丁就完全推理不了。这个补丁把上限改成 110 倍，并自动备份原文件。代价是每次推理要多付手续费（100 倍时约 1.2 个测试网 FLOP）。用户同意后再执行：

```bash
# macOS / Linux
python3 patch-cli-fee-ceiling.py --cli-dir runtime/npm-global/lib/node_modules/@flop-labs/cli
```

```powershell
# Windows
python patch-cli-fee-ceiling.py --cli-dir runtime\npm-global\node_modules\@flop-labs\cli
```

应该看到三行 `50 → 110`。自动升级会给新版也打上；自己手动重装 CLI 的话要重新打一次。想还原，在命令后面加 `--restore`。

## 第 4 步：建钱包、配代理

```bash
python3 flop_agent.py batch-init --count 3
```

应该看到每个钱包一行 `✓ w001 地址`。已有的钱包不会被覆盖，一次最多建 200 个。

然后参照 `proxies.example.txt` 新建 `agent100/proxies.txt`，请用户填入代理：第 1 行给 w001，第 2 行给 w002，依此类推。没有代理的位置写 `-` 占位，不要删中间的行，否则后面的钱包会全部错位。

```bash
python3 flop_agent.py proxy-check
```

应该看到每个钱包各自的出口 IP，而且互不相同。

提醒用户现在就离线备份整个 `agent100/wallets` 文件夹。

## 第 5 步：跑 1 个钱包

```bash
python3 flop_agent.py run --wallet w001
python3 flop_agent.py status --wallet w001
```

- 水龙头经常满，看到“水龙头忙”或 `faucet_busy` 是正常的，隔几分钟再跑，不用改任何东西。
- 领到第一笔水之后才会开始推理。一次推理可能要十几分钟到一个小时，等它自己结束。
- 出现“推理成功”就算跑通了。

## 第 6 步：批量运行

先定 `LOOP_JOBS`，也就是同时处理几个钱包。同时推理的数量等于它减 8，所以必须大于 8。

| 空闲内存 | LOOP_JOBS |
|---|---|
| 4 GB | 12 |
| 6–8 GB | 20 |
| 14 GB 以上 | 40 |

```bash
# macOS / Linux
LOOP_JOBS=20 ./start.sh
```

```powershell
# Windows
$env:LOOP_JOBS = "20"
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

应该看到进程号。`run-all-100.log` 里会有一行“loop_runner 启动”，之后不断有各个钱包的记录。

## 第 7 步：停止

```bash
kill $(cat loop_runner.pid)                              # macOS / Linux
```

```powershell
Stop-Process -Id (Get-Content .\loop_runner.pid)         # Windows
Remove-Item .\loop_runner.pid                            # 打开了自检的必须删，否则 20 分钟后会被它重新拉起来
```

这样只停调度，正在跑的推理会自己收尾，最长约一个多小时。

## 日常查看

| 想看什么 | 命令或文件 |
|---|---|
| 整体情况（只读，可以每小时跑一次） | `python3 flop_hourly_report.py agent100 --name 我的电脑` |
| 图表版监控网页（可选，用户要才装） | 看 `dashboard/README.md`。网页没有登录，不要暴露到公网 |
| 所有钱包的地址、代理和余额 | `python3 flop_agent.py wallets --balance` |
| 某个钱包 | `python3 flop_agent.py status --wallet w001` |
| 某个钱包可以回收的托管 | `python3 flop_agent.py reclaim --dry-run --wallet w001`（平时会自动回收） |
| 轻量领水程序（打开后才有） | `python3 flop_claimer.py --stats`，日志是 `agent100/light-claim.log` |
| 自检结果（打开后才有） | `python3 flop_guard.py agent100 --dry` 现在查一次，只看不修；修过什么看 `agent100/guard-log.jsonl` |
| 总日志 | `run-all-100.log` |
| 某个钱包的日志 | `agent100/wallets/w001/run.log` |

## 可选功能（用户要才开，先跑稳再说）

小费自动跟价、“每次最多 45 轮”和保命默认就开着，不用设。其余可选功能默认全关，要开就在 `agent100` 里放配置文件，`config-examples/` 有现成的例子。改完不用重启，下一次推理就生效；删掉文件就恢复原样。

**`agent100/mt-overrides.json`：推理的设置**（只留要用的几行）

| 键 | 作用 |
|---|---|
| `h2_share`、`h2_ping_s` | 连接保活。代理会掐断空闲连接时打开，`1.0` 和 `15` 是全部推理每 15 秒保活一次 |
| `tip_auto`、`tip`、`tip_share`、`tip_max`、`tip_min` | 开通道的小费。默认自动跟价：按最近区块的行情付；读不到行情时先付 `tip`（默认 0.2）；任何时候不超过 `tip_max`（默认 0.3，最高可以写 1.5）。行情高过 `tip_max` 就先不开，没花钱。2027-01-02 的行情中位是 0.7–1.5：写 0.3 大部分时间开不出来，写 1.5 开得出但每 100 FLOP 只换约 1 个凭证。完全不付就写 `"tip": 0`。说明见 [docs/tips.md](docs/tips.md) |
| `bare_share`、`bare_window`、`bare_window_good`、`bare_escrow`、`bare_min`、`bare_wallets` | 长单（试用，默认关）：不用报价，直接在有空位的矿工那里开几个小时。`bare_share` 是多少比例的推理试它。**多半不划算，不建议直接全开**，先看 [docs/long.md](docs/long.md) |
| `offer_wait_s` | 报价刚被抢走时，原地等矿工补挂多少秒。默认 45，`0` 是不等 |
| `side_min` | 余额到这个数、旧通道不超过 2 条的钱包，不等旧押金退回，先开下一单。不写是关，可以写 `20` |
| `due_min` | 已经花够续领的钱包接着开押金 3 以上的单，多花多领。不写是关，可以写 `4.5` |
| `node_slim` | 省内存：`1.0` 是全部推理都用，每个从约 300 MB 降到 240 MB。不写是关 |
| `fast_share`、`fast_until`、`fast_escrow` | 优先找高速矿工开大单，`1.0` 是全部、`0.5` 是随机一半。单次押金最多放宽到 `fast_escrow`，不超过余额的三分之一。余额够的话建议写 `1.0`：实测每个名额每小时的凭证是小单的 3 倍。到 `fast_until` 自动停，日期自己改 |
| `grow_wallets`、`grow_escrow`、`grow_min`、`grow_big_min`、`grow_until` | 小钱包养大：让余额 10–15 的钱包也能开大单。默认关，还在观察。养号的完整做法和每一项的意思见 [docs/growing.md](docs/growing.md) |
| `long_share`、`long_until` | 让一部分推理优先走长通道：单条时间更长，占名额更久。24 小时对比下来，每个名额每小时的凭证比短通道少，不建议开 |
| `house_h`、`house_min`、`house_rate` | 差矿工先停用（默认开）：最近 `house_h` 小时（默认 6）里，同一家坏了 `house_min` 次以上（默认 2）、占比到 `house_rate`（默认 0.5），先不选它，过后自动恢复。`"house_h": 0` 是关。打开自检后改用自检的名单 |
| `flop_weight` | 挑矿工时多看重“每 FLOP 换多少凭证”。默认 1，`0` 是不看，FLOP 不够花时可以写 `2` |
| `save_life` | 保命（默认开）：余额快用光、还没花够续领的钱包，只挑近 24 小时靠谱的矿工，一轮只试一家，没做成就歇一阵。写 `false` 是关 |
| `open_fail_fast` | 通道开好后矿工没接上，重试约 70 秒就退出，押金到期自动退（默认开）。写 `false` 是恢复成一直等 |
| `first_chars` | 第一轮发多长的文本（字符）。网络慢的电脑调小一点，第一轮更不容易超时 |
| `max_turns` | 一次推理最多做几轮，默认 45。矿工每轮都要登记一笔上链，轮数太多来不及登记完，整条通道就白做。不建议调高 |
| `settle_share` | 让一部分推理在结算前先等矿工把每一轮的记录登记上链，矿工没结算就反复请它结算。**不建议开**：有些好矿工等到结算时才一次登记完，脚本会误以为它跟不上，中途停下来等，凭证反而少很多 |

**`agent100/light-claim-config.json`：轻量领水程序（建议打开）**

内容写 `{"enabled": true, "max": 2000}`。打开后，领水交给一个单独的小程序 `flop_claimer.py`：一个进程管全部钱包，每个钱包只签一次名，队伍开门时按水龙头要求的间隔原样重发，比每次都启动官方 CLI 省得多。它由 `flop_agent.py` 自动拉起，不用另外启动；把 `enabled` 改成 `false`，半分钟内停下，领水交回主脚本。每个钱包仍然只走自己的固定代理。

几台电脑共用一条宽带时，几百个钱包一起敲门会把线路占满，推理也跟着变慢。加一项 `"live_auto": [40, 200]`，它会自己量新建连接要多久：线路顺就慢慢加，变慢马上减，同时敲门的数量保持在这两个数之间。觉得快慢的两条线是 `line_good`（默认 1.8 秒）和 `line_slow`（默认 2.5 秒），离代理远的要自己调高。只想固定一个数，就写 `"live": 100`。都不写就是不限。

每个钱包 24 小时最多领多少，它直接读官方接口，记在 `agent100/claim-rules.json`，官方改了会自己跟着变。

它还会处理“续领窗口”：官方有时查“上次领水”只往回看 21,600 个区块（约 10 小时），更早的续领都回“索引器不可用”。2026-12-23 下午有过约 9 小时，当晚放开了，官方没有公告，随时可能再来。

- 还在窗口里、花够了的钱包最先领，越快过线越靠前；还没花够的，推理名额也优先给它们，先做一笔小单。
- 过线的钱包只留 8 个轮流试。有两个能排进队伍，就当官方恢复了，自动全部放开；以后又连续不行，再自动收回来。

**`agent100/guard-config.json`：自检自修（建议打开）**

照抄 `config-examples/guard-config.json`。打开后，`flop_guard.py` 每 10 分钟按标准查一次，发现问题自己修：配置写坏了换回来，新脚本出错换回上一版，调度意外退出就重启，差矿工先停用，小费跟不上就抬一点。修不了的记下来等人查。它不碰钱包和代理，不转 FLOP，不结束进程。标准线怎么定、每一项怎么修，见 [docs/self-check.md](docs/self-check.md)。

**`agent100/ip-plan-config.json`：几个钱包共用一个代理 IP 时的分工**

每个 IP 固定一个余额最多的钱包当主力，主力正常时，同 IP 上还没领到过水的钱包先停下，不再抢这个 IP 的领水机会。不会换 IP，也不会转钱。`hungry` 让 24 小时没出过凭证的 IP 优先排队；`small_stop` 让余额低于这个数的钱包花够续领就停，`0` 是关；想养号就写 15，见 [docs/growing.md](docs/growing.md)。监控网页的“每个 IP”那一页也要靠它。

钱包很多、大部分都不出凭证时，可以再加 `"keep": 2`：每个 IP 只留 2 个地址在跑，其余停着当备用。能用的、余额多的先留；留着的满 3 小时还开不了单，而备用的能用，就自动顶上。不写就是不限。停着的地址不会自动退押金，打开前先看看它们有没有锁着的钱。

**`agent100/roles-config.json`：按余额分工**

照抄 `config-examples/roles-config.json`。不开时，所有钱包排一条队，有钱没钱都一样要等。打开后，每 30 秒看一次配置，不用重启：

| 余额 | 做什么 |
|---|---|
| 到 `big`（默认 20） | 拿凭证：最先轮到推理 |
| 1.8 到 `big` | 养号：有空名额就做；有钱的在排队时，最多占 `grow_share`（默认两成）的名额 |
| 不到 1.8，或没领过水 | 等领水：隔 `idle_s` 秒（默认 1 小时）看一眼，不占名额 |

刚领到水的、还差续领那一笔的，排在所有人前面。钱包多、经常等名额时才需要开；我们自己打开以后，产出还没看到明显提升。最好和轻量领水程序一起开。

文件必须是合法的 JSON，写错了等于没写。可以先看 README 里的实测情况，再让用户决定。

## 常见情况

| 看到什么 | 说明和做法 |
|---|---|
| 水龙头忙、`faucet_busy` | 正常，会自动重试 |
| 续领一直回“索引器不可用”、`indexer_unavailable` | 上次领水离现在超过约 10 小时，官方暂时查不到。只能等官方恢复；余额照样能推理。见“可选功能”里的轻量领水程序 |
| 领水日志 `light-claim.log` 里很多 `dead`、`renonce` | 正常。排队失效了，正在换新编号重新排。排进队的只有一两成能到账，这是官方那边的成功率 |
| 没有可用报价、矿工容量满、报价 nonce 被用掉 | 矿工忙，会自动换一个 |
| 第一轮失败·已快退 | 矿工没回应，这笔托管到期后自动退回 |
| “保命：……这会儿没有够靠谱的矿工，先等等” | 正常。这个钱包的钱只够再试几次，脚本在等靠谱的矿工，等得越久要求越低 |
| “没开通道：提交前查到……” | 正常。矿工满了或报价被别人用掉了，没提交、没花钱，会自动换一个 |
| 余额不够 | 手续费 100 倍时一次普通推理大约要 2.5 FLOP，等下次领水 |
| “空位被别人抢先 …… 次（白付了手续费）” | 正常，长单的位子大家都在抢。次数一直很多、几乎抢不到时，见 [docs/long.md](docs/long.md) |
| “记下 …… 的规矩” | 正常。矿工拒绝时说了它的条件，下次照着开；说不接的先停用 |
| 手续费超过官方 CLI 的上限 | 补丁没打上，回到第 3 步 |
| 很多推理停在“结果未知”（`offer open outcome unknown`）、通道没开成 | 多半是交易排不进区块。先看汇报里“小费”那一行的进块率和别人付的中位数；再看 `agent100/mt-overrides.json` 里是不是写了 `"tip_auto": false`、`"tip": 0`，或者 `tip_max` 太低。改之前先问用户，见 [docs/tips.md](docs/tips.md) |
| “现在开通道要付……以上的小费，超过上限” | 行情高过了 `tip_max`，脚本先不开通道，没花钱。要不要提高上限由用户决定 |
| CLI 太旧、`Unsupported runtime` | 链升级了。运行 `python3 cli-upgrade/cli_autoupdate.py --check` 看官方有没有出支持的版本：有就去掉 `--check` 再跑一次，没有就等，脚本每 10 分钟会自己再查 |
| 没有代理清单、没有代理 | 回到第 4 步检查 `agent100/proxies.txt` |
| 推理总在 50 秒左右断开 | 代理会掐断空闲连接。在 `agent100/mt-overrides.json` 里写 `{"h2_share": 1.0, "h2_ping_s": 15}`，下一次推理生效；删掉就恢复 |
| 汇报里自检写着“还要查” | 它自己修不了的。看 `agent100/guard-state.json` 里的 `need`，再查对应的日志。见 [docs/self-check.md](docs/self-check.md) |
| 停掉的调度程序自己又跑起来了 | 自检把它当成意外退出，重新拉起了。按第 7 步停 |
| 显示“停领” | 开了 IP 分工，这个钱包在给同 IP 的主力让位，正常 |

## 做完后告诉用户

CLI 版本、钱包数量、代理检查通过几个、w001 的运行结果、`LOOP_JOBS` 设了多少、runner 的进程号，以及还没解决的问题。
