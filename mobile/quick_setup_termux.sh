#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
# BiliBridge iQOO 15 Termux 一键全流程向导
# 自动完成：存储授权 -> 安装依赖 -> 定位并解压 BiliBridge -> 部署分享钩子
# -> 一键创建 rclone gdrive 远程 -> 自动导入 Cookie -> 可选代理配置 -> 自检

echo "========================================="
echo "  BiliBridge iQOO 15 Termux 一键配置向导"
echo "========================================="

# 1) 存储权限（仅首次缺失 ~/storage/downloads 时请求）
if [ ! -d "$HOME/storage/downloads" ]; then
    echo "[1/6] 请求 Android 存储权限（请在弹窗点「允许」）..."
    termux-setup-storage || true
    for _ in $(seq 1 15); do
        [ -d "$HOME/storage/downloads" ] && break
        sleep 1
    done
fi
if [ ! -d "$HOME/storage/downloads" ]; then
    echo "警告：尚未检测到 ~/storage/downloads，若压缩包在 Download 目录请手动确认权限。"
fi

# 2) 安装基础依赖（含 curl / unzip，确保后续自动下载与解压）
echo "[2/6] 安装基础工具（python / python-pip / ffmpeg / rclone / termux-api / curl / unzip）..."
pkg update -y
pkg install -y python python-pip ffmpeg rclone termux-api curl unzip

# 3) 自动定位、下载并解压 BiliBridge（优先本地最新包，否则从 GitHub 直连拉取）
echo "[3/6] 查找或从 GitHub 下载 BiliBridge..."
TARGET_DIR="$HOME/BiliBridge"
GH_RELEASE_ZIP="https://github.com/zouyachen/BiliBridge/archive/refs/tags/v1.2.1.zip"
GH_ARCHIVE_ZIP="https://github.com/zouyachen/BiliBridge/archive/refs/heads/main.zip"
if [ -f "$TARGET_DIR/mobile/setup_termux.sh" ]; then
    echo "已检测到现有目录：$TARGET_DIR"
else
    ZIP_PATH=""
    for candidate in \
        "$HOME/storage/downloads/BiliBridge_v1.2.1_termux.zip" \
        "$HOME/storage/downloads/BiliBridge_v1.2.zip" \
        "$HOME/BiliBridge_v1.2.1_termux.zip" \
        "$HOME/BiliBridge_v1.2.zip"; do
        if [ -f "$candidate" ]; then
            ZIP_PATH="$candidate"
            break
        fi
    done
    if [ -z "$ZIP_PATH" ] && [ -d "$HOME/storage/downloads" ]; then
        ZIP_PATH="$(find "$HOME/storage/downloads" -maxdepth 2 -type f -name 'BiliBridge*.zip' 2>/dev/null | sort -r | head -n 1 || true)"
    fi
    if [ -z "$ZIP_PATH" ]; then
        ZIP_PATH="$HOME/BiliBridge_v1.2.1_termux.zip"
        echo "本地未找到压缩包，正在从 GitHub Release 直连下载..."
        if ! curl -fsSL --connect-timeout 15 --max-time 120 -o "$ZIP_PATH" "$GH_RELEASE_ZIP"; then
            echo "Release 下载失败，回退至 main 分支压缩包..."
            rm -f "$ZIP_PATH"
            ZIP_PATH="$HOME/BiliBridge-main.zip"
            curl -fsSL --connect-timeout 15 --max-time 120 -o "$ZIP_PATH" "$GH_ARCHIVE_ZIP"
        fi
    fi
    echo "正在解压 $ZIP_PATH 到 $HOME ..."
    TMP_UNZIP="$(mktemp -d)"
    unzip -o "$ZIP_PATH" -d "$TMP_UNZIP" >/dev/null
    if [ -f "$TMP_UNZIP/BiliBridge/mobile/setup_termux.sh" ]; then
        mv "$TMP_UNZIP/BiliBridge" "$TARGET_DIR"
    elif [ -f "$TMP_UNZIP/BiliBridge-main/mobile/setup_termux.sh" ]; then
        mv "$TMP_UNZIP/BiliBridge-main" "$TARGET_DIR"
    else
        FOUND_DIR="$(find "$TMP_UNZIP" -maxdepth 2 -type f -path '*/mobile/setup_termux.sh' 2>/dev/null | head -n 1 || true)"
        if [ -n "$FOUND_DIR" ]; then
            mv "$(dirname "$(dirname "$FOUND_DIR")")" "$TARGET_DIR"
        fi
    fi
    rm -rf "$TMP_UNZIP"
    if [ ! -f "$TARGET_DIR/mobile/setup_termux.sh" ]; then
        echo "错误：解压后未找到 $TARGET_DIR/mobile/setup_termux.sh，请检查压缩包结构。"
        exit 1
    fi
    # 清理脚本自动下载的临时 zip（保留用户自己放在 Download 的文件）
    case "$ZIP_PATH" in
        "$HOME/BiliBridge_v1.2.1_termux.zip"|"$HOME/BiliBridge-main.zip")
            rm -f "$ZIP_PATH"
            ;;
    esac
