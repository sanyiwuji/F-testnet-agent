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

应该看到一个版本号，0.13.0 或更新。环境变量只在当前终端有效，每次新开终端都要重新设。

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

应该看到三行 `50 → 110`。CLI 每次重装或升级后都要重新打一次。想还原，在命令后面加 `--restore`。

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
| 总日志 | `run-all-100.log` |
| 某个钱包的日志 | `agent100/wallets/w001/run.log` |

## 常见情况

| 看到什么 | 说明和做法 |
|---|---|
| 水龙头忙、`faucet_busy` | 正常，会自动重试 |
| 没有可用报价、矿工容量满、报价 nonce 被用掉 | 矿工忙，会自动换一个 |
| 第一轮失败·已快退 | 矿工没回应，这笔托管到期后自动退回 |
| 余额不够 | 手续费 100 倍时一次推理大约要 2.5 FLOP，等下次领水 |
| 手续费超过官方 CLI 的上限 | 补丁没打上，或升级 CLI 后没重打，回到第 3 步 |
| CLI 太旧、`Unsupported runtime` | 链升级了，重做第 2、3 步 |
| 没有代理清单、没有代理 | 回到第 4 步检查 `agent100/proxies.txt` |
| 推理总在 50 秒左右断开 | 代理会掐断空闲连接。新建 `agent100/mt-overrides.json`，内容 `{"h2_ping_s": 15}`，下一次推理生效；删掉文件就恢复 |

## 做完后告诉用户

CLI 版本、钱包数量、代理检查通过几个、w001 的运行结果、`LOOP_JOBS` 设了多少、runner 的进程号，以及还没解决的问题。
