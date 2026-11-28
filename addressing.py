"""群聊消息指向解析、隐式点名识别、热聊续接与看群触发分级。

借鉴 nyaturingtest-enhanced 的三级看群触发（ADDRESSED / CONVERSATION / RHYTHM）
以及 private_companion 的隐式点名与群聊接龙规则。
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Iterable, Sequence

PLAIN_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
INHIBIT_INTERJECT_RE = re.compile(
    r"(?:别插嘴|别插话|别回|不要回|不用回|不是问你|不是叫你|没叫你|别理我|闭嘴|别打断|别说话)"
)
GROUP_CALLOUT_RE = re.compile(
    r"(?:大家|群里|群友|各位|有没有人|有谁|谁知道|谁懂|求问|请问|救命|帮看看|推荐一下|有人吗)"
)
BOT_DIRECT_PATTERN_RE = re.compile(
    r"(?:你|妳|bot|机器人).{0,10}(?:觉得|看|说|怎么说|咋看|会不会|能不能|要不要|帮|解释|评价|懂不懂|知道吗|干嘛呢|在干嘛|睡了吗)"
)
BOT_DIRECT_PHRASE_RE = re.compile(
    r"(?:你觉得|你看|你说|你来|问你|那你|所以你|按你说|刚才你|你刚才|跟你说|你呢)"
)
BOT_CONTINUATION_RE = re.compile(
    r"(?:然后呢|然后嘞|后来呢|接着呢|所以呢|咋办|怎么办|怎么说|怎么看|咋看|真的假的|真的吗|不会吧|不对吧|是吧|对吧|对不对|是不是|可以吧|行吧|没错吧|那我|还有呢|还有吗|细说|展开说说)"
)
REDIRECT_TO_OTHERS_RE = re.compile(r"(?:你们|大家|群里|有人|谁|他|她|他们|她们)")
SHORT_INTERJECTION_RE = re.compile(
    r"^(?:\[图片\]|\[表情\]|\[动画表情\]|\[语音\]|\[视频\]|图片|表情|草|艹|6+|w+|哈{1,6}|笑死|确实|雀食|对|嗯|啊|哦|好|好耶|离谱|绷|急|乐|？|\?|!|！|。|…|~|～|\+1)+$",
    re.IGNORECASE,
)


class LookTrigger(Enum):
    """本次看群的触发类型，决定防抖等待、冷却绕过与评分门槛。"""

    ADDRESSED = "addressed"        # 明显对 Bot 说话但未被主链唤醒（点名/回复Bot/强隐式追问）
    CONVERSATION = "conversation"  # 热聊窗口内，刚聊过的群友继续接话
    RHYTHM = "rhythm"              # 定时/定量常规翻看未读


def is_short_interjection(text: str) -> bool:
    """判断是否为极短语气词/附和，用于接龙链穿透。"""
    compact = re.sub(r"\s+", "", str(text or ""))
    if not compact:
        return True
    if SHORT_INTERJECTION_RE.fullmatch(compact):
        return True
    if len(compact) <= 3 and not re.search(
        r"(你|妳|吗|呢|啥|谁|咋|帮|求|\?|？)", compact
    ):
        return True
    return False


def text_mentions_any_name(text: str, names: Iterable[str]) -> str:
    """检查消息文本是否明确提及 Bot 名字或别名（返回命中的词，未命中返回空串）。"""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    for raw_name in names:
        token = str(raw_name or "").strip()
        if len(token) < 2:
            continue
        if re.fullmatch(r"[A-Za-z0-9_\-]{2,}", token):
            if re.search(
                rf"(?<![A-Za-z0-9_\-]){re.escape(token)}(?![A-Za-z0-9_\-])",
                cleaned,
                re.IGNORECASE,
            ):
                return token
        elif token in cleaned:
            return token
    return ""


def compute_implicit_bot_score(
    text: str,
    *,
    mentioned_name: str = "",
    in_bot_conversation: bool = False,
    seconds_since_bot: float = 9999.0,
) -> int:
    """估算一条未 @Bot 的消息有多大概率其实是在对 Bot 说话（0~120）。"""
    cleaned = str(text or "").strip()
    if not cleaned or INHIBIT_INTERJECT_RE.search(cleaned):
        return 0

    score = 0
    if mentioned_name:
        score += 75

    has_direct_pattern = bool(BOT_DIRECT_PATTERN_RE.search(cleaned))
    has_direct_phrase = bool(BOT_DIRECT_PHRASE_RE.search(cleaned))
    has_continuation = bool(BOT_CONTINUATION_RE.search(cleaned))
    has_question = bool(re.search(r"[？?]|(?:吗|嘛|呢)[。！？!?~～]*$", cleaned))
    redirects_group = bool(REDIRECT_TO_OTHERS_RE.search(cleaned)) and not (
        mentioned_name or has_direct_pattern or has_direct_phrase
    )

    if redirects_group:
        return max(0, score - 25)

    if has_direct_pattern:
        score += 42
    if has_direct_phrase:
        score += 36
    if has_continuation:
        score += 28
    if has_question:
        score += 14

    if in_bot_conversation:
        if seconds_since_bot <= 45.0:
            score += 28
        elif seconds_since_bot <= 120.0:
            score += 18
        elif seconds_since_bot <= 180.0:
            score += 10

    if len(cleaned) <= 32 and (mentioned_name or (in_bot_conversation and (has_direct_phrase or has_continuation))):
        score += 8

    return min(120, score)


def detect_two_person_rally(
    recent_msgs: Sequence[object],
    *,
    sender_id: str,
    now: float,
    max_gap_seconds: float = 25.0,
) -> tuple[str, str] | None:
    """检测无 @ 的两人快速来回接龙对话（例如 A -> B -> A -> 当前 B）。

    若命中，返回 (other_sender_id, other_sender_name)，否则返回 None。
    """
    meaningful = []
    for m in reversed(recent_msgs[-10:]):
        if getattr(m, "is_bot", False):
            break
        if is_short_interjection(getattr(m, "content", "")):
            continue
        meaningful.append(m)
        if len(meaningful) >= 4:
            break

    if len(meaningful) < 3:
        return None

    # meaningful 是倒序：[prev1(最近), prev2, prev3, ...]
    prev1, prev2, prev3 = meaningful[0], meaningful[1], meaningful[2]
    p1_id = getattr(prev1, "sender_id", "")
    p2_id = getattr(prev2, "sender_id", "")
    p3_id = getattr(prev3, "sender_id", "")

    if not p1_id or p1_id == sender_id:
        return None
    # 必须是两人交替：prev3(other) -> prev2(sender) -> prev1(other) -> 当前(sender)
    if p2_id != sender_id or p3_id != p1_id:
        return None

    # 检查时间紧密度
    if now - getattr(prev1, "timestamp", 0.0) > max_gap_seconds:
        return None
    if getattr(prev1, "timestamp", 0.0) - getattr(prev2, "timestamp", 0.0) > max_gap_seconds * 1.5:
        return None
    if getattr(prev2, "timestamp", 0.0) - getattr(prev3, "timestamp", 0.0) > max_gap_seconds * 1.5:
        return None

    # 若对方上一句是在叫全群或对 Bot 说，则不算两人私聊接龙
    if getattr(prev1, "target_type", "") in {"at_all", "to_bot", "to_bot_implicit"}:
        return None

    return p1_id, getattr(prev1, "sender_name", "") or p1_id


def infer_message_target(
    *,
    recent_msgs: Sequence[object],
    sender_id: str,
    content: str,
    is_wake: bool,
    signals: dict,
    now: float,
    bot_names: Sequence[str],
    bot_message_ids: set[str],
    conversation_partners: set[str],
    last_bot_speak_time: float,
    conversation_window_seconds: float,
    filter_directed_messages: bool,
    enable_implicit_addressing: bool = True,
) -> tuple[str, str, str, bool]:
    """推断消息的对话指向。

    返回 (target_type, target_id, target_name, skip_interject)：
    - to_bot: 已被 AstrBot 主链唤醒（@Bot / 唤醒词）
    - to_bot_implicit: 明显在对 Bot 说但主链未唤醒（引用 Bot / 提到 Bot 名字 / 强隐式追问）
    - bot_followup: 刚和 Bot 聊过的对象在对话窗口内继续接话
    - at_other / reply_other / reply_in_flow: 定向其他群友
    - at_all: @全体
    - link_only / media_only: 纯卡片或纯无摘要媒体
    - to_group: 公开群聊消息
    """
    at_targets = signals.get("at_targets", [])
    self_id = str(signals.get("self_id", "") or "").strip()
    reply_to_id = str(signals.get("reply_to_id", "") or "").strip()
    reply_sender_id = str(signals.get("reply_sender_id", "") or "").strip()
    reply_sender_name = str(signals.get("reply_sender_name", "") or "").strip()
    is_forward_only = bool(signals.get("has_forward")) and not str(content or "").strip()

    # 1. 已被框架唤醒的直接对 Bot 消息
    if is_wake:
        return ("to_bot", self_id or "bot", "Bot", False)

    # 2. 显式 @Bot 但未被框架标记唤醒（例如部分适配器或配置关闭了 @ 唤醒）
    if any(t.get("is_bot") for t in at_targets):
        return ("to_bot_implicit", self_id or "bot", "Bot", False)

    # 3. 显式引用回复 Bot 的消息（且未被框架唤醒）
    is_reply_to_bot = bool(
        (reply_sender_id and self_id and reply_sender_id == self_id)
        or (reply_to_id and reply_to_id in bot_message_ids)
    )
    if is_reply_to_bot:
        if INHIBIT_INTERJECT_RE.search(content):
            return ("to_group", "", "", True)
        return ("to_bot_implicit", self_id or "bot", "Bot", False)

    # 4. 显式 @ 其他群友（不含 @Bot）
    non_bot_ats = [t for t in at_targets if not t.get("is_bot")]
    if non_bot_ats:
        t = non_bot_ats[0]
        return ("at_other", t.get("id", ""), t.get("name", "群友"), True)

    # 5. 显式引用回复其他群友
    if reply_sender_id and (not self_id or reply_sender_id != self_id):
        target_name = reply_sender_name
        if not target_name:
            for m in reversed(recent_msgs):
                if getattr(m, "sender_id", "") == reply_sender_id:
                    target_name = getattr(m, "sender_name", "")
                    break
        return ("reply_other", reply_sender_id, target_name or reply_sender_id, True)

    # 6. 群友显式表达不希望被打断
    if INHIBIT_INTERJECT_RE.search(content):
        return ("to_group", "", "", True)

    # 7. @全体成员
    if signals.get("at_all"):
        return ("at_all", "all", "全体成员", False)

    # 8. 隐式叫 Bot 名字/别名（排除纯合并转发）
    mentioned_name = ""
    if enable_implicit_addressing and not is_forward_only:
        mentioned_name = text_mentions_any_name(content, bot_names)
        if mentioned_name:
            return ("to_bot_implicit", self_id or "bot", mentioned_name, False)

    # 9. 纯链接/分享卡片 或 纯无文字媒体（注：带图消息若之后拿到视觉摘要，会在评估前自动升级）
    if signals.get("has_link_or_card") and not GROUP_CALLOUT_RE.search(content):
        return ("link_only", "", "", True)
    if signals.get("is_media_only"):
        return ("media_only", "", "", True)

    # 10. 热聊对话窗口内：判断是不是在延续和 Bot 的对话
    seconds_since_bot = (
        now - last_bot_speak_time if last_bot_speak_time > 0 else 9999.0
    )
    in_conv_window = (
        conversation_window_seconds > 0
        and seconds_since_bot <= conversation_window_seconds
        and sender_id in conversation_partners
    )
    if enable_implicit_addressing and in_conv_window and not GROUP_CALLOUT_RE.search(content):
        implicit_score = compute_implicit_bot_score(
            content,
            mentioned_name=mentioned_name,
            in_bot_conversation=True,
            seconds_since_bot=seconds_since_bot,
        )
        # 检查 Bot 发言后是否有其他群友明显插进了新话题
        other_speakers_after_bot = [
            m
            for m in recent_msgs[-8:]
            if not getattr(m, "is_bot", False)
            and getattr(m, "timestamp", 0.0) > last_bot_speak_time
            and getattr(m, "sender_id", "") != sender_id
            and not is_short_interjection(getattr(m, "content", ""))
        ]
        if implicit_score >= 68:
            return ("to_bot_implicit", self_id or "bot", "Bot", False)
        if not other_speakers_after_bot and not REDIRECT_TO_OTHERS_RE.search(content):
            return ("bot_followup", self_id or "bot", "Bot", False)
        if implicit_score >= 42:
            return ("bot_followup", self_id or "bot", "Bot", False)

    # 11. 群友一对一接龙对话过滤（定向他人接话 + 无 @ 两人快速交替接龙）
    if filter_directed_messages and not GROUP_CALLOUT_RE.search(content):
        if recent_msgs:
            last_other = None
            for prev in reversed(list(recent_msgs)[-8:]):
                if getattr(prev, "sender_id", "") != sender_id:
                    if (
                        is_short_interjection(getattr(prev, "content", ""))
                        and getattr(prev, "target_type", "") == "to_group"
                    ):
                        continue
                    last_other = prev
                    break

            if last_other is not None and not getattr(last_other, "is_bot", False):
                gap = now - getattr(last_other, "timestamp", 0.0)
                if getattr(last_other, "target_id", "") == sender_id and gap <= 60.0:
                    return (
                        "reply_in_flow",
                        getattr(last_other, "sender_id", ""),
                        getattr(last_other, "sender_name", ""),
                        True,
                    )
                if (
                    gap <= 15.0
                    and getattr(last_other, "target_type", "") == "reply_in_flow"
                    and getattr(last_other, "target_id", "") == sender_id
                ):
                    return (
                        "reply_in_flow",
                        getattr(last_other, "sender_id", ""),
                        getattr(last_other, "sender_name", ""),
                        True,
                    )

            rally = detect_two_person_rally(
                recent_msgs,
                sender_id=sender_id,
                now=now,
            )
            if rally is not None:
                return ("reply_in_flow", rally[0], rally[1], True)

    return ("to_group", "", "", False)
