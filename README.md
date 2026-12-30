# BiliBridge

B 站视频字幕自动化转存工具（Windows PC 主力端 + Android/Termux 极速分享端），输出 UTF-8 `.txt`（按 `≤28,000` 字符分块 + 紧凑 `[00:05]` 时间戳 + `EOF_CHECK` 哨兵）到 Google Drive（`gdrive:BiliBridge/done`）。

- 零 Gemini API 调用
- 手机端仅用纯 Python 版 `yt-dlp`，**不装 `yutto`**，阅后即焚零视频堆积
- 全链路 `subprocess.run(..., shell=False)`，日志自动脱敏，域名白名单 + 412/-352 精确风控熔断

---

## 一、手机端直连下载与一键安装（iQOO 15 / Android）

### 1. 安装 Termux 与 Termux:API（必须同签名 GitHub 版）
- **Termux v0.118.3（arm64-v8a，iQOO 15 适用）**：
  [直接下载 APK](https://github.com/termux/termux-app/releases/download/v0.118.3/termux-app_v0.118.3%2Bgithub-debug_arm64-v8a.apk)
- **Termux:API v0.54.1（GitHub 同签名配套版）**：
  [直接下载 APK](https://github.com/termux/termux-api/releases/download/v0.54.1/termux-api-app_v0.54.1%2Bgithub.debug.apk)

> 不要从 Google Play 安装停更旧版，也不要混装 F-Droid 与 GitHub 两个不同签名的 APK。

### 2. Termux 一键安装（直连 GitHub，无需先下 zip）
打开 Termux，先授权存储（弹窗点「允许」）：
```bash
termux-setup-storage
```
再粘贴这一行（自动下载脚本、拉取 `BiliBridge`、装依赖、部署分享钩子、一键建 `rclone` 远程、自检）：
```bash
curl -fsSLo ~/quick_setup_termux.sh https://raw.githubusercontent.com/zouyachen/BiliBridge/main/mobile/quick_setup_termux.sh && bash ~/quick_setup_termux.sh
```

### 3. 其他直连下载
- **v1.2.1 稳定版直连 zip**：[BiliBridge v1.2.1.zip](https://github.com/zouyachen/BiliBridge/archive/refs/tags/v1.2.1.zip)
- **main 分支最新源码包**：[BiliBridge main.zip](https://github.com/zouyachen/BiliBridge/archive/refs/heads/main.zip)
- **Google Drive 备份（含 `BiliBridge_v1.2.1_termux.zip`）**：`BiliBridge_交付包`

### 4. OriginOS 保活设置
Termux 开启：**允许自启动** + **电池不优化** + **允许高后台耗电** + **多任务下拉锁定**，并在开发者选项开启 **停用子进程限制**。

> 可选：连接 Windows PC 开 USB 调试后运行 `pc/push_to_phone_adb.ps1`，可自动装 APK、推送文件并尝试通过 ADB 关闭电池优化与子进程限制。

---

## 二、Windows PC 端

详见 [HANDOFF_ANTIGRAVITY.md](HANDOFF_ANTIGRAVITY.md) 与 [SETUP_GUIDE.html](SETUP_GUIDE.html)：
```powershell
powershell -ExecutionPolicy Bypass -File .\pc\bootstrap_pc.ps1
yutto login
```

---

## 三、v1.2.1（Termux 修复与加固）变更
- 修复 `mobile/setup_termux.sh` 在 Termux 上因 `pip install --upgrade pip` 报 `Installing pip is forbidden` 中断的问题。
- `mobile/setup_termux.sh` 显式安装 `python-pip`、`unzip`，增加 PEP 668 `--break-system-packages` 回退及版本自检。
- `mobile/bili_mobile.py` 增加 `termux-wake-lock` / `termux-wake-unlock`、字幕语言优先级去重（`zh-Hans` > `zh-CN` > `ai-zh`）、`TimeoutExpired` 处理、`python3 -m yt_dlp` 回退与脱敏日志 `~/.config/bilibridge/last_run.log`。
- 新增 `mobile/quick_setup_termux.sh`（支持 GitHub 直连下载 + `rclone config create` 一键建远程 + Cookie 自动搬运锁权）与 `pc/push_to_phone_adb.ps1`。

## 四、测试
```bash
python3 -m unittest discover -s tests -v
```
