#!/usr/bin/env python3
"""安全工具模块（蓝/红军热修复 v1.1）：
- 日志脱敏、文件名净化（防路径穿越/Windows保留名）
- URL 域名白名单 + 禁 userinfo/反斜杠/非标端口 + 精确 412/-352 风控正则
- 跨平台安全原子写 JSON + 跨进程熔断冷却器
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ALLOWED_HOSTS = frozenset({
    "www.bilibili.com",
    "bilibili.com",
    "m.bilibili.com",
    "space.bilibili.com",
})
SHORT_HOSTS = frozenset({"b23.tv", "b22.top"})

TRACKING_PARAMS = frozenset({
    "from_spmid", "spm_id_from", "h5awaken", "track_id", "vd_source",
    "share_source", "share_medium", "share_plat", "share_session_id",
    "share_tag", "share_times", "share_from", "bbid", "ts", "unique_k",
    "buvid", "from", "seid", "csource", "plat_id", "is_story_h5", "mid",
    "timestamp",
})
KEEP_PARAMS = frozenset({"p", "t", "bvid", "aid", "cid", "season_id", "series_id"})

_WIN_RESERVED = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})

# 严格仅匹配合法 ASCII URL 字符，避免吞入中文文案与标点
_RE_URL_IN_TEXT = re.compile(r"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+", re.IGNORECASE)
_RE_BV = re.compile(r"/(BV[0-9A-Za-z]{10})(?:/|$)")
_RE_AV = re.compile(r"/(av\d+)(?:/|$)", re.IGNORECASE)
_RE_EP = re.compile(r"/bangumi/play/(ep\d+)(?:/|$)", re.IGNORECASE)
_RE_SECRET = re.compile(
    r"(SESSDATA|bili_jct|DedeUserID|refresh_token|access_token|client_secret|buvid3|buvid4)"
    r"(\s*[=:]\s*)([^\s;&,\"'\}]+)",
    re.IGNORECASE,
)
# 精确边界锚定风控正则，杜绝 BV1412 / 04:12 / 412 bytes 误判熔断
_RE_RISK_412_352 = re.compile(
    r"(?:HTTP/\d(?:\.\d)?\s+412\b|\bHTTP\s*(?:Error)?\s*412\b|"
    r"\b412\s+Precondition\s+Failed\b|"
    r"""\b(?:code|status(?:_code)?)["']?\s*[:=]\s*(?:412|-352)\b)""",
    re.IGNORECASE,
)


def is_risk_control_error(err_text: str) -> bool:
    """精确判定错误日志中是否真正触发 HTTP 412 或业务码 -352 风控。"""
    if not err_text:
        return False
    return bool(_RE_RISK_412_352.search(err_text))


def redact_secrets(text: str) -> str:
    """对日志或错误输出中的敏感 Cookie / Token 做脱敏处理。"""
    if not text:
        return ""
    return _RE_SECRET.sub(r"\1\2***REDACTED***", text)


def sanitize_filename(name: str, max_len: int = 80) -> str:
    """严格净化文件名，杜绝路径穿越（.. / 斜杠）与 Windows 非法字符/保留名。"""
    cleaned = name.replace("\\", "_").replace("/", "_")
    cleaned = re.sub(r'[<>:"|?*\x00-\x1f]', "_", cleaned)
    cleaned = cleaned.replace("..", "_")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._")
    if not cleaned:
        cleaned = "untitled"
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" ._")
    if cleaned.split(".")[0].upper() in _WIN_RESERVED:
        cleaned = f"_{cleaned}"
    return cleaned


def safe_resolve_child(base_dir: Path, filename: str) -> Path:
    """确保目标文件严格为 base_dir 的直接子项，拦截空名、`.`、`..`、斜杠、冒号及保留名。"""
    if not filename or filename in (".", ".."):
        raise ValueError("非法文件名（空或当前/上级目录）")
    if any(sep in filename for sep in ("/", "\\", ":", "\x00")):
        raise ValueError(f"非法文件名（含路径分隔符或控制符）: {filename}")
    if filename.endswith((".", " ")) or filename.split(".")[0].upper() in _WIN_RESERVED:
        raise ValueError(f"非法或不安全的 Windows 文件名: {filename}")
    base_resolved = base_dir.resolve()
    target = (base_resolved / filename).resolve()
    if target == base_resolved:
        raise ValueError("目标路径不能等于基目录本身")
    try:
        target.relative_to(base_resolved)
    except ValueError as exc:
        raise ValueError(f"检测到非法路径穿越: {filename}") from exc
    return target


