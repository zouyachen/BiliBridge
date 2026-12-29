# 电脑反重力交接包：BiliBridge v1.2 双端自动化套件

## 1. 任务目标与禁区
- **目标**：在 Windows PC 本地部署已完成编码、审计与单测的 **BiliBridge v1.2**（`BiliBridge_v1.2.zip`），实现 B 站单视频/多 P/合集全自动转存为 UTF-8 `.txt`（按 `≤28,000` 字符 + 紧凑 `[00:05]` + `EOF_CHECK` 哨兵）同步至 Google Drive（`F:\学习资料\谷歌云盘\BiliBridge`），配合 iQOO 15 Termux 端实现日常有字幕视频 3 步直传并阅后即焚。
- **禁区**：不用 Gemini API；不做微信/支付宝小程序；手机零视频堆积；禁 `BBDown` / `Kiwi`；Termux 禁装 `yutto`。

## 2. 硬性约束与安全红线
- 零硬编码凭据，`config.json` 与 `*cookies*.txt` 严禁提交；日志自动脱敏。
- 全链路 `subprocess.run(..., shell=False)`；URL 严格校验协议、域名白名单、禁 userinfo `@`、禁非标端口。
- PC 代理开 TUN 时，强制将 `*.bilibili.com`、`*.bilivideo.com`、`*.biliapi.net`、`*.hdslb.com`、`*.b23.tv`、`*.b22.top`、`yutto.exe` 加入 `DIRECT` 直连规则（模板见 `pc/proxy_rules.example.txt`）。
- 统一母本 UTF-8 `.txt` 或 Google Docs（禁依赖 Drive `.md`）。

## 3. 已验证结论（免重复调研）
- **实测通过**：`py_compile` 退出码 `0`、`bash -n` 退出码 `0`、`python3 -m unittest discover -s tests -v` **18/18 全部通过（EXIT_CODE=0）**。
- **蓝/红军热修复与 v1.2 加固已全部合入**：
  1. `core/security.py`：URL 提取正则不吞中文标点；补齐 userinfo/反斜杠/非标端口拦截；`safe_resolve_child` 拦截 `.`/`""`/保留名；`atomic_write_json` 使用 `mkstemp` + Windows `PermissionError` 重试；精确边界锚定 `is_risk_control_error()` 防 `BV1412`/`04:12` 误熔断。
  2. `core/subtitle_utils.py`：头尾预留 4 位数分块总数防 ≥100 块越界；`atomic_write_text` 补齐 Windows `PermissionError` 重试与异常清理临时文件。
  3. `pc/bili_worker.py`：OS 级单实例互斥锁（Windows `msvcrt` / POSIX `fcntl`）；短链多跳 `urljoin` 绝对化 + `HEAD` 遇 403/405/501 回退 `GET Range: bytes=0-0`；`subprocess.run` 加 `timeout=180`。
  4. `pc/asr_fallback.py` & `pc/video_slice.py`：补齐命令行入口（`--help` 可直跑）、参数边界校验与子进程 `timeout`。
  5. `pc/bootstrap_pc.ps1` / `pc/proxy_rules.example.txt` / `pc/register_task.ps1`：一键体检装依赖初始化、`Clash/Mihomo` 与 `Sing-box` 直连规则模板、计划任务 `-AtLogOn -User $env:USERNAME` 与 `config.json` 校验。
  6. `mobile/bili_mobile.py` & `mobile/setup_termux.sh`：`fcntl.flock` 锁、`--no-playlist`、`--windows-filenames`、`%(title).40B`（去除单视频 `_PNA_`）、`rclone move` 排除 `*.part/*.ytdl/*.tmp` 与网络超时；安装脚本自动写入真实解压路径。

## 4. 已踩坑位与本地后续步骤
1. 解压 `BiliBridge_v1.2.zip` 到固定目录（如 `D:\Tools\BiliBridge`），在 Windows PowerShell 执行 `powershell -ExecutionPolicy Bypass -File .\pc\bootstrap_pc.ps1`（自动体检、装 `yutto` + `opencc`、生成 `config.json` 并跑 18/18 单测），再执行 `yutto login` 扫码。
2. 参考 `pc/proxy_rules.example.txt` 配置 TUN `DIRECT` 分流规则。
3. 往 `BiliBridge\inbox\` 放 1 个测试 `.url` 文件，双击 `pc/run_once.bat` 验证 `done\` 产物，再运行 `pc/register_task.ps1` 开启登录自启 + 每 15 分钟静默自动扫盘。
4. 按需扩展 CLI：
   - 无字幕老课：`python pc\asr_fallback.py <音频路径> --model-dir <SenseVoiceSmall-onnx目录> --out-dir F:\学习资料\谷歌云盘\BiliBridge\done --source-id <BV号>`
   - 板书推导课切片：`python pc\video_slice.py <视频路径> --out-dir F:\学习资料\谷歌云盘\BiliBridge\done --fps 1 --threshold-min 55 --segment-min 50`