fi

# 4) 执行核心安装（纯 Python yt-dlp + termux-url-opener 钩子）
echo "[4/6] 安装 yt-dlp 并部署 B 站分享钩子..."
bash "$TARGET_DIR/mobile/setup_termux.sh"

# 5) 可选：代理、Cookie 自动导入与 rclone 一键建远程
echo "[5/6] 引导一次性配置..."

# 5a) 代理端口（供 rclone 访问 Google Drive）
if ! grep -q "BILIBRIDGE_GOOGLE_PROXY" "$HOME/.bashrc" 2>/dev/null; then
    read -r -p "手机代理是否是仅本地端口（如 Clash/v2rayNG 127.0.0.1:7890）而非全局 TUN？[y/N] " NEED_PROXY
    if [[ "${NEED_PROXY:-N}" =~ ^[Yy]$ ]]; then
        read -r -p "请输入本地代理地址（回车默认 http://127.0.0.1:7890）: " PROXY_VAL
        PROXY_VAL="${PROXY_VAL:-http://127.0.0.1:7890}"
        printf '\nexport BILIBRIDGE_GOOGLE_PROXY=%q\n' "$PROXY_VAL" >> "$HOME/.bashrc"
        export BILIBRIDGE_GOOGLE_PROXY="$PROXY_VAL"
        echo "已写入 ~/.bashrc：BILIBRIDGE_GOOGLE_PROXY=$PROXY_VAL"
    fi
fi

# 5b) Cookie 自动搬运与锁权
COOKIE_DST="$HOME/.config/bilibridge/bili_cookies.txt"
if [ ! -f "$COOKIE_DST" ] && [ -d "$HOME/storage/downloads" ]; then
    COOKIE_SRC=""
    for c in \
        "$HOME/storage/downloads/bili_cookies.txt" \
        "$HOME/storage/downloads/cookies.txt" \
        "$HOME/storage/downloads/bilibili_cookies.txt"; do
        if [ -f "$c" ]; then
            COOKIE_SRC="$c"
            break
        fi
    done
    if [ -n "$COOKIE_SRC" ]; then
        read -r -p "检测到 $COOKIE_SRC，是否移入安全目录并 chmod 600？[Y/n] " MOVE_CK
        if [[ "${MOVE_CK:-Y}" =~ ^[Yy]$ ]]; then
            cp "$COOKIE_SRC" "$COOKIE_DST"
            chmod 600 "$COOKIE_DST"
            rm -f "$COOKIE_SRC"
            echo "已安全导入 Cookie 并移除 Download 中的副本。"
        fi
    else
        echo "提示：未在 Download 检测到 Cookie 文件（仅抓 AI 字幕时需要；以后可放至 $COOKIE_DST 并 chmod 600）。"
    fi