def validate_url_host(url: str, allowed_hosts: frozenset[str]) -> str:
    """强制校验 URL：禁止控制字符/反斜杠/userinfo/非标端口，且域名必须命中白名单。"""
    s = (url or "").strip()
    if not s or any(ch in s for ch in ("\r", "\n", "\x00", "\\")):
        raise ValueError("URL 含非法控制字符或反斜杠")
    p = urllib.parse.urlsplit(s)
    if p.scheme not in {"http", "https"}:
        raise ValueError(f"不支持的协议: {p.scheme}")
    if p.username is not None or p.password is not None:
        raise ValueError("禁止在 URL 中包含 userinfo (@)")
    if p.port not in (None, 80, 443):
        raise ValueError(f"禁止非标准端口: {p.port}")
    host = (p.hostname or "").lower()
    if host not in allowed_hosts:
        raise ValueError(f"域名不在白名单内: {host}")
    return s


def extract_first_bili_url(raw_text: str) -> Optional[str]:
    """从 B 站 App 分享文案中提取首个合法 B 站链接（拒收带 userinfo 的伪造链接）。"""
    if not raw_text:
        return None
    for m in _RE_URL_IN_TEXT.finditer(raw_text):
        candidate = m.group(0).rstrip(".,;!?)'")
        try:
            validate_url_host(candidate, ALLOWED_HOSTS | SHORT_HOSTS)
            return candidate
        except ValueError:
            continue
    return None


@dataclass
class CleanedURL:
    kind: str  # BV | av | ep | collection | short | invalid_activity | invalid_host | invalid_unknown
    canonical_id: Optional[str]
    clean_url: str
    stripped_params: List[str]
    kept_params: Dict[str, str]
    reason: str = ""


def clean_bili_url(raw_url: str, short_link_map: Optional[Dict[str, str]] = None) -> CleanedURL:
    """校验域名白名单、userinfo、端口、反斜杠，剥离追踪参数并识别资源类型。"""
    url = (raw_url or "").strip()
    if not url:
        return CleanedURL("invalid_unknown", None, "", [], {}, "empty url")
    if any(ch in url for ch in ("\r", "\n", "\x00", "\\")):
        return CleanedURL("invalid_unknown", None, "", [], {}, "control/backslash char in url")

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        return CleanedURL("invalid_host", None, url, [], {}, f"disallowed scheme: {parsed.scheme}")
    if parsed.username is not None or parsed.password is not None:
        return CleanedURL("invalid_host", None, url, [], {}, "userinfo forbidden")
    if parsed.port not in (None, 80, 443):
        return CleanedURL("invalid_host", None, url, [], {}, f"disallowed port: {parsed.port}")
    host = (parsed.hostname or "").lower()

    if host in SHORT_HOSTS:
        lookup_key = f"https://{host}{parsed.path}"
        target = None
        if short_link_map:
            target = short_link_map.get(url) or short_link_map.get(lookup_key)
        if not target:
            return CleanedURL("short", None, lookup_key, [], {}, "short link needs 302 resolution")
        url = target.strip()
        try:
            validate_url_host(url, ALLOWED_HOSTS)
        except ValueError as exc:
            return CleanedURL("invalid_host", None, url, [], {}, str(exc))
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()

    if host not in ALLOWED_HOSTS:
        return CleanedURL("invalid_host", None, url, [], {}, f"disallowed host: {host}")

    q_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    stripped: List[str] = []
    kept: Dict[str, str] = {}
    for k, v in q_pairs:
        kl = k.lower()
        if kl in TRACKING_PARAMS or kl not in KEEP_PARAMS:
            stripped.append(k)
        else:
            kept[kl] = v

    path = parsed.path
    path_l = path.lower()
    if any(seg in path_l for seg in ("/blackboard/", "/activity/", "/festival/", "/topic/")):
        return CleanedURL(
            "invalid_activity",
            None,
            urllib.parse.urlunsplit(("https", host, path, "", "")),
            stripped,
            kept,
            "activity/blackboard page is not a video resource",
        )

    if "/lists/" in path_l or "collectiondetail" in path_l or "seriesdetail" in path_l:
        m_list = re.search(r"/lists/(\d+)", path, re.IGNORECASE)
        cid = (
            f"list:{m_list.group(1)}"
            if m_list
            else kept.get("season_id") or kept.get("series_id") or "collection"
        )
        clean_q = urllib.parse.urlencode(sorted(kept.items()))
        return CleanedURL(
            "collection",
            cid,
            urllib.parse.urlunsplit(("https", host, path.rstrip("/"), clean_q, "")),
            stripped,
            kept,
            "matched collection/list",
        )

    m_ep = _RE_EP.search(path)
    if m_ep:
        ep_id = m_ep.group(1).lower()
        clean_q = urllib.parse.urlencode(sorted(kept.items()))
        return CleanedURL(
            "ep",
            ep_id,
            urllib.parse.urlunsplit(("https", "www.bilibili.com", f"/bangumi/play/{ep_id}", clean_q, "")),
            stripped,
            kept,
            "matched bangumi/ep",
        )

    m_bv = _RE_BV.search(path)
    if m_bv:
        bvid = m_bv.group(1)
        clean_q = urllib.parse.urlencode(sorted(kept.items()))
        return CleanedURL(
            "BV",
            bvid,
            urllib.parse.urlunsplit(("https", "www.bilibili.com", f"/video/{bvid}", clean_q, "")),
            stripped,
            kept,
            "matched BV",
        )

    m_av = _RE_AV.search(path)
    if m_av:
        avid = m_av.group(1).lower()
        clean_q = urllib.parse.urlencode(sorted(kept.items()))
        return CleanedURL(
            "av",
            avid,
            urllib.parse.urlunsplit(("https", "www.bilibili.com", f"/video/{avid}", clean_q, "")),
            stripped,
            kept,
            "matched av",
        )

    return CleanedURL(
        "invalid_unknown",
        None,
        urllib.parse.urlunsplit(("https", host, path, "", "")),
        stripped,
        kept,
        "no recognized BV/av/ep/collection pattern",
    )


