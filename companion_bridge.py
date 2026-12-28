"""与 astrbot_plugin_private_companion (v6.7.0) 及 astrbot_plugin_memory_companion (v1.10.4)
的松耦合运行时桥接器。

设计原则：
1. 零硬依赖：通过 AstrBot context.get_all_stars() / get_registered_star() 按需发现运行实例，
   任一插件未安装、被禁用、重载或升级改签名时均自动降级，绝不影响 Heartflow 独立运行。
2. 严守隐私边界：所有群聊记忆检索严格声明 scope="group"，绝不读取或暴露私聊专属记忆。
3. 双向上下文闭合与唤醒防撞：
   - 读：图片视觉摘要/缓存/按需识图、群气氛/群梗及释义/群聊片段记忆、角色口语风格、群聊长期记忆、
     以及陪伴插件的近期群聊唤醒/防抖状态（防止与陪伴插件唤醒增强或对话续接撞车双回复）。
   - 写：将 Heartflow 主动回复安全写回陪伴插件群记录与记忆插件短期时间线。
   - 不读取或依赖陪伴插件的生活状态、日程作息与睡眠模拟。
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Any

from astrbot.api import logger

_PRIVATE_COMPANION_ALIASES = frozenset(
    {
        "astrbot_plugin_private_companion",
        "private_companion",
        "我会永远陪着你",
    }
)
_MEMORY_COMPANION_ALIASES = frozenset(
    {
        "astrbot_plugin_memory_companion",
        "astrbot_plugin_remember_you",
        "memory_companion",
        "memorycompanion",
        "我会牢牢记住你",
    }
)


def _single_line(value: Any, limit: int = 200) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if limit > 0 and len(text) > limit:
        return text[: max(0, limit - 1)].rstrip() + "…"
    return text


def extract_group_id_from_umo(umo: str) -> str:
    """从 AstrBot unified_msg_origin 解析群号（兼容 unique_session 的 uid%gid 格式）。"""
    text = str(umo or "").strip()
    if not text:
        return ""
    lower = text.lower()
    tail = ""
    if ":groupmessage:" in lower:
        idx = lower.rfind(":groupmessage:")
        tail = text[idx + len(":groupmessage:") :].strip()
    elif lower.startswith(("groupmessage:", "group:")):
        tail = text.split(":", 1)[1].strip()
    else:
        parts = text.split(":")
        if len(parts) >= 3 and parts[1].strip().lower() not in {
            "friendmessage",
            "privatemessage",
            "private",
        }:
            tail = parts[-1].strip()
    if not tail:
        return ""
    if "%" in tail:
        candidate = tail.rsplit("%", 1)[-1].strip()
        if candidate:
            return candidate
    return tail


def extract_platform_from_umo(umo: str) -> str:
    text = str(umo or "").strip()
    if ":" in text:
        return text.split(":", 1)[0].strip()
    return ""


@dataclass
class BridgeDiagnostics:
    """桥接统计信息，供 /heartflow 状态面板展示。"""

    image_hits_observation: int = 0
    image_hits_task_wait: int = 0
    image_hits_cache: int = 0
    image_hits_on_demand: int = 0
    memory_recall_hits: int = 0
    memory_recall_empty: int = 0
    memory_recall_timeouts: int = 0
    memory_recall_errors: int = 0
    memory_recall_circuit_skips: int = 0
    memory_last_latency_ms: int = 0
    memory_last_status: str = ""
    reply_syncs_companion: int = 0
    reply_syncs_memory: int = 0
    wakeup_yields: int = 0
    last_error: str = ""


class CompanionBridge:
    """运行期发现并安全复用 private_companion 与 memory_companion 能力。"""

    _DISCOVERY_TTL = 20.0
    _MEMORY_CIRCUIT_THRESHOLD = 3
    _MEMORY_CIRCUIT_COOLDOWN_SECONDS = 300.0

    def __init__(self, context: Any, *, enabled: bool = True) -> None:
        self.context = context
        self.enabled = bool(enabled)
        self._pc_cache: Any | None = None
        self._pc_checked_at: float = 0.0
        self._mc_cache: Any | None = None
        self._mc_checked_at: float = 0.0
        self._vision_semaphore = asyncio.Semaphore(2)
        self._memory_consecutive_timeouts: int = 0
        self._memory_circuit_open_until: float = 0.0
        self._memory_timeout_warned_at: float = 0.0
        self.stats = BridgeDiagnostics()

    def invalidate_cache(self) -> None:
        self._pc_cache = None
        self._pc_checked_at = 0.0
        self._mc_cache = None
        self._mc_checked_at = 0.0
        self._memory_consecutive_timeouts = 0
        self._memory_circuit_open_until = 0.0

    # ------------------------------------------------------------------
    # 插件实例发现
    # ------------------------------------------------------------------

    @staticmethod
    def _matches_aliases(metadata: Any, aliases: frozenset[str]) -> bool:
        if metadata is None:
            return False
        values = (
            getattr(metadata, "name", ""),
            getattr(metadata, "display_name", ""),
            getattr(metadata, "root_dir_name", ""),
            getattr(metadata, "module_path", ""),
        )
        for raw in values:
            try:
                text = str(raw or "").strip().lower()
            except Exception:
                continue
            if not text:
                continue
            norm = re.sub(r"[\s\-]+", "_", text)
            if text in aliases or norm in aliases:
                return True
            if any(part in aliases for part in text.split(".")):
                return True
        return False

    def _discover_star_instance(self, aliases: frozenset[str]) -> Any | None:
        if not self.enabled or self.context is None:
            return None
        get_all_stars = getattr(self.context, "get_all_stars", None)
        if callable(get_all_stars):
            try:
                stars = list(get_all_stars() or [])
            except Exception:
                stars = []
            for meta in stars:
                if not bool(getattr(meta, "activated", True)):
                    continue
                if not self._matches_aliases(meta, aliases):
                    continue
                inst = getattr(meta, "star_cls", None)
                if inst is not None:
                    return inst

        get_star = getattr(self.context, "get_registered_star", None)
        if callable(get_star):
            for alias in aliases:
                try:
                    meta = get_star(alias)
                except Exception:
                    meta = None
                if meta is None or not bool(getattr(meta, "activated", True)):
                    continue
                inst = getattr(meta, "star_cls", None)
                if inst is not None:
                    return inst
        return None

    def get_private_companion(self) -> Any | None:
        if not self.enabled:
            return None
        now = time.monotonic()
        if now - self._pc_checked_at < self._DISCOVERY_TTL:
            return self._pc_cache
        self._pc_cache = self._discover_star_instance(_PRIVATE_COMPANION_ALIASES)
        self._pc_checked_at = now
        return self._pc_cache

    def get_memory_bridge(self) -> Any | None:
        """获取 MemoryCompanionBridge（优先从运行中的 memory_companion 实例获取）。"""
        if not self.enabled:
            return None
        now = time.monotonic()
        if now - self._mc_checked_at < self._DISCOVERY_TTL:
            return self._mc_cache

        bridge = None
        mc_plugin = self._discover_star_instance(_MEMORY_COMPANION_ALIASES)
        if mc_plugin is not None:
            candidate = getattr(mc_plugin, "memory_companion", None)
            if candidate is not None and (
                callable(getattr(candidate, "compose_context", None))
                or callable(getattr(candidate, "record_visible_turn", None))
            ):
                bridge = candidate

        # 兜底：通过 private_companion 已协商好的桥接器获取
        if bridge is None:
            pc = self.get_private_companion()
            getter = getattr(pc, "_memory_companion_bridge", None) if pc is not None else None
            if callable(getter):
                try:
                    bridge = getter()
                except Exception:
                    bridge = None

        self._mc_cache = bridge
        self._mc_checked_at = now
        return bridge

    def status_summary(self) -> dict[str, Any]:
        pc = self.get_private_companion()
        mc = self.get_memory_bridge()
        return {
            "enabled": self.enabled,
            "private_companion_connected": pc is not None,
            "memory_companion_connected": mc is not None,
            "stats": {
                "image_obs": self.stats.image_hits_observation,
                "image_wait": self.stats.image_hits_task_wait,
                "image_cache": self.stats.image_hits_cache,
                "image_on_demand": self.stats.image_hits_on_demand,
                "memory_hits": self.stats.memory_recall_hits,
                "memory_empty": self.stats.memory_recall_empty,
                "memory_timeouts": self.stats.memory_recall_timeouts,
                "memory_errors": self.stats.memory_recall_errors,
                "memory_circuit_skips": self.stats.memory_recall_circuit_skips,
                "memory_last_latency_ms": self.stats.memory_last_latency_ms,
                "memory_last_status": self.stats.memory_last_status,
                "sync_companion": self.stats.reply_syncs_companion,
                "sync_memory": self.stats.reply_syncs_memory,
                "wakeup_yields": self.stats.wakeup_yields,
            },
        }

    # ------------------------------------------------------------------
    # 1. Bot 名称 / 别名 / 唤醒词读取
    # ------------------------------------------------------------------

    def get_bot_names_and_wake_words(self) -> list[str]:
        pc = self.get_private_companion()
        if pc is None:
            return []
        names: list[str] = []

        def _add(val: Any) -> None:
            s = _single_line(val, 40)
            if len(s) >= 2 and s not in names:
                names.append(s)

        # 读取 bot_name
        setter = getattr(pc, "persona_setting", None)
        if callable(setter):
            try:
                _add(setter("bot_name", ""))
            except Exception:
                pass
        _add(getattr(pc, "bot_name", ""))

        # 读取强唤醒词
        for method_name in (
            "_configured_group_direct_wakeup_words",
            "_configured_group_owner_direct_wakeup_words",
        ):
            getter = getattr(pc, method_name, None)
            if callable(getter):
                try:
                    for item in getter() or []:
                        _add(item)
                except Exception:
                    pass
        return names

    # ------------------------------------------------------------------
    # 2. 群聊图片视觉理解复用（核心）
    # ------------------------------------------------------------------

    def extract_image_sources_from_event(self, event: Any) -> list[str]:
        """优先借助 private_companion 的图片来源提取器，并结合组件扫描兜底。"""
        sources: list[str] = []

        def _add(val: Any) -> None:
            s = str(val or "").strip()
            if s and s not in sources:
                sources.append(s)

        pc = self.get_private_companion()
        if pc is not None:
            extractor = getattr(pc, "_group_image_sources_from_event", None)
            if callable(extractor):
                try:
                    for src in extractor(event) or []:
                        _add(src)
                except Exception:
                    pass

        # 通用兜底提取 AstrBot Comp.Image 组件来源
        getter = getattr(event, "get_messages", None)
        comps = []
        if callable(getter):
            try:
                comps = list(getter() or [])
            except Exception:
                comps = []
        if not comps:
            msg_obj = getattr(event, "message_obj", None)
            raw_comps = getattr(msg_obj, "message", None)
            if isinstance(raw_comps, (list, tuple)):
                comps = list(raw_comps)

        for comp in comps:
            cname = comp.__class__.__name__.lower()
            if cname not in {"image", "photo", "picture"} and "image" not in cname:
                continue
            for attr in ("url", "file", "path", "file_path"):
                val = getattr(comp, attr, None)
                if isinstance(val, str) and val.strip():
                    _add(val.strip())
                    break

        return sources[:4]

    async def resolve_group_image_vision(
        self,
        *,
        umo: str,
        group_id: str,
        sender_id: str,
        raw_text: str,
        message_id: str,
        image_sources: list[str],
        allow_on_demand: bool = True,
        wait_task_seconds: float = 2.5,
        on_demand_timeout_seconds: float = 12.0,
    ) -> tuple[str, str]:
        """按 4 级接力获取群聊图片的视觉摘要，返回 (summary, source_stage)。

        接力顺序：
        1) 陪伴插件群观察记录里已写好的 image_vision（零成本）
        2) 陪伴插件后台正在运行的群图理解任务（短等最多 wait_task_seconds）
        3) 陪伴插件持久视觉缓存（同图跨消息/跨群永久复用，零成本）
        4) 按需调用陪伴插件 _transcribe_private_inbound_images（复用其视觉模型与 GIF 九宫格能力）
        """
        pc = self.get_private_companion()
        if pc is None:
            return "", "no_companion"

        clean_gid = group_id or extract_group_id_from_umo(umo)

        # Stage 1: 直接读取群观察记录里已生成的 image_vision
        obs_getter = getattr(pc, "_group_image_summary_from_observation", None)
        if clean_gid and callable(obs_getter):
            try:
                summary = _single_line(
                    obs_getter(
                        group_id=clean_gid,
                        sender_id=sender_id,
                        text=raw_text,
                        message_id=message_id,
                    ),
                    400,
                )
                if summary:
                    self.stats.image_hits_observation += 1
                    return summary, "observation"
            except Exception as exc:
                logger.debug(f"读取陪伴插件群图观察摘要失败: {exc}")

        # Stage 2: 若陪伴插件后台正在识图，短等该任务完成
        task_store_getter = getattr(pc, "_group_image_understanding_task_store", None)
        if clean_gid and wait_task_seconds > 0 and callable(task_store_getter):
            try:
                store = task_store_getter()
                if isinstance(store, dict):
                    entry = None
                    if message_id:
                        entry = store.get(f"{clean_gid}:{message_id}")
                    if entry is None and message_id:
                        for candidate in store.values():
                            if (
                                isinstance(candidate, dict)
                                and str(candidate.get("group_id") or "") == clean_gid
                                and str(candidate.get("message_id") or "") == message_id
                            ):
                                entry = candidate
                                break
                    if isinstance(entry, dict):
                        cached_res = _single_line(entry.get("result"), 400)
                        if cached_res:
                            self.stats.image_hits_task_wait += 1
                            return cached_res, "task_result"
                        task = entry.get("task")
                        if isinstance(task, asyncio.Task):
                            try:
                                res = await asyncio.wait_for(
                                    asyncio.shield(task),
                                    timeout=max(0.2, float(wait_task_seconds)),
                                )
                                summary = _single_line(res, 400)
                                if summary:
                                    self.stats.image_hits_task_wait += 1
                                    return summary, "task_wait"
                            except asyncio.TimeoutError:
                                pass
                            except Exception:
                                pass
            except Exception as exc:
                logger.debug(f"等待陪伴插件群图任务失败: {exc}")

        # Stage 3: 查询陪伴插件视觉缓存（同表情包/图片复用）
        clean_sources = [str(s).strip() for s in (image_sources or []) if str(s or "").strip()][:4]
        cache_getter = getattr(pc, "_group_image_cached_summary_from_sources", None)
        if clean_sources and callable(cache_getter):
            try:
                summary = _single_line(cache_getter(clean_sources), 400)
                if summary:
                    self.stats.image_hits_cache += 1
                    return summary, "vision_cache"
            except Exception as exc:
                logger.debug(f"查询陪伴插件图片视觉缓存失败: {exc}")

        # Stage 4: 按需调用陪伴插件视觉转写工具（自带 GIF 九宫格、多 provider 回退与缓存写入）
        transcriber = getattr(pc, "_transcribe_private_inbound_images", None)
        if allow_on_demand and clean_sources and callable(transcriber):
            async with self._vision_semaphore:
                try:
                    raw_summary = await asyncio.wait_for(
                        transcriber(
                            clean_sources,
                            umo=umo,
                            cache_scope="group_image",
                            task_name="group_image_vision",
                            log_subject="心流群聊图片",
                            namespace="group_vision",
                        ),
                        timeout=max(2.0, float(on_demand_timeout_seconds)),
                    )
                    summary = _single_line(raw_summary, 400)
                    if summary:
                        self.stats.image_hits_on_demand += 1
                        # 顺便回写陪伴插件群观察，形成良性共享缓存
                        updater = getattr(pc, "_update_group_observation_image_vision", None)
                        if clean_gid and callable(updater):
                            try:
                                await updater(
                                    group_id=clean_gid,
                                    sender_id=sender_id,
                                    text=raw_text,
                                    message_id=message_id,
                                    summary=summary,
                                )
                            except Exception:
                                pass
                        return summary, "on_demand"
                except asyncio.TimeoutError:
                    logger.debug(f"按需复用陪伴插件识图超时 | group={clean_gid}")
                except Exception as exc:
                    self.stats.last_error = f"vision:{_single_line(exc, 80)}"
                    logger.debug(f"按需复用陪伴插件识图失败: {exc}")

        return "", "miss"

    def image_summary_addresses_bot(self, summary: str, *, sender_id: str = "") -> bool:
        """检查陪伴插件是否判定该图片视觉摘要命中了 Bot 名称/强唤醒词。"""
        if not summary:
            return False
        pc = self.get_private_companion()
        matcher = getattr(pc, "_group_wakeup_from_image_vision_summary", None) if pc is not None else None
        if callable(matcher):
            try:
                res = matcher(summary, sender_id=sender_id)
                if isinstance(res, dict) and res:
                    return True
            except Exception:
                pass
        return False

    # ------------------------------------------------------------------
    # 3. 陪伴插件唤醒防撞、口吻风格与群聊观察层（不读取生活状态/作息）
    # ------------------------------------------------------------------

    def get_companion_recent_wakeup_ts(self, group_id: str) -> float:
        """读取 private_companion 最近一次群聊唤醒或发言时间戳，用于防止双回复撞车。"""
        pc = self.get_private_companion()
        if pc is None or not group_id:
            return 0.0
        getter = getattr(pc, "_get_group", None)
        if not callable(getter):
            return 0.0
        try:
            group = getter(group_id)
            if not isinstance(group, dict):
                return 0.0
            candidates: list[float] = []
            for key in ("last_group_wakeup_at", "last_bot_reply_at"):
                raw = group.get(key)
                if isinstance(raw, (int, float)) and raw > 0:
                    candidates.append(float(raw))
            last_wakeup = group.get("last_group_wakeup")
            if isinstance(last_wakeup, dict):
                raw_ts = last_wakeup.get("ts")
                if isinstance(raw_ts, (int, float)) and raw_ts > 0:
                    candidates.append(float(raw_ts))
            return max(candidates) if candidates else 0.0
        except Exception:
            return 0.0

    def is_companion_debouncing_group(self, group_id: str) -> bool:
        """检查 private_companion 当前是否正对该群执行高强度合并或消息防抖等待。"""
        pc = self.get_private_companion()
        if pc is None or not group_id:
            return False
        gid = str(group_id).strip()
        if not gid:
            return False
        try:
            for attr in (
                "_semantic_message_buffers",
                "_message_debounce_buffers",
                "_message_debounce_tasks",
                "_group_high_intensity_buffers",
            ):
                store = getattr(pc, attr, None)
                if not isinstance(store, dict) or not store:
                    continue
                for key, val in store.items():
                    if gid not in str(key):
                        continue
                    if isinstance(val, asyncio.Task):
                        if not val.done():
                            return True
                    elif val:
                        return True
        except Exception:
            pass
        return False

    def get_conversation_voice_style(self, limit: int = 380) -> str:
        """读取陪伴插件已配置的群聊/日常说话风格（reply_style_prompt 与 persona_conversation_voice_prompt）。"""
        pc = self.get_private_companion()
        if pc is None:
            return ""
        getter = getattr(pc, "persona_setting", None)

        def _read(key: str, default: Any = "") -> Any:
            if callable(getter):
                try:
                    return getter(key, default)
                except Exception:
                    pass
            return getattr(pc, key, default)

        parts: list[str] = []
        reply_style = _single_line(_read("reply_style_prompt", ""), 180)
        if reply_style:
            parts.append(reply_style)
        if bool(_read("enable_persona_voice_channels", False)):
            voice_prompt = _single_line(
                _read("persona_conversation_voice_prompt", ""), 260
            )
            if voice_prompt:
                parts.append(voice_prompt)
        return _single_line("；".join(parts), limit)

    def get_group_observation_hint(self, group_id: str) -> str:
        """只读提取陪伴插件的群气氛、群黑话及释义、近期群聊片段与话题线程（绝不含私聊信息）。"""
        pc = self.get_private_companion()
        if pc is None or not group_id:
            return ""
        getter = getattr(pc, "_get_group", None)
        if not callable(getter):
            return ""
        try:
            group = getter(group_id)
            if not isinstance(group, dict):
                return ""
            parts: list[str] = []
            atm = group.get("atmosphere")
            if isinstance(atm, dict):
                pace = _single_line(atm.get("pace"), 20)
                mood = _single_line(atm.get("mood"), 20)
                atm_tokens = [x for x in (pace, mood) if x and x not in {"未知", "平稳"}]
                if atm_tokens:
                    parts.append("群气氛：" + "/".join(atm_tokens))

            # 优先复用陪伴插件已确认的群黑话释义（enable_group_slang_meanings）
            meaning_text = ""
            meaning_formatter = getattr(pc, "_format_group_slang_meanings_for_prompt", None)
            if callable(meaning_formatter):
                try:
                    meaning_text = _single_line(meaning_formatter(group), 180)
                except Exception:
                    meaning_text = ""
            if meaning_text:
                parts.append("群黑话释义：" + meaning_text)
            else:
                slang = group.get("slang_terms")
                if isinstance(slang, list) and slang:
                    promoter = getattr(pc, "_group_slang_term_is_promoted", None)
                    terms = []
                    for item in slang[:12]:
                        if not isinstance(item, dict):
                            continue
                        term = _single_line(item.get("term"), 16)
                        if not term:
                            continue
                        if callable(promoter):
                            try:
                                if not promoter(group, item):
                                    continue
                            except Exception:
                                pass
                        terms.append(term)
                        if len(terms) >= 8:
                            break
                    if terms:
                        parts.append("群内常见梗：" + "、".join(terms))

            # 近期群聊片段记忆与避免重复接的话头（enable_group_episode_memory）
            episodes = group.get("group_episodes")
            if isinstance(episodes, list) and episodes:
                ep_summaries: list[str] = []
                avoid_topics: list[str] = []
                for ep in episodes[-2:]:
                    if not isinstance(ep, dict):
                        continue
                    summary = _single_line(ep.get("summary"), 70)
                    if summary:
                        ep_summaries.append(summary)
                    raw_avoid = ep.get("avoid_repeat")
                    if isinstance(raw_avoid, list):
                        for t in raw_avoid[:3]:
                            clean_t = _single_line(t, 24)
                            if clean_t and clean_t not in avoid_topics:
                                avoid_topics.append(clean_t)
                if ep_summaries:
                    parts.append("近期群片段：" + " | ".join(ep_summaries))
                if avoid_topics:
                    parts.append("近期已聊过勿重复：" + "、".join(avoid_topics[:4]))

            threads = group.get("topic_threads")
            if isinstance(threads, list) and threads:
                titles = []
                for item in threads[-3:]:
                    if isinstance(item, dict):
                        t = _single_line(item.get("topic") or item.get("title"), 24)
                        if t:
                            titles.append(t)
                if titles:
                    parts.append("近期话题线：" + " / ".join(titles))

            return _single_line("；".join(parts), 420)
        except Exception as exc:
            logger.debug(f"读取陪伴插件群观察摘要失败: {exc}")
            return ""

    # ------------------------------------------------------------------
    # 4. 分段能力借用
    # ------------------------------------------------------------------

    def split_text_with_companion(
        self,
        text: str,
        *,
        umo: str,
        max_segments: int = 3,
    ) -> list[str] | None:
        """若陪伴插件开启了分段配置，尝试借用其 _split_proactive_text；否则返回 None 由内置分段器处理。"""
        pc = self.get_private_companion()
        splitter = getattr(pc, "_split_proactive_text", None) if pc is not None else None
        if not callable(splitter):
            return None
        try:
            # 仅在陪伴插件确实启用了主动/规则分段时使用，避免返回未拆分的整段覆盖 Heartflow 分段
            checker = getattr(pc, "_feature_enabled_or_temp_unlocked", None)
            if callable(checker) and not checker("enable_segmented_proactive_reply"):
                return None
            parts = splitter(
                text,
                umo=umo,
                chat_type="group",
                max_segments_override=max(1, min(6, int(max_segments))),
            )
            if isinstance(parts, list):
                cleaned = [str(p or "").strip() for p in parts if str(p or "").strip()]
                if len(cleaned) >= 2:
                    return cleaned[:max_segments]
        except Exception as exc:
            logger.debug(f"借用陪伴插件分段器失败，将回退内置分段器: {exc}")
        return None

    async def calc_interval_with_companion(self, text: str, *, umo: str) -> float | None:
        pc = self.get_private_companion()
        calc = getattr(pc, "_calc_segmented_proactive_interval", None) if pc is not None else None
        if not callable(calc):
            return None
        try:
            val = await calc(text, umo=umo, chat_type="group")
            val_f = float(val)
            if 0.1 <= val_f <= 8.0:
                return val_f
        except Exception:
            pass
        return None

    # ------------------------------------------------------------------
    # 5. MemoryCompanion 长期记忆检索（严守 group scope 隔离）
    # ------------------------------------------------------------------

    @staticmethod
    def _inspect_memory_retrieval_diag(bridge: Any) -> str:
        """只读提取 memory_companion 内部检索路径与超时配置，辅助定位超时原因。"""
        service = getattr(bridge, "_plugin", None)
        if service is None:
            return ""
        parts: list[str] = []
        path_info = getattr(service, "_last_retrieval_path_info", None)
        if isinstance(path_info, dict):
            path = _single_line(path_info.get("path"), 30)
            reason = _single_line(path_info.get("reason"), 40)
            emb_reason = _single_line(path_info.get("embedding_reason"), 50)
            if path:
                parts.append(f"path={path}")
            if reason:
                parts.append(f"reason={reason}")
            if emb_reason and emb_reason != "disabled":
                parts.append(f"emb={emb_reason}")
        cfg = getattr(service, "config", None)
        cfg_int = getattr(cfg, "int", None)
        if callable(cfg_int):
            try:
                emb_ms = cfg_int("retrieval.embedding_timeout_ms", 5000)
                rr_ms = cfg_int("retrieval.rerank_timeout_ms", 1200)
                parts.append(f"mc_budget={emb_ms}+{rr_ms}ms")
            except Exception:
                pass
        return ", ".join(parts)

    async def compose_group_memory_context(
        self,
        *,
        umo: str,
        group_id: str = "",
        query: str,
        focus_sender_id: str = "",
        focus_sender_name: str = "",
        bot_id: str = "",
        max_chars: int = 700,
        top_k: int = 5,
        timeout_seconds: float = 6.5,
    ) -> str:
        """从 memory_companion 召回当前群聊作用域可见的长期记忆参考。"""
        bridge = self.get_memory_bridge()
        composer = getattr(bridge, "compose_context", None) if bridge is not None else None
        if not callable(composer):
            return ""
        clean_query = _single_line(query, 900)
        if not clean_query or not umo:
            return ""

        now_mono = time.monotonic()
        if self._memory_circuit_open_until > now_mono:
            self.stats.memory_recall_circuit_skips += 1
            remaining = int(self._memory_circuit_open_until - now_mono)
            self.stats.memory_last_status = f"熔断冷却中(剩{remaining}s)"
            return ""

        clean_gid = _single_line(group_id, 80) or extract_group_id_from_umo(umo)
        effective_timeout = max(0.05, min(15.0, float(timeout_seconds)))
        session_context = {
            "session_id": umo,
            "scope": "group",
            "group_id": clean_gid,
            "platform": extract_platform_from_umo(umo),
            "user_id": _single_line(focus_sender_id, 80),
            "user_name": _single_line(focus_sender_name, 80),
            "bot_id": _single_line(bot_id, 80),
            "message_text": clean_query,
            "strict_session_only": False,
            "topic_fit_policy": (
                "旧话题和未完成话头只作可选参考；和当前群聊不贴时忽略，"
                "严禁在群聊透露任何私聊记忆或隐私。"
            ),
        }
        started = time.monotonic()
        try:
            text = await asyncio.wait_for(
                composer(
                    query=clean_query,
                    session_context=session_context,
                    top_k=max(1, min(8, int(top_k))),
                    max_chars=max(200, min(1400, int(max_chars))),
                    companion_bot_mood="",
                    companion_bot_energy=0.0,
                ),
                timeout=effective_timeout,
            )
            elapsed_ms = int((time.monotonic() - started) * 1000)
            self.stats.memory_last_latency_ms = elapsed_ms
            self._memory_consecutive_timeouts = 0
            self._memory_circuit_open_until = 0.0

            cleaned = str(text or "").strip()
            if cleaned:
                self.stats.memory_recall_hits += 1
                self.stats.memory_last_status = f"命中({elapsed_ms}ms, {len(cleaned)}字)"
            else:
                self.stats.memory_recall_empty += 1
                self.stats.memory_last_status = f"无相关记忆({elapsed_ms}ms)"
            return cleaned[:max_chars]
        except asyncio.TimeoutError:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            self.stats.memory_recall_timeouts += 1
            self.stats.memory_last_latency_ms = elapsed_ms
            self._memory_consecutive_timeouts += 1
            diag = self._inspect_memory_retrieval_diag(bridge)
            self.stats.memory_last_status = f"超时({effective_timeout:g}s)"

            if self._memory_consecutive_timeouts >= self._MEMORY_CIRCUIT_THRESHOLD:
                self._memory_circuit_open_until = (
                    time.monotonic() + self._MEMORY_CIRCUIT_COOLDOWN_SECONDS
                )
                self._memory_consecutive_timeouts = 0
                logger.warning(
                    f"MemoryCompanion 群聊记忆检索连续超时 {self._MEMORY_CIRCUIT_THRESHOLD} 次"
                    f"（timeout={effective_timeout:g}s"
                    f"{f', {diag}' if diag else ''}），"
                    f"已自动熔断冷却 {int(self._MEMORY_CIRCUIT_COOLDOWN_SECONDS)}s；"
                    "请检查 memory_companion 的 Embedding/Rerank 响应速度或调大 memory_recall_timeout_seconds。"
                )
            elif time.monotonic() - self._memory_timeout_warned_at >= 120.0:
                self._memory_timeout_warned_at = time.monotonic()
                logger.warning(
                    f"MemoryCompanion 群聊记忆检索超时({effective_timeout:g}s"
                    f"{f', {diag}' if diag else ''})，本次已跳过"
                )
            return ""
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            self.stats.memory_recall_errors += 1
            self.stats.memory_last_latency_ms = elapsed_ms
            self.stats.memory_last_status = f"异常({_single_line(exc, 40)})"
            self.stats.last_error = f"memory_recall:{_single_line(exc, 80)}"
            logger.debug(f"MemoryCompanion 群聊记忆检索失败: {exc}")
            return ""

    # ------------------------------------------------------------------
    # 6. 主动回复发送后双向同步写回（闭合陪伴 & 记忆时间线）
    # ------------------------------------------------------------------

    async def sync_proactive_reply(
        self,
        *,
        umo: str,
        group_id: str,
        full_text: str,
        segments: list[str],
        focus_sender_id: str = "",
        focus_sender_name: str = "",
        talking_to_bot: bool = False,
    ) -> None:
        """将 Heartflow 发出的主动回复安全同步给 private_companion 与 memory_companion。"""
        cleaned = _single_line(full_text, 600)
        if not cleaned:
            return
        clean_gid = group_id or extract_group_id_from_umo(umo)

        # 6A. 同步至 private_companion 群观察记录
        pc = self.get_private_companion()
        if pc is not None and clean_gid:
            group_getter = getattr(pc, "_get_group", None)
            recorder = getattr(pc, "_record_group_bot_reply", None)
            if callable(group_getter) and callable(recorder):
                try:
                    lock = getattr(pc, "_data_lock", None)

                    def _apply() -> None:
                        group = group_getter(clean_gid)
                        if not isinstance(group, dict):
                            return
                        recorder(
                            group,
                            text=cleaned,
                            reply_to_id=focus_sender_id,
                            kind="interjection",
                            talking_to_bot=bool(talking_to_bot),
                            llm_segments=segments if len(segments) >= 2 else None,
                        )
                        marker = getattr(pc, "_mark_group_bot_conversation", None)
                        if callable(marker) and focus_sender_id:
                            try:
                                marker(
                                    group,
                                    focus_sender_id,
                                    focus_sender_name or focus_sender_id,
                                    active=True,
                                    text=cleaned,
                                    contextual_followup=False,
                                )
                            except Exception:
                                pass
                        scheduler = getattr(pc, "_schedule_data_save", None)
                        if callable(scheduler):
                            try:
                                scheduler(sections={"groups"})
                            except Exception:
                                pass

                    if lock is not None and hasattr(lock, "__aenter__"):
                        async with lock:
                            _apply()
                    else:
                        _apply()
                    self.stats.reply_syncs_companion += 1
                except Exception as exc:
                    logger.debug(f"同步主动回复至 private_companion 失败: {exc}")

        # 6B. 同步至 memory_companion 短期可见时间线
        bridge = self.get_memory_bridge()
        visible_recorder = getattr(bridge, "record_visible_turn", None) if bridge is not None else None
        if callable(visible_recorder) and umo:
            try:
                await asyncio.wait_for(
                    visible_recorder(
                        role="assistant",
                        content=cleaned,
                        scope="group",
                        session_id=umo,
                        platform=extract_platform_from_umo(umo),
                        user_id=_single_line(focus_sender_id, 80),
                        user_name=_single_line(focus_sender_name, 80),
                        source="heartflow_proactive",
                        metadata={
                            "clean_visible_text": cleaned,
                            "segment_count": len(segments),
                            "talking_to_bot": bool(talking_to_bot),
                        },
                    ),
                    timeout=2.0,
                )
                self.stats.reply_syncs_memory += 1
            except Exception as exc:
                logger.debug(f"同步主动回复至 memory_companion 失败: {exc}")
