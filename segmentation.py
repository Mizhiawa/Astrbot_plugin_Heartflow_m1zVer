"""拟人化消息分段、文本清洗与模拟打字节拍。

核心特性：
1. 保护代码块、行内代码、URL 与成对引号/括号内部不被强行切碎。
2. 支持清理并解析 LLM 自主分段控制符（兼容 private_companion 与通用标记）。
3. 合并过短碎片、可选去除句末机械句号，并限制单条回复最大分段数。
4. 支持优先复用 private_companion / AstrBot 的分段规则并在异常时平滑降级。
"""

from __future__ import annotations

import math
import random
import re
from typing import Any

COMPANION_SPLIT_MARKER = "<<PRIVATE_COMPANION_SPLIT>>"
HEARTFLOW_SPLIT_MARKER = "<<SPLIT>>"

_CONTROL_MARKER_RE = re.compile(
    r"(?:<<\s*(?:PRIVATE\s*_\s*COMPANION\s*_\s*)?SPLIT\s*>>"
    r"|&lt;&lt;\s*(?:PRIVATE_COMPANION_)?SPLIT\s*&gt;&gt;"
    r"|\{\{\s*split_marker\s*\}\})",
    re.IGNORECASE,
)
_PIPE_SPLIT_RE = re.compile(r"\s*\|\|\|\s*")
_URL_RE = re.compile(r"https?://[^\s<>\"'）)】」』]+", re.IGNORECASE)
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?…~～])\s*")
_ONLY_PUNCT_RE = re.compile(r"^[\s，。！？、；：,.!?;:~～…·\-—]+$")
_SOFT_PREFIX_WORDS = frozenset(
    {
        "啊",
        "嗯",
        "呃",
        "额",
        "哦",
        "噢",
        "哈",
        "哈哈",
        "哈哈哈",
        "笑死",
        "草",
        "噗",
        "欸",
        "诶",
        "哎",
        "诶嘿",
        "卧槽",
        "我靠",
        "好家伙",
        "嘶",
        "emmm",
        "emm",
        "hhh",
    }
)
_BRACKET_PAIRS = {
    "(": ")",
    "（": "）",
    "[": "]",
    "【": "】",
    "{": "}",
    "「": "」",
    "『": "』",
    "《": "》",
}
_BRACKET_CLOSERS = {v: k for k, v in _BRACKET_PAIRS.items()}
_QUOTE_PAIRS = {
    "“": "”",
    "‘": "’",
    '"': '"',
    "'": "'",
}


def sanitize_control_tokens(text: Any) -> str:
    """移除残留分段控制符，避免暴露到群聊正文。"""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw:
        return ""
    cleaned = _CONTROL_MARKER_RE.sub("", raw)
    cleaned = _PIPE_SPLIT_RE.sub("\n", cleaned)
    lines = [line.rstrip() for line in cleaned.split("\n")]
    return "\n".join(lines).strip()


def _protect_spans(text: str) -> tuple[str, list[tuple[str, str]]]:
    """保护代码块、行内代码、URL 以及成对引号/括号内部不被切分。"""
    replacements: list[tuple[str, str]] = []

    def _stash(match: re.Match[str]) -> str:
        token = f"\x00HFPROT{len(replacements)}\x00"
        replacements.append((token, match.group(0)))
        return token

    protected = _FENCED_CODE_RE.sub(_stash, text)
    protected = _INLINE_CODE_RE.sub(_stash, protected)
    protected = _URL_RE.sub(_stash, protected)

    # 保护成对引号与括号，防止把引文或括注从中间劈成两个气泡
    out: list[str] = []
    buf: list[str] = []
    stack: list[str] = []

    def _flush_protected() -> None:
        nonlocal buf
        chunk = "".join(buf)
        buf = []
        if not chunk:
            return
        token = f"\x00HFPROT{len(replacements)}\x00"
        replacements.append((token, chunk))
        out.append(token)

    for ch in protected:
        if stack:
            buf.append(ch)
            expected = stack[-1]
            if ch == expected:
                stack.pop()
                if not stack:
                    _flush_protected()
            elif ch in _BRACKET_PAIRS:
                stack.append(_BRACKET_PAIRS[ch])
            continue

        if ch in _BRACKET_PAIRS:
            stack.append(_BRACKET_PAIRS[ch])
            buf = [ch]
        elif ch in _QUOTE_PAIRS:
            stack.append(_QUOTE_PAIRS[ch])
            buf = [ch]
        else:
            out.append(ch)

    # 若引号/括号未闭合，按普通字符原样放回，避免吞字
    if buf:
        out.append("".join(buf))

    return "".join(out), replacements


