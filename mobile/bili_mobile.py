#!/usr/bin/env python3
"""
BiliBridge iQOO 15 手机端（Termux C1-a 方案，蓝/红军热修复 v1.1）：
- 仅依赖纯 Python 版 yt-dlp（严禁在 Termux 安装 yutto，避开 Rust biliass 编译坑）
- POSIX flock 单实例锁防重复分享并发撞车
- 按字节截断文件名（%(title).40B + --windows-filenames）防 Android 255B Errno 36
- rclone move 排除 *.part/*.ytdl/*.tmp 且设网络超时，杜绝挂死与脏传
"""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.security import (  # noqa: E402
    ALLOWED_HOSTS,
    SHORT_HOSTS,
    clean_bili_url,
    extract_first_bili_url,
    is_risk_control_error,
    redact_secrets,
    sanitize_filename,
    validate_url_host,
)
from core.subtitle_utils import (  # noqa: E402
    atomic_write_text,
    chunk_lines_with_sentinel,
    cues_to_compact_lines,
    parse_srt,
)

RCLONE_REMOTE = os.environ.get("BILIBRIDGE_REMOTE", "gdrive:BiliBridge/done")
CONFIG_DIR = Path.home() / ".config" / "bilibridge"
COOKIE_FILE = CONFIG_DIR / "bili_cookies.txt"
PROXY_FOR_RCLONE = os.environ.get("BILIBRIDGE_GOOGLE_PROXY", "")
LOCK_FILE = CONFIG_DIR / ".mobile.lock"
LOG_FILE = CONFIG_DIR / "last_run.log"
SUB_LANG_PRIORITY = ("zh-hans", "zh-cn", "ai-zh")


def _append_log(line: str) -> None:
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(LOG_FILE, "a", encoding="utf-8") as fp:
            fp.write(f"[{ts}] {line}\n")
    except OSError:
        pass


def notify(msg: str) -> None:
    safe_msg = redact_secrets(msg)
    print(f"[BiliBridge-Mobile] {safe_msg}", flush=True)
    _append_log(safe_msg)
    if shutil.which("termux-toast"):
        subprocess.run(["termux-toast", safe_msg[:120]], shell=False, check=False)


@contextmanager
def wake_lock() -> Iterator[None]:
    has_lock = bool(shutil.which("termux-wake-lock"))
    has_unlock = bool(shutil.which("termux-wake-unlock"))
    if has_lock:
        subprocess.run(["termux-wake-lock"], shell=False, check=False)
    try:
        yield
    finally:
        if has_unlock:
            subprocess.run(["termux-wake-unlock"], shell=False, check=False)


def select_preferred_srt(srts: List[Path]) -> List[Path]:
    """当视频同时命中多个中文字幕标签时，按优先级仅保留 1 份，避免重复上传或相互覆盖。"""
    if len(srts) <= 1:
        return srts

    def rank(path: Path) -> tuple[int, str]:
        parts = path.stem.rsplit(".", 1)
        lang = parts[1].lower() if len(parts) == 2 else ""
        if lang in SUB_LANG_PRIORITY:
            return (SUB_LANG_PRIORITY.index(lang), path.name)
        return (len(SUB_LANG_PRIORITY), path.name)

    return [min(srts, key=rank)]


def _build_ytdlp_base_cmd() -> List[str]:
    if shutil.which("yt-dlp"):
        return ["yt-dlp"]
    return [sys.executable, "-m", "yt_dlp"]


def resolve_short_url(url: str, max_hops: int = 5) -> str:
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedirect())
    current = validate_url_host(url, SHORT_HOSTS)
    ua = "Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 Chrome/126.0 Mobile Safari/537.36"

    for _ in range(max_hops):
        loc = ""
        for method in ("HEAD", "GET"):
            headers = {"User-Agent": ua}
            if method == "GET":
                headers["Range"] = "bytes=0-0"
            req = urllib.request.Request(current, headers=headers, method=method)
            try:
                with opener.open(req, timeout=10) as resp:
                    if resp.status in {301, 302, 303, 307, 308}:
                        loc = (resp.headers.get("Location") or "").strip()
                        break
                    return validate_url_host(current, ALLOWED_HOSTS | SHORT_HOSTS)
            except urllib.error.HTTPError as exc:
                if exc.code in {301, 302, 303, 307, 308}:
                    loc = (exc.headers.get("Location") or "").strip() if exc.headers else ""
                    break
                if method == "HEAD" and exc.code in {403, 405, 501}:
                    continue
                raise
        if not loc:
            raise ValueError("重定向缺少 Location")
        next_url = urllib.parse.urljoin(current, loc)
        if (urllib.parse.urlsplit(next_url).hostname or "").lower() in SHORT_HOSTS:
            current = validate_url_host(next_url, SHORT_HOSTS)
            continue
        return validate_url_host(next_url, ALLOWED_HOSTS)
    raise ValueError("短链跳数超限")


