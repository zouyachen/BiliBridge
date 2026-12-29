# BiliBridge PC 一键体检与初始化脚本（Windows PowerShell）
# 用法：在 D:\Tools\BiliBridge 目录执行：powershell -ExecutionPolicy Bypass -File .\pc\bootstrap_pc.ps1
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $ScriptDir
Set-Location $RootDir

Write-Host "=== BiliBridge PC 环境检查与初始化 ===" -ForegroundColor Cyan

# 1. 检查 Python >= 3.11
$PyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PyCmd) {
    throw "未找到 python 命令，请先安装 Python 3.11+ 并勾选 Add to PATH"
}
$PyVer = python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
Write-Host "[1/5] Python 版本: $PyVer"
$PyOk = python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
if ($LASTEXITCODE -ne 0) {
    throw "yutto v2.3.1 要求 Python 3.11+，当前为 $PyVer"
}

# 2. 安装依赖
Write-Host "[2/5] 安装 yutto 与 opencc-python-reimplemented..."
python -m pip install --upgrade yutto opencc-python-reimplemented

# 3. 初始化 config.json
$CfgExample = Join-Path $ScriptDir "config.example.json"
$CfgTarget = Join-Path $ScriptDir "config.json"
if (-not (Test-Path $CfgTarget)) {
    Copy-Item $CfgExample $CfgTarget
    Write-Host "[3/5] 已生成 $CfgTarget（请核对 drive_bridge_dir 路径）" -ForegroundColor Green
} else {
    Write-Host "[3/5] 已存在 $CfgTarget，保留原配置"
}

# 4. 检查可选 ffmpeg / ffprobe（用于 ASR 兜底和 720p 视频切片）
$Ffmpeg = Get-Command ffmpeg -ErrorAction SilentlyContinue
$Ffprobe = Get-Command ffprobe -ErrorAction SilentlyContinue
if ($Ffmpeg -and $Ffprobe) {
    Write-Host "[4/5] 已检测到 ffmpeg / ffprobe" -ForegroundColor Green
} else {
    Write-Host "[4/5] 未检测到 ffmpeg/ffprobe（仅字幕模式不受影响；需 ASR/视频切片时请安装 FFmpeg）" -ForegroundColor Yellow
}

# 5. 运行全量离线单测
Write-Host "[5/5] 运行离线单元测试..."
python -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) {
    throw "单元测试未全部通过，请检查上方报错"
}

Write-Host ""
Write-Host "=== 初始化完成，请继续以下 4 步一次性手动操作 ===" -ForegroundColor Green
Write-Host "  1) 运行: yutto login   （用 B 站 App 扫码登录）"
Write-Host "  2) 若开着 TUN 代理，把 pc\proxy_rules.example.txt 中的规则加入客户端 DIRECT 直连"
Write-Host "  3) 在 Google Drive 的 BiliBridge\inbox\ 放一个 .url 测试文件，双击 pc\run_once.bat 验证 done\"
Write-Host "  4) 确认无误后，右键运行 pc\register_task.ps1 注册每 15 分钟自动扫盘"
