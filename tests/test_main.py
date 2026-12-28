import asyncio
import gc
import importlib.util
import json
import sys
import time
import types
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import AsyncMock


class _Logger:
    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None


def _decorator(*_args, **_kwargs):
    return lambda func: func


def _load_plugin_module():
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    star = types.ModuleType("astrbot.api.star")
    event = types.ModuleType("astrbot.api.event")
    provider_api = types.ModuleType("astrbot.api.provider")
    components = types.ModuleType("astrbot.api.message_components")

    class Star:
        def __init__(self, context):
            self.context = context

    class Context:
        pass

    class AstrMessageEvent:
        pass

    class Provider:
        pass

    class Plain:
        def __init__(self, text=""):
            self.text = text

    class At:
        def __init__(self, qq="", name=""):
            self.qq = qq
            self.name = name

    class AtAll(At):
        def __init__(self, name="全体成员"):
            super().__init__(qq="all", name=name)

    class Reply:
        def __init__(
            self,
            id="",
            sender_id="",
            sender_nickname="",
            message_str="",
            chain=None,
        ):
            self.id = id
            self.sender_id = sender_id
            self.sender_nickname = sender_nickname
            self.message_str = message_str
            self.chain = chain or []

    class Image:
        def __init__(self, file="", url=""):
            self.file = file
            self.url = url

    class Json:
        def __init__(self, data=None):
            self.data = data or {}

    class MessageChain:
        def __init__(self, chain=None):
            self.chain = list(chain) if chain else []

        def message(self, text):
            self.chain.append(Plain(text))
            return self

    filter_api = types.SimpleNamespace(
        event_message_type=_decorator,
        after_message_sent=_decorator,
        on_llm_request=_decorator,
        on_llm_response=_decorator,
        permission_type=_decorator,
        command=_decorator,
        EventMessageType=types.SimpleNamespace(GROUP_MESSAGE="group"),
        PermissionType=types.SimpleNamespace(ADMIN="admin"),
    )

    star.Star = Star
    star.Context = Context
    event.AstrMessageEvent = AstrMessageEvent
    event.MessageChain = MessageChain
    event.filter = filter_api
    provider_api.Provider = Provider
    components.Plain = Plain
    components.At = At
    components.AtAll = AtAll
    components.Reply = Reply
    components.Image = Image
    components.Json = Json
    api.star = star
    api.logger = _Logger()
    astrbot.api = api

    modules = {
        "astrbot": astrbot,
        "astrbot.api": api,
        "astrbot.api.star": star,
        "astrbot.api.event": event,
        "astrbot.api.provider": provider_api,
        "astrbot.api.message_components": components,
    }
    previous = {name: sys.modules.get(name) for name in modules}
    sys.modules.update(modules)
    # 清理本地缓存模块，确保重新加载最新代码
    for key in [k for k in list(sys.modules) if k.startswith("_heartflow_local_")]:
        sys.modules.pop(key, None)
    try:
        module_path = Path(__file__).resolve().parents[1] / "main.py"
        spec = importlib.util.spec_from_file_location(
            "heartflow_test_module", module_path
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module, components
    finally:
        for name, old_module in previous.items():
            if old_module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old_module


heartflow, comp = _load_plugin_module()


class _Context:
    def __init__(self, judge_provider=None, main_provider=None, stars=None, astr_config=None):
        self.judge_provider = judge_provider
        self.main_provider = main_provider
        self.sent_messages = []
        self._stars = list(stars or [])
        self._astr_config = astr_config or {}

    def get_provider_by_id(self, _provider_id):
        return self.judge_provider

    async def get_using_provider_async(self, _umo):
        return self.main_provider

    def get_all_stars(self):
        return list(self._stars)

    def get_config(self, umo=None):
        del umo
        return self._astr_config

    async def send_message(self, umo, chain):
        self.sent_messages.append((umo, chain))
        return True


class _Event:
    def __init__(
        self,
        message="hello",
        *,
        wake=False,
        command=False,
        umo=None,
        sender_id="user-1",
        sender_name="alice",
        self_id="bot-1",
        message_id="msg-1",
        components=None,
        bot=None,
    ):
        self.unified_msg_origin = umo or "aiocqhttp:GroupMessage:10001"
        self.message_str = message
        self.is_at_or_wake_command = wake
        self._sender_id = sender_id
        self._sender_name = sender_name
        self._self_id = self_id
        self.bot = bot
        self.message_obj = types.SimpleNamespace(
            message_id=message_id,
            message=(
                list(components)
                if components is not None
                else ([comp.Plain(message)] if message else [])
            ),
        )
        self._extras = {"handlers_parsed_params": {"command": {}} if command else {}}

    def get_messages(self):
        return self.message_obj.message

    def get_sender_name(self):
        return self._sender_name

    def get_sender_id(self):
        return self._sender_id

    def get_self_id(self):
        return self._self_id

    def get_extra(self, key, default=None):
        return self._extras.get(key, default)

    def set_extra(self, key, value):
        self._extras[key] = value

    def is_private_chat(self):
        return False

    def plain_result(self, text):
        return text

    def set_result(self, result):
        self.result = result


def _config(**overrides):
    config = {
        "enable_heartflow": True,
        "judge_provider_name": "judge",
        "judge_max_retries": 1,
        "context_messages_count": 5,
        "judge_context_count": 5,
        "look_interval_seconds": 900,
        "look_unread_threshold": 20,
        "look_debounce_seconds": 0,
        "addressed_debounce_seconds": 0,
        "conversation_cooldown_seconds": 0,
        "min_reply_interval_seconds": 0,
        "judge_cooldown_seconds": 0,
        "judge_max_requests_per_minute": 0,
        "typing_delay_min_seconds": 0.0,
        "typing_delay_max_seconds": 0.0,
        "quiet_hours_mode": "off",
    }
    config.update(overrides)
    return config


class _Response:
    def __init__(self, completion_text, *, role="assistant", result_chain=None):
        self.completion_text = completion_text
        self.role = role
        self.result_chain = result_chain


class _FakePrivateCompanion:
    """模拟运行中的 astrbot_plugin_private_companion v6.7.0 实例。"""

    def __init__(
        self,
        *,
        bot_name="伊地知虹夏",
        wakeup_words=None,
        obs_vision=None,
        cache_vision=None,
        on_demand_vision="",
        split_parts=None,
        reply_style_prompt="每次回复至多三句话，口语化简洁。",
        voice_prompt="使用语气词如“嘛”、“哦”、“呢”、“啦”、“～”",
        slang_meanings_text="下北泽大天使=对虹夏的爱称",
    ):
        self.bot_name = bot_name
        self._wakeup_words = list(wakeup_words) if wakeup_words is not None else [bot_name, "虹夏"]
        self._obs_vision = dict(obs_vision or {})
        self._cache_vision = dict(cache_vision or {})
        self._on_demand_vision = on_demand_vision
        self._split_parts = split_parts
        self._reply_style_prompt = reply_style_prompt
        self._voice_prompt = voice_prompt
        self._slang_meanings_text = slang_meanings_text
        self._data_lock = asyncio.Lock()
        self.recorded_bot_replies = []
        self.on_demand_calls = []
        # 故意放一个陈旧的 daily_state.sleep_runtime，验证 Heartflow 绝不读生活状态/睡眠
        self.data = {
            "daily_state": {
                "energy": 10,
                "mood_bias": "疲惫",
                "weather": "暴雨",
                "sleep_runtime": {"phase": "sleeping"},
            },
            "daily_plan": {},
        }
        self._groups = {
            "10001": {
                "group_id": "10001",
                "atmosphere": {"pace": "活跃", "mood": "轻松"},
                "slang_terms": [{"term": "绝绝子", "count": 5}],
                "topic_threads": [{"topic": "周末聚餐"}],
                "group_episodes": [
                    {
                        "summary": "群里刚聊完排练室预约和周末拉面",
                        "avoid_repeat": ["昨天停电"],
                    }
                ],
                "recent_bot_replies": [],
                "last_group_wakeup_at": 0.0,
            }
        }

    def persona_setting(self, key, default=""):
        mapping = {
            "bot_name": self.bot_name,
            "reply_style_prompt": self._reply_style_prompt,
            "enable_persona_voice_channels": True,
            "persona_conversation_voice_prompt": self._voice_prompt,
        }
        return mapping.get(key, default)

    def _configured_group_direct_wakeup_words(self):
        return list(self._wakeup_words)

    def _configured_group_owner_direct_wakeup_words(self):
        return []

    def _get_group(self, group_id):
        return self._groups.setdefault(
            str(group_id), {"group_id": str(group_id), "recent_bot_replies": []}
        )

    def _group_slang_term_is_promoted(self, _group, item):
        return item.get("count", 0) >= 2

    def _format_group_slang_meanings_for_prompt(self, _group):
        return self._slang_meanings_text

    def _group_image_summary_from_observation(self, *, group_id, sender_id, text, message_id):
        del group_id, sender_id, text
        return self._obs_vision.get(message_id, "")

    def _group_image_cached_summary_from_sources(self, sources):
        for src in sources:
            if src in self._cache_vision:
                return self._cache_vision[src]
        return ""

    async def _transcribe_private_inbound_images(self, sources, **kwargs):
        self.on_demand_calls.append((list(sources), kwargs))
        return self._on_demand_vision

    async def _update_group_observation_image_vision(self, **kwargs):
        self._obs_vision[kwargs.get("message_id", "")] = kwargs.get("summary", "")
        return True

    def _record_group_bot_reply(self, group, **kwargs):
        self.recorded_bot_replies.append((group.get("group_id"), kwargs))
        group.setdefault("recent_bot_replies", []).append(kwargs)
        return kwargs

    def _feature_enabled_or_temp_unlocked(self, name):
        return bool(self._split_parts) and name == "enable_segmented_proactive_reply"

    def _split_proactive_text(self, text, **kwargs):
        del text, kwargs
        return list(self._split_parts) if self._split_parts else None


class _FakeMemoryBridge:
    """模拟运行中的 astrbot_plugin_memory_companion v1.10.4 桥接对象。"""

    def __init__(self, recalled_text=""):
        self.recalled_text = recalled_text
        self.compose_calls = []
        self.visible_turns = []

    async def compose_context(self, **kwargs):
        self.compose_calls.append(kwargs)
        return self.recalled_text

    async def record_visible_turn(self, **kwargs):
        self.visible_turns.append(kwargs)
        return "turn-1"


def _make_star_meta(name, instance, activated=True):
    return types.SimpleNamespace(
        name=name,
        display_name=name,
        root_dir_name=name,
        module_path=name,
        star_cls=instance,
        activated=activated,
    )


class HeartflowAddressingTests(unittest.IsolatedAsyncioTestCase):
    async def test_at_other_and_reply_other_are_marked_directed(self):
        plugin = heartflow.HeartflowPlugin(_Context(), _config())
        try:
            e1 = _Event(
                "晚上开黑吗",
                sender_id="u1",
                sender_name="张三",
                components=[comp.At(qq="u2", name="李四"), comp.Plain("晚上开黑吗")],
            )
            e2 = _Event(
                "好啊九点",
                sender_id="u2",
                sender_name="李四",
                components=[
                    comp.Reply(id="m1", sender_id="u1", sender_nickname="张三", message_str="晚上开黑吗"),
                    comp.Plain("好啊九点"),
                ],
            )
            await plugin.on_group_message(e1)
            await plugin.on_group_message(e2)

            buf = plugin._get_raw_buffer(e1.unified_msg_origin)
            self.assertEqual(buf[0].target_type, "at_other")
            self.assertTrue(buf[0].skip_interject)
            self.assertEqual(buf[1].target_type, "reply_other")
            self.assertTrue(buf[1].skip_interject)
            self.assertFalse(plugin._batch_has_interjectable_candidate(buf))
        finally:
            await plugin.terminate()

    async def test_one_on_one_flow_without_at_is_detected(self):
        plugin = heartflow.HeartflowPlugin(_Context(), _config())
        try:
            e1 = _Event(
                "你作业交了吗",
                sender_id="u1",
                sender_name="张三",
                components=[comp.At(qq="u2", name="李四"), comp.Plain("你作业交了吗")],
            )
            e2 = _Event("交完了刚刚传上去", sender_id="u2", sender_name="李四")
            e3 = _Event("我还没写完呢", sender_id="u1", sender_name="张三")

            await plugin.on_group_message(e1)
            await plugin.on_group_message(e2)
            await plugin.on_group_message(e3)

            buf = plugin._get_raw_buffer(e1.unified_msg_origin)
            self.assertEqual(buf[1].target_type, "reply_in_flow")
            self.assertEqual(buf[1].target_id, "u1")
            self.assertEqual(buf[2].target_type, "reply_in_flow")
            self.assertEqual(buf[2].target_id, "u2")
            self.assertFalse(plugin._batch_has_interjectable_candidate(buf))
        finally:
            await plugin.terminate()

    async def test_two_person_rally_without_initial_at_is_detected(self):
        plugin = heartflow.HeartflowPlugin(_Context(), _config())
        try:
            umo = "aiocqhttp:GroupMessage:rally"
            await plugin.on_group_message(_Event("你昨天几点走的", umo=umo, sender_id="u1", sender_name="甲"))
            await plugin.on_group_message(_Event("大概十点多吧", umo=umo, sender_id="u2", sender_name="乙"))
            await plugin.on_group_message(_Event("怪不得我没碰到你", umo=umo, sender_id="u1", sender_name="甲"))
            await plugin.on_group_message(_Event("下次早点喊你", umo=umo, sender_id="u2", sender_name="乙"))

            buf = plugin._get_raw_buffer(umo)
            self.assertEqual(buf[-1].target_type, "reply_in_flow")
            self.assertTrue(buf[-1].skip_interject)
        finally:
            await plugin.terminate()

    async def test_implicit_bot_name_and_reply_bot_trigger_addressed_mode(self):
        plugin = heartflow.HeartflowPlugin(
            _Context(), _config(bot_aliases=["小星"], look_interval_seconds=900, look_debounce_seconds=5, addressed_debounce_seconds=2)
        )
        try:
            umo = "aiocqhttp:GroupMessage:addressed"
            await plugin.on_group_message(_Event("小星你晚上吃啥呀", umo=umo, sender_id="u1", sender_name="小明"))
            buf = plugin._get_raw_buffer(umo)
            self.assertEqual(buf[0].target_type, "to_bot_implicit")
            self.assertFalse(buf[0].skip_interject)
            self.assertTrue(plugin._is_safe_focus(buf[0]))

            # 隐式点名应走短防抖（<= 2s），绝不等 900s 定时
            wait = plugin._compute_next_wait_seconds(umo)
            self.assertLessEqual(wait, 2.5)

            # 引用回复 Bot 消息但未触发 framework wake 也应归类为 to_bot_implicit
            await plugin.on_group_message(
                _Event(
                    "真的吗我也要试试",
                    umo=umo,
                    sender_id="u2",
                    sender_name="小红",
                    components=[
                        comp.Reply(id="bot-m1", sender_id="bot-1", sender_nickname="Bot", message_str="很好吃"),
                        comp.Plain("真的吗我也要试试"),
                    ],
                )
            )
            self.assertEqual(plugin._get_raw_buffer(umo)[-1].target_type, "to_bot_implicit")
        finally:
            await plugin.terminate()

    async def test_conversation_followup_window_triggers_fast_look(self):
        plugin = heartflow.HeartflowPlugin(
            _Context(),
            _config(
                look_interval_seconds=900,
                conversation_window_seconds=180,
                conversation_cooldown_seconds=10,
            ),
        )
        try:
            umo = "aiocqhttp:GroupMessage:conv"
            # 模拟刚和 u1 聊完天
            state = plugin._get_chat_state(umo)
            now = time.time()
            state.last_bot_speak_time = now - 15
            state.last_look_time = now - 15
            state.last_read_ts = now - 15
            state.conversation_partners = {"u1"}

            await plugin.on_group_message(_Event("那还有别的推荐吗？", umo=umo, sender_id="u1", sender_name="小明"))
            unread = plugin._get_unread_messages(umo)
            trigger = plugin._detect_unread_trigger(umo, unread)
            self.assertIn(trigger, {heartflow.LookTrigger.CONVERSATION, heartflow.LookTrigger.ADDRESSED})
            wait = plugin._compute_next_wait_seconds(umo)
            self.assertLess(wait, 20.0)
        finally:
            await plugin.terminate()

    async def test_group_callout_breaks_flow_and_becomes_interjectable(self):
        plugin = heartflow.HeartflowPlugin(_Context(), _config())
        try:
            e1 = _Event(
                "你作业交了吗",
                sender_id="u1",
                sender_name="张三",
                components=[comp.At(qq="u2", name="李四"), comp.Plain("你作业交了吗")],
            )
            e2 = _Event("大家觉得这周实验难吗", sender_id="u2", sender_name="李四")

            await plugin.on_group_message(e1)
            await plugin.on_group_message(e2)

            buf = plugin._get_raw_buffer(e1.unified_msg_origin)
            self.assertEqual(buf[1].target_type, "to_group")
            self.assertFalse(buf[1].skip_interject)
            self.assertTrue(plugin._batch_has_interjectable_candidate(buf))
        finally:
            await plugin.terminate()

    async def test_directed_only_batch_skips_judge_llm_and_advances_watermark(self):
        judge = AsyncMock()
        plugin = heartflow.HeartflowPlugin(_Context(), _config())
        plugin.judge_unread_batch = judge
        try:
            umo = "aiocqhttp:GroupMessage:directed"
            e1 = _Event(
                "你到家了吗",
                umo=umo,
                sender_id="u1",
                sender_name="张三",
                components=[comp.At(qq="u2", name="李四"), comp.Plain("你到家了吗")],
            )
            e2 = _Event("刚进门", umo=umo, sender_id="u2", sender_name="李四")
            await plugin.on_group_message(e1)
            await plugin.on_group_message(e2)

            await plugin._run_look_cycle(umo)

            judge.assert_not_awaited()
            state = plugin._get_chat_state(umo)
            self.assertEqual(state.skipped_directed_batches, 1)
            self.assertEqual(plugin._get_unread_messages(umo), [])
        finally:
            await plugin.terminate()


class HeartflowSegmentationTests(unittest.TestCase):
    def test_splits_chinese_sentences_and_strips_trailing_period(self):
        seg = heartflow._seg_mod
        parts = seg.split_reply_text(
            "这家拉面我上周刚去过！溏心蛋超绝。不过汤底稍微有点咸。",
            max_segments=3,
            min_segment_chars=4,
            strip_trailing_period=True,
        )
        self.assertEqual(parts, ["这家拉面我上周刚去过！", "溏心蛋超绝", "不过汤底稍微有点咸"])

    def test_protects_quotes_brackets_and_urls(self):
        seg = heartflow._seg_mod
        parts = seg.split_reply_text(
            '刚才看到一句“别急！慢慢来。”挺有道理的。链接在这 https://example.com/a.b?x=1！',
            max_segments=3,
            min_segment_chars=4,
            strip_trailing_period=True,
        )
        self.assertEqual(len(parts), 2)
        self.assertIn("“别急！慢慢来。”", parts[0])
        self.assertIn("https://example.com/a.b?x=1", parts[1])

    def test_explicit_split_markers_are_cleaned_and_split(self):
        seg = heartflow._seg_mod
        parts = seg.split_reply_text(
            "哈哈笑死我了<<PRIVATE_COMPANION_SPLIT>>这也太离谱了吧。",
            max_segments=3,
            strip_trailing_period=True,
        )
        self.assertEqual(parts, ["哈哈笑死我了", "这也太离谱了吧"])
        self.assertNotIn("SPLIT", "".join(parts))


class HeartflowLookRhythmAndReplyTests(unittest.IsolatedAsyncioTestCase):
    async def test_look_interval_and_unread_threshold_calculation(self):
        plugin = heartflow.HeartflowPlugin(
            _Context(),
            _config(
                look_interval_seconds=900,
                look_unread_threshold=3,
                look_debounce_seconds=5,
            ),
        )
        try:
            umo = "aiocqhttp:GroupMessage:rhythm"
            now = time.time()
            state = plugin._get_chat_state(umo)
            state.last_look_time = now - 10

            plugin._raw_msg_buffer[umo] = deque(
                [heartflow.RawMessage("a", "u1", "m1", now - 2)], maxlen=50
            )
            wait1 = plugin._compute_next_wait_seconds(umo, now=now)
            self.assertGreater(wait1, 800)

            plugin._raw_msg_buffer[umo].extend(
                [
                    heartflow.RawMessage("b", "u2", "m2", now - 2),
                    heartflow.RawMessage("c", "u3", "m3", now - 2),
                ]
            )
            wait2 = plugin._compute_next_wait_seconds(umo, now=now)
            self.assertAlmostEqual(wait2, 3.0, places=1)
        finally:
            await plugin.terminate()

    async def test_multi_bubble_json_and_multi_focus_reply(self):
        class JudgeProvider(heartflow.Provider):
            async def text_chat(self, **_kwargs):
                return _Response(
                    json.dumps(
                        {
                            "relevance": 9,
                            "willingness": 9,
                            "social": 9,
                            "timing": 9,
                            "continuity": 8,
                            "focus_index": 0,
                            "secondary_focus_index": 2,
                            "topic_summary": "拉面推荐与游戏更新",
                            "should_quote": False,
                            "reply_plan": "multi_topic",
                            "reasoning": "两条都是公开话题",
                        },
                        ensure_ascii=False,
                    )
                )

        class MainProvider(heartflow.Provider):
            async def text_chat(self, **_kwargs):
                return _Response(
                    json.dumps(
                        {
                            "replies": [
                                {"content": "街角那家豚骨超赞，溏心蛋绝了。", "reply_to": 0},
                                {"content": "新版本我也刚下好！晚上冲吗", "reply_to": 2},
                            ]
                        },
                        ensure_ascii=False,
                    )
                )

        ctx = _Context(judge_provider=JudgeProvider(), main_provider=MainProvider())
        plugin = heartflow.HeartflowPlugin(ctx, _config())
        try:
            umo = "aiocqhttp:GroupMessage:multi"
            await plugin.on_group_message(_Event("周末吃哪家拉面呀", umo=umo, sender_id="u1", sender_name="王五", message_id="m0"))
            await plugin.on_group_message(_Event("好饿", umo=umo, sender_id="u2", sender_name="赵六", message_id="m1"))
            await plugin.on_group_message(_Event("新版本终于更新了！", umo=umo, sender_id="u3", sender_name="孙七", message_id="m2"))

            await plugin._run_look_cycle(umo)

            # 第二条回复被分段（！拆两句），共发出 3 条气泡
            self.assertGreaterEqual(len(ctx.sent_messages), 2)
            first_chain = ctx.sent_messages[0][1].chain
            self.assertIsInstance(first_chain[0], comp.Reply)
            self.assertEqual(first_chain[0].id, "m0")
            # 确认句末中文句号已清理
            self.assertEqual(first_chain[-1].text, "街角那家豚骨超赞，溏心蛋绝了")
            # 确认第二焦点也被正确引用
            quoted_ids = [
                c.id
                for _u, ch in ctx.sent_messages
                for c in ch.chain
                if isinstance(c, comp.Reply)
            ]
            self.assertIn("m2", quoted_ids)
        finally:
            await plugin.terminate()

    async def test_quotes_focus_when_topic_buried_by_later_messages(self):
        class JudgeProvider(heartflow.Provider):
            async def text_chat(self, **_kwargs):
                return _Response(
                    json.dumps(
                        {
                            "relevance": 9,
                            "willingness": 9,
                            "social": 9,
                            "timing": 9,
                            "continuity": 8,
                            "focus_index": 0,
                            "topic_summary": "老话题",
                            "should_quote": True,
                        }
                    )
                )

        class MainProvider(heartflow.Provider):
            async def text_chat(self, **_kwargs):
                return _Response("我也觉得那个不错")

        ctx = _Context(judge_provider=JudgeProvider(), main_provider=MainProvider())
        plugin = heartflow.HeartflowPlugin(ctx, _config())
        try:
            umo = "aiocqhttp:GroupMessage:quote"
            for i in range(4):
                await plugin.on_group_message(
                    _Event(
                        f"msg-{i}",
                        umo=umo,
                        sender_id=f"u{i}",
                        sender_name=f"user{i}",
                        message_id=f"id-{i}",
                    )
                )

            await plugin._run_look_cycle(umo)

            self.assertEqual(len(ctx.sent_messages), 1)
            chain = ctx.sent_messages[0][1].chain
            self.assertIsInstance(chain[0], comp.Reply)
            self.assertEqual(chain[0].id, "id-0")
        finally:
            await plugin.terminate()

    async def test_judge_selecting_directed_message_as_focus_is_blocked(self):
        class JudgeProvider(heartflow.Provider):
            async def text_chat(self, **_kwargs):
                return _Response(
                    json.dumps(
                        {
                            "relevance": 9,
                            "willingness": 9,
                            "social": 9,
                            "timing": 9,
                            "continuity": 9,
                            "focus_index": 0,
                            "topic_summary": "打断别人",
                        }
                    )
                )

        class MainProvider(heartflow.Provider):
            async def text_chat(self, **_kwargs):
                raise AssertionError("不应调用主模型")

        ctx = _Context(judge_provider=JudgeProvider(), main_provider=MainProvider())
        plugin = heartflow.HeartflowPlugin(ctx, _config())
        try:
            umo = "aiocqhttp:GroupMessage:blockfocus"
            await plugin.on_group_message(
                _Event(
                    "明天几点碰头",
                    umo=umo,
                    sender_id="u1",
                    sender_name="张三",
                    components=[comp.At(qq="u2", name="李四"), comp.Plain("明天几点碰头")],
                )
            )
            await plugin.on_group_message(
                _Event("今天天气真好", umo=umo, sender_id="u3", sender_name="王五")
            )

            await plugin._run_look_cycle(umo)
            self.assertEqual(ctx.sent_messages, [])
        finally:
            await plugin.terminate()

    async def test_main_model_skip_token_cancels_send(self):
        class JudgeProvider(heartflow.Provider):
            async def text_chat(self, **_kwargs):
                return _Response(
                    json.dumps(
                        {
                            "relevance": 8,
                            "willingness": 8,
                            "social": 8,
                            "timing": 8,
                            "continuity": 8,
                            "focus_index": 0,
                        }
                    )
                )

        class MainProvider(heartflow.Provider):
            async def text_chat(self, **_kwargs):
                return _Response("[SKIP]")

        ctx = _Context(judge_provider=JudgeProvider(), main_provider=MainProvider())
        plugin = heartflow.HeartflowPlugin(ctx, _config())
        try:
            umo = "aiocqhttp:GroupMessage:skip"
            await plugin.on_group_message(_Event("随便聊聊", umo=umo))
            await plugin._run_look_cycle(umo)
            self.assertEqual(ctx.sent_messages, [])
            self.assertEqual(plugin._get_chat_state(umo).total_replies, 0)
        finally:
            await plugin.terminate()

    async def test_self_share_limit_prevents_spamming(self):
        judge = AsyncMock()
        plugin = heartflow.HeartflowPlugin(
            _Context(), _config(self_share_limit=0.25)
        )
        plugin.judge_unread_batch = judge
        try:
            umo = "aiocqhttp:GroupMessage:share"
            now = time.time()
            plugin._raw_msg_buffer[umo] = deque(
                [
                    heartflow.RawMessage("bot", "bot", "b1", now - 20, is_bot=True),
                    heartflow.RawMessage("u1", "u1", "m1", now - 10, is_bot=False),
                    heartflow.RawMessage("u2", "u2", "m2", now - 5, is_bot=False),
                ],
                maxlen=50,
            )
            await plugin._run_look_cycle(umo)
            judge.assert_not_awaited()
            self.assertEqual(plugin._get_unread_messages(umo), [])
        finally:
            await plugin.terminate()

    async def test_wake_message_records_context_and_advances_watermark(self):
        plugin = heartflow.HeartflowPlugin(_Context(), _config())
        try:
            wake_event = _Event("@bot question", wake=True)
            command_event = _Event("/help", wake=True, command=True)

            await plugin.on_group_message(wake_event)
            await plugin.on_group_message(command_event)

            messages = plugin._get_raw_buffer(wake_event.unified_msg_origin)
            self.assertEqual([m.content for m in messages], ["@bot question"])
            self.assertEqual(
                plugin._get_unread_messages(wake_event.unified_msg_origin), []
            )
        finally:
            await plugin.terminate()


class HeartflowCompanionAndImageBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_reuses_companion_image_vision_memory_and_syncs_back(self):
        fake_pc = _FakePrivateCompanion(
            obs_vision={"img-m1": "一只橘猫趴在机械键盘上打哈欠"},
        )
        fake_mc_bridge = _FakeMemoryBridge(recalled_text="[群聊记忆] 小明家里养了一只橘猫叫大橘")
        fake_mc_plugin = types.SimpleNamespace(memory_companion=fake_mc_bridge)

        judge_prompts = []
        main_calls = []

        class JudgeProvider(heartflow.Provider):
            async def text_chat(self, **kwargs):
                judge_prompts.append(kwargs)
                return _Response(
                    json.dumps(
                        {
                            "relevance": 9,
                            "willingness": 9,
                            "social": 9,
                            "timing": 9,
                            "continuity": 8,
                            "focus_index": 0,
                            "topic_summary": "大橘占领键盘",
                            "should_quote": False,
                        },
                        ensure_ascii=False,
                    )
                )

        class MainProvider(heartflow.Provider):
            async def text_chat(self, **kwargs):
                main_calls.append(kwargs)
                # 模拟不支持 image_urls 时自动降级重试
                if kwargs.get("image_urls"):
                    raise RuntimeError("image input not supported")
                return _Response(
                    json.dumps(
                        {"replies": [{"content": "大橘又来霸占你的键盘了哈哈"}]},
                        ensure_ascii=False,
                    )
                )

        ctx = _Context(
            judge_provider=JudgeProvider(),
            main_provider=MainProvider(),
            stars=[
                _make_star_meta("astrbot_plugin_private_companion", fake_pc),
                _make_star_meta("astrbot_plugin_memory_companion", fake_mc_plugin),
            ],
        )
        plugin = heartflow.HeartflowPlugin(ctx, _config())
        try:
            umo = "aiocqhttp:GroupMessage:10001"
            # 纯图片消息（无文字）
            await plugin.on_group_message(
                _Event(
                    "",
                    umo=umo,
                    sender_id="u1",
                    sender_name="小明",
                    message_id="img-m1",
                    components=[comp.Image(url="https://example.com/cat.jpg")],
                )
            )
            await plugin._run_look_cycle(umo)

            # 1. 纯图通过陪伴插件观察摘要升级为可评估消息，进入小模型
            self.assertEqual(len(judge_prompts), 1)
            self.assertIn("一只橘猫趴在机械键盘上打哈欠", judge_prompts[0]["prompt"])

            # 2. 主模型先尝试携带原图，报错后自动降级为纯文本重试成功，且已注入精准召回的群记忆
            self.assertEqual(len(main_calls), 2)
            self.assertEqual(main_calls[0]["image_urls"], ["https://example.com/cat.jpg"])
            self.assertEqual(main_calls[1]["image_urls"], [])
            self.assertIn("大橘", main_calls[0]["prompt"])

            # 3. 记忆插件严格以 scope="group" + 显式 group_id="10001" 召回
            self.assertEqual(len(fake_mc_bridge.compose_calls), 1)
            self.assertEqual(fake_mc_bridge.compose_calls[0]["session_context"]["scope"], "group")
            self.assertEqual(fake_mc_bridge.compose_calls[0]["session_context"]["group_id"], "10001")

            # 4. 回复成功发送并双向写回陪伴插件与记忆插件
            self.assertEqual(len(ctx.sent_messages), 1)
            self.assertEqual(len(fake_pc.recorded_bot_replies), 1)
            self.assertEqual(len(fake_mc_bridge.visible_turns), 1)
            self.assertEqual(fake_mc_bridge.visible_turns[0]["scope"], "group")
            self.assertEqual(plugin._bridge.stats.image_hits_observation, 1)
            self.assertEqual(plugin._bridge.stats.memory_recall_hits, 1)
        finally:
            await plugin.terminate()

    async def test_memory_recall_skips_when_judge_rejects_and_circuit_breaks_timeouts(self):
        class SlowOrEmptyMemoryBridge:
            def __init__(self):
                self.calls = 0
                self.mode = "timeout"

            async def compose_context(self, **kwargs):
                del kwargs
                self.calls += 1
                if self.mode == "timeout":
                    await asyncio.sleep(0.2)
                    return "late"
                if self.mode == "empty":
                    return ""
                return "[群聊记忆] 命中"

        class RejectJudge(heartflow.Provider):
            async def text_chat(self, **_kwargs):
                return _Response(
                    '{"relevance":2,"willingness":2,"social":2,"timing":2,"continuity":2}'
                )

        mc_bridge = SlowOrEmptyMemoryBridge()
        mc_plugin = types.SimpleNamespace(memory_companion=mc_bridge)
        ctx = _Context(
            judge_provider=RejectJudge(),
            stars=[_make_star_meta("astrbot_plugin_memory_companion", mc_plugin)],
        )
        plugin = heartflow.HeartflowPlugin(ctx, _config())
        try:
            umo = "伊地知虹夏:GroupMessage:10001"
            # 1. 默认 reply_only 模式：小模型判定不回复时，完全不调用记忆检索
            await plugin.on_group_message(_Event("随便水水", umo=umo, sender_id="u1"))
            await plugin._run_look_cycle(umo)
            self.assertEqual(mc_bridge.calls, 0)

            # 2. 连续 3 次超时后触发熔断，第 4 次直接跳过不等待
            for _ in range(3):
                res = await plugin._bridge.compose_group_memory_context(
                    umo=umo,
                    group_id="10001",
                    query="测试超时",
                    timeout_seconds=0.05,
                )
                self.assertEqual(res, "")
            self.assertEqual(plugin._bridge.stats.memory_recall_timeouts, 3)
            self.assertEqual(mc_bridge.calls, 3)

            res4 = await plugin._bridge.compose_group_memory_context(
                umo=umo,
                group_id="10001",
                query="熔断期间应跳过",
                timeout_seconds=0.5,
            )
            self.assertEqual(res4, "")
            self.assertEqual(mc_bridge.calls, 3)
            self.assertEqual(plugin._bridge.stats.memory_recall_circuit_skips, 1)

            # 3. 刷新缓存重置熔断后，空结果与正常命中均正确计数
            plugin._bridge.invalidate_cache()
            mc_bridge.mode = "empty"
            self.assertEqual(
                await plugin._bridge.compose_group_memory_context(
                    umo=umo, group_id="10001", query="空结果", timeout_seconds=1.0
                ),
                "",
            )
            self.assertEqual(plugin._bridge.stats.memory_recall_empty, 1)

            mc_bridge.mode = "hit"
            hit_text = await plugin._bridge.compose_group_memory_context(
                umo=umo, group_id="10001", query="正常命中", timeout_seconds=1.0
            )
            self.assertIn("命中", hit_text)
            self.assertEqual(plugin._bridge.stats.memory_recall_hits, 1)
        finally:
            await plugin.terminate()

    async def test_companion_wakeup_and_on_llm_request_prevent_double_reply(self):
        fake_pc = _FakePrivateCompanion(bot_name="伊地知虹夏", wakeup_words=["伊地知虹夏", "虹夏"])
        judge = AsyncMock(
            return_value=heartflow.JudgeResult(
                should_reply=False, reasoning="test", failed=False
            )
        )
        ctx = _Context(
            stars=[_make_star_meta("astrbot_plugin_private_companion", fake_pc)]
        )
        plugin = heartflow.HeartflowPlugin(ctx, _config())
        plugin.judge_unread_batch = judge
        try:
            umo = "伊地知虹夏:GroupMessage:10001"
            # 1. 即使陪伴插件 data 里残留 sleep_runtime="sleeping"，Heartflow 也绝不依赖睡眠状态阻断正常评估
            await plugin.on_group_message(_Event("周末去哪玩好呢", umo=umo, sender_id="u1"))
            await plugin._run_look_cycle(umo)
            self.assertEqual(judge.await_count, 1)

            # 2. 陪伴插件已通过名称/兴趣词唤醒并写入 last_group_wakeup_at -> Heartflow 礼让不双回复
            await plugin.on_group_message(_Event("虹夏今天练鼓吗", umo=umo, sender_id="u1"))
            fake_pc._groups["10001"]["last_group_wakeup_at"] = time.time()
            await plugin._run_look_cycle(umo)
            self.assertEqual(judge.await_count, 1)
            self.assertEqual(plugin._bridge.stats.wakeup_yields, 1)

            # 3. AstrBot 主链触发 on_llm_request（例如陪伴插件热聊续接拉起主链）-> Heartflow 推进水位不重复回复
            ev = _Event("那下周呢", umo=umo, sender_id="u1")
            await plugin.on_group_message(ev)
            await plugin.on_llm_request(ev, object())
            self.assertEqual(plugin._get_unread_messages(umo), [])
        finally:
            await plugin.terminate()

    async def test_syncs_companion_voice_style_slang_meanings_and_episodes(self):
        fake_pc = _FakePrivateCompanion(
            bot_name="伊地知虹夏",
            reply_style_prompt="每次回复至多三句话，口语化简洁。",
            voice_prompt="使用语气词如“嘛”、“哦”、“呢”、“啦”、“～”",
            slang_meanings_text="下北泽大天使=对虹夏的爱称",
        )
        judge_calls = []
        main_calls = []

        class JudgeProvider(heartflow.Provider):
            async def text_chat(self, **kwargs):
                judge_calls.append(kwargs)
                return _Response(
                    json.dumps(
                        {
                            "relevance": 9,
                            "willingness": 9,
                            "social": 9,
                            "timing": 9,
                            "continuity": 8,
                            "focus_index": 0,
                            "topic_summary": "周末排练",
                        },
                        ensure_ascii=False,
                    )
                )

        class MainProvider(heartflow.Provider):
            async def text_chat(self, **kwargs):
                main_calls.append(kwargs)
                return _Response(
                    json.dumps(
                        {"replies": [{"content": "好呀好呀，周末一起去嘛～"}]},
                        ensure_ascii=False,
                    )
                )

        ctx = _Context(
            judge_provider=JudgeProvider(),
            main_provider=MainProvider(),
            stars=[_make_star_meta("astrbot_plugin_private_companion", fake_pc)],
        )
        plugin = heartflow.HeartflowPlugin(ctx, _config())
        try:
            umo = "伊地知虹夏:GroupMessage:10001"
            await plugin.on_group_message(_Event("下北泽大天使周末有空吗", umo=umo, sender_id="u1"))
            await plugin._run_look_cycle(umo)

            # 小模型收到黑话释义、近期群片段与避免重复话题，但不包含已移除的 companion_state/暴雨/睡眠
            self.assertEqual(len(judge_calls), 1)
            self.assertIn("下北泽大天使=对虹夏的爱称", judge_calls[0]["prompt"])
            self.assertIn("群里刚聊完排练室预约和周末拉面", judge_calls[0]["prompt"])
            self.assertIn("昨天停电", judge_calls[0]["prompt"])
            self.assertNotIn("companion_state", judge_calls[0]["prompt"])
            self.assertNotIn("暴雨", judge_calls[0]["prompt"])

            # 主模型系统提示词融合了陪伴插件的口吻风格
            self.assertEqual(len(main_calls), 1)
            self.assertIn("角色口语风格同步", main_calls[0]["system_prompt"])
            self.assertIn("每次回复至多三句话", main_calls[0]["system_prompt"])
            self.assertIn("嘛", main_calls[0]["system_prompt"])
        finally:
            await plugin.terminate()

    async def test_on_demand_image_caption_and_quoted_image_lookup(self):
        fake_pc = _FakePrivateCompanion(
            bot_name="小星",
            obs_vision={"old-img-id": "一盘刚出锅的蛋炒饭"},
            on_demand_vision="一张写着“召唤小星出来聊天”的搞笑表情包",
        )
        ctx = _Context(
            stars=[_make_star_meta("astrbot_plugin_private_companion", fake_pc)]
        )
        plugin = heartflow.HeartflowPlugin(ctx, _config())
        try:
            umo = "aiocqhttp:GroupMessage:10001"
            # 1. 未命中观察与缓存时按需识图，且图内文字提及 Bot 名称 -> 升级为 to_bot_implicit
            await plugin.on_group_message(
                _Event(
                    "",
                    umo=umo,
                    sender_id="u1",
                    sender_name="小明",
                    message_id="new-img-1",
                    components=[comp.Image(url="https://example.com/meme.png")],
                )
            )
            # 2. 引用历史图片（本地缓冲没有原图，但陪伴插件观察记录里有 old-img-id）
            await plugin.on_group_message(
                _Event(
                    "这盘看着好香啊",
                    umo=umo,
                    sender_id="u2",
                    sender_name="小红",
                    message_id="q-msg-2",
                    components=[
                        comp.Reply(id="old-img-id", sender_id="", message_str="[图片]"),
                        comp.Plain("这盘看着好香啊"),
                    ],
                )
            )
            unread = plugin._get_unread_messages(umo)
            await plugin._enrich_unread_images(umo, unread, allow_on_demand=True)

            self.assertEqual(len(fake_pc.on_demand_calls), 1)
            self.assertEqual(unread[0].target_type, "to_bot_implicit")
            self.assertIn("召唤小星出来聊天", unread[0].content)
            self.assertIn("蛋炒饭", unread[1].content)
        finally:
            await plugin.terminate()

    async def test_mid_burst_wake_aborts_remaining_bubbles(self):
        ctx = _Context()
        plugin = heartflow.HeartflowPlugin(
            ctx,
            _config(
                typing_delay_min_seconds=0.02,
                typing_delay_max_seconds=0.03,
            ),
        )
        original_send = ctx.send_message

        async def _send_and_trigger_wake(umo, chain):
            res = await original_send(umo, chain)
            # 第一条发出后模拟群友立刻 @Bot
            plugin._get_chat_state(umo).last_bot_wake_time = time.time() + 10.0
            return res

        ctx.send_message = _send_and_trigger_wake
        try:
            umo = "aiocqhttp:GroupMessage:abort"
            m0 = heartflow.RawMessage("小明", "u1", "聊聊呗", time.time(), message_id="m0")
            sent = await plugin._send_proactive_replies(
                umo=umo,
                unread=[m0],
                focus_pairs=[(0, m0)],
                planned_replies=[
                    heartflow.PlannedReplyItem("第一条先发出去", None),
                    heartflow.PlannedReplyItem("第二条应该被刹车拦截", None),
                ],
                should_quote=False,
                trigger_time=time.time(),
            )
            self.assertEqual(sent, ["第一条先发出去"])
            self.assertEqual(len(ctx.sent_messages), 1)
        finally:
            await plugin.terminate()

    async def test_addressed_judge_failure_preserves_watermark_once_then_advances(self):
        class BrokenJudge(heartflow.Provider):
            async def text_chat(self, **_kwargs):
                return _Response("not-valid-json")

        plugin = heartflow.HeartflowPlugin(
            _Context(judge_provider=BrokenJudge()),
            _config(bot_aliases=["小星"], judge_max_retries=0),
        )
        try:
            umo = "aiocqhttp:GroupMessage:addrfail"
            await plugin.on_group_message(_Event("小星在不在", umo=umo, sender_id="u1"))

            # 第 1 次判断失败：保留未读不吞消息，并设置退避时间
            await plugin._run_look_cycle(umo)
            self.assertEqual(len(plugin._get_unread_messages(umo)), 1)
            self.assertGreater(plugin._get_chat_state(umo).addressed_retry_after, time.time())

            # 第 2 次连续失败：推进水位防止死循环
            await plugin._run_look_cycle(umo)
            self.assertEqual(plugin._get_unread_messages(umo), [])
        finally:
            await plugin.terminate()


class HeartflowStateAndRateLimitTests(unittest.IsolatedAsyncioTestCase):
    def test_zero_weights_fall_back_to_defaults(self):
        plugin = heartflow.HeartflowPlugin(
            _Context(),
            _config(
                judge_relevance=0,
                judge_willingness=0,
                judge_social=0,
                judge_timing=0,
                judge_continuity=0,
            ),
        )
        self.assertAlmostEqual(sum(plugin.weights.values()), 1.0)
        self.assertEqual(plugin.weights["relevance"], 0.30)

    def test_chat_state_count_is_bounded(self):
        plugin = heartflow.HeartflowPlugin(_Context(), _config(max_tracked_chats=2))
        plugin._get_chat_state("group-1")
        plugin._get_chat_state("group-2")
        plugin._get_chat_state("group-3")
        self.assertEqual(len(plugin.chat_states), 2)
        self.assertNotIn("group-1", plugin.chat_states)

    def test_unused_chat_locks_are_weakly_referenced(self):
        plugin = heartflow.HeartflowPlugin(_Context(), _config())
        lock = plugin._get_chat_lock("temporary-group")
        self.assertIn("temporary-group", plugin._chat_locks)
        del lock
        gc.collect()
        self.assertNotIn("temporary-group", plugin._chat_locks)

    async def test_global_minute_limit_caps_total_requests(self):
        class JudgeProvider(heartflow.Provider):
            def __init__(self):
                self.calls = 0

            async def text_chat(self, **_kwargs):
                self.calls += 1
                return _Response(
                    '{"relevance":2,"willingness":2,"social":2,"timing":2,"continuity":2}'
                )

        prov = JudgeProvider()
        plugin = heartflow.HeartflowPlugin(
            _Context(judge_provider=prov),
            _config(judge_max_requests_per_minute=2),
        )
        try:
            for index in range(4):
                umo = f"group-{index}"
                await plugin.on_group_message(_Event("hi", umo=umo))
                await plugin._run_look_cycle(umo)
            self.assertEqual(prov.calls, 2)
            self.assertEqual(plugin._recent_judge_count(), 2)
        finally:
            await plugin.terminate()

    async def test_judge_retries_and_timeout_safety(self):
        class SlowProvider(heartflow.Provider):
            async def text_chat(self, **_kwargs):
                await asyncio.sleep(1)
                return _Response("{}")

        plugin = heartflow.HeartflowPlugin(
            _Context(judge_provider=SlowProvider()), _config()
        )
        plugin.judge_timeout_seconds = 0.02
        try:
            umo = "aiocqhttp:GroupMessage:timeout"
            await plugin.on_group_message(_Event("hello", umo=umo))
            await plugin._run_look_cycle(umo)
            self.assertFalse(plugin._get_chat_lock(umo).locked())
        finally:
            await plugin.terminate()

    async def test_status_command_reports_v3_diagnostics(self):
        plugin = heartflow.HeartflowPlugin(
            _Context(),
            _config(
                look_interval_seconds=900,
                look_unread_threshold=20,
                judge_cooldown_seconds=60,
                judge_max_requests_per_minute=12,
                bot_aliases=["小星"],
            ),
        )
        try:
            event = _Event("/heartflow")
            await plugin.heartflow_status(event)
            self.assertIn("900s", event.result)
            self.assertIn("20条", event.result)
            self.assertIn("60s/群", event.result)
            self.assertIn("12次/分钟", event.result)
            self.assertIn("生态联动状态", event.result)
            self.assertIn("小星", event.result)
            self.assertIn("纯群号(Group ID)", event.result)
            self.assertIn("白名单诊断", event.result)
        finally:
            await plugin.terminate()


class HeartflowWhitelistTests(unittest.IsolatedAsyncioTestCase):
    async def test_pure_group_id_and_dirty_formats_match_group_umo(self):
        plugin = heartflow.HeartflowPlugin(
            _Context(),
            _config(
                whitelist_enabled=True,
                chat_whitelist=[
                    " 10001 ",
                    "「20002」",
                    "UMO: 「aiocqhttp:groupmessage:30003」",
                    "GroupMessage:40004",
                    "50005, 60006",
                    70007,
                ],
            ),
        )
        try:
            for gid in ("10001", "20002", "30003", "40004", "50005", "60006", "70007"):
                umo = f"snowluma:GroupMessage:{gid}"
                await plugin.on_group_message(_Event("大家好", umo=umo))
                self.assertEqual(
                    len(plugin._get_raw_buffer(umo)),
                    1,
                    f"群 {gid} 应命中白名单",
                )

            blocked_umo = "snowluma:GroupMessage:99999"
            await plugin.on_group_message(_Event("不该收进去", umo=blocked_umo))
            self.assertEqual(plugin._get_raw_buffer(blocked_umo), [])
        finally:
            await plugin.terminate()

    async def test_string_whitelist_and_friend_umo_isolation(self):
        plugin = heartflow.HeartflowPlugin(
            _Context(),
            _config(
                whitelist_enabled=True,
                chat_whitelist="10001，20002\naiocqhttp:FriendMessage:30003",
            ),
        )
        try:
            self.assertTrue(plugin._is_chat_allowed("aiocqhttp:GroupMessage:10001"))
            self.assertTrue(plugin._is_chat_allowed("snowluma:GroupMessage:20002"))
            # 私聊 UMO 不应误放行同号群聊
            self.assertFalse(plugin._is_chat_allowed("aiocqhttp:GroupMessage:30003"))
        finally:
            await plugin.terminate()

    async def test_account_switch_cross_platform_prefix_matching(self):
        cfg = _config(
            whitelist_enabled=True,
            chat_whitelist=["old_bot_adapter:GroupMessage:10001"],
            whitelist_ignore_platform_prefix=True,
        )
        plugin = heartflow.HeartflowPlugin(_Context(), cfg)
        try:
            new_umo = "snowluma_new_qq:GroupMessage:10001"
            await plugin.on_group_message(_Event("换号后发的消息", umo=new_umo))
            self.assertEqual(len(plugin._get_raw_buffer(new_umo)), 1)

            # 关闭跨适配器匹配后，不同前缀 UMO 被严格隔离
            cfg["whitelist_ignore_platform_prefix"] = False
            self.assertFalse(plugin._is_chat_allowed(new_umo))
            self.assertTrue(
                plugin._is_chat_allowed("old_bot_adapter:GroupMessage:10001")
            )
        finally:
            await plugin.terminate()

    async def test_unique_session_umo_matches_same_group_for_all_members(self):
        plugin = heartflow.HeartflowPlugin(
            _Context(),
            _config(
                whitelist_enabled=True,
                chat_whitelist=["aiocqhttp:GroupMessage:admin_888%10001"],
                whitelist_ignore_platform_prefix=False,
            ),
        )
        try:
            member_event = _Event(
                "群友消息",
                umo="aiocqhttp:GroupMessage:member_777%10001",
                sender_id="member_777",
            )
            member_event.get_group_id = lambda: "10001"
            await plugin.on_group_message(member_event)
            self.assertEqual(
                len(plugin._get_raw_buffer(member_event.unified_msg_origin)), 1
            )
            self.assertTrue(plugin._should_record_llm_response(member_event))
        finally:
            await plugin.terminate()

    async def test_dynamic_config_hot_update_takes_effect_without_reload(self):
        cfg = _config(whitelist_enabled=True, chat_whitelist=[])
        plugin = heartflow.HeartflowPlugin(_Context(), cfg)
        try:
            umo = "snowluma:GroupMessage:88888"
            await plugin.on_group_message(_Event("加白之前", umo=umo))
            self.assertEqual(plugin._get_raw_buffer(umo), [])

            # 模拟 AstrBot WebUI 原地更新 config 字典
            cfg["chat_whitelist"] = ["88888"]
            await plugin.on_group_message(_Event("加白之后立刻生效", umo=umo))
            self.assertEqual(len(plugin._get_raw_buffer(umo)), 1)

            # 关闭白名单开关也实时生效
            cfg["whitelist_enabled"] = False
            other_umo = "snowluma:GroupMessage:77777"
            await plugin.on_group_message(_Event("关白名单后生效", umo=other_umo))
            self.assertEqual(len(plugin._get_raw_buffer(other_umo)), 1)
        finally:
            await plugin.terminate()

    async def test_sender_self_id_normalized_comparison(self):
        plugin = heartflow.HeartflowPlugin(_Context(), _config())
        try:
            umo = "snowluma:GroupMessage:10001"
            # int vs str 相同 ID 应识别为 Bot 自己并跳过
            await plugin.on_group_message(
                _Event("自己发的", umo=umo, sender_id=123456, self_id="123456")
            )
            self.assertEqual(plugin._get_raw_buffer(umo), [])
            # 两者都为空时不应误伤正常群友消息
            await plugin.on_group_message(
                _Event("正常消息", umo=umo, sender_id="", self_id="")
            )
            self.assertEqual(len(plugin._get_raw_buffer(umo)), 1)
        finally:
            await plugin.terminate()

    async def test_heartflow_wl_command_manages_and_persists_whitelist(self):
        class _SaveableConfig(dict):
            def __init__(self, data):
                super().__init__(data)
                self.save_calls = 0

            def save_config(self):
                self.save_calls += 1

        cfg = _SaveableConfig(_config(whitelist_enabled=True, chat_whitelist=[]))
        plugin = heartflow.HeartflowPlugin(_Context(), cfg)
        try:
            umo = "snowluma_new:GroupMessage:543210"
            # 初始状态：/heartflow 明确提示列表为空
            st_before = _Event("/heartflow", umo=umo)
            await plugin.heartflow_status(st_before)
            self.assertIn("列表为空", st_before.result)
            self.assertIn("543210", st_before.result)

            # /heartflow_wl add 不带参数 -> 添加本群纯群号并持久化
            add_ev = _Event("/heartflow_wl add", umo=umo)
            await plugin.heartflow_whitelist(add_ev)
            self.assertIn("543210", cfg["chat_whitelist"])
            self.assertEqual(cfg.save_calls, 1)
            self.assertTrue(plugin._is_chat_allowed(umo))

            # /heartflow 命中诊断
            st_after = _Event("/heartflow", umo=umo)
            await plugin.heartflow_status(st_after)
            self.assertIn("✅ 已命中", st_after.result)

            # /heartflow_wl list
            list_ev = _Event("/heartflow_wl list", umo=umo)
            await plugin.heartflow_whitelist(list_ev)
            self.assertIn("543210", list_ev.result)
            self.assertIn("✅ 当前群已命中", list_ev.result)

            # /heartflow_wl remove 不带参数 -> 移除本群
            rm_ev = _Event("/heartflow_wl remove", umo=umo)
            await plugin.heartflow_whitelist(rm_ev)
            self.assertEqual(cfg["chat_whitelist"], [])
            self.assertFalse(plugin._is_chat_allowed(umo))

            # /heartflow_wl off & on
            off_ev = _Event("/heartflow_wl off", umo=umo)
            await plugin.heartflow_whitelist(off_ev)
            self.assertFalse(plugin.whitelist_enabled)
            self.assertTrue(plugin._is_chat_allowed(umo))

            on_ev = _Event("/heartflow_wl on", umo=umo)
            await plugin.heartflow_whitelist(on_ev)
            self.assertTrue(plugin.whitelist_enabled)
            self.assertIn("当前白名单为空", on_ev.result)

            # 显式传参形式（模拟 AstrBot CommandFilter 参数注入）
            add_explicit = _Event("/heartflow_wl add 999888", umo=umo)
            await plugin.heartflow_whitelist(add_explicit, "add", "999888")
            self.assertIn("999888", cfg["chat_whitelist"])
            self.assertTrue(plugin._is_chat_allowed("snowluma:GroupMessage:999888"))
        finally:
            await plugin.terminate()


class HeartflowTokenStatsTests(unittest.IsolatedAsyncioTestCase):
    def test_extracts_usage_from_astrbot_openai_anthropic_gemini_and_fallback(self):
        ts = heartflow._token_stats_mod

        # 1. AstrBot 4.x TokenUsage (input_other / input_cached / output)
        astr_resp = types.SimpleNamespace(
            usage=types.SimpleNamespace(input_other=120, input_cached=80, output=45),
            completion_text="ok",
        )
        u1 = ts.extract_llm_usage(astr_resp, fallback_model="deepseek-chat")
        self.assertEqual(
            (u1.prompt_tokens, u1.cached_tokens, u1.completion_tokens, u1.total_tokens, u1.estimated),
            (200, 80, 45, 245, False),
        )
        self.assertEqual(u1.model, "deepseek-chat")

        # 2. OpenAI raw_completion.usage + cached_tokens
        oai_resp = types.SimpleNamespace(
            raw_completion=types.SimpleNamespace(
                model="gpt-4o-mini",
                usage=types.SimpleNamespace(
                    prompt_tokens=300,
                    completion_tokens=60,
                    total_tokens=360,
                    prompt_tokens_details=types.SimpleNamespace(cached_tokens=100),
                ),
            ),
            completion_text="ok",
        )
        u2 = ts.extract_llm_usage(oai_resp)
        self.assertEqual(
            (u2.prompt_tokens, u2.cached_tokens, u2.completion_tokens, u2.total_tokens, u2.estimated, u2.model),
            (300, 100, 60, 360, False, "gpt-4o-mini"),
        )

        # 3. Anthropic usage
        anth_resp = types.SimpleNamespace(
            raw_completion=types.SimpleNamespace(
                model="claude-3-5-haiku",
                usage={"input_tokens": 150, "output_tokens": 40, "cache_read_input_tokens": 50},
            ),
            completion_text="ok",
        )
        u3 = ts.extract_llm_usage(anth_resp)
        self.assertEqual(
            (u3.prompt_tokens, u3.cached_tokens, u3.completion_tokens, u3.total_tokens, u3.estimated),
            (200, 50, 40, 240, False),
        )

        # 4. Gemini usage_metadata
        gem_resp = types.SimpleNamespace(
            raw_completion=types.SimpleNamespace(
                usage_metadata={
                    "prompt_token_count": 210,
                    "candidates_token_count": 55,
                    "total_token_count": 265,
                    "cached_content_token_count": 30,
                }
            ),
            completion_text="ok",
        )
        u4 = ts.extract_llm_usage(gem_resp)
        self.assertEqual(
            (u4.prompt_tokens, u4.cached_tokens, u4.completion_tokens, u4.total_tokens, u4.estimated),
            (210, 30, 55, 265, False),
        )

        # 5. 无 usage 字段时启发式估算并标记 estimated=True
        bare_resp = _Response("我也觉得这家拉面超级好吃哈哈")
        u5 = ts.extract_llm_usage(bare_resp, prompt_text="大家晚上想吃啥拉面", system_prompt="你是群友")
        self.assertTrue(u5.estimated)
        self.assertGreater(u5.prompt_tokens, 0)
        self.assertGreater(u5.completion_tokens, 0)
        self.assertEqual(u5.total_tokens, u5.prompt_tokens + u5.completion_tokens)

    async def test_tracks_only_heartflow_calls_and_reports_via_commands(self):
        class JudgeProvider(heartflow.Provider):
            def get_model(self):
                return "qwen-turbo"

            async def text_chat(self, **_kwargs):
                resp = _Response(
                    json.dumps(
                        {
                            "relevance": 9,
                            "willingness": 9,
                            "social": 9,
                            "timing": 9,
                            "continuity": 8,
                            "focus_index": 0,
                            "topic_summary": "吃拉面",
                        },
                        ensure_ascii=False,
                    )
                )
                resp.usage = types.SimpleNamespace(
                    input_other=100, input_cached=50, output=40
                )
                return resp

        class MainProvider(heartflow.Provider):
            def get_model(self):
                return "deepseek-chat"

            async def text_chat(self, **_kwargs):
                resp = _Response(
                    json.dumps(
                        {"replies": [{"content": "这家我上次去过超赞"}]},
                        ensure_ascii=False,
                    )
                )
                resp.raw_completion = types.SimpleNamespace(
                    model="deepseek-chat",
                    usage=types.SimpleNamespace(
                        prompt_tokens=400, completion_tokens=80, total_tokens=480
                    ),
                )
                return resp

        ctx = _Context(judge_provider=JudgeProvider(), main_provider=MainProvider())
        plugin = heartflow.HeartflowPlugin(ctx, _config())
        try:
            umo = "snowluma:GroupMessage:10086"
            await plugin.on_group_message(_Event("大家觉得那家拉面怎么样", umo=umo))
            await plugin._run_look_cycle(umo)

            # 模拟外部被动 @Bot 回复（AstrBot 主链调用），不应计入本插件 Token 统计
            passive_resp = _Response("被动回答")
            passive_resp.usage = types.SimpleNamespace(
                input_other=9999, input_cached=0, output=999
            )
            await plugin.on_llm_response(_Event("@bot 你好", umo=umo, wake=True), passive_resp)

            tracker = plugin._token_tracker
            # judge: 150 + 40 = 190, reply: 400 + 80 = 480 -> total = 670
            self.assertEqual(tracker.total.calls, 2)
            self.assertEqual(tracker.total.total_tokens, 670)
            self.assertEqual(tracker.total.cached_tokens, 50)
            self.assertEqual(tracker.by_category["judge"].total_tokens, 190)
            self.assertEqual(tracker.by_category["reply"].total_tokens, 480)
            self.assertEqual(tracker.by_chat["10086"].total_tokens, 670)
            self.assertIn("qwen-turbo", tracker.by_model)
            self.assertIn("deepseek-chat", tracker.by_model)

            # /heartflow 面板包含摘要
            st_ev = _Event("/heartflow", umo=umo)
            await plugin.heartflow_status(st_ev)
            self.assertIn("本插件 Token 消耗", st_ev.result)
            self.assertIn("670", st_ev.result)

            # /heartflow_tokens 查看明细
            tk_ev = _Event("/heartflow_tokens", umo=umo)
            await plugin.heartflow_tokens(tk_ev)
            self.assertIn("小模型看群评估", tk_ev.result)
            self.assertIn("主模型主动回复", tk_ev.result)
            self.assertIn("qwen-turbo", tk_ev.result)
            self.assertIn("deepseek-chat", tk_ev.result)
            self.assertIn("10086", tk_ev.result)

            # /heartflow_tokens reset 清空统计
            rst_ev = _Event("/heartflow_tokens reset", umo=umo)
            await plugin.heartflow_tokens(rst_ev)
            self.assertEqual(tracker.total.calls, 0)
            self.assertEqual(tracker.total.total_tokens, 0)
        finally:
            await plugin.terminate()

    def test_token_tracker_persists_and_reloads_json(self):
        import tempfile

        ts = heartflow._token_stats_mod
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "token_stats.json"
            t1 = ts.TokenUsageTracker(storage_path=path, save_interval_seconds=0.0)
            t1.record(
                category="judge",
                usage=ts.ExtractedUsage(
                    prompt_tokens=120,
                    completion_tokens=30,
                    total_tokens=150,
                    cached_tokens=20,
                    estimated=False,
                    model="mini-model",
                ),
                chat_key="66666",
            )
            self.assertTrue(path.exists())

            t2 = ts.TokenUsageTracker(storage_path=path)
            self.assertEqual(t2.total.total_tokens, 150)
            self.assertEqual(t2.total.cached_tokens, 20)
            self.assertEqual(t2.by_category["judge"].calls, 1)
            self.assertEqual(t2.by_chat["66666"].total_tokens, 150)
            self.assertEqual(t2.by_model["mini-model"].total_tokens, 150)

    async def test_disabling_token_stats_skips_recording(self):
        class JudgeProvider(heartflow.Provider):
            async def text_chat(self, **_kwargs):
                return _Response(
                    '{"relevance":2,"willingness":2,"social":2,"timing":2,"continuity":2}'
                )

        plugin = heartflow.HeartflowPlugin(
            _Context(judge_provider=JudgeProvider()),
            _config(enable_token_stats=False),
        )
        try:
            umo = "snowluma:GroupMessage:offstats"
            await plugin.on_group_message(_Event("hello", umo=umo))
            await plugin._run_look_cycle(umo)
            self.assertEqual(plugin._token_tracker.total.calls, 0)
        finally:
            await plugin.terminate()


if __name__ == "__main__":
    unittest.main()
