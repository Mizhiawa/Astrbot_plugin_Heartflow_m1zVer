# 心流插件（Heartflow v3.0）

面向 **AstrBot `>=4.27,<5` + SnowLuma / OneBot v11** 的拟人化群聊主动回复插件。**模拟真人混群的完整节奏**：按三级触发翻看未读、精准识别“明显在对自己说但没被唤醒”的话与热聊续接、理解群聊图片、单次看群支持自然多条气泡分段连发，并可与陪伴插件 [`astrbot_plugin_private_companion`](https://github.com/menglimi/astrbot_plugin_private_companion) (v6.7.0) 及长期记忆插件 [`astrbot_plugin_memory_companion`](https://github.com/menglimi/astrbot_plugin_memory_companion) (v1.10.4) 松耦合深度协同。

## v3.0 核心优化亮点

- **三级拟人看群节拍（隐式点名 / 热聊续接 / 定时定量）**：
  - **隐式点名 (`ADDRESSED`)**：自动识别未触发框架唤醒、但明显在对 Bot 说的话（叫 Bot 名字/别名、引用回复 Bot 历史消息、热聊中明确追问“你觉得呢/然后呢”等），短防抖（默认 `3s`）立即评估，绕过长定时与发言占比限制，且小模型偶发超时不吞未读。
  - **热聊续接 (`CONVERSATION`)**：Bot 发言后 `180s` 内，刚聊过的群友继续接话时采用短冷却（`16s`）与适度放宽的门槛，像真人聊开了自然有来有回（最多连续追答 `3` 轮防拉扯刷屏）。
  - **常规翻看 (`RHYTHM`)**：按定时（`900s`）或定量（`20` 条）+ 防抖（`5s`）批量翻看，严格遵守最短间隔、近期发言占比（防慢群虚高算法）与深夜静默策略（默认 `02:00-08:00`）。
- **单次看群多焦点 + 多气泡自然分段 + 模拟打字延迟**：
  - 小模型支持选出主焦点 + 可选次焦点（如一条在叫自己 + 一条群友刚发的趣图），主模型支持结构化多条回复 JSON（并兼容纯文本自动降级），一次看群不再死锁为“只发一句”。
  - 内置安全中文口语分段器（保护引号、括号、URL、代码块不被劈碎；合并过短碎片；可选去除句末机械句号 `。`），也可优先借用 `private_companion` 的分段规则或遵循 AstrBot 全局 `segmented_reply` 清理规则。
  - 气泡间按字数计算自然打字停顿（`1.2s~3.2s`），每条气泡发出前实时检测是否有新的唤醒冲突，有则立刻刹车避免与主链打架。
- **群聊图片 4 级视觉接力 + 多模态原图直传**：
  - 优先零成本复用 `private_companion` 已完成的群图观察摘要、运行中后台识图任务与持久视觉缓存（含 GIF 增强与自识别）；未命中时按预算借用其视觉转写能力按需识图。
  - 纯图消息拿到视觉摘要后自动升级为正常话题候选，不再一刀切当噪音过滤；如果图片内容里提到了 Bot 名字还能触发隐式点名。
  - 决定发言时，可选将焦点消息（或所引用消息）的原图直接传给多模态主模型“亲眼看图”，不支持多模态的提供商自动无感降级为纯文本 + 视觉摘要重试。
- **与 `private_companion` 6.7.0 & `memory_companion` 1.10.4 松耦合双向协同**：
  - **零硬依赖**：运行期自动发现，任一插件未安装或被禁用时自动优雅降级独立运行；不依赖陪伴插件的生活状态、日程作息与睡眠模块。
  - **唤醒防撞**：同时监听 `@filter.on_llm_request()` 与 `private_companion` 的 `last_group_wakeup_at` / 防抖缓冲状态，当陪伴插件已通过名称唤醒、兴趣词或对话续接拉起主链时，Heartflow 自动礼让杜绝双回复。
  - **群观察与口吻同步**：复用陪伴插件的群气氛、群黑话及释义（`slang_meanings`）、近期群聊片段与防重复话题（`group_episodes`），并同步其角色对话口语风格（`reply_style_prompt` / `persona_conversation_voice_prompt`）与名称/唤醒词。
  - **记忆安全召回**：严格按 `scope="group"` 从 `memory_companion` 召回本群长期记忆参考，绝不串台泄露私聊秘密。
  - **双向写回闭合**：Heartflow 主动发出回复后，自动写回 `private_companion` 群观察记录（`recent_bot_replies`）与 `memory_companion` 可见时间线（`record_visible_turn`），彻底消除上下文断层。
- **强化定向他人过滤**：
  - 除 `@他人`、引用回复他人、定向接龙外，新增**无 `@` 两人快速交替接龙检测**（A→B→A→B），严禁选为回复焦点或引用目标。
- **独立 Token 消耗统计**：
  - 仅统计本插件自身的 LLM 调用（小模型看群评估 / 主模型主动回复 / 人格压缩），支持多厂商精确 `usage` 解析、估算回退与本地持久化。

## 插件模块结构

```text
Astrbot_plugin_Heartflow/
├── main.py                # AstrBot 插件入口、后台看群循环、多气泡发送与管理命令
├── addressing.py          # 消息指向识别、隐式点名评分、两人交替接龙检测与三级触发分级
├── segmentation.py        # 引号/括号/URL/代码块保护分段器、句末句号清理与打字延迟
├── companion_bridge.py    # private_companion 6.7.0 与 memory_companion 1.10.4 松耦合桥接
├── prompts.py             # 拟人化双模型提示词构造与多气泡 JSON/降级解析
├── token_stats.py         # 轻量级 Token 消耗统计（多厂商 usage 解析、估算回退与本地持久化）
├── _conf_schema.json      # WebUI 可视化配置 Schema
├── metadata.yaml          # 插件元信息
└── tests/                 # 单元测试与 AstrBot 真实类型 E2E 验证脚本
```

## 兼容性与共存建议

- AstrBot `>=4.27,<5`（针对 AstrBot 4.29.4 + SnowLuma / aiocqhttp 优化验证，Docker Linux Ubuntu 可直接运行）
- **零额外第三方 pip 依赖**（仅使用 Python 标准库与 AstrBot 内置 API）
- 共存建议：
  1. 关闭 AstrBot 内置主动回复：`provider_ltm_settings.active_reply.enable = false`。
  2. 同时安装 `astrbot_plugin_private_companion` 6.7.0 时，建议**关闭陪伴插件自身的群聊主动插话（`enable_group_interjection`）**，将群聊主动接话统一交给 Heartflow；陪伴插件的群聊观察、群黑话与片段记忆、群图理解（`enable_group_image_understanding`）、唤醒增强、对话续接与私聊陪伴均可正常开启并协同运行（无需开启生活状态或日程作息）。
  3. 同时安装 `astrbot_plugin_memory_companion` 1.10.4 时，保持默认桥接开启即可，Heartflow 会自动以 `scope="group"` 安全召回并写回可见群聊回复。

## 快速配置

1. 在 AstrBot 中配置一个响应快、成本较低的小模型提供商，填入 `judge_provider_name`。
2. 打开 `enable_heartflow`。
3. 如未安装 `private_companion`，建议在 `bot_aliases` 中填入机器人常用名字/昵称（安装了陪伴插件会自动同步）。
4. 在群聊发送 `/heartflow` 即可查看联动连接状态、视觉缓存命中率与看群触发分布。

## 关键配置说明

| 配置 | 默认值 | 说明 |
| --- | ---: | --- |
| `enable_heartflow` | `false` | 是否启用心流主动回复 |
| `judge_provider_name` | 空 | 看群评估小模型提供商 ID |
| `look_interval_seconds` | `900` | 常规看群定时间隔（秒） |
| `look_unread_threshold` | `20` | 未读累计达该条数提前看群 |
| `enable_implicit_addressing` | `true` | 识别隐式点名与热聊续接 |
| `bot_aliases` | `[]` | 机器人别名列表（陪伴插件已装时自动合并） |
| `conversation_window_seconds` | `180` | 热聊续接窗口秒数 |
| `conversation_max_turns` | `3` | 单次热聊最大连续追答轮数 |
| `allow_multi_focus` | `true` | 允许单次看群回应主/次两个焦点 |
| `max_replies_per_look` | `2` | 单次看群主模型最多输出几条独立回复 |
| `enable_segmentation` | `true` | 启用智能中文口语分段发送 |
| `max_segments_per_reply` | `3` | 单条回复最多拆分气泡数 |
| `max_total_bubbles_per_look` | `4` | 整轮看群物理气泡发送上限 |
| `strip_trailing_period` | `true` | 去掉气泡末尾单个中文句号 `。` |
| `typing_delay_min_seconds` / `max` | `1.2` / `3.2` | 气泡间模拟打字延迟范围（秒） |
| `enable_image_understanding` | `true` | 复用陪伴插件群聊图片视觉摘要与缓存 |
| `image_vision_on_demand` | `true` | 未命中缓存时按预算借用陪伴插件识图 |
| `image_vision_wait_seconds` | `4.0` | 等待陪伴插件后台识图任务的最大秒数 |
| `pass_focus_images_to_main_model` | `true` | 将焦点消息原图直传多模态主模型（失败自动降级） |
| `enable_companion_bridge` | `true` | 自动协同 `private_companion` 与 `memory_companion`（含唤醒防撞与口吻同步） |
| `enable_memory_companion_recall` | `true` | 严格按 `scope=group` 召回长期记忆（内置连续超时自动熔断） |
| `memory_recall_stage` | `reply_only` | 召回时机：`reply_only`（决定回复后按焦点精准召回，推荐）或 `both` |
| `memory_recall_timeout_seconds` | `6.5` | 记忆检索超时秒数（覆盖 `memory_companion` 内部 Embedding+Rerank 预算） |
| `sync_replies_to_companions` | `true` | 将心流主动回复双向写回陪伴与记忆插件 |
| `quiet_hours_mode` | `raise_threshold` | 深夜静默策略（默认 `02:00-08:00`，`off` / `raise_threshold` / `mute`） |
| `whitelist_enabled` | `false` | 启用群聊白名单（支持实时热生效） |
| `chat_whitelist` | `[]` | 群聊白名单，支持纯 QQ 群号（推荐）与 `/sid` 完整 UMO，自动清理空格/引号 |
| `whitelist_ignore_platform_prefix` | `true` | 换号/换适配器后仍按群号命中旧 UMO 白名单（多 Bot 严格隔离时可关） |
| `enable_token_stats` | `true` | 统计本插件自身的 LLM Token 消耗（支持多厂商精确 usage 与估算回退） |

## 管理命令（仅限管理员）

- `/heartflow`：查看当前群聊 UMO/纯群号、白名单命中诊断、精力、本插件 Token 消耗摘要、触发分布、气泡统计、陪伴/记忆插件联动（含唤醒防撞礼让）与图片视觉命中状态
- `/heartflow_tokens [reset]`：查看本插件自身的 Token 消耗明细（今日/累计/按用途/按模型/群聊 Top5/近 7 日），附带 `reset` 可清空统计
- `/heartflow_wl [list|add|remove|on|off] [群号或UMO]`：在群聊内直接查看、开关或增删白名单（不带参数运行 `/heartflow_wl add` 自动将本群纯群号加入白名单并持久化保存）
- `/heartflow_reset`：重置当前群聊状态、定时任务与消息缓冲
- `/heartflow_cache`：查看人格提示词摘要缓存
- `/heartflow_cache_clear`：清空人格摘要缓存并刷新联动桥接发现缓存

## 本地测试

```bash
python -m unittest discover -s tests -v
```
