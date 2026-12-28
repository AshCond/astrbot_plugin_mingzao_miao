# 更新日志

<!--
【给后续改这个仓库的 AI 看：渲染后用户看不到这段】

每个版本的每条记录都必须让读者能从用户可见结果追溯到变更原因和设计取舍；新增功能也要写清需求，不用空泛的「增强沉浸感」「提高智能度」代替证据。
- 一条只写一个可独立理解的行为变化，按「改动；原因：复现条件下的根因或明确需求；理由：为什么该方案能解决问题，以及刻意保留/限制了什么边界」组织。不要把无关模块、版本同步、打包过程或用户原话塞成一条。
- 修复项写清旧行为何时发生、修复后有什么可观察差异；新增项写清触发入口、作用范围和默认行为；删除/收紧项写清被移除的行为及其影响对象。涉及配置时列出键名、默认值/范围和旧配置升级行为；涉及数据格式、持久化状态、隐私隔离、权限或跨插件接口时，写清数据来源、兼容/失败边界，不宣称未验证的能力。
- 测试写在该版本独立的「测试」小节，记录实际运行的完整测试集及 RAN / FAIL / ERR；没跑的部分明确写出，不虚报通过。测试结果不写进功能条目。
- 不写与本次更新无关的文字：不写版本对齐/同步发版说明、过程复盘或「本次整理 / 清理」等元信息。
- README 与 metadata.yaml 的功能描述不写版本号（版本徽章、升级说明、更新节奏示例除外）；功能项不超过 20 字。只改与本次变更直接相关的文档段落。
-->