elif [ -f "$COOKIE_DST" ]; then
    chmod 600 "$COOKIE_DST"
    echo "已检测到 Cookie 文件，已确保权限为 600。"
fi

# 5c) rclone 一键创建 gdrive（跳过冗长 15 步菜单）
if rclone listremotes 2>/dev/null | grep -q '^gdrive:$'; then
    echo "已检测到 rclone 远程 gdrive:（如需重绑 OAuth 可手动执行 rclone config reconnect gdrive:）。"
else
    read -r -p "现在一键配置 Google Drive 远程 gdrive？（会打开浏览器点允许）[Y/n] " DO_RCLONE
    if [[ "${DO_RCLONE:-Y}" =~ ^[Yy]$ ]]; then
        read -r -p "是否有自建 GCP OAuth client_id？（没有直接回车）: " GCP_ID
        RCLONE_ARGS=(gdrive drive scope=drive)
        if [ -n "${GCP_ID:-}" ]; then
            read -r -s -p "请输入 client_secret（输入不回显）: " GCP_SEC
            echo ""
            RCLONE_ARGS+=("client_id=$GCP_ID" "client_secret=$GCP_SEC")
            echo "提醒：请确认 GCP 后台已切到 In Production，否则 Token 7 天过期！"
        fi
        # 若设置了 BILIBRIDGE_GOOGLE_PROXY，本次授权也走该代理
        if [ -n "${BILIBRIDGE_GOOGLE_PROXY:-}" ]; then
            HTTPS_PROXY="$BILIBRIDGE_GOOGLE_PROXY" HTTP_PROXY="$BILIBRIDGE_GOOGLE_PROXY" rclone config create "${RCLONE_ARGS[@]}" || echo "警告：rclone 授权未完成，稍后可重跑 rclone config reconnect gdrive:"
        else
            rclone config create "${RCLONE_ARGS[@]}" || echo "警告：rclone 授权未完成，稍后可重跑 rclone config reconnect gdrive:"
        fi
    fi
fi

# 6) 自动体检
echo "[6/6] 运行环境自检..."
echo "  - yt-dlp: $(python3 -m yt_dlp --version)"
echo "  - termux-url-opener: $([ -x "$HOME/bin/termux-url-opener" ] && echo 'OK' || echo 'MISSING')"
echo "  - cookie: $([ -f "$COOKIE_DST" ] && echo '已配置 (600)' || echo '未配置（可抓 CC 字幕）')"
if rclone listremotes 2>/dev/null | grep -q '^gdrive:$'; then
    if [ -n "${BILIBRIDGE_GOOGLE_PROXY:-}" ]; then
        CHECK_OUT="$(HTTPS_PROXY="$BILIBRIDGE_GOOGLE_PROXY" HTTP_PROXY="$BILIBRIDGE_GOOGLE_PROXY" rclone lsd gdrive:BiliBridge 2>&1 || true)"
    else
        CHECK_OUT="$(rclone lsd gdrive:BiliBridge 2>&1 || true)"
    fi
    if [ -n "$CHECK_OUT" ]; then
        echo "  - gdrive 连通性检查输出："
        echo "$CHECK_OUT" | sed 's/^/      /'
    else
        echo "  - gdrive 连通性：OK（可正常访问 gdrive:BiliBridge）"
    fi
else
    echo "  - gdrive: 尚未配置"
fi

echo ""
echo "========================================="
echo "  脚本配置完成！只剩 1 次手机系统设置："
echo "  OriginOS 设置 -> Termux：自启动 + 电池不优化"
echo "  + 允许高后台耗电 + 多任务下拉锁定"
echo "  + 开发者选项【停用子进程限制】"
echo "  日常用法：B 站分享 -> Termux -> 等 2-5 秒！"
echo "  排错日志：cat ~/.config/bilibridge/last_run.log"
echo "========================================="
