<#
.SYNOPSIS
    BiliBridge Windows 一键 ADB 推送与 Android 保活辅助脚本（iQOO 15 / OriginOS）
.DESCRIPTION
    1. 检查 adb 与 USB 已连接设备
    2. 如当前目录放有 termux-app*.apk / termux-api*.apk，自动安装
    3. 推送 BiliBridge_v1.2.1_termux.zip 与 quick_setup_termux.sh 到手机 /sdcard/Download/
    4. 自动尝试关闭 Termux 电池优化与 Android 子进程限制（phantom process killer）
    5. 自动拉起 Termux 并提示 1 行粘贴命令
#>
param(
    [string]$ZipPath = "",
    [string]$ApkDir = "."
)

$ErrorActionPreference = "Stop"

if (-not (Get-Command adb -ErrorAction SilentlyContinue)) {
    Write-Error "未检测到 adb。请先安装 Android platform-tools 并加入 PATH（或 winget install Google.PlatformTools）。"
}

Write-Host "[1/5] 检查已连接的 Android 设备..." -ForegroundColor Cyan
$devices = adb devices | Select-String "\tdevice$"
if (-not $devices) {
    Write-Error "未检测到已授权的 USB 调试设备。请开启手机【开发者选项 -> USB 调试】并允许此电脑调试。"
}
Write-Host "已连接：$devices" -ForegroundColor Green

Write-Host "[2/5] 检查本地 Termux / Termux:API APK（如有则自动安装）..." -ForegroundColor Cyan
$apks = Get-ChildItem -Path $ApkDir -Filter "termux*.apk" -ErrorAction SilentlyContinue
foreach ($apk in $apks) {
    Write-Host "  安装 $($apk.Name) ..."
    adb install -r $apk.FullName
}

Write-Host "[3/5] 推送 BiliBridge 文件到 /sdcard/Download/ ..." -ForegroundColor Cyan
$repoRoot = Split-Path -Parent $PSScriptRoot
$quickScript = Join-Path $repoRoot "mobile\quick_setup_termux.sh"
if (Test-Path $quickScript) {
    adb push $quickScript /sdcard/Download/quick_setup_termux.sh
}
if (-not $ZipPath) {
    $candidates = @(
        (Join-Path $repoRoot "BiliBridge_v1.2.1_termux.zip"),
        (Join-Path $ApkDir "BiliBridge_v1.2.1_termux.zip")
    )
    foreach ($c in $candidates) {
        if (Test-Path $c) { $ZipPath = $c; break }
    }
}
if ($ZipPath -and (Test-Path $ZipPath)) {
    adb push $ZipPath /sdcard/Download/BiliBridge_v1.2.1_termux.zip
} else {
    Write-Host "  未在本地发现 zip 包（没关系，手机向导会自动从 GitHub 直连下载）。" -ForegroundColor Yellow
}

Write-Host "[4/5] 尝试通过 ADB 应用保活设置（电池白名单 + 停用子进程限制）..." -ForegroundColor Cyan
try { adb shell cmd deviceidle whitelist +com.termux | Out-Null; Write-Host "  已加入电池优化白名单 (com.termux)" -ForegroundColor Green } catch { Write-Warning "电池白名单设置失败，请手动设置" }
try { adb shell settings put global settings_enable_monitor_phantom_procs false | Out-Null; Write-Host "  已关闭 phantom process 监控" -ForegroundColor Green } catch { Write-Warning "phantom process 开关失败，请手动设置" }
try { adb shell device_config set_sync_disabled_for_tests persistent | Out-Null; adb shell device_config put activity_manager max_phantom_processes 2147483647 | Out-Null; Write-Host "  已提高 max_phantom_processes" -ForegroundColor Green } catch { Write-Warning "device_config 设置受厂商限制，请在开发者选项手动开启【停用子进程限制】" }

Write-Host "[5/5] 启动 Termux..." -ForegroundColor Cyan
adb shell monkey -p com.termux -c android.intent.category.LAUNCHER 1 | Out-Null

Write-Host ""
Write-Host "完成！现在请在手机 Termux 中运行：" -ForegroundColor Green
Write-Host "  termux-setup-storage"
Write-Host "  bash ~/storage/downloads/quick_setup_termux.sh"
Write-Host "（仍建议在 OriginOS 手动确认：Termux 自启动 + 允许高后台耗电 + 多任务下拉锁定）" -ForegroundColor Yellow
