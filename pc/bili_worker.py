#!/usr/bin/env python3
"""
BiliBridge PC 主力引擎（Windows C3 方案，蓝/红军热修复 v1.1）：
- OS 级单实例互斥锁（Windows msvcrt / POSIX fcntl），杜绝计划任务重入抢文件
- 受控多跳短链解析（HEAD 遇 403/405/501 回退 GET + Range: bytes=0-0 + urljoin 绝对化）
- 边界锚定风控正则（绝不把 BV1412 / 04:12 误判为 412 熔断）
- subprocess.run 显式 timeout=180 + encoding='utf-8' + shell=False
"""

from __future__ import annotations

import argparse
import json
import os
import random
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
from typing import Dict, Iterator, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.security import (  # noqa: E402
    ALLOWED_HOSTS,
    SHORT_HOSTS,
    CooldownCircuitBreaker,
    classify_bili_response,
    clean_bili_url,
    extract_first_bili_url,
    is_risk_control_error,
    redact_secrets,
    safe_resolve_child,
    sanitize_filename,
    validate_url_host,
)
from core.subtitle_utils import (  # noqa: E402
    atomic_write_text,
    chunk_lines_with_sentinel,
    cues_to_compact_lines,
    parse_srt,
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {redact_secrets(msg)}", flush=True)


@contextmanager
def single_instance_lock(lock_path: Path) -> Iterator[bool]:
    """OS 级非阻塞单实例互斥锁（崩溃/断电由内核自动释放，无死锁残留）。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fp = open(lock_path, "a+", encoding="utf-8")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt  # type: ignore
            fp.seek(0)
            try:
                msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError:
                locked = False
        else:
            import fcntl  # type: ignore
            try:
                fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except BlockingIOError:
                locked = False
        yield locked
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt  # type: ignore
                    fp.seek(0)
                    msvcrt.locking(fp.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl  # type: ignore
                    fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fp.close()


def load_config(path: Path) -> Dict[str, object]:
    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在: {path}（请先复制 config.example.json 为 config.json）")
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_short_url_safe(short_url: str, max_hops: int = 5, timeout: int = 10) -> str:
    """
    受控多跳短链解析：
    - 强制白名单校验起始短链与每一跳域名
    - HEAD 遇 403/405/501 自动退化为 GET (Range: bytes=0-0) 只读头
    - 使用 urljoin 将相对 Location / 协议相对路径规范化为绝对 URL
    """

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedirect())
    current = validate_url_host(short_url, SHORT_HOSTS)

    for _ in range(max_hops):
        loc = ""
        for method in ("HEAD", "GET"):
            headers = {"User-Agent": USER_AGENT}
            if method == "GET":
                headers["Range"] = "bytes=0-0"
            req = urllib.request.Request(current, headers=headers, method=method)
            try:
                with opener.open(req, timeout=timeout) as resp:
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
            raise ValueError("重定向响应缺少 Location 头")
        next_url = urllib.parse.urljoin(current, loc)
        host = (urllib.parse.urlsplit(next_url).hostname or "").lower()
        if host in SHORT_HOSTS:
            current = validate_url_host(next_url, SHORT_HOSTS)
            continue
        return validate_url_host(next_url, ALLOWED_HOSTS)
    raise ValueError("短链重定向跳数超限")


def preflight_check_bili(breaker: CooldownCircuitBreaker, timeout: int = 10) -> bool:
    is_open, remain = breaker.is_open()
    if is_open:
        log(f"熔断冷却中，跳过本次运行（剩余 {remain} 秒）")
        return False

    req = urllib.request.Request(
        "https://api.bilibili.com/x/web-interface/nav",
        headers={"User-Agent": USER_AGENT, "Referer": "https://www.bilibili.com/"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        cat, _, _ = classify_bili_response(exc.code, None)
        if cat == "RISK_CONTROL":
            breaker.trip(f"preflight HTTP {exc.code}")
        log(f"B站预检异常: HTTP {exc.code}（{cat}），请检查 TUN 是否已将 *.bilibili.com 设为 DIRECT")
        return False
    except Exception as exc:
        log(f"B站预检网络错误: {exc}")
        return False

    cat, _, _ = classify_bili_response(status, body)
    if cat == "RISK_CONTROL":
        breaker.trip(f"preflight biz risk {body.get('code')}")
        log("B站预检触发风控拦截，已启动熔断冷却")
        return False
    return True


def append_failed_manifest(failed_dir: Path, source_file: str, url: str, reason: str) -> None:
    failed_dir.mkdir(parents=True, exist_ok=True)
    manifest = failed_dir / "failed_manifest.tsv"
    if not manifest.exists():
        manifest.write_text("timestamp\tsource_file\turl\treason\n", encoding="utf-8")
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    safe_reason = redact_secrets(reason).replace("\t", " ").replace("\n", " ")[:300]
    with open(manifest, "a", encoding="utf-8", newline="\n") as f:
        f.write(f"{ts}\t{source_file}\t{url}\t{safe_reason}\n")


def run_yutto_subtitles(
    yutto_cmd: str,
    clean_url: str,
    tmp_out_dir: Path,
    is_batch: bool = False,
    timeout_sec: int = 180,
) -> Tuple[int, str, List[Path]]:
    cmd = [
        yutto_cmd,
        clean_url,
        "--subtitle-only",
        "--dir", str(tmp_out_dir),
        "--no-progress",
    ]
    if is_batch:
        cmd.append("--batch")
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        return 124, f"yutto 执行超时 ({timeout_sec}s)", sorted(tmp_out_dir.rglob("*.srt"))
    srts = sorted(tmp_out_dir.rglob("*.srt"))
    return proc.returncode, redact_secrets((proc.stderr or proc.stdout)[-800:]), srts


def process_one_url_file(url_file: Path, cfg: Dict[str, object], dirs: Dict[str, Path], breaker: CooldownCircuitBreaker) -> bool:
    raw_content = url_file.read_text(encoding="utf-8", errors="replace").strip()
    raw_url = extract_first_bili_url(raw_content)
    if not raw_url:
        append_failed_manifest(dirs["failed"], url_file.name, raw_content[:80], "未提取到合法 B 站链接")
        shutil.move(str(url_file), str(safe_resolve_child(dirs["failed"], url_file.name)))
        return False

    cleaned = clean_bili_url(raw_url)
    if cleaned.kind == "short":
        try:
            expanded = resolve_short_url_safe(cleaned.clean_url)
            cleaned = clean_bili_url(expanded)
        except Exception as exc:
            append_failed_manifest(dirs["failed"], url_file.name, raw_url, f"短链展开失败: {exc}")
            return False

    if cleaned.kind not in {"BV", "av", "ep", "collection"}:
        append_failed_manifest(dirs["failed"], url_file.name, raw_url, f"不支持的链接类型: {cleaned.kind} ({cleaned.reason})")
        shutil.move(str(url_file), str(safe_resolve_child(dirs["failed"], url_file.name)))
        return False

    yutto_cmd = str(cfg.get("yutto_cmd", "yutto"))
    max_chars = int(cfg.get("max_chars_per_file", 28000))
    bucket_sec = int(cfg.get("subtitle_bucket_sec", 10))
    to_simp = bool(cfg.get("to_simplified", True))
    is_batch = cleaned.kind == "collection"

    with tempfile.TemporaryDirectory(prefix="bilibridge_") as td:
        tmp_out = Path(td)
        rc, err_tail, srts = run_yutto_subtitles(yutto_cmd, cleaned.clean_url, tmp_out, is_batch=is_batch)
        if is_risk_control_error(err_tail):
            breaker.trip(f"yutto risk block on {cleaned.canonical_id}")
            append_failed_manifest(dirs["failed"], url_file.name, cleaned.clean_url, f"触发风控 412/-352，已熔断: {err_tail}")
            return False
        if rc != 0 and not srts:
            append_failed_manifest(dirs["failed"], url_file.name, cleaned.clean_url, f"yutto 退出码 {rc}: {err_tail}")
            shutil.move(str(url_file), str(safe_resolve_child(dirs["failed"], url_file.name)))
            return False
        if not srts:
            append_failed_manifest(
                dirs["failed"],
                url_file.name,
                cleaned.clean_url,
                "未检测到 CC/AI 字幕（静默空字幕），需启用 SenseVoiceSmall-onnx 兜底或 720p 切片",
            )
            shutil.move(str(url_file), str(safe_resolve_child(dirs["failed"], url_file.name)))
            return False

        written = 0
        for srt_path in srts:
            try:
                content = srt_path.read_text(encoding="utf-8", errors="replace")
                cues = parse_srt(content)
                compact = cues_to_compact_lines(cues, bucket_sec=bucket_sec, to_simplified=to_simp)
                if not compact:
                    append_failed_manifest(dirs["failed"], srt_path.name, cleaned.clean_url, "SRT 解析后为空")
                    continue
                title = sanitize_filename(srt_path.stem.rsplit(".", 1)[0], 50)
                chunks = chunk_lines_with_sentinel(
                    title=title,
                    source_id=cleaned.canonical_id or "bili",
                    lines=compact,
                    max_chars=max_chars,
                )
                for fname, text in chunks:
                    atomic_write_text(dirs["staging"], dirs["done"], fname, text)
                    written += 1
            except Exception as exc:
                append_failed_manifest(dirs["failed"], srt_path.name, cleaned.clean_url, f"字幕处理异常: {exc}")

    processed_target = safe_resolve_child(dirs["processed"], url_file.name)
    dirs["processed"].mkdir(parents=True, exist_ok=True)
    shutil.move(str(url_file), str(processed_target))
    log(f"完成 {cleaned.canonical_id}：已原子落盘 {written} 个文本块 -> done/")
    return written > 0


def ensure_dirs(base: Path) -> Dict[str, Path]:
    dirs = {
        "inbox": base / "inbox",
        "staging": base / "staging",
        "done": base / "done",
        "failed": base / "failed",
        "processed": base / "processed",
    }
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    return dirs


def main() -> int:
    ap = argparse.ArgumentParser(description="BiliBridge PC 主力异步队列引擎")
    ap.add_argument("--config", type=Path, default=Path(__file__).resolve().parent / "config.json")
    ap.add_argument("--skip-preflight", action="store_true", help="跳过启动前 B 站 412 连通性预检")
    args = ap.parse_args()

    cfg = load_config(args.config)
    base_dir = Path(str(cfg["drive_bridge_dir"]))
    dirs = ensure_dirs(base_dir)

    with single_instance_lock(dirs["staging"] / ".worker.lock") as got_lock:
        if not got_lock:
            log("已有另一个 BiliBridge 实例正在运行，本次跳过防重入")
            return 0

        breaker = CooldownCircuitBreaker(
            state_file=dirs["staging"] / ".cooldown_state.json",
            default_cooldown_sec=int(cfg.get("cooldown_sec_on_412", 600)),
        )
        queue_files = sorted(dirs["inbox"].glob("*.url"))
        if not queue_files:
            log("inbox/ 暂无待处理 .url 任务")
            return 0

        if not args.skip_preflight and not preflight_check_bili(breaker):
            return 2

        sleep_min = float(cfg.get("sleep_min_sec", 3.0))
        sleep_max = float(cfg.get("sleep_max_sec", 8.0))
        for i, uf in enumerate(queue_files):
            log(f"开始处理 ({i + 1}/{len(queue_files)}): {uf.name}")
            process_one_url_file(uf, cfg, dirs, breaker)
            is_open, remain = breaker.is_open()
            if is_open:
                log(f"已触发风控熔断（冷却 {remain}s），中止本轮剩余任务")
                return 3
            if i + 1 < len(queue_files):
                time.sleep(random.uniform(sleep_min, max(sleep_min, sleep_max)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
