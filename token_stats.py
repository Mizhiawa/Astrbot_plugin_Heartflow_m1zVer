"""Heartflow 轻量级 Token 消耗统计模块。

特性：
1. 兼容 AstrBot 4.x TokenUsage (input_other/input_cached/output)、
   OpenAI/DeepSeek (prompt_tokens/completion_tokens/cached_tokens)、
   Anthropic (input_tokens/output_tokens/cache_read_input_tokens) 与
   Gemini (prompt_token_count/candidates_token_count) 等多种返回结构。
2. 当底层提供商未返回 usage 字段时，自动按中英文字符启发式估算并标记为估算调用。
3. 支持按总计、按日（保留近 30 天）、按用途（判断/回复/人格压缩）、按模型、按群聊统计，
   并支持基于原子写入的轻量级 JSON 持久化（可选，无路径时纯内存运行）。
"""

from __future__ import annotations

import datetime
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astrbot.api import logger

_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_MAX_DAILY_DAYS = 30
_MAX_TRACKED_CHATS = 200
_MAX_TRACKED_MODELS = 100

CATEGORY_LABELS: dict[str, str] = {
    "judge": "小模型看群评估",
    "reply": "主模型主动回复",
    "summarize": "人格提示词压缩",
}


def _safe_nonneg_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return max(0, parsed)


