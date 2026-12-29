#!/usr/bin/env python3
"""字幕解析、紧凑时间戳格式化、简繁统一（可选 opencc）、<=28,000 字符智能分块与原子落盘。"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from core.security import safe_resolve_child, sanitize_filename

DEFAULT_MAX_CHARS = 28_000  # 低于 Gemini 2026-12 ~31,484 字符静默截断线留 ~11% 余量
_RE_SRT_BLOCK = re.compile(
    r"^\s*\d+\s*\r?\n"
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*\d{2}:\d{2}:\d{2}[,.]\d{3}.*\r?\n"
    r"([\s\S]+?)(?=\r?\n\s*\r?\n|\Z)",
    re.MULTILINE,
)


@dataclass
class Cue:
    start_sec: float
    text: str


def format_compact_ts(seconds: float) -> str:
    """紧凑时间戳：[MM:SS]（不足 1 小时）或 [H:MM:SS]（超过 1 小时）。"""
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"[{h}:{m:02d}:{s:02d}]"
    return f"[{m:02d}:{s:02d}]"


def _maybe_opencc_t2s(text: str) -> str:
    """若本机已安装 opencc，则自动统一为简体中文；否则原样返回。"""
    try:
        from opencc import OpenCC  # type: ignore
        return OpenCC("t2s").convert(text)
    except Exception:
        return text


def parse_srt(content: str) -> List[Cue]:
    """解析 SRT 字幕文本为 Cue 列表。"""
    cues: List[Cue] = []
    for m in _RE_SRT_BLOCK.finditer(content.replace("\r\n", "\n")):
        hh, mm, ss, ms, body = m.groups()
        start = int(hh) * 3600 + int(mm) * 60 + int(ss) + int(ms) / 1000.0
        clean_body = re.sub(r"<[^>]+>", "", body)
        clean_body = re.sub(r"\s+", " ", clean_body).strip()
        if clean_body:
            cues.append(Cue(start_sec=start, text=clean_body))
    return cues


def parse_bili_json_subtitle(raw_json: str) -> List[Cue]:
    """解析 B 站播放器 JSON 字幕格式（body[].from / content）。"""
    data = json.loads(raw_json)
    body = data.get("body", []) if isinstance(data, dict) else []
    cues: List[Cue] = []
    for item in body:
        if not isinstance(item, dict):
            continue
        start = float(item.get("from", 0.0) or 0.0)
        text = re.sub(r"\s+", " ", str(item.get("content", ""))).strip()
        if text:
            cues.append(Cue(start_sec=start, text=text))
    return cues


def cues_to_compact_lines(cues: Sequence[Cue], bucket_sec: int = 10, to_simplified: bool = True) -> List[str]:
    """
    将高频字幕按 bucket_sec（默认 10s）合并为紧凑行，降低时间戳字符膨胀。
    示例：[00:05] 大家好 今天讲机械原理自由度
    """
    if not cues:
        return []
    lines: List[str] = []
    cur_start = cues[0].start_sec
    buf: List[str] = [cues[0].text]
    for cue in cues[1:]:
        if cue.start_sec - cur_start >= bucket_sec:
            merged = " ".join(buf).strip()
            if to_simplified:
                merged = _maybe_opencc_t2s(merged)
            lines.append(f"{format_compact_ts(cur_start)} {merged}")
            cur_start = cue.start_sec
            buf = [cue.text]
        else:
            buf.append(cue.text)
    if buf:
        merged = " ".join(buf).strip()
        if to_simplified:
            merged = _maybe_opencc_t2s(merged)
        lines.append(f"{format_compact_ts(cur_start)} {merged}")
    return lines


def chunk_lines_with_sentinel(
    title: str,
    source_id: str,
    lines: Sequence[str],
    max_chars: int = DEFAULT_MAX_CHARS,
    part_label: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """
    按渲染后总字符数 <= max_chars 安全切块（绝不在行内截断公式或句子），
    并在每块末尾附加 === EOF_CHECK: ... === 哨兵。
    返回 [(建议文件名后缀, 完整文本), ...]
    """
    if max_chars < 500:
        raise ValueError("max_chars must be >= 500")
    safe_title = sanitize_filename(title, max_len=50)
    safe_id = sanitize_filename(source_id, max_len=24)
    p_tag = f"_{sanitize_filename(part_label, 12)}" if part_label else ""

    # 预留 4 位数分块总数占位，避免 >=100 块时因头尾长度增长突破 max_chars
    def make_header(idx: int, total_placeholder: str = "9999") -> str:
        return (
            f"=== META ===\n"
            f"标题: {title}\n"
            f"来源ID: {source_id}{f' | 分集: {part_label}' if part_label else ''} | 分块: {idx}/{total_placeholder}\n"
            f"=== CONTENT ===\n"
        )

    def make_footer(idx: int) -> str:
        return f"\n=== EOF_CHECK: {safe_id}{p_tag}_C{idx:02d}_END ===\n"

    clean_lines = [ln.rstrip() for ln in lines if ln.strip()]
    if not clean_lines:
        raise ValueError("字幕内容为空，拒绝生成空文件")

    chunks_body: List[List[str]] = []
    cur: List[str] = []
    cur_len = 0

    for ln in clean_lines:
        next_idx = len(chunks_body) + 1
        overhead = len(make_header(next_idx)) + len(make_footer(next_idx))
        limit = max_chars - overhead
        if limit <= 100:
            raise ValueError("max_chars 过小，无法容纳头尾元数据")

        # 极端情况：单行本身超长时按句号/分号/空白软切
        if len(ln) > limit:
            segments = re.split(r"(?<=[。！？；;])", ln)
            for seg in segments:
                seg = seg.strip()
                if not seg:
                    continue
                while len(seg) > limit:
                    piece, seg = seg[:limit], seg[limit:]
                    if cur:
                        chunks_body.append(cur)
                        cur, cur_len = [], 0
                    chunks_body.append([piece])
                add_len = len(seg) + (1 if cur else 0)
                if cur and cur_len + add_len > limit:
                    chunks_body.append(cur)
                    cur, cur_len = [seg], len(seg)
                else:
                    cur.append(seg)
                    cur_len += add_len
            continue

        add_len = len(ln) + (1 if cur else 0)
        if cur and cur_len + add_len > limit:
            chunks_body.append(cur)
            cur, cur_len = [ln], len(ln)
        else:
            cur.append(ln)
            cur_len += add_len

    if cur:
        chunks_body.append(cur)

    total = len(chunks_body)
    results: List[Tuple[str, str]] = []
    for idx, body_lines in enumerate(chunks_body, 1):
        header = make_header(idx, str(total))
        footer = make_footer(idx)
        full_text = header + "\n".join(body_lines) + footer
        if len(full_text) > max_chars:
            raise RuntimeError(f"分块超出上限: {len(full_text)} > {max_chars}")
        if total == 1:
            fname = f"{safe_title}_{safe_id}{p_tag}.txt"
        else:
            fname = f"{safe_title}_{safe_id}{p_tag}_C{idx:02d}of{total:02d}.txt"
        results.append((fname, full_text))
    return results


def atomic_write_text(
    staging_dir: Path,
    done_dir: Path,
    filename: str,
    content: str,
    write_ready_flag: bool = False,
    retries: int = 3,
) -> Path:
    """
    原子落盘：先写入 staging/*.tmp（UTF-8 无 BOM + LF），校验非空后再 os.replace 移入 done/。
    对 Windows Google Drive Desktop 短暂占锁做 PermissionError 重试。
    """
    if not content or not content.strip():
        raise ValueError("拒绝写入空内容文件")
    staging_dir.mkdir(parents=True, exist_ok=True)
    done_dir.mkdir(parents=True, exist_ok=True)
    safe_name = sanitize_filename(Path(filename).stem, max_len=90) + Path(filename).suffix
    tmp_path = safe_resolve_child(staging_dir, f".{safe_name}.tmp")
    final_path = safe_resolve_child(done_dir, safe_name)

    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())

        if tmp_path.stat().st_size == 0:
            raise RuntimeError("临时文件写入后为 0 字节")

        for i in range(retries):
            try:
                os.replace(tmp_path, final_path)
                break
            except PermissionError:
                if i == retries - 1:
                    raise
                time.sleep(0.1 * (i + 1))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    if write_ready_flag:
        flag_path = safe_resolve_child(done_dir, f"READY_{safe_name}.flag")
        flag_path.write_text("READY\n", encoding="utf-8")
    return final_path


def check_duration_integrity(actual_sec: float, meta_sec: float, min_ratio: float = 0.90) -> bool:
    """防 6 分钟试看残缺片段混入：仅当实际时长 >= min_ratio * 元数据时长 时通过。"""
    if meta_sec <= 0:
        return actual_sec > 0
    return actual_sec >= min_ratio * meta_sec
