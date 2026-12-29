#!/usr/bin/env python3
"""
无字幕老网课零 API 费本地 ASR 兜底模块（PC 端专用）：
- 推荐模型：iic/SenseVoiceSmall-onnx 量化版（~241 MB，免 PyTorch / CUDA）
- 安全铁律：强制切片 <= 30s（防官方文档警告的长音频直喂 OOM）
- 导出后通过 opencc 统一简体中文，并附紧凑 [00:05] 时间戳
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.security import sanitize_filename  # noqa: E402
from core.subtitle_utils import (  # noqa: E402
    DEFAULT_MAX_CHARS,
    Cue,
    atomic_write_text,
    chunk_lines_with_sentinel,
    cues_to_compact_lines,
)


def split_audio_for_vad(input_audio: Path, seg_dir: Path, segment_sec: int = 30) -> List[Path]:
    """用 ffmpeg 将长音频强制切片为 <= 30s 的 16kHz 单声道 WAV，避免 SenseVoiceSmall OOM。"""
    if segment_sec > 30 or segment_sec < 5:
        raise ValueError("segment_sec 必须位于 [5, 30] 之间以防 OOM")
    if not shutil.which("ffmpeg"):
        raise RuntimeError("未找到 ffmpeg，请先安装并加入 PATH")
    seg_dir.mkdir(parents=True, exist_ok=True)
    pattern = seg_dir / "seg_%05d.wav"
    cmd = [
        "ffmpeg", "-y", "-i", str(input_audio),
        "-ac", "1", "-ar", "16000",
        "-f", "segment", "-segment_time", str(segment_sec),
        str(pattern),
    ]
    proc = subprocess.run(cmd, shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg 切片失败: {proc.stderr[-300:]}")
    return sorted(seg_dir.glob("seg_*.wav"))


def transcribe_with_sensevoice_onnx(
    input_audio: Path,
    model_dir: Path,
    segment_sec: int = 30,
    bucket_sec: int = 10,
) -> List[str]:
    """
    调用 funasr-onnx 的 SenseVoiceSmall 对长音频分段转写，返回紧凑时间戳文本行。
    """
    try:
        from funasr_onnx import SenseVoiceSmall  # type: ignore
    except ImportError as exc:
        raise RuntimeError("请先在 PC 安装: pip install funasr-onnx onnxruntime opencc-python-reimplemented") from exc

    model = SenseVoiceSmall(str(model_dir), batch_size=1, quantize=True)
    cues: List[Cue] = []
    with tempfile.TemporaryDirectory(prefix="sv_seg_") as td:
        segs = split_audio_for_vad(input_audio, Path(td), segment_sec=segment_sec)
        for idx, seg_path in enumerate(segs):
            res = model(str(seg_path), language="zh", textnorm="withitn")
            text = ""
            if isinstance(res, list) and res:
                text = str(res[0]).strip()
            if text:
                cues.append(Cue(start_sec=idx * segment_sec, text=text))
    return cues_to_compact_lines(cues, bucket_sec=bucket_sec, to_simplified=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="BiliBridge 无字幕老课本地 ASR 兜底（SenseVoiceSmall-onnx）")
    ap.add_argument("input_audio", type=Path, help="输入音视频文件路径")
    ap.add_argument("--model-dir", type=Path, required=True, help="iic/SenseVoiceSmall-onnx 本地模型目录")
    ap.add_argument("--out-dir", type=Path, required=True, help="输出 done/ 目录")
    ap.add_argument("--staging-dir", type=Path, default=None, help="临时原子写 staging/ 目录（默认 out-dir/.staging）")
    ap.add_argument("--title", default="", help="输出标题（默认取文件名）")
    ap.add_argument("--source-id", default="asr_local", help="来源ID（例如 BV 号）")
    ap.add_argument("--segment-sec", type=int, default=30, help="切片时长（5-30 秒，默认 30）")
    ap.add_argument("--bucket-sec", type=int, default=10, help="紧凑时间戳聚合窗口（秒）")
    ap.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS, help="单文件最大字符数（默认 28000）")
    args = ap.parse_args()

    lines = transcribe_with_sensevoice_onnx(
        args.input_audio,
        args.model_dir,
        segment_sec=args.segment_sec,
        bucket_sec=args.bucket_sec,
    )
    title = sanitize_filename(args.title or args.input_audio.stem, max_len=50)
    chunks = chunk_lines_with_sentinel(
        title=title,
        source_id=args.source_id,
        lines=lines,
        max_chars=args.max_chars,
    )
    stg = args.staging_dir or (args.out_dir / ".staging")
    for fname, text in chunks:
        out_path = atomic_write_text(stg, args.out_dir, fname, text)
        print(f"[OK] 已写入: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
