#!/usr/bin/env python3
"""
理工科满屏公式板书视频切片模块（PC 端专用）：
- 升级 480p -> 720p 低帧率（1–2 fps）保公式上下标清晰度同时大幅压小体积
- ffprobe 检测时长：> 55 分钟自动按 50 分钟切片，规避 Gemini Pro 1 小时视频硬上限
- 严禁 shell=True
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.security import sanitize_filename  # noqa: E402


def probe_duration_sec(video_path: Path) -> float:
    """用 ffprobe 获取视频时长（秒）。"""
    if not shutil.which("ffprobe"):
        raise RuntimeError("未找到 ffprobe，请先安装 FFmpeg")
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(video_path),
    ]
    proc = subprocess.run(cmd, shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe 失败: {proc.stderr[-200:]}")
    return float(proc.stdout.strip())


def compress_and_slice_720p(
    input_video: Path,
    out_dir: Path,
    fps: int = 1,
    threshold_min: int = 55,
    segment_min: int = 50,
) -> List[Path]:
    """
    将视频重封装为 720p 低帧率（默认 1 fps）mp4；若超过 threshold_min 则自动按 segment_min 切片。
    """
    if fps < 1 or fps > 5:
        raise ValueError("fps 建议在 1–5 之间")
    if threshold_min < 1 or segment_min < 1:
        raise ValueError("threshold_min 与 segment_min 必须 >= 1")
    if not shutil.which("ffmpeg"):
        raise RuntimeError("未找到 ffmpeg，请先安装 FFmpeg")
    out_dir.mkdir(parents=True, exist_ok=True)
    dur_sec = probe_duration_sec(input_video)
    stem = sanitize_filename(input_video.stem, max_len=50)
    vf = f"scale=-2:720,fps={fps}"

    if dur_sec <= threshold_min * 60:
        out_path = out_dir / f"{stem}_720p_{fps}fps.mp4"
        cmd = [
            "ffmpeg", "-y", "-i", str(input_video),
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
            "-c:a", "aac", "-b:a", "64k", "-ac", "1",
            "-movflags", "+faststart",
            str(out_path),
        ]
        proc = subprocess.run(cmd, shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg 转码失败: {proc.stderr[-300:]}")
        return [out_path]

    pattern = out_dir / f"{stem}_720p_{fps}fps_part%02d.mp4"
    cmd = [
        "ffmpeg", "-y", "-i", str(input_video),
        "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
        "-c:a", "aac", "-b:a", "64k", "-ac", "1",
        "-f", "segment", "-segment_time", str(segment_min * 60),
        "-reset_timestamps", "1",
        str(pattern),
    ]
    proc = subprocess.run(cmd, shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg 切片失败: {proc.stderr[-300:]}")
    return sorted(out_dir.glob(f"{stem}_720p_{fps}fps_part*.mp4"))


def main() -> int:
    ap = argparse.ArgumentParser(description="BiliBridge 720p 低帧率视频压缩与 50 分钟切片工具")
    ap.add_argument("input_video", type=Path, help="输入视频路径")
    ap.add_argument("--out-dir", type=Path, required=True, help="输出切片目录")
    ap.add_argument("--fps", type=int, default=1, help="目标帧率（1-5，默认 1）")
    ap.add_argument("--threshold-min", type=int, default=55, help="触发切片的时长阈值（分钟，默认 55）")
    ap.add_argument("--segment-min", type=int, default=50, help="每段切片时长（分钟，默认 50）")
    args = ap.parse_args()

    outputs = compress_and_slice_720p(
        args.input_video,
        args.out_dir,
        fps=args.fps,
        threshold_min=args.threshold_min,
        segment_min=args.segment_min,
    )
    for out_p in outputs:
        print(f"[OK] 已生成: {out_p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
