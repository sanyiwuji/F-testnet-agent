# Windows launcher corresponding to macOS start.sh.
# Runner runs in the background; keep_awake.py prevents idle sleep while it is alive.
# Stop: Stop-Process -Id (Get-Content .\loop_runner.pid)
# Do NOT use taskkill /F /IM python.exe, and do NOT kill flop_agent.py run
# (killing a mid-inference run can leave funds stuck in escrow).
$ErrorActionPreference = "Stop"
$D = $PSScriptRoot
Set-Location -LiteralPath $D

$nodeDir = Join-Path $D "runtime\node"
$npmGlobal = Join-Path $D "runtime\npm-global"
$env:PATH = "$nodeDir;$npmGlobal;" + $env:PATH
$env:FLOP_AGENT_DIR = Join-Path $D "agent100"

# Inference on by default (unlimited). To pause inference: $env:FLOP_INFER_PER_DAY = "0"
if ($null -eq $env:FLOP_INFER_PER_DAY) { $env:FLOP_INFER_PER_DAY = "" }
# Default miner allow-list. To allow all: $env:FLOP_MINER_ALLOW = ""
if ($null -eq $env:FLOP_MINER_ALLOW) { $env:FLOP_MINER_ALLOW = "" }
if ($null -eq $env:FLOP_MINER_DENY) { $env:FLOP_MINER_DENY = "" }
if ($null -eq $env:FLOP_MINER_MAX_ESCROW) { $env:FLOP_MINER_MAX_ESCROW = "" }
if ($null -eq $env:FLOP_MINER_MAX_PRICE) { $env:FLOP_MINER_MAX_PRICE = "" }
if ($null -eq $env:FLOP_MINER_MIN_SUCCESS) { $env:FLOP_MINER_MIN_SUCCESS = "0.45" }
if ($null -eq $env:FLOP_MINER_MIN_SETTLED) { $env:FLOP_MINER_MIN_SETTLED = "5" }
if ($null -eq $env:FLOP_MINER_EXCLUDE_TUNNELS) { $env:FLOP_MINER_EXCLUDE_TUNNELS = "1" }
if ($null -eq $env:FLOP_MINER_REQUIRE_FRESH_OFFER) { $env:FLOP_MINER_REQUIRE_FRESH_OFFER = "1" }
if ($null -eq $env:FLOP_KEEP_BALANCE) { $env:FLOP_KEEP_BALANCE = "0.2" }
# Number of wallets processed at the same time. Inference slots = LOOP_JOBS - 8, so keep it above 8.
# Each running inference needs about 350 MB RAM: 20 -> ~5.5 GB free RAM, 40 -> ~13 GB.
if (-not $env:LOOP_JOBS) { $env:LOOP_JOBS = "20" }
if (-not $env:LOOP_INTERVAL_S) { $env:LOOP_INTERVAL_S = "60" }

$cmd = Get-Command python -ErrorAction SilentlyContinue
if ($cmd) { $py = $cmd.Source } else { throw "python not found" }

function Test-RunnerPid([string]$pidFile) {
    if (-not (Test-Path -LiteralPath $pidFile)) { return $null }
    $raw = (Get-Content -LiteralPath $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if (-not $raw) { return $null }
    $n = 0
    if (-not [int]::TryParse($raw.Trim(), [ref]$n)) { return $null }
    if (Get-Process -Id $n -ErrorAction SilentlyContinue) { return $n }
    return $null
}

$already = Test-RunnerPid (Join-Path $D "loop_runner.pid")
if ($already) {
    Write-Host "already running: pid $already"
    exit 0
}

$launch = Join-Path $D "_launch_detached.py"
$runnerOut = Join-Path $D "loop_runner.out"
$runnerPid = & $py $launch (Join-Path $D "loop_runner.py") $runnerOut
if (-not $runnerPid) { throw "failed to start loop_runner.py" }
Set-Content -LiteralPath (Join-Path $D "loop_runner.pid") -Value "$runnerPid" -Encoding ascii

$awakeOut = Join-Path $D "keep_awake.out"
$awakePid = & $py $launch (Join-Path $D "keep_awake.py") $awakeOut "$runnerPid"
if ($awakePid) {
    Set-Content -LiteralPath (Join-Path $D "keep_awake.pid") -Value "$awakePid" -Encoding ascii
}

Start-Sleep -Seconds 1
Write-Host "started: pid $runnerPid (keep_awake pid $awakePid)"