def main() -> int:
    if len(sys.argv) < 2:
        notify("缺少分享文本参数")
        return 1

    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "a+", encoding="utf-8") as lock_fp:
        try:
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            notify("已有任务正在运行，请稍后重试")
            return 0

        try:
            LOG_FILE.write_text("", encoding="utf-8")
        except OSError:
            pass

        with wake_lock():
            raw_text = sys.argv[1]
            raw_url = extract_first_bili_url(raw_text)
            if not raw_url:
                notify("未在分享内容中找到合法 B 站链接")
                return 1

            cleaned = clean_bili_url(raw_url)
            if cleaned.kind == "short":
                try:
                    cleaned = clean_bili_url(resolve_short_url(cleaned.clean_url))
                except Exception as exc:
                    notify(f"短链展开失败: {exc}")
                    return 2

            if cleaned.kind not in {"BV", "av", "ep", "collection"}:
                notify(f"不支持的链接类型: {cleaned.kind}")
                return 2

            notify(f"正在拉取字幕: {cleaned.canonical_id}")
            with tempfile.TemporaryDirectory(prefix="bb_mob_") as td:
                tmp_dir = Path(td)
                out_dir = tmp_dir / "out"
                stg_dir = tmp_dir / "stg"
                out_dir.mkdir(parents=True, exist_ok=True)
                cmd = [
                    *_build_ytdlp_base_cmd(),
                    "--skip-download",
                    "--write-subs",
                    "--write-auto-subs",
                    "--sub-langs", "zh-Hans,zh-CN,ai-zh",
                    "--convert-subs", "srt",
                    "--no-playlist",
                    "--windows-filenames",
                    "--socket-timeout", "20",
                    "--retries", "3",
                    "--fragment-retries", "3",
                    "--proxy", "",
                    "-o", str(tmp_dir / "%(id)s_%(title).40B.%(ext)s"),
                ]
                if COOKIE_FILE.exists():
                    cmd.extend(["--cookies", str(COOKIE_FILE)])
                cmd.append(cleaned.clean_url)

                try:
                    proc = subprocess.run(
                        cmd,
                        shell=False,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=180,
                    )
                except subprocess.TimeoutExpired:
                    notify("拉取字幕超时（180s），请检查网络后重试")
                    return 3

                srts = select_preferred_srt(sorted(tmp_dir.glob("*.srt")))
                if not srts:
                    detail = redact_secrets((proc.stderr or proc.stdout)[-400:])
                    if is_risk_control_error(detail):
                        notify("触发 B 站 412 风控，请确认 B 站未走代理并更新 Cookie")
                    else:
                        notify("未找到 CC/AI 字幕（建议丢给 PC 端 SenseVoice 兜底）")
                    if detail.strip():
                        _append_log(f"yt-dlp stderr/stdout: {detail.strip()}")
                    return 3

                written = 0
                for srt_path in srts:
                    cues = parse_srt(srt_path.read_text(encoding="utf-8", errors="replace"))
                    compact = cues_to_compact_lines(cues, bucket_sec=10, to_simplified=True)
                    if not compact:
                        continue
                    title = sanitize_filename(srt_path.stem.rsplit(".", 1)[0], 45)
                    chunks = chunk_lines_with_sentinel(title=title, source_id=cleaned.canonical_id or "bili", lines=compact)
                    for fname, text in chunks:
                        atomic_write_text(stg_dir, out_dir, fname, text)
                        written += 1

                if written == 0:
                    notify("字幕内容为空，已取消上传")
                    return 3

                if not shutil.which("rclone"):
                    notify("未安装 rclone，请先运行 setup_termux.sh")
                    return 4

                env = os.environ.copy()
                if PROXY_FOR_RCLONE:
                    env["HTTPS_PROXY"] = PROXY_FOR_RCLONE
                    env["HTTP_PROXY"] = PROXY_FOR_RCLONE
                up_cmd = [
                    "rclone", "move", str(out_dir), RCLONE_REMOTE,
                    "--exclude", "*.part", "--exclude", "*.ytdl", "--exclude", "*.tmp",
                    "--contimeout", "15s", "--timeout", "60s",
                    "--retries", "3", "--low-level-retries", "5",
                    "--delete-empty-src-dirs",
                ]
                try:
                    up_proc = subprocess.run(
                        up_cmd,
                        shell=False,
                        env=env,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=180,
                    )
                except subprocess.TimeoutExpired:
                    notify("上传 Google Drive 超时（180s），请检查代理或网络")
                    return 5

                if up_proc.returncode != 0:
                    notify(f"上传 Drive 失败（请检查代理或 OAuth Token）: {redact_secrets(up_proc.stderr[-120:])}")
                    return 5

            notify(f"已入库 Google Drive：{written} 个文件（本地已清空）")
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
