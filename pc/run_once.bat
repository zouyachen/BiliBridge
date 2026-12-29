@echo off
chcp 65001 >nul
cd /d "%~dp0\.."
python "%~dp0bili_worker.py" --config "%~dp0config.json"
echo.
if %ERRORLEVEL% NEQ 0 (
    echo [BiliBridge] 运行结束，返回码: %ERRORLEVEL%（2=预检失败或冷却中，3=本轮触发风控熔断）
) else (
    echo [BiliBridge] 本轮处理完成
)
pause