def _get_field(obj: Any, key: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def estimate_text_tokens(text: str) -> int:
    """无第三方依赖的中英文启发式 Token 估算。"""
    s = str(text or "")
    if not s:
        return 0
    cjk_count = len(_CJK_RE.findall(s))
    other_count = max(0, len(s) - cjk_count)
    return max(1, int(round(cjk_count * 0.85 + other_count * 0.30)))


@dataclass
class ExtractedUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    estimated: bool = False
    model: str = ""


def _parse_usage_object(usage_obj: Any) -> ExtractedUsage | None:
    """从 AstrBot TokenUsage / OpenAI / Anthropic / Gemini usage 对象中提取精确用量。"""
    if usage_obj is None:
        return None

    # 1. AstrBot 4.x TokenUsage: input_other + input_cached + output
    input_other = _safe_nonneg_int(_get_field(usage_obj, "input_other"))
    input_cached = _safe_nonneg_int(_get_field(usage_obj, "input_cached"))
    output_val = _safe_nonneg_int(_get_field(usage_obj, "output"))
    if input_other is not None or input_cached is not None or output_val is not None:
        prompt = (input_other or 0) + (input_cached or 0)
        completion = output_val or 0
        total = _safe_nonneg_int(_get_field(usage_obj, "total"))
        if total is None or total < prompt + completion:
            total = prompt + completion
        if total > 0 or prompt > 0 or completion > 0:
            return ExtractedUsage(
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_tokens=total,
                cached_tokens=min(prompt, input_cached or 0),
                estimated=False,
            )

    # 2. OpenAI / DeepSeek / OpenAI 兼容格式
    prompt_tokens = _safe_nonneg_int(_get_field(usage_obj, "prompt_tokens"))
    completion_tokens = _safe_nonneg_int(_get_field(usage_obj, "completion_tokens"))
    total_tokens = _safe_nonneg_int(_get_field(usage_obj, "total_tokens"))
    if (
        prompt_tokens is not None
        or completion_tokens is not None
        or total_tokens is not None
    ):
        prompt = prompt_tokens or 0
        completion = completion_tokens or 0
        total = total_tokens if total_tokens is not None else (prompt + completion)
        if total == 0 and (prompt > 0 or completion > 0):
            total = prompt + completion

        cached = 0
        details = _get_field(usage_obj, "prompt_tokens_details")
        if details is not None:
            cached = _safe_nonneg_int(_get_field(details, "cached_tokens")) or 0
        if cached == 0:
            cached = (
                _safe_nonneg_int(_get_field(usage_obj, "prompt_cache_hit_tokens"))
                or _safe_nonneg_int(_get_field(usage_obj, "cached_tokens"))
                or 0
            )
        if total > 0 or prompt > 0 or completion > 0:
            return ExtractedUsage(
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_tokens=total,
                cached_tokens=min(prompt, cached),
                estimated=False,
            )

    # 3. Anthropic 格式
    anth_in = _safe_nonneg_int(_get_field(usage_obj, "input_tokens"))
    anth_out = _safe_nonneg_int(_get_field(usage_obj, "output_tokens"))
    if anth_in is not None or anth_out is not None:
        cache_read = (
            _safe_nonneg_int(_get_field(usage_obj, "cache_read_input_tokens")) or 0
        )
        cache_create = (
            _safe_nonneg_int(_get_field(usage_obj, "cache_creation_input_tokens")) or 0
        )
        prompt = (anth_in or 0) + cache_read + cache_create
        completion = anth_out or 0
        total = prompt + completion
        if total > 0:
            return ExtractedUsage(
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_tokens=total,
                cached_tokens=min(prompt, cache_read),
                estimated=False,
            )

    # 4. Gemini usage_metadata 格式
    gem_in = _safe_nonneg_int(_get_field(usage_obj, "prompt_token_count"))
    gem_out = _safe_nonneg_int(_get_field(usage_obj, "candidates_token_count"))
    gem_total = _safe_nonneg_int(_get_field(usage_obj, "total_token_count"))
    if gem_in is not None or gem_out is not None or gem_total is not None:
        prompt = gem_in or 0
        completion = gem_out or 0
        total = gem_total if gem_total is not None else (prompt + completion)
        cached = (
            _safe_nonneg_int(_get_field(usage_obj, "cached_content_token_count")) or 0
        )
        if total > 0 or prompt > 0 or completion > 0:
            return ExtractedUsage(
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_tokens=total,
                cached_tokens=min(prompt, cached),
                estimated=False,
            )

    return None


def extract_llm_usage(
    response: Any,
    *,
    prompt_text: str = "",
    system_prompt: str = "",
    completion_text: str = "",
    fallback_model: str = "",
) -> ExtractedUsage:
    """从 AstrBot LLMResponse 提取真实 Token 用量，缺失时回退为字符启发式估算。"""
    raw_completion = getattr(response, "raw_completion", None)
    model_name = ""
    for candidate in (
        _get_field(raw_completion, "model"),
        _get_field(response, "model"),
        fallback_model,
    ):
        if isinstance(candidate, str) and candidate.strip():
            model_name = candidate.strip()
            break

    for usage_source in (
        getattr(response, "usage", None),
        _get_field(raw_completion, "usage"),
        _get_field(raw_completion, "usage_metadata"),
    ):
        parsed = _parse_usage_object(usage_source)
        if parsed is not None:
            parsed.model = model_name
            return parsed

    # 底层未返回 usage 时降级估算
    in_text = f"{system_prompt}\n{prompt_text}" if system_prompt else prompt_text
    out_text = completion_text or str(getattr(response, "completion_text", "") or "")
    est_prompt = estimate_text_tokens(in_text)
    est_completion = estimate_text_tokens(out_text)
    return ExtractedUsage(
        prompt_tokens=est_prompt,
        completion_tokens=est_completion,
        total_tokens=est_prompt + est_completion,
        cached_tokens=0,
        estimated=True,
        model=model_name,
    )


def format_token_count(count: int) -> str:
    """将 Token 数量格式化为易读字符串（如 1.25万 / 856）。"""
    n = max(0, int(count or 0))
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 10_000:
        return f"{n / 10_000:.2f}万"
    return f"{n:,}"


@dataclass
class TokenBucket:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    estimated_calls: int = 0

    def add(self, usage: ExtractedUsage) -> None:
        self.calls += 1
        self.prompt_tokens += max(0, usage.prompt_tokens)
        self.completion_tokens += max(0, usage.completion_tokens)
        self.total_tokens += max(0, usage.total_tokens)
        self.cached_tokens += max(0, usage.cached_tokens)
        if usage.estimated:
            self.estimated_calls += 1

    def to_dict(self) -> dict[str, int]:
        return {
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cached_tokens": self.cached_tokens,
            "estimated_calls": self.estimated_calls,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "TokenBucket":
        if not isinstance(data, dict):
            return cls()
        return cls(
            calls=_safe_nonneg_int(data.get("calls")) or 0,
            prompt_tokens=_safe_nonneg_int(data.get("prompt_tokens")) or 0,
            completion_tokens=_safe_nonneg_int(data.get("completion_tokens")) or 0,
            total_tokens=_safe_nonneg_int(data.get("total_tokens")) or 0,
            cached_tokens=_safe_nonneg_int(data.get("cached_tokens")) or 0,
            estimated_calls=_safe_nonneg_int(data.get("estimated_calls")) or 0,
        )

    def format_brief(self) -> str:
        base = (
            f"{format_token_count(self.total_tokens)} "
            f"(输入 {format_token_count(self.prompt_tokens)} / 输出 {format_token_count(self.completion_tokens)} / {self.calls}次)"
        )
        extras: list[str] = []
        if self.cached_tokens > 0:
            extras.append(f"缓存命中 {format_token_count(self.cached_tokens)}")
        if self.estimated_calls > 0:
            extras.append(f"含估算 {self.estimated_calls}次")
        if extras:
            base += f" [{', '.join(extras)}]"
        return base


class TokenUsageTracker:
    """心流插件 Token 消耗统计器（支持按总计/日/用途/模型/群聊聚合与轻量持久化）。"""

    def __init__(
        self,
        storage_path: Path | str | None = None,
        *,
        save_interval_seconds: float = 15.0,
    ) -> None:
        self._storage_path = Path(storage_path) if storage_path else None
        self._save_interval = max(0.0, float(save_interval_seconds))
        self._last_saved_at = 0.0
        self._dirty = False

        self.started_at: float = time.time()
        self.total = TokenBucket()
        self.daily: dict[str, TokenBucket] = {}
        self.by_category: dict[str, TokenBucket] = {}
        self.by_model: dict[str, TokenBucket] = {}
        self.by_chat: dict[str, TokenBucket] = {}

        if self._storage_path is not None:
            self.load()

    @staticmethod
    def _today_key(now: float | None = None) -> str:
        dt = (
            datetime.datetime.fromtimestamp(now)
            if now is not None
            else datetime.datetime.now()
        )
        return dt.strftime("%Y-%m-%d")

    def record(
        self,
        *,
        category: str,
        usage: ExtractedUsage,
        chat_key: str = "",
        model_label: str = "",
        now: float | None = None,
    ) -> None:
        cat = str(category or "other").strip() or "other"
        day_key = self._today_key(now)
        model_key = str(model_label or usage.model or "unknown").strip()[:80] or "unknown"
        chat = str(chat_key or "").strip()[:120]

        self.total.add(usage)
        self.daily.setdefault(day_key, TokenBucket()).add(usage)
        self.by_category.setdefault(cat, TokenBucket()).add(usage)
        self.by_model.setdefault(model_key, TokenBucket()).add(usage)
        if chat:
            self.by_chat.setdefault(chat, TokenBucket()).add(usage)

        self._prune_maps()
        self._dirty = True
        self._maybe_save()

    def _prune_maps(self) -> None:
        if len(self.daily) > _MAX_DAILY_DAYS:
            for old_day in sorted(self.daily.keys())[:-_MAX_DAILY_DAYS]:
                self.daily.pop(old_day, None)
        if len(self.by_chat) > _MAX_TRACKED_CHATS:
            keep = sorted(
                self.by_chat.items(),
                key=lambda kv: kv[1].total_tokens,
                reverse=True,
            )[:_MAX_TRACKED_CHATS]
            self.by_chat = dict(keep)
        if len(self.by_model) > _MAX_TRACKED_MODELS:
            keep = sorted(
                self.by_model.items(),
                key=lambda kv: kv[1].total_tokens,
                reverse=True,
            )[:_MAX_TRACKED_MODELS]
            self.by_model = dict(keep)

    def get_today_bucket(self, now: float | None = None) -> TokenBucket:
        return self.daily.get(self._today_key(now), TokenBucket())

    def get_chat_bucket(self, chat_key: str) -> TokenBucket:
        key = str(chat_key or "").strip()[:120]
        return self.by_chat.get(key, TokenBucket())

    def reset(self) -> None:
        self.started_at = time.time()
        self.total = TokenBucket()
        self.daily.clear()
        self.by_category.clear()
        self.by_model.clear()
        self.by_chat.clear()
        self._dirty = True
        self.save(force=True)

    def _maybe_save(self) -> None:
        if self._storage_path is None or not self._dirty:
            return
        now = time.time()
        if self._save_interval <= 0.0 or now - self._last_saved_at >= self._save_interval:
            self.save(force=True)

    def save(self, *, force: bool = False) -> bool:
        if self._storage_path is None:
            return False
        if not force and not self._dirty:
            return False
        payload = {
            "version": 1,
            "started_at": self.started_at,
            "total": self.total.to_dict(),
            "daily": {k: v.to_dict() for k, v in sorted(self.daily.items())},
            "by_category": {k: v.to_dict() for k, v in self.by_category.items()},
            "by_model": {k: v.to_dict() for k, v in self.by_model.items()},
            "by_chat": {k: v.to_dict() for k, v in self.by_chat.items()},
        }
        try:
            self._storage_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self._storage_path.with_suffix(".json.tmp")
            tmp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp_path, self._storage_path)
            self._last_saved_at = time.time()
            self._dirty = False
            return True
        except Exception as exc:
            logger.debug(f"保存心流 Token 统计失败: {exc}")
            return False

    def load(self) -> bool:
        if self._storage_path is None or not self._storage_path.exists():
            return False
        try:
            raw = json.loads(self._storage_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return False
            started = raw.get("started_at")
            if isinstance(started, (int, float)) and started > 0:
                self.started_at = float(started)
            self.total = TokenBucket.from_dict(raw.get("total"))
            self.daily = {
                str(k): TokenBucket.from_dict(v)
                for k, v in (raw.get("daily") or {}).items()
                if isinstance(v, dict)
            }
            self.by_category = {
                str(k): TokenBucket.from_dict(v)
                for k, v in (raw.get("by_category") or {}).items()
                if isinstance(v, dict)
            }
            self.by_model = {
                str(k): TokenBucket.from_dict(v)
                for k, v in (raw.get("by_model") or {}).items()
                if isinstance(v, dict)
            }
            self.by_chat = {
                str(k): TokenBucket.from_dict(v)
                for k, v in (raw.get("by_chat") or {}).items()
                if isinstance(v, dict)
            }
            self._prune_maps()
            self._dirty = False
            return True
        except Exception as exc:
            logger.debug(f"加载心流 Token 统计失败，将从空统计重新开始: {exc}")
            return False

    def format_inline_summary(self, chat_key: str = "") -> str:
        """用于 /heartflow 面板的简明单行摘要。"""
        today = self.get_today_bucket()
        parts = [
            f"今日 {format_token_count(today.total_tokens)} ({today.calls}次)",
            f"累计 {format_token_count(self.total.total_tokens)} ({self.total.calls}次)",
        ]
        if chat_key:
            chat_b = self.get_chat_bucket(chat_key)
            parts.append(
                f"本群 {format_token_count(chat_b.total_tokens)} ({chat_b.calls}次)"
            )
        return " | ".join(parts)

    def format_report(self, *, current_chat_key: str = "") -> str:
        """生成 /heartflow_tokens 详细报表。"""
        today_key = self._today_key()
        today = self.get_today_bucket()
        since_str = datetime.datetime.fromtimestamp(self.started_at).strftime(
            "%Y-%m-%d %H:%M"
        )
        persist_str = "已开启本地持久化" if self._storage_path else "仅内存统计"

        lines = [
            "💰 心流 Token 消耗统计",
            "",
            f"📅 **今日 ({today_key})**: {today.format_brief()}",
            f"📦 **累计 (自 {since_str})**: {self.total.format_brief()}",
        ]
        if current_chat_key:
            chat_b = self.get_chat_bucket(current_chat_key)
            lines.append(f"💬 **当前群 ({current_chat_key})**: {chat_b.format_brief()}")

        lines.append("")
        lines.append("🧩 **按用途分布**")
        has_cat = False
        for key in ("judge", "reply", "summarize"):
            bucket = self.by_category.get(key)
            if bucket and bucket.calls > 0:
                has_cat = True
                label = CATEGORY_LABELS.get(key, key)
                lines.append(f"- {label}: {bucket.format_brief()}")
        for key, bucket in self.by_category.items():
            if key not in CATEGORY_LABELS and bucket.calls > 0:
                has_cat = True
                lines.append(f"- {key}: {bucket.format_brief()}")
        if not has_cat:
            lines.append("- 暂无调用记录")

        if self.by_model:
            lines.append("")
            lines.append("🤖 **按模型分布**")
            top_models = sorted(
                self.by_model.items(),
                key=lambda kv: kv[1].total_tokens,
                reverse=True,
            )[:8]
            for model_name, bucket in top_models:
                lines.append(f"- {model_name}: {bucket.format_brief()}")

        if self.by_chat:
            lines.append("")
            lines.append("🏆 **群聊消耗排行 (Top 5)**")
            top_chats = sorted(
                self.by_chat.items(),
                key=lambda kv: kv[1].total_tokens,
                reverse=True,
            )[:5]
            for idx, (cid, bucket) in enumerate(top_chats, 1):
                lines.append(f"{idx}. {cid}: {bucket.format_brief()}")

        recent_days = sorted(self.daily.items(), reverse=True)[:7]
        if len(recent_days) > 1:
            lines.append("")
            lines.append("📆 **近 7 日消耗**")
            for day, bucket in recent_days:
                lines.append(f"- {day}: {format_token_count(bucket.total_tokens)} ({bucket.calls}次)")

        lines.append("")
        lines.append(f"💾 存储状态: {persist_str} | 发送 `/heartflow_tokens reset` 可清空统计")
        return "\n".join(lines)