def classify_bili_response(
    http_status: int,
    payload: Optional[Dict[str, object]],
    subtitle_body: Optional[str] = None,
) -> Tuple[str, str, bool]:
    if http_status == 412:
        return ("RISK_CONTROL", "CIRCUIT_BREAK_COOL_DOWN", True)
    if http_status == 429:
        return ("RATE_LIMIT", "BACKOFF_RETRY", True)
    if http_status != 200 or not isinstance(payload, dict):
        return ("UNKNOWN_ERROR", "MANUAL_CHECK", False)

    code = payload.get("code")
    if code == -101:
        return ("AUTH", "REFRESH_COOKIE", False)
    if code in {-352, -412}:
        return ("RISK_CONTROL", "CIRCUIT_BREAK_COOL_DOWN", True)
    if code in {-509, -799}:
        return ("RATE_LIMIT", "BACKOFF_RETRY", True)
    if code == -403:
        return ("FORBIDDEN", "SKIP_OR_LOGIN", False)
    if code in {-404, 62002, 62004}:
        return ("NOT_FOUND", "SKIP_PERMANENT", False)
    if code == 62012:
        return ("FORBIDDEN", "SKIP_PERMANENT", False)
    if code == 0:
        data = payload.get("data")
        if isinstance(data, dict):
            sub_block = data.get("subtitle")
            if isinstance(sub_block, dict):
                sub_list = sub_block.get("subtitles")
                if sub_list is not None and len(sub_list) == 0:
                    return ("EMPTY_SUBTITLE", "FALLBACK_ASR", False)
        if subtitle_body is not None and not subtitle_body.strip():
            return ("EMPTY_SUBTITLE", "FALLBACK_ASR", False)
        return ("OK", "PROCEED", False)
    return ("UNKNOWN_ERROR", "MANUAL_CHECK", False)


def atomic_write_json(path: Path, data: Dict[str, object], retries: int = 3) -> None:
    """使用独立 mkstemp 临时文件 + Windows PermissionError 重试的原子 JSON 写入。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        for i in range(retries):
            try:
                os.replace(tmp_name, path)
                return
            except PermissionError:
                if i == retries - 1:
                    raise
                time.sleep(0.1 * (i + 1))
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


class CooldownCircuitBreaker:
    """持久化风控冷却熔断器（独立临时文件写入，杜绝多进程竞态损坏）。"""

    def __init__(self, state_file: Path, default_cooldown_sec: int = 600) -> None:
        self.state_file = state_file
        self.default_cooldown_sec = default_cooldown_sec

    def _read_state(self) -> Dict[str, object]:
        if not self.state_file.exists():
            return {}
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def is_open(self, now: Optional[float] = None) -> Tuple[bool, int]:
        now_ts = time.time() if now is None else now
        state = self._read_state()
        until = float(state.get("cooldown_until", 0.0) or 0.0)
        if until > now_ts:
            return (True, int(until - now_ts) + 1)
        return (False, 0)

    def trip(self, reason: str, cooldown_sec: Optional[int] = None, now: Optional[float] = None) -> float:
        now_ts = time.time() if now is None else now
        dur = self.default_cooldown_sec if cooldown_sec is None else max(1, int(cooldown_sec))
        until = now_ts + dur
        payload: Dict[str, object] = {
            "cooldown_until": until,
            "tripped_at": now_ts,
            "reason": redact_secrets(reason)[:200],
        }
        atomic_write_json(self.state_file, payload)
        return until

    def reset(self) -> None:
        if self.state_file.exists():
            try:
                self.state_file.unlink()
            except OSError:
                pass
