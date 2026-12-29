# 一键注册 Windows 任务计划程序：登录时 + 每 15 分钟静默扫描 Google Drive inbox/
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$WorkerPy = Join-Path $ScriptDir "bili_worker.py"
$ConfigJson = Join-Path $ScriptDir "config.json"
$PythonExe = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $PythonExe) {
    $PythonExe = (Get-Command python.exe).Source
}

$TaskName = "BiliBridge_AutoWorker"
if (-not (Test-Path $ConfigJson)) {
    throw "缺少配置文件: $ConfigJson（请先运行 pc\bootstrap_pc.ps1 或复制 config.example.json 为 config.json）"
}
$Action = New-ScheduledTaskAction -Execute $PythonExe -Argument "`"$WorkerPy`" --config `"$ConfigJson`"" -WorkingDirectory (Split-Path -Parent $ScriptDir)
$TriggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$TriggerRepeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 30)

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger @($TriggerLogon, $TriggerRepeat) -Settings $Settings -Force | Out-Null
Write-Host "[OK] 已注册静默定时任务: $TaskName (登录时 + 每 15 分钟自动扫盘)" -ForegroundColor Green
Write-Host "如需取消: Unregister-ScheduledTask -TaskName '$TaskName' -Confirm:`$false"