> 💬 各位朋友如果在使用中觉得哪方面有问题，欢迎直接在[仓库 Issues](https://github.com/AshCond/astrbot_plugin_mingzao_miao/issues)提问反馈——有反馈才能有提升~
>
> ⚠️ 每次更新都有可能带来默认值变化，更新后请留意一下配置项~

## v0.5.1 — 主动问候避开已说过的早晚安（2026-12-28）

- **用户可观察**：目标会话当天已经有人说过早安或晚安时，对应时段的定时主动问候不再补发；其他会话和当天没人说过的情况照常发送。
- **改动**：`GreetingScheduler.due()` 新增 `_already_said()`，按会话查询当天 `night_at` / `morning_at` 会话，命中则把该计划标记为已用并跳过；手动广播不受影响。
- **原因**：0.5.0 已把事件识别改为整句精确匹配，但定时晚安仍会在 23:00 窗口内独立发送；群里 22:52 有人说过晚安、23:16 又收到定时晚安时，看起来仍像抢答。
- **理由**：事件识别和定时问候是两条链路，保留定时问候但在用户已说过对应问候时不重复发，既消除重复感又不砍功能。
- **边界**：按会话维度判断，群聊任一成员当天说过早安/晚安都会让该群跳过对应定时问候；午安没有事件记录，不受影响；手动 `/早晚安 广播` 仍按原逻辑发送。

### 测试

- **测试**：完整 `python tests/test_all.py` —— RAN 90 / PASS 90 / FAIL 0 / ERR 0 / skipped 0，无未运行部分。

## v0.5.0 — 早晚安整句精确识别（2026-12-28）

- **用户可观察**：只有整条消息（忽略首尾空白和标点）等于触发词时才记录并回复早晚安；「我昨天说了晚安」「晚安，明天见」这类长句不再触发，重复说晚安也不会再次回复。
- **改动**：`PatternMatcher.detect` 从 `search` 改为 `fullmatch`，新增 `clean()` 先做全角半角归一化、再去掉首尾空白/标点/符号/控制字符；`on_message` 跳过机器人自身消息和 `/`、`／` 开头的命令消息；重复晚安在 `update_open` 策略下返回 `updated`，只更新时间不回复。
- **原因**：旧版 `search` 只要消息里任意位置出现触发词就命中，长句、引用和讨论里的「晚安/睡了」都会抢答；重复晚安每次都会再回一条；命令和自身消息也可能被当成普通聊天识别。
- **理由**：整句精确匹配满足「准确相同字才识别」；只忽略首尾标点，保留「晚安！」「晚安~」等常见写法；不提供包含模式，想宽松可在触发词里自行写正则 `.*晚安.*`。重复晚安不回复减少刷屏，仍保留时间更新和记录。
- **边界**：默认触发词统一加入「早上好呀」「晚安好梦」，英文改为 `good\s*morning` / `good\s*night`；已有自定义触发词原样保留；`create_new` 策略仍会新建并回复；自身消息和命令消息不记录发送目标。

### 测试

- **测试**：完整 `python tests/test_all.py` —— RAN 89 / PASS 89 / FAIL 0 / ERR 0 / skipped 0，无未运行部分。

## v0.4.1 — 模型 Provider 改为下拉选择（2026-12-20）

- **用户可观察**：配置页「回复与模板 → LLM 设置 → Provider」不再需要手填 ID，变成 AstrBot 原生 Provider 选择菜单，留空表示使用当前会话模型。
- **改动**：`_conf_schema.json` 的 `reply.llm.provider_id` 增加 `"_special": "select_provider"`，描述同步为“专用模型 Provider，留空用当前会话模型”；运行时代码仍读同一个 `reply.llm.provider_id`，空值逻辑不变。
- **原因**：旧字段是普通 string，用户必须手抄 Provider ID，容易填错；AstrBot 4.30.5 配置页支持 `_special: select_provider`，会动态读取当前 Provider 列表。
- **理由**：沿用宿主原生选择器，不新增面板接口、不复制 Provider 列表，Provider 增删后菜单自动跟随；旧键 `llm_provider_id` 仍保留在隐藏兼容键里。
- **边界**：只列出 `chat_completion` 类型 Provider；选空使用当前会话模型；旧配置里的 `llm_provider_id` 继续通过迁移和兜底读取，不需要手动改配置。

### 测试

- **测试**：完整 `python tests/test_all.py` —— RAN 87 / PASS 87 / FAIL 0 / ERR 0 / skipped 0（约 17 秒），无未运行部分。

## v0.4.0 — 自动发现发送目标、多目标广播与配置分组（2026-12-19）

- **用户可观察**：定时问候不再要求先手填固定白名单。插件会记录每条收到的消息所在会话作为发送目标，白名单为空时自动覆盖最近活跃的群 / 私聊；面板和 `/早晚安 目标` 能看到目标、最近活跃、消息数、开关和上次错误。自动发现只覆盖机器人收到过消息的会话，不能凭空私聊没说过话的用户。
- **改动**：新增 `targets` 表与 `LifeStore.touch_target/list_targets/set_target_enabled`；`main.py` 在 `on_message` 入口调用 `_touch_target`，不依赖早晚安关键词；`GreetingScheduler.targets()` 合并白名单、自动发现目标并扣除黑名单，按 `greeting.auto.include_groups/include_private/active_days/max_targets/min_messages` 过滤；`GreetingScheduler.rebuild()` 改为遍历 `targets()`。
- **原因**：旧版 `greeting_whitelist` 为空时生成 0 条计划，且只能手填 UMO，导致“没配固定用户就完全不发”。
- **理由**：在消息入口记录目标不增加用户操作，白名单保留作为固定目标，自动发现按活跃度和数量上限控制范围，避免无限制群发。
- **边界**：升级时旧白名单为空则 `greeting.auto_enabled=true`，非空则迁移为 `false` 保持旧行为；旧配置总开关保持原值，新装默认打开。目标只能从收到过消息的会话产生，平台主动消息限制仍然存在。

- **用户可观察**：管理员可用 `/早晚安 广播 早|晚` 先看目标数，再发 `确认` 向全部目标发送；默认跳过今日已发送目标，加 `强制` 才重发。发送串行限速，默认每条间隔 1.5 秒，广播结果计入发送日志。
- **改动**：新增 `_broadcast_greetings`、`/早晚安 广播` 两步确认、`/早晚安 发送记录`、`/早晚安 诊断`、`/早晚安 重试`；`_send_greeting` 支持 `trigger=manual`、`force` 并返回发送结果；面板新增广播预览 / 确认、目标管理、发送记录、诊断接口。
- **原因**：旧版只有白名单逐个发，没有批量入口、确认步骤和发送结果汇总。
- **理由**：两步确认和限速避免误触刷屏，广播与定时发送共用同一套发送与日志逻辑，失败可追溯。
- **边界**：广播只发给 `targets()` 当前选中的目标；没有目标时直接提示；平台限流或主动消息限制会导致失败并写入日志。

- **用户可观察**：发送失败不再只存在内存里。每次尝试写入 `send_logs`，记录目标、规则、触发方式、状态、尝试次数、错误、耗时和正文；计划发送写入 `greeting_outbox`，插件重启后窗口内继续重试，超过窗口标记失败不补发。面板「发送记录」可按今天 / 近 7 天 / 近 30 天和状态筛选，「重试失败任务」或 `/早晚安 重试` 可把今日失败任务放回队列。
- **改动**：新增 `greeting_outbox`、`send_logs` 表及 `enqueue_greeting/mark_outbox_*/recover_outbox/expire_outbox/requeue_failed_outbox/add_send_log/list_send_logs`；`GreetingScheduler.rebuild()` 恢复队列中的重试次数和下次重试时间；`_send_greeting` 成功 / 失败都落日志并更新目标状态；`initialize()` 恢复卡在 sending 的任务并清理过期队列；`greeting.retry.max_attempts/interval_sec` 可配。
- **原因**：旧版 `sends` 只记录成功，`mark_failed` 只在内存里重试，重启即丢，无法回答“昨晚到底发没发、为什么没发”。
- **理由**：队列和日志都落在本插件 SQLite，不引入外部依赖；成功去重仍由 `sends` 负责，日志和队列只做审计与恢复。
- **边界**：超过发送窗口不补发；`greeting.daily_max_sends` 达上限时跳过本轮；日志按 `advanced.log_retention_days` 清理，0 为永久保留。

- **用户可观察**：插件配置页从 30 多个平铺项改为「基础 / 定时问候 / 回复与模板 / 触发识别与作息 / 统计 / 高级与安全」六个可折叠分组；定时问候关闭时规则、重试、自动发现等子项隐藏；自动发现关闭时自动范围隐藏；回复模式不是 mixed 时混合概率隐藏；插件总开关关闭时除基础外分组隐藏。
- **改动**：重写 `_conf_schema.json`，使用 AstrBot 的 `type: "object"`、`collapsed` 和字段 `condition`；旧平铺键继续留在 schema 中并标记 `invisible: true`；新增 `mingzao/config.py` 的 `cfg_get/cfg_set/migrate_config_layout`，启动时一次性把旧键搬进分组并写入 `meta.config_layout_v2` 标记；所有代码改读分组路径，旧键兜底。
- **原因**：旧 schema 平铺 30 多个键，且 AstrBot 加载配置时会删除 schema 里不存在的键；直接改成嵌套会在插件迁移前丢旧值。
- **理由**：隐藏旧键让宿主保留旧值，迁移后再用新路径；`cfg_set` 同步旧键，插件写入的值降级后仍可读；配置页手动修改的分组值旧版读不到。分组和条件显示在 AstrBot 4.30.5 验证可用。
- **边界**：更低版本若不支持 `condition` / `collapsed`，会退化成分组全部展开，配置仍可读写；旧平铺键在迁移完成并稳定一个版本后再考虑删除。

- **用户可观察**：新增发送频率保护：`greeting.send_interval_ms` 控制多目标间隔，`greeting.daily_max_sends` 控制每日成功发送上限，`greeting.quiet_hours` 控制定时问候静默时段；自动发现可按群聊 / 私聊、最近活跃天数、最少消息数、最多目标数过滤，`greeting.blacklist` 做硬排除。
- **改动**：`GreetingScheduler` 新增 `send_interval_ms/daily_max_sends/quiet_hours/in_quiet_hours`；主循环在静默时段跳过定时发送，在每日上限达到后停止本轮；`_broadcast_greetings` 与主循环共用间隔配置。
- **原因**：自动发现和多目标广播打开后，如果没有限速和上限，容易在多个群刷屏或触发平台限流。
- **理由**：限速放在发送循环而不是单个平台适配器里，所有平台统一生效；静默时段只限制定时问候，管理员手动广播仍可执行。
- **边界**：`daily_max_sends` 按 `send_logs` 成功数计算；`quiet_hours` 只跳过窗口内的定时发送，不会把已过期计划补发。

- **用户可观察**：`/早晚安 开启` 现在会同时把当前会话加入白名单、启用该目标并打开定时问候总开关；`/早晚安 关闭` 会移出白名单并关闭该目标，自动模式下也不会再发。面板目标开关与命令共用同一份持久化状态。
- **改动**：`_toggle_whitelist` 改写 `greeting.whitelist` 和 `targets.enabled`，并同步旧键；面板 `target/toggle`、`target/add`、`target/delete`、`target/test` 都校验面板口令；`/早晚安 状态` 增加自动发现与目标数。
- **原因**：旧版 `/早晚安 关闭` 只移白名单，自动发现打开后目标仍会被自动选中；旧版 `/早晚安 开启` 也不会打开总开关。
- **理由**：命令语义改为“当前会话的开关”，用户不需要再区分白名单和自动目标；所有入口共用 `set_target_enabled`，状态不会分叉。
- **边界**：面板删除目标是物理删除，之后该会话再发消息会重新被自动发现；黑名单优先级高于白名单和自动发现。

- **用户可观察**：面板新增「定时问候」「发送目标」「发送记录」「诊断」四个分区；总览新增目标数、启用数、今日成功 / 失败、队列待发 / 失败计数；诊断会直接显示插件总开关、定时开关、自动开关、宿主 `send_message`、Provider、今日发送和最近失败。
- **改动**：`views/panel/index.html`、`panel.js`、`style.css` 增加目标表格、日志表格、诊断、广播预览 / 确认和重试按钮；`panel_api.py` 新增 `targets/target_add/target_toggle/target_delete/target_test/send_logs/diagnose/outbox_retry/broadcast` 路由；`h_overview` 返回 `targets/outbox/recent/auto_enabled`。
- **原因**：旧面板只能看记录和统计，发送目标与失败原因完全不可见。
- **理由**：目标、日志、诊断都放在已有黑灰毛玻璃卡片里，沿用 `<details>` 折叠和 `panel_token` 写保护，不引入新的前端框架。
- **边界**：读接口保持面板内直接可看；写接口和广播需要口令；目标 UMO 和日志正文只在面板内显示，不上传。

### 测试

- **测试**：完整 `python tests/test_all.py` —— RAN 87 / PASS 87 / FAIL 0 / ERR 0 / skipped 0（约 17 秒），无未运行部分。

## v0.3.0 — 丰富回复模板、可自定义规则与记录视图（2026-12-19）

- **用户可观察**：早安 / 晚安不再固定一句，默认分别有 8 条、午间 5 条模板随机轮换，并尽量避开最近用过的 5 条；在 `static_morning` / `static_night` / `static_noon` 里一行写一条即可自定义。升级时若配置仍是 v0.2.0 的单句默认值，会一次性替换为多句默认池；改过的自定义模板原样保留。
- **改动**：`static_morning` / `static_night` 由单句改为多行模板池，新增 `static_noon`；`_template_pool` 解析模板池，`_pick_template` 随机选取并把最近用过的模板写入 SQLite `meta` 表的 `reply_recent_<kind>`；`_migrate_reply_pools` 用 `reply_pool_migrated_v3` 标记只迁移一次。
- **原因**：旧版每个事件固定回同一句，配置也只能写一条，用户看到的回复重复且无法扩展。
- **理由**：多行文本框在 AstrBot 配置页最直观，不引入需要手写 JSON 的列表；按模板原文记录最近使用，用户改完模板后旧记录自动失效。
- **边界**：模板一行一条，不支持模板内换行；`#` 开头视为注释；池里只有 1 条时不轮换；旧自定义模板若恰好等于旧默认句子会被替换，其余不动。

- **用户可观察**：模板支持 `{name}`、`{time}`、`{date}`、`{weekday}`、`{sleep_hours}`、`{goal}`、`{goal_diff}`、`{avg_sleep}`、`{streak}`、`{days}`、`{scope}` 变量；拿不到昵称时 `{name}` 显示「你」。
- **改动**：`_template_values` 汇总时区时间、本次或最近闭合会话的睡眠、睡眠目标差值、近 30 天个人平均睡眠、连续记录天数、累计记录天数；`_render_template` 只做字面量替换，未知 `{占位}` 原样保留。
- **原因**：只有固定文本时用户无法把称呼、时间、数据带进回复，可变性不足。
- **理由**：直接替换而不使用 `str.format`，自定义模板里出现英文花括号不会抛异常；每次回复只读本插件库里的聚合值，不接触聊天原文。
- **边界**：无闭合记录时 `{sleep_hours}` 与 `{goal_diff}` 显示 `—`；`{goal}` 在 `sleep_goal_hours` 为 0 时显示 `—`；主动问候没有发送者上下文，`{name}` 为「你」且数据变量取全库口径。

- **用户可观察**：新增 `reply_mode: mixed`，按 `mixed_llm_chance`（默认 `0.5`，范围 0–1）随机决定走 LLM 还是模板池；`llm` 或 `mixed` 走到 LLM 时，模型不可用仍回退模板池。LLM 的系统、回复、分析提示词分别由 `llm_system_prompt`、`llm_reply_prompt`、`llm_analysis_prompt` 配置，回复提示词支持 `{label}` `{name}` `{time}` 等变量，分析提示词支持 `{days}` `{closed}` `{avg_sleep_hours}` `{goal_hours}` `{top_users}`。
- **改动**：`_use_llm_now` 统一判断回复模式；`_compose_reply`、`_send_greeting`、`_analysis_text` 改用配置的系统提示词；移除硬编码的早安/晚安回复句。
- **原因**：旧版 LLM 提示词写死在代码里，且没有在模板与模型之间过渡的选择。
- **理由**：把模式判断收拢到一处，三种模式共享同一套回退链；提示词改动即时生效，不需要改代码。
- **边界**：`mixed_llm_chance` 会被钳制到 0–1；`reply_mode` 填了未知值时按 `static` 处理；`llm_reply_prompt` 中未识别的变量原样保留。

- **用户可观察**：主动问候默认规则从早 / 晚两条扩为早 / 午 / 晚三条（08:00 / 12:30 / 23:00 前后随机窗口）；默认触发词新增「早安呀 / 早哦 / 早晨好 / 晚安呀 / 睡了 / 准备睡了」等；`greeting_rules` 每条新增可选 `fallback` 回退模板，回退时按 `slot` 选 `static_morning` / `static_noon` / `static_night` 模板池。
- **改动**：`DEFAULT_RULES` 与 `_conf_schema.json` 的 `greeting_rules` 默认值扩为三条；`GreetingScheduler.rules` 保留 `fallback` 字段并新增 `rule_of`；`_send_greeting` 按规则 `slot` 与自定义 `fallback` 生成兜底文案。
- **原因**：旧版默认只有早 / 晚且回退只按规则名判断，新增规则或午间问候时回退会选错模板。
- **理由**：`slot` 是已有字段，用它决定回退池既不破坏旧配置，也让自定义规则可预期。
- **边界**：旧配置里 `greeting_rules` 为空列表时仍使用代码内置三条规则；已启用的问候会因此多出午间一条，更新后请留意 `greeting_rules` 与 `greeting_enabled`。

- **用户可观察**：新增 `sleep_goal_hours`（默认 `0` 不启用，范围 0–24）；`/早晚安 统计` 显示目标与平均差值；`/早晚安 状态` 与 `/早晚安 年轮卡` 显示连续记录天数与累计天数；新增 `/早晚安 记录 [天]` 输出最近 N 天每日摘要（默认 7 天）；面板总览新增「连续记录」「累计天数」两项。
- **改动**：`LifeStore` 新增 `streak`、`recorded_days`、`daily_summary`，按日界线与时区统计会话与随手记的不重复日期；`_dispatch` 增加 `记录` 分支；`panel_api.h_overview` 返回 `streak`、`recorded_days`、`sleep_goal_hours`；面板前端渲染两项新 KPI。
- **原因**：旧版只有总闭合数和平均睡眠，看不到坚持程度、目标差距与逐日明细。
- **理由**：连续天数只按「当天有早晚安或随手记」判断，不依赖会话语义；每日摘要复用现有表与日界线，不新增存储结构。
- **边界**：连续记录从今天往前数，今天还没记录时从昨天起算；`记录` 只列有数据的日期；面板总览的两项为全库口径，不随会话筛选变化。

- **用户可观察**：插件根目录新增 `logo.png`（512×512 PNG），AstrBot 插件页与 README 顶部会显示这幅图。
- **改动**：把素材裁成方形、压缩为 512×512 的 `logo.png` 打进发布包，README 顶部引用 `logo.png`。
- **原因**：旧版没有插件图标，列表里只显示默认占位。
- **理由**：方形 512 在插件列表、详情页与 README 三种尺寸下都清晰，体积控制在 250 KB 内。
- **边界**：只新增图标文件，不改插件 ID、显示名与面板布局。

### 测试

- **测试**：完整 `python tests/test_all.py` —— RAN 73 / PASS 73 / FAIL 0 / ERR 0 / skipped 0（约 7.7 秒），无未运行部分。

## v0.2.0 — 面板接入插件页，补全回复、白名单与会话修正（2026-12-19）

- **用户可观察**：从 AstrBot 插件页打开早晚安~ 面板能正常加载数据与操作；旧版面板放在 `web/` 且直接 fetch 相对路径，宿主只认 `views/panel/index.html` 与插件页 bridge，打开只会空白或报错。
- **改动**：面板文件迁到 `views/panel/`（`index.html`、`panel.js`、`style.css`），引入 `/api/plugin/page/bridge-sdk.js`，调用走 `apiGet/apiPost("panel/<子路径>")`，bridge 不可用时退回 `/api/v1/plugins/extensions/<插件>/panel/<子路径>` 与 `/api/plug/<插件>/panel/<子路径>`；后端面板路由注册与 `terminate` 时的反注册放在 `mingzao/panel_api.py`。
- **原因**：宿主 4.27.5+ 的插件页只从 `views/<name>/index.html` 提供页面，扩展接口请求不会带页面自己的相对路径，旧面板在正式宿主上打不开。
- **理由**：沿用 Pro 版与关系档案插件已跑通的 bridge 方案，保留 h_page/h_style/h_js 路由供兼容访问；注册时给路由加插件名前缀，匹配宿主 `_match_registered_web_api` 的匹配方式。
- **边界**：未改 `views` 名称与 `panel` 页签数量；`astrbot_version` 下限由 `>=4.5.7` 调整为 `>=4.27.5`（插件页面 bridge 自该版本提供），低版本命令行功能未单独验证。

- **用户可观察**：`reply_mode: llm` 时用户发早晚安会收到一句模型生成的短回复，模型不可用或超时则自动回退 `static_morning` / `static_night` 模板；`/早晚安 测试 早|晚` 在 llm 模式也会真的生成回复（不再返回空消息）。`llm_provider_id` 填了 Provider ID 时优先走该 Provider，找不到再回退当前会话 Provider。
- **改动**：主入口新增 `_compose_reply` 与 `_llmText`，事件回复、主动问候、测试命令与统计分析共用同一套 Provider 解析；事件回复的 LLM 超时取 `llm_timeout_sec` 与 15 秒的较小值；`{name}` 模板变量优先用发言者昵称，取不到再用用户 ID。
- **原因**：旧版 `reply_mode: llm` 在事件里直接返回空串，`llm_provider_id` 配了但从未读取，`temperature`/`max_tokens` 也因宿主 Provider 接口不接受单次覆盖而不产生效果。
- **理由**：把回复生成收拢到一个入口，LLM 失败只降级不加长事件耗时；删掉两个无效配置键，避免配置页给出「调了也没用」的错觉。
- **边界**：删除 `llm_temperature`、`llm_max_tokens` 两个配置键，旧配置文件里的残留键会被忽略；`llm_timeout_sec` 仍为 5–300 秒。QQ 官方等不支持主动消息的平台仍会发送失败并按下面的重试规则处理。

- **用户可观察**：`/早晚安 开启|关闭` 现在真正维护 `greeting_whitelist`，不再和记一记的 `note_whitelist` 混用；`note_whitelist` 非空时，聊天里的 `/早晚安记` 与 `/早晚安 记` 只允许白名单内会话使用。首次启动会把 v0.1.0 留在 `note_whitelist` 的旧白名单一次性搬到 `greeting_whitelist` 并清空 `note_whitelist`。
- **改动**：新增配置键 `greeting_whitelist`（list，默认 `[]`）；迁移完成标记写入 SQLite `meta` 表的 `whitelist_migrated_v2`，用 `store.get_meta/set_meta` 读写；配置对象保留宿主传入的 `AstrBotConfig` 以便 `save_config` 落盘。
- **原因**：旧版命令把会话标识写进 `note_whitelist`，而定时问候却读不存在的 `greeting_whitelist` 再兜底读 `note_whitelist`，导致白名单语义重叠；`note_whitelist` 在聊天指令里从未被检查。
- **理由**：两个白名单拆开后，问候与随手记各自可配；一次性迁移保住旧用户已经加过的问候会话，且清空 `note_whitelist` 不改变旧版「随手记不受限」的行为。
- **边界**：面板写入不受 `note_whitelist` 限制（面板本身是管理员入口）；迁移只执行一次，之后再手动改 `note_whitelist` 不会反向影响 `greeting_whitelist`。

- **用户可观察**：定时问候只在规则窗口内发送，插件在窗口结束后才启动不会补发上午的「早安」；同一会话同一条规则同一天最多成功发送一次，发送失败时在窗口内最多尝试 3 次（首次失败后间隔 120 秒再试）；聊天里超过 `max_open_session_hours`（默认 24）的进行中会话会自动转为 `abandoned`，之后说早安不会再闭合成几十小时的睡眠。
- **改动**：问候计划加入 `window_end`、`day`、`attempts`、`next_try` 字段，`due()` 先查窗口与 `store.has_sent`，发送成功才调 `mark_sent` 落库、失败调 `mark_failed`（`MAX_ATTEMPTS = 3`）；同一 `(day, scope, rule)` 的随机时间用固定种子生成，重启不会换时间；窗口跨零点时收在当天 23:59:59 内。主循环每 15 秒先执行一次全局 `sweep_abandoned()`，再处理问候计划。
- **原因**：旧版把「先占位后发送」当作去重，发送失败也会丢当天问候；启动晚于窗口时仍会立刻补发；超时会话清理方法存在但从未被调用。
- **理由**：发送成功才计数，失败可重试但不跨窗口、不重复；计划时间确定性让重启与配置重载不会把当天问候提前；超时清理独立于问候开关，关掉问候也能收拾脏会话。
- **边界**：重试上限 3 次固定在代码里（常量 `MAX_ATTEMPTS`），不新增配置键；被标记 `abandoned` 的会话不再被早安闭合，只能由管理员修正或删除。

- **用户可观察**：`duplicate_night_policy: ignore` 时重复晚安保留第一次的时间（旧版会先判断再直接覆盖），`create_new` 会另起一条进行中会话（旧版与 `update_open` 一样只更新），`update_open` 行为不变；统计日界线、问候计划和年轮卡统一按 `timezone` 计算，不再用服务器本地时区。
- **改动**：`Lifecycle.on_night` 按策略分支调用 `store.open_night(..., new_session=...)`；`Lifecycle.on_morning` 传入 `max_open_hours`，`store.close_with_morning` 对超时会话先标记 `abandoned` 再走孤立早安策略；`LifeStore` 接收 `tzinfo`，`_day_key(ts, boundary, tz)` 用配置时区；`day_boundary_hour` 钳制到 0–12。
- **原因**：旧版 `ignore` 的查询之后无条件调用会更新时间的 `open_night`；`create_new` 没有分支；`timezone` 配置只在问候计划里生效，存储日界线仍用本地时区，跨时区部署会错日。
- **理由**：三种策略语义分别落到 store 的不同写入方式，时区作为参数贯穿存储与调度，不依赖运行机器时区。
- **边界**：旧数据的 `day_key` 不重算；时区修改只影响之后写入的会话与随手记。

- **用户可观察**：`/早晚安 统计`、`/早晚安 分析`、`/早晚安 年轮卡` 只统计当前群/私聊会话（旧版是全库合计）；面板可翻看任意历史月份的热力图（旧版只取最近 N 天再按月份过滤，过去的月份总是空的）；面板可按会话标识筛选记录、修正或删除会话、删除随手记。
- **改动**：`store.heatmap` 增加 `year/month` 月模式与 `scope/user_id` 过滤；`store.stats` 增加 `user_id` 过滤；新增 `store.overview()` 用 SQL 聚合总览；面板新增 `note/delete`、`session/update`、`session/delete` 写接口；会话 `set_session` 修正 SQL 参数顺序，不再把 `updated_at` 写成会话 id；面板旧输入非法 `limit` 等参数回退默认值，不再抛 500。
- **原因**：旧版 `h_heatmap` 按月请求 `days=当月天数` 再按前缀过滤，请求历史月份必然返回空；`h_sessions` 等直接 `int()` 查询参数，非法值会让接口 500；`stats`、`capsule` 的 `scope` 参数在面板接口里没有传，命令也没有传；`set_session` 的 `WHERE id=?` 收到的是当前时间戳。
- **理由**：月模式直接按 `day_key LIKE` 取数，和年轮卡的口径一致；写接口集中在面板并校验参数；会话筛选按 `store.scope` 走索引。
- **边界**：面板写接口（记一笔、删除记录、修正/删除会话）在配置了 `panel_token` 时需在面板右上角填入口令或带 `X-Panel-Token` 头/同名字段；读接口保持面板内直接可看。热力图颜色等级仍是 0/1/2–3/4+ 四档。

- **用户可观察**：`/早晚安记 <内容>` 作为独立命令可用（旧版帮助里写了但没注册），`/za` 带子命令与 `/早晚安` 行为一致；新增管理员命令 `/早晚安 修正 <会话ID> <小时>`、`/早晚安 删除会话 <ID>`、`/早晚安 删除记录 <ID>`；`/早晚安 状态` 多显示时区、日界线和下一条问候计划。
- **改动**：主入口注册 `@filter.command("早晚安记")`，`_dispatch` 补 `修正/删除会话/删除记录` 分支与参数校验（睡眠 0–48 小时），`_help_text` 同步；`cmd_help_short` 改为复用 `_dispatch`。
- **原因**：旧版只注册了 `/早晚安`，用户按帮助发 `/早晚安记` 不会匹配；`/za` 忽略参数；`store.set_session/delete_session/delete_note` 有方法但没有聊天入口。
- **理由**：保留原 `/早晚安 记` 写法，新增独立命令兼容已有文档；修正命令只改睡眠时长并闭合会话，避免暴露任意时间戳写入。
- **边界**：三个管理命令都需要管理员权限；`删除会话` / `删除记录` 是物理删除且无回收站，面板删除按钮同样直接生效。

### 测试

- **测试**：完整 `python tests/test_all.py` —— RAN 63 / PASS 63 / FAIL 0 / ERR 0 / skipped 0（约 5.2 秒），无未运行部分。