def _restore_spans(text: str, replacements: list[tuple[str, str]]) -> str:
    restored = text
    # 逆序恢复，保证嵌套占位也能完整还原
    for token, original in reversed(replacements):
        restored = restored.replace(token, original)
    return restored


def _split_explicit_markers(text: str) -> tuple[list[str], bool]:
    """如果文本中显式包含分段控制符，先按控制符拆开。"""
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return [], False
    if _CONTROL_MARKER_RE.search(normalized):
        parts = [p.strip() for p in _CONTROL_MARKER_RE.split(normalized) if p.strip()]
        if len(parts) >= 2:
            return parts, True
        return ([parts[0]] if parts else []), False
    if "|||" in normalized:
        parts = [p.strip() for p in _PIPE_SPLIT_RE.split(normalized) if p.strip()]
        if len(parts) >= 2:
            return parts, True
    return [normalized], False


def clean_segment_text(
    segment: str,
    *,
    strip_trailing_period: bool = True,
    cleanup_regex: str = "",
) -> str:
    text = sanitize_control_tokens(segment).strip()
    if not text:
        return ""
    if cleanup_regex:
        try:
            candidate = re.sub(cleanup_regex, "", text).strip()
            if candidate:
                text = candidate
        except re.error:
            pass
    if strip_trailing_period:
        # 仅去掉末尾单个中文句号（保留省略号 …… / ... / 感叹号 / 问号 / 波浪号）
        if text.endswith("。") and not text.endswith("。。"):
            candidate = text[:-1].rstrip()
            if candidate:
                text = candidate
    return text


_clean_segment_text = clean_segment_text


def _merge_short_segments(
    segments: list[str],
    *,
    min_segment_chars: int = 5,
    max_segments: int = 3,
) -> list[str]:
    if len(segments) <= 1:
        return segments

    merged: list[str] = []
    for seg in segments:
        seg = seg.strip()
        if not seg:
            continue
        if not merged:
            merged.append(seg)
            continue

        prev = merged[-1]
        prev_plain = re.sub(r"[，。！？!?~～…\s]+", "", prev).lower()
        seg_plain = re.sub(r"[，。！？!?~～…\s]+", "", seg).lower()

        # 纯标点直接粘到前一条
        if _ONLY_PUNCT_RE.match(seg):
            merged[-1] = prev + seg
            continue

        # 过短碎片优先合并，除非前一条是常见独立感叹/起手词且后一条较长
        if len(seg_plain) < min_segment_chars:
            if prev_plain in _SOFT_PREFIX_WORDS and len(seg_plain) >= 3:
                merged.append(seg)
            else:
                sep = "" if re.search(r"[，。！？!?~～…、；：]$", prev) else " "
                merged[-1] = f"{prev}{sep}{seg}".strip()
            continue

        if len(prev_plain) < min_segment_chars and prev_plain not in _SOFT_PREFIX_WORDS:
            sep = "" if re.search(r"[，。！？!?~～…、；：]$", prev) else " "
            merged[-1] = f"{prev}{sep}{seg}".strip()
            continue

        merged.append(seg)

    # 超出最大段数时，优先合并相邻最短的两段，保持节奏自然
    while len(merged) > max_segments:
        best_idx = 0
        best_len = float("inf")
        for i in range(len(merged) - 1):
            pair_len = len(merged[i]) + len(merged[i + 1])
            if pair_len < best_len:
                best_len = pair_len
                best_idx = i
        left, right = merged[best_idx], merged[best_idx + 1]
        sep = "" if re.search(r"[，。！？!?~～…、；：]$", left) else " "
        merged[best_idx] = f"{left}{sep}{right}".strip()
        del merged[best_idx + 1]

    return merged


