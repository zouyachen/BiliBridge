#!/usr/bin/env python3
"""BiliBridge 全量离线单元测试套件 v1.1（含蓝/红军全部 5 大坑位回归用例）。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.security import (  # noqa: E402
    ALLOWED_HOSTS,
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
    check_duration_integrity,
    chunk_lines_with_sentinel,
    cues_to_compact_lines,
    format_compact_ts,
    parse_bili_json_subtitle,
    parse_srt,
)
from pc import bili_worker  # noqa: E402


class TestSecurity(unittest.TestCase):
    def test_redact_secrets(self) -> None:
        raw = "Cookie: SESSDATA=abc123def; bili_jct=xyz789; DedeUserID=424242"
        out = redact_secrets(raw)
        self.assertNotIn("abc123def", out)
        self.assertNotIn("xyz789", out)
        self.assertNotIn("424242", out)
        self.assertIn("***REDACTED***", out)

    def test_sanitize_filename_and_traversal_and_reserved(self) -> None:
        self.assertNotIn("..", sanitize_filename("../../etc/passwd"))
        self.assertNotIn("/", sanitize_filename("a/b\\c:d*e?f"))
        self.assertEqual(sanitize_filename("CON"), "_CON")
        self.assertEqual(sanitize_filename("   "), "untitled")
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            for bad in ("../escape.txt", ".", "..", "", "CON.txt", "a/b.txt", "a:b.txt", "end."):
                with self.assertRaises(ValueError, msg=f"should reject {bad!r}"):
                    safe_resolve_child(base, bad)
            ok = safe_resolve_child(base, "normal.txt")
            self.assertEqual(ok.parent, base.resolve())

    def test_url_host_validation_blocks_userinfo_port_backslash(self) -> None:
        for bad in (
            "https://www.bilibili.com@evil.com/video/BV1xx411c7mD",
            "https://www.bilibili.com:8443/video/BV1xx411c7mD",
            "https://www.bilibili.com\\@evil.com",
            "javascript:alert(1)",
            "https://www.bilibili.com/video/BV1xx411c7mD\r\nX-Inject: 1",
        ):
            with self.assertRaises(ValueError, msg=f"should reject {bad}"):
                validate_url_host(bad, ALLOWED_HOSTS)

    def test_extract_first_bili_url_from_share_text(self) -> None:
        share = "【【期末冲刺上大分】《机械原理》3小时快速突击-哔哩哔哩】 https://b23.tv/R5SBzzS"
        self.assertEqual(extract_first_bili_url(share), "https://b23.tv/R5SBzzS")
        self.assertIsNone(extract_first_bili_url("伪造 https://www.bilibili.com@evil.com/BV1xx411c7mD"))
        self.assertEqual(
            extract_first_bili_url("推荐 https://www.bilibili.com/video/BV1xx411c7mD?p=2，快看！"),
            "https://www.bilibili.com/video/BV1xx411c7mD?p=2",
        )

    def test_clean_bili_url_cases(self) -> None:
        smap = {
            "https://b23.tv/R5SBzzS": "https://www.bilibili.com/video/BV1xx411c7mD/?p=1&from_spmid=main&h5awaken=1&track_id=t9",
            "https://b23.tv/badAct": "https://www.bilibili.com/festival/spring2026?from_spmid=home",
        }
        r1 = clean_bili_url("https://b23.tv/R5SBzzS", short_link_map=smap)
        self.assertEqual(r1.kind, "BV")
        self.assertEqual(r1.canonical_id, "BV1xx411c7mD")
        self.assertEqual(r1.kept_params, {"p": "1"})
        self.assertNotIn("from_spmid", r1.clean_url)
        self.assertEqual(clean_bili_url("https://b23.tv/badAct", short_link_map=smap).kind, "invalid_activity")
        r_col = clean_bili_url("https://space.bilibili.com/12345/lists/67890?type=season")
        self.assertEqual(r_col.kind, "collection")
        self.assertEqual(r_col.canonical_id, "list:67890")
        self.assertEqual(clean_bili_url("https://www.bilibili.com@evil.com/video/BV1xx411c7mD").kind, "invalid_host")

    def test_risk_412_regex_avoids_false_positives(self) -> None:
        # 必须拦截真实风控
        self.assertTrue(is_risk_control_error("HTTP Error 412: Precondition Failed"))
        self.assertTrue(is_risk_control_error("GET failed: HTTP/1.1 412"))
        self.assertTrue(is_risk_control_error('{"code": -352, "message": "risk"}'))
        self.assertTrue(is_risk_control_error("status_code=412"))
        # 绝不能误判正常噪声
        self.assertFalse(is_risk_control_error("Downloading BV1412abcd... 412.3KiB/s ETA 04:12"))
        self.assertFalse(is_risk_control_error("Saved 1412 bytes to /tmp/av14123.srt"))

    def test_error_classifier(self) -> None:
        self.assertEqual(classify_bili_response(412, None), ("RISK_CONTROL", "CIRCUIT_BREAK_COOL_DOWN", True))
        self.assertEqual(classify_bili_response(429, None), ("RATE_LIMIT", "BACKOFF_RETRY", True))
        self.assertEqual(classify_bili_response(200, {"code": -101})[0], "AUTH")
        self.assertEqual(classify_bili_response(200, {"code": -352})[0], "RISK_CONTROL")
        self.assertEqual(classify_bili_response(200, {"code": -412})[0], "RISK_CONTROL")
        self.assertEqual(classify_bili_response(200, {"code": -509})[0], "RATE_LIMIT")
        self.assertEqual(classify_bili_response(200, {"code": -799})[0], "RATE_LIMIT")
        self.assertEqual(classify_bili_response(200, {"code": -404})[0], "NOT_FOUND")
        self.assertEqual(classify_bili_response(200, {"code": 62002})[0], "NOT_FOUND")
        self.assertEqual(classify_bili_response(200, {"code": 62004})[0], "NOT_FOUND")
        self.assertEqual(classify_bili_response(200, {"code": 62012})[0], "FORBIDDEN")
        self.assertEqual(classify_bili_response(200, {"code": 0, "data": {"subtitle": {"subtitles": []}}})[0], "EMPTY_SUBTITLE")
        self.assertEqual(classify_bili_response(200, {"code": 0}, subtitle_body="  \n")[0], "EMPTY_SUBTITLE")
        self.assertEqual(classify_bili_response(200, {"code": 0}, subtitle_body="正常正文")[0], "OK")

    def test_circuit_breaker(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sf = Path(td) / "cb.json"
            cb = CooldownCircuitBreaker(sf, default_cooldown_sec=600)
            self.assertEqual(cb.is_open(now=1000.0), (False, 0))
            cb.trip("HTTP 412 SESSDATA=secret123", now=1000.0)
            open_flag, remain = cb.is_open(now=1100.0)
            self.assertTrue(open_flag)
            self.assertGreaterEqual(remain, 500)
            self.assertNotIn("secret123", sf.read_text(encoding="utf-8"))
            self.assertEqual(cb.is_open(now=1700.0), (False, 0))
            cb.reset()
            self.assertFalse(sf.exists())


class TestSubtitleAndAtomic(unittest.TestCase):
    def test_parse_srt_and_compact(self) -> None:
        srt = (
            "1\n00:00:01,000 --> 00:00:04,000\n大家好\n\n"
            "2\n00:00:05,000 --> 00:00:09,000\n今天讲自由度\n\n"
            "3\n00:00:15,000 --> 00:00:19,000\n平面机构计算\n"
        )
        cues = parse_srt(srt)
        self.assertEqual(len(cues), 3)
        lines = cues_to_compact_lines(cues, bucket_sec=10, to_simplified=False)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("[00:01]"))
        self.assertEqual(format_compact_ts(3665), "[1:01:05]")

    def test_parse_bili_json_subtitle(self) -> None:
        raw = json.dumps({"body": [{"from": 1.2, "content": "第一句"}, {"from": 12.8, "content": "第二句"}]})
        cues = parse_bili_json_subtitle(raw)
        self.assertEqual(len(cues), 2)

    def test_chunk_never_exceeds_28k_and_has_sentinel(self) -> None:
        long_lines = [f"[{i // 6:02d}:{(i % 6) * 10:02d}] 第{i}句：机械原理四杆机构传动角与压力角公式推导。" for i in range(2500)]
        chunks = chunk_lines_with_sentinel(
            title="机械原理3小时突击",
            source_id="BV1xx411c7mD",
            lines=long_lines,
            max_chars=28_000,
        )
        self.assertGreaterEqual(len(chunks), 3)
        for fname, body in chunks:
            self.assertLessEqual(len(body), 28_000)
            self.assertIn("=== EOF_CHECK: BV1xx411c7mD_", body)
            self.assertTrue(fname.endswith(".txt"))

    def test_atomic_write_and_duration_check(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            stg = Path(td) / "staging"
            done = Path(td) / "done"
            p = atomic_write_text(stg, done, "demo_BV1.txt", "hello world\n", write_ready_flag=True)
            self.assertTrue(p.exists())
            self.assertTrue((done / "READY_demo_BV1.txt.flag").exists())
            self.assertEqual(list(stg.glob("*.tmp")), [])
        self.assertFalse(check_duration_integrity(360.0, 3600.0))
        self.assertTrue(check_duration_integrity(3500.0, 3600.0))


class TestWorkerEndToEndMock(unittest.TestCase):
    def test_single_instance_lock_prevents_reentry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lf = Path(td) / ".worker.lock"
            with bili_worker.single_instance_lock(lf) as got1:
                self.assertTrue(got1)
                with bili_worker.single_instance_lock(lf) as got2:
                    self.assertFalse(got2)

    def test_worker_processes_inbox_and_isolates_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            dirs = bili_worker.ensure_dirs(base)
            uf = dirs["inbox"] / "20261230_01.url"
            uf.write_text("【机械原理】 https://www.bilibili.com/video/BV1xx411c7mD?from_spmid=abc", encoding="utf-8")

            def fake_yutto(yutto_cmd, clean_url, tmp_out_dir, is_batch=False):
                srt_ok = tmp_out_dir / "P01_自由度.zh-CN.srt"
                srt_ok.write_text("1\n00:00:01,000 --> 00:00:05,000\n公式 F=3n-2PL-PH\n", encoding="utf-8")
                srt_empty = tmp_out_dir / "P02_充电专属.zh-CN.srt"
                srt_empty.write_text("   \n", encoding="utf-8")
                return 0, "", [srt_ok, srt_empty]

            cfg = {"yutto_cmd": "yutto", "max_chars_per_file": 28000, "subtitle_bucket_sec": 10, "to_simplified": False}
            breaker = CooldownCircuitBreaker(dirs["staging"] / ".cb.json", 600)
            with mock.patch.object(bili_worker, "run_yutto_subtitles", side_effect=fake_yutto):
                ok = bili_worker.process_one_url_file(uf, cfg, dirs, breaker)

            self.assertTrue(ok)
            self.assertFalse(uf.exists())
            self.assertTrue((dirs["processed"] / uf.name).exists())
            done_files = list(dirs["done"].glob("*.txt"))
            self.assertEqual(len(done_files), 1)
            text = done_files[0].read_text(encoding="utf-8")
            self.assertIn("F=3n-2PL-PH", text)
            self.assertIn("=== EOF_CHECK:", text)
            manifest = (dirs["failed"] / "failed_manifest.tsv").read_text(encoding="utf-8")
            self.assertIn("P02_充电专属", manifest)

    def test_worker_trips_breaker_on_412(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            dirs = bili_worker.ensure_dirs(base)
            uf = dirs["inbox"] / "20261230_02.url"
            uf.write_text("https://www.bilibili.com/video/BV1xx411c7mD", encoding="utf-8")

            def fake_412(yutto_cmd, clean_url, tmp_out_dir, is_batch=False):
                return 1, "HTTP Error 412: Precondition Failed", []

            cfg = {"yutto_cmd": "yutto", "max_chars_per_file": 28000}
            breaker = CooldownCircuitBreaker(dirs["staging"] / ".cb.json", 600)
            with mock.patch.object(bili_worker, "run_yutto_subtitles", side_effect=fake_412):
                ok = bili_worker.process_one_url_file(uf, cfg, dirs, breaker)

            self.assertFalse(ok)
            self.assertTrue(breaker.is_open()[0])
            self.assertTrue(uf.exists())


class TestReleaseHardening(unittest.TestCase):
    def test_chunk_over_100_chunks_respects_max_chars(self) -> None:
        lines = [f"[{i // 6:02d}:{(i % 6) * 10:02d}] 第{i:03d}行：这是一段用于测试超过一百个分块边界的字幕内容。" for i in range(1200)]
        chunks = chunk_lines_with_sentinel(
            title="超多分块边界回归",
            source_id="BV1xx411c7mD",
            lines=lines,
            max_chars=500,
        )
        self.assertGreaterEqual(len(chunks), 100)
        for fname, body in chunks:
            self.assertLessEqual(len(body), 500, msg=f"{fname} exceeded max_chars")
            self.assertIn("=== EOF_CHECK: BV1xx411c7mD_", body)

    def test_mobile_output_template_avoids_pna(self) -> None:
        src = (ROOT / "mobile" / "bili_mobile.py").read_text(encoding="utf-8")
        self.assertNotIn("P%(playlist_index)03d", src)
        self.assertIn("%(title).40B", src)

    def test_termux_setup_avoids_pip_self_upgrade(self) -> None:
        sh = (ROOT / "mobile" / "setup_termux.sh").read_text(encoding="utf-8")
        self.assertNotIn("pip install --upgrade pip", sh)
        self.assertIn("python-pip", sh)
        self.assertIn("unzip", sh)

    def test_mobile_select_preferred_srt_and_timeout(self) -> None:
        import subprocess
        from mobile import bili_mobile

        picked = bili_mobile.select_preferred_srt([
            Path("BV1xx_demo.ai-zh.srt"),
            Path("BV1xx_demo.zh-CN.srt"),
            Path("BV1xx_demo.zh-Hans.srt"),
        ])
        self.assertEqual([p.name for p in picked], ["BV1xx_demo.zh-Hans.srt"])

        with tempfile.TemporaryDirectory() as td:
            lock_file = Path(td) / ".mobile.lock"
            log_file = Path(td) / "last_run.log"
            with (
                mock.patch.object(bili_mobile, "LOCK_FILE", lock_file),
                mock.patch.object(bili_mobile, "LOG_FILE", log_file),
                mock.patch.object(bili_mobile.shutil, "which", return_value=None),
                mock.patch.object(bili_mobile.sys, "argv", ["bili_mobile.py", "https://www.bilibili.com/video/BV1xx411c7mD"]),
                mock.patch.object(bili_mobile.subprocess, "run", side_effect=subprocess.TimeoutExpired(cmd="yt-dlp", timeout=180)),
            ):
                rc = bili_mobile.main()
            self.assertEqual(rc, 3)
            self.assertIn("超时", log_file.read_text(encoding="utf-8"))

    def test_asr_and_video_slice_cli_help_and_guards(self) -> None:
        import subprocess
        from pc import asr_fallback, video_slice

        for script in (ROOT / "pc" / "asr_fallback.py", ROOT / "pc" / "video_slice.py"):
            proc = subprocess.run(
                [sys.executable, str(script), "--help"],
                shell=False,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)

        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                asr_fallback.split_audio_for_vad(Path(td) / "a.mp4", Path(td) / "out", segment_sec=45)
            with self.assertRaises(ValueError):
                video_slice.compress_and_slice_720p(Path(td) / "v.mp4", Path(td) / "out", fps=10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
