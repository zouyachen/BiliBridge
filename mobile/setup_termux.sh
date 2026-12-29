#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
# iQOO 15 (OriginOS) Termux 一键安装脚本（严禁在此安装 yutto，避免 Rust 编译失败）
echo "[1/4] 更新 Termux 软件源并安装 python / python-pip / ffmpeg / rclone / termux-api / unzip..."
pkg update -y
pkg install -y python python-pip ffmpeg rclone termux-api unzip

echo "[2/4] 安装纯 Python 版 yt-dlp（跳过 pip 自升级以避免 Termux 报 Installing pip is forbidden）..."
if ! python3 -m pip install --upgrade yt-dlp; then
    echo "提示：检测到 PEP 668 限制，改用 --break-system-packages 重试..."
    python3 -m pip install --upgrade --break-system-packages yt-dlp
fi
echo "yt-dlp 版本：$(python3 -m yt_dlp --version)"
echo "rclone 版本：$(rclone version | head -n 1)"

echo "[3/4] 部署 termux-url-opener 分享钩子..."
mkdir -p "$HOME/bin" "$HOME/.config/bilibridge"
chmod 700 "$HOME/.config/bilibridge"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cat > "$HOME/bin/termux-url-opener" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
# B站 App 分享 -> Termux 时会自动执行 ~/bin/termux-url-opener "\$1"
exec python3 $(printf '%q' "$REPO_ROOT/mobile/bili_mobile.py") "\${1:-}"
EOF
chmod +x "$HOME/bin/termux-url-opener"

echo "[4/4] 安装完成！请继续完成 3 项一次性配置："
echo "  1) 运行 rclone config 配置名为 gdrive 的 Google Drive 远程（自建 GCP OAuth 务必切到 In Production 后再执行 rclone config reconnect gdrive:）"
echo "  2) 如需抓取 AI 字幕，将 B 站 Netscape Cookie 放入 ~/.config/bilibridge/bili_cookies.txt 并 chmod 600 ~/.config/bilibridge/bili_cookies.txt"
echo "  3) 在 iQOO 15 开启 Termux 自启动/电池不优化/允许高后台耗电/多任务锁定 + 开发者选项【停用子进程限制】"
echo "  提示：若手机代理非全局 TUN、仅开本地端口（如 127.0.0.1:7890），可在 ~/.bashrc 设置 export BILIBRIDGE_GOOGLE_PROXY=http://127.0.0.1:7890"
echo "  提示：最近一次运行日志（已脱敏）保存在 ~/.config/bilibridge/last_run.log"