def split_reply_text(
    text: str,
    *,
    enable_segmentation: bool = True,
    max_segments: int = 3,
    min_segment_chars: int = 5,
    max_total_chars_for_split: int = 260,
    strip_trailing_period: bool = True,
    split_regex: str = "",
    cleanup_regex: str = "",
) -> list[str]:
    """将单条回复文本按真人聊天习惯拆分为自然气泡列表。"""
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []

    max_segments = max(1, min(8, int(max_segments)))
    min_segment_chars = max(1, min(30, int(min_segment_chars)))

    # 1. 先检查显式控制符分段
    explicit_parts, has_explicit = _split_explicit_markers(normalized)
    if not enable_segmentation:
        cleaned = _clean_segment_text(
            " ".join(explicit_parts) if has_explicit else normalized,
            strip_trailing_period=strip_trailing_period,
            cleanup_regex=cleanup_regex,
        )
        return [cleaned] if cleaned else []

    if has_explicit:
        cleaned_parts = [
            _clean_segment_text(
                part,
                strip_trailing_period=strip_trailing_period,
                cleanup_regex=cleanup_regex,
            )
            for part in explicit_parts
        ]
        cleaned_parts = [p for p in cleaned_parts if p]
        if not cleaned_parts:
            return []
        return _merge_short_segments(
            cleaned_parts,
            min_segment_chars=1,
            max_segments=max_segments,
        )

    # 2. 含多行代码块或超长科普文本时，不做机械乱拆
    if "```" in normalized or "~~~" in normalized:
        cleaned = _clean_segment_text(
            normalized,
            strip_trailing_period=False,
            cleanup_regex=cleanup_regex,
        )
        return [cleaned] if cleaned else []

    if max_total_chars_for_split > 0 and len(normalized) > max_total_chars_for_split:
        # 超长内容仅按自然空行/换行轻拆，避免把长解释拆成碎片
        lines = [line.strip() for line in normalized.split("\n") if line.strip()]
        if len(lines) <= 1:
            cleaned = _clean_segment_text(
                normalized,
                strip_trailing_period=strip_trailing_period,
                cleanup_regex=cleanup_regex,
            )
            return [cleaned] if cleaned else []
        cleaned_lines = [
            _clean_segment_text(
                line,
                strip_trailing_period=strip_trailing_period,
                cleanup_regex=cleanup_regex,
            )
            for line in lines
        ]
        return _merge_short_segments(
            [p for p in cleaned_lines if p],
            min_segment_chars=min_segment_chars,
            max_segments=max_segments,
        )

    # 3. 保护引号/括号/URL/行内代码，再按换行和自然句末标点切分
    protected, replacements = _protect_spans(normalized)

    custom_pattern: re.Pattern[str] | None = None
    if split_regex:
        try:
            custom_pattern = re.compile(split_regex)
        except re.error:
            custom_pattern = None

    raw_chunks: list[str] = []
    for line in protected.split("\n"):
        line = line.strip()
        if not line:
            continue
        if custom_pattern is not None:
            # 若自定义正则带捕获组或匹配分隔符，按 findall/split 安全拆句
            parts = [p.strip() for p in custom_pattern.findall(line) if isinstance(p, str) and p.strip()]
            if not parts:
                parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(line) if p.strip()]
        else:
            parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(line) if p.strip()]
        raw_chunks.extend(parts)

    restored = [_restore_spans(chunk, replacements) for chunk in raw_chunks]
    cleaned = [
        _clean_segment_text(
            chunk,
            strip_trailing_period=strip_trailing_period,
            cleanup_regex=cleanup_regex,
        )
        for chunk in restored
    ]
    cleaned = [c for c in cleaned if c]
    if not cleaned:
        return []

    return _merge_short_segments(
        cleaned,
        min_segment_chars=min_segment_chars,
        max_segments=max_segments,
    )


def calc_typing_delay(
    next_text: str,
    *,
    min_delay: float = 0.8,
    max_delay: float = 3.2,
    jitter: float = 0.35,
) -> float:
    """根据下一条气泡的字数模拟真人打字停顿（秒）。"""
    min_delay = max(0.0, float(min_delay))
    max_delay = max(min_delay, float(max_delay))
    if max_delay <= 0.0:
        return 0.0

    text = str(next_text or "").strip()
    if all(ord(ch) < 128 for ch in text):
        units = max(1, len(text.split()))
    else:
        units = max(1, len(re.sub(r"\s+", "", text)))

    # 对数打字曲线：短句 ~0.9s，中句 ~1.6-2.2s，长句封顶 max_delay
    base = 0.55 + math.log(units + 1.0, 1.85) * 0.42
    delta = random.uniform(-jitter, jitter) if jitter > 0 else 0.0
    return max(min_delay, min(max_delay, base + delta))
