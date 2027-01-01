# 面板前后端对齐审计（修复后）

- 原审计基线：`feat/panel-redo2` @ `e9b3b27`；历史证据为生产只读查询、隔离宿主实测和 Windows 测试日志。下表未复测的数值、行号及生产状态均为当时记录。
- DEEP 复核（2026-12-31）：依据 A1–A5 的代码追踪、定向测试及文末本地模拟截图。这里的「真实接通」指请求或数据有可追踪的生产者与回流，不代表本轮在生产环境验收。
- 仍按四页（总览、活动、库、异常与运行）、搜索和设置卡 11 个字段及其交互逐行计数：S 6 + Q 6 + O 13 + A 5 + L 16 + R 17 + T 25 = **88 条**。未增删编号。A1 的 29 个交互和 14 个独立根因是另一种统计，不叠加。

## 分类计数

| 分类 | 原修复前 | 原修复后 | DEEP 复核后 | 本轮变化 |
|---|---:|---:|---:|---|
| 真实接通 | 47 | 56 | 59 | +3：A5、R17、T25 |
| 明示未知 | 15 | 12 | 14 | +2：S6、Q6 |
| 纯前端 | 15 | 15 | 15 | 0 |
| 缺口 | 11 | 5 | 0 | −5：按下表重新归类 |
| **合计** | **88** | **88** | **88** | **0** |

每项只取一个主分类。S6 的目标是在没有快照时说明原因，Q6 说明请求参数但不能证明实际命中路径，均归「明示未知」。A5、R17、T25 已有可核对的回流，即使个别字段缺报也不重复计入「明示未知」。**原五项不再有未说明的缺口，但仍有 14 项明示未知**，不等于所有能力或外部数据已具备。

## 完整审计表（修复后分类）

| 编号 | 项目 | 所在页面/组件 | 后端真实生产者（文件:行） | 分类 | 证据与现状 | 若缺口：建议后端补什么 / 如何明示未知 |
|---|---|---|---|---|---|---|
| S1 | 面板标题、四页签（总览/活动/库/异常与运行）、方向键与 Home/End、记住上次页签 | 壳 / Panel.tsx:21-33,58-114,152-169 | 无（内存变量 rememberedPage） | 纯前端 | 无后端数据依赖；页签切换与键盘导航仅前端状态。 | — |
| S2 | 同步时间标签（头部「上次同步」；总览底部复用） | 壳 Panel.tsx:132-137；总览 AutonomyOverview.tsx:126-131,740 | autonomy.generatedAt ← autonomy-index.ts:126-131（SQLite 事务内 now）；失败态回退 store.ts:82-91 receivedAt | 真实接通 | 当前证据显示「上次同步 12:01」；fetch 失败保留上次快照并标 stale。 | — |
| S3 | 搜索开关按钮「查找」、聚焦输入、收起 | Panel.tsx:37-42,60,82-83,139-143,175 | 无 | 纯前端 | 仅切换 showSearch 并聚焦 .dsh-memory-search-input。 | — |
| S4 | 设置入口与导航回执 | Panel.tsx、settings-host.ts | 宿主插件项或已注册设置分区 | 真实接通 | 仅肯定回执才关闭面板；无回执显示已请求和手动指引，不重复打开。拒绝或异常时可回退到已注册分区。 | 未验证真实宿主最终落点。 |
| S5 | 10s 轮询 /autonomy、请求超时中止、scopeId 变化清空搜索/状态 | store.ts:23-27,49-99,55-64；index.ts:409-423 | GET /api/dsh-unified-agent-memory/autonomy（guard GET/HEAD） | 真实接通 | 面板无手动刷新按钮；scopeId 不一致时搜索调用被拒绝。 | — |
| S6 | 四页冷启动失败与上次快照 | store.ts、AutonomyOverview.tsx | GET /autonomy 的响应、请求错误与本地超时 | 明示未知 | 无快照时统一说明网络、超时、服务响应、格式或不可用等原因并提示自动重试；原因不明则明说未知，不冒充空数据。有过成功读取则保留旧快照和时间、提示可能过期。 | A3；见文末活动页首读 503。 |
| Q1 | 搜索输入框、清空、Enter 提交、Esc 退出 | Console.tsx:93-122；search-mode.ts:20-59；Panel.tsx:264-277 | 无 | 纯前端 | draftQuery 非空即进入 search 模式；输入变化清空上一次结果。 | — |
| Q2 | GET /search?q=…&hybrid=1、scopeId 同源校验、结果形状校验 | store.ts:258-266,341-343；index.ts:465,469,475-476；route-search.ts:14,23,34-35,66-74,110；core app/query/commands.py:48-58,213-214 | 面板固定请求混合检索，路由将 hybrid=1 转为 core search --json --hybrid，调用 hybrid_search（默认 limit=8，最多 50） | 真实接通 | HTTP 失败、ok 非 true、结果格式无效或已知 scopeId 不匹配时显示搜索错误，不当作空结果。 | — |
| Q3 | 命中列表：doc 文件名高亮、title、N 条命中 | Console.tsx:53-89,124-145,161-209；view.ts:44-65；core search_index.py:467-475 | search.data.results[].doc/title/snippet ← core fts_search | 真实接通 | doc/title/snippet 脱敏后透传；前端按字面量高亮，不编译正则。 | — |
| Q4 | 搜索加载/空/失败三态区分（搜索中…、没有匹配的记忆、搜索暂不可用） | Console.tsx:136-145；store.ts:226-250,299-307；view.ts:13-15 | store.runSearch 抛错与空数组分离 | 真实接通 | 空结果与请求失败显示不同文案，链路真实。 | — |
| Q5 | 搜索命中展开读正文、错误与缓存 | Console.tsx、store.ts、read.ts | index.ts 的 /doc 与范围校验 | 真实接通 | 按库范围隔离缓存。读前、读后和回包均核对范围；不一致则拒显并清旧命中，保留查询词。读取超时允许重试，失败不视为空文档。 | — |
| Q6 | 搜索请求口径与实际命中范围 | Console.tsx、store.ts | route-search.ts → core/unified_memory/app/query/commands.py 的日期与混合检索分支 | 明示未知 | 面板明确请求 hybrid=1，未指定 asOf，条数按服务默认。发起混合检索不证明词法、向量各路都参与或命中。 | A4；日期分支优先返回当日主张，不是混合文档回溯。未开放组合开关、日期及条数控件。 |
| O1 | 总览「现在」状态徽章与状态文案 | AutonomyOverview.tsx:116-134,901-921；route-autonomy.ts:52,139；catchup-boot.ts:165-168,170 | catchupObservation 判定心跳是否过期并输出 state（过期为 stale，否则取运行状态或 null）；路由在未配置时将 system.state 设为 unconfigured | 真实接通 | idle 显示「空闲」；状态缺失时显示未知原因。 | — |
| O2 | 当前动作（总览「现在」+ 运行详情「当前动作」+ stale 的「上次动作」） | AutonomyOverview.tsx:646-648,721-725；route-autonomy.ts:134-135；catchup-boot.ts:155-156 | system.doing / lastDoing ← catchupObservation 仅 running 时返回 catchup，否则 null | 真实接通 | 当前 idle 时 doing=null，界面显示「当前动作未知（快照未上报）」，实际应为「空闲」；stale 且 lastDoing=null 同理。 修复后：空闲时显示「无进行中任务（空闲）」，不再把 doing=null 当作未知。 | —（已修复） |
| O3 | 原因/说明（总览「现在」+ 运行详情「原因」+ 安静态运行原因） | AutonomyOverview.tsx:648,715-720,726；route-autonomy.ts:136；catchup-boot.ts:157 | system.reason ← catchupObservation：heartbeat_expired / catchup_failed / catchup_timeout / null；unconfigured | 真实接通 | 原为缺口。修复后：空闲显示无任务及下次到期；heartbeat_expired/catchup_failed/catchup_timeout 有中文原因；补跑明细从 /status 透传到 /autonomy。 | 已修复。原建议：null 显示「无异常/正常」，并补译三个运行原因码。 |
| O4 | 有效记忆占比表盘（圆环/百分比/未就绪分支） | AutonomyOverview.tsx:189-198,673-698；route-autonomy.ts:60-69；core app/system.py:307-346 | health.effectiveFacts / isolated / disputed / dormant + comparable ← core _inventory_counts（status --snapshot） | 真实接通 | 当前 total=null → 显示「未知（分类计数不全）」，不画环。根因 core dormant/inventory 计数不完整；route 把 null 标为 health.dormant/effectiveFacts=not_reported，UI 只给泛化原因。 修复后：5 个旧版未映射遗忘归档已备份并隔离到 记忆遗忘区/legacy-unmapped-20261231/，生产 core 返回 isolated=0/disputed=2/dormant=0/effectiveFacts=2161、comparable=true；环图与 99.9% 占比在真机出现。 | —（生产已修复；其他库若仍有未映射归档仍会明示未知） |
| O5 | 反馈覆盖率（总览条 + 库页结论与独立计数 + 范围说明） | AutonomyOverview.tsx:273-338,700-713；route-autonomy.ts:70-76,115-124；status-snapshot.ts:40-62,111,127-135；recall.ts:328-335,467；core infra/store/readonly.py:175-261 | recall.* ← core recall_window/_recall_summary（audit 表 recall:* verified 行）→ status-snapshot readRecallWindow | 明示未知 | 当前全部 unknown=recall_recording_disabled → 「未知（召回记录未开启）」。根因：status-snapshot.ts:130 与 recall.ts:330,335,467 把召回观测绑定到 catchupMode=write；生产 catchupMode=check、recall=always，召回在跑但统计永远关。 | 建议解耦召回观测开关；若产品决定只在 write 模式采集，则保持未知并在设置/总览明示「仅检查模式不采集召回」。 |
| O6 | 上次检查结论（总览关键结论 + 运行页检查结论 + 安静态） | AutonomyOverview.tsx:744-751,404-407,652-654；route-autonomy.ts:52-57,141-143；catchup-boot.ts:128-142,243-246；core catchup.py:152-162,178-189；core maintain/dispatch.py:53-70 | system.lastCheckResult ← check.result(complete/partial/failed) 或 doctor patrol；scope=due 时加「仅核对到期任务：」前缀 | 真实接通 | 当前「仅核对到期任务：检查通过」；链路为 core catchup --check 报告 → catchup-boot receipt → autonomy。 | — |
| O7 | 补跑/巡检明细 status.catchup 未消费 | status-payload.ts:62-67,119-121；catchup-boot.ts:49-58,171-179；client store.ts:23-27（只轮询 /autonomy） | /status.catchup.detail（生产证据为「read-only check: promote due」） | 真实接通 | 面板只看见「检查通过」，看不到 promote due / 仅检查 / 上次补跑失败。 修复后：/autonomy.system.catchupDetail 携带 /status.catchup.detail，总览关键结论与运行页补跑明细显示「只读检查：晋升到期」。 | —（已修复） |
| O8 | 最近变化列表/空态/安静态（最多 3 组；时间/类型/结果/原因） | AutonomyOverview.tsx:390-483,485-513；activity.ts:55-84,86-115；route-autonomy.ts:77-78,94-100；autonomy-activity.ts:73-100,128-180；core audit.py:65-96,148-186 | audit 表最近 500 行 → autonomy-activity readActivity/assembleActivity → activityPage（默认 20 组） | 真实接通 | 当前显示最近 3 条 promote（如「晋升 · memory」）；无数据时走 quietActivity，使用 lastChangeAt/lastCheckAt/lastCheckResult。 | — |
| O9 | 最近变化 meta：活动覆盖起点/截至/最后变化 | AutonomyOverview.tsx:498-505；activity.ts:55-84；route-autonomy.ts:127-130,92-93；autonomy-index.ts:62-76；core audit.py:114-123,126-145 | activity_observation 视图（activity_range 触发器维护）→ readActivityRange | 明示未知 | 当前「活动覆盖起点未知（缺少连续观测记录）」「最后变化未知（缺少已提交的变化记录）」。 | 建议推进连续观测写入/巡检刷新，或持续如实显示未知原因。 |
| O10 | 活动分组与「同批 N 项/裁决项数未知」徽章 | AutonomyOverview.tsx:437-440,467-475；activity.ts:18-53；autonomy-activity.ts:122-180；route-autonomy.ts:96-98；evidence autonomy.json（activity 行 batchId/scopeId/operationId/objectId/eventId 全 null） | assembleActivity 按 scopeId+batchId+operationId+objectId 分组并回填 count/adjudicationCount；route 标 unknown[activity[].batchId]=execution_batch_unavailable | 明示未知 | 当前 20 条各自成组（16 promote 同分钟也不合并），无「同批」徽章；未知码未在 UI 说明。 修复后：消费后端 resultText/reasonState；旧审计缺批次关联时活动页明示「部分历史记录缺少批次关联」；历史行仍无批次元数据，未伪造分组。 | 历史批次元数据缺失已明示；如需回填需审计历史迁移，本次未做。 |
| O11 | 活动事件字段（时间、类型 chip、结果文本、原因未知、原因展开） | AutonomyOverview.tsx:367-388,410-483；activity.ts:86-115；autonomy-activity.ts:19-37,43-69,110-120 | audit.action/detail/outcome 等 → project/recordedReason → assembleActivity | 真实接通 | 当前显示类型「晋升」、结果「已晋升 · memory」、原因「未记录原因（活动明细缺少说明）」；reasonState=withheld 与 unrecorded 前端未区分。 | — |
| O12 | ActivityReason 原因展开/收起按钮 | AutonomyOverview.tsx:367-388 | 无（ResizeObserver 检测溢出） | 纯前端 | 仅当文本被裁剪才出现；当前 reason 为空不出现。 | — |
| O13 | 「查看活动记录」按钮（总览→活动页） | AutonomyOverview.tsx:761-763；Panel.tsx:185-188 | 无 | 纯前端 | 切换 activePage 并聚焦活动页签。 | — |
| A1 | 活动页快照与分页提示 | AutonomyOverview.tsx、store.ts | /autonomy 的活动页与读取状态 | 真实接通 | 分别提示上次快照、断档、截断及还有下一页；翻旧见 A4，断档恢复见 A5。 | — |
| A2 | 本页活动 N 组计数 + 完整活动列表 | AutonomyOverview.tsx:467-483,532-546；activity.ts:55-84；activity-page.ts:47-54；autonomy-activity.ts:128-180 | activityPage 默认 limit=20 组；页面 count 为前端 regrouping 后长度 | 真实接通 | 当前「本页活动 20 组」，20 条条目（16 promote / 3 submit / 1 demote）。 | — |
| A3 | 裁决记录分区（仅当前页按 kind=decide/adjudication 过滤、计数、空态） | AutonomyOverview.tsx:515-530,532-546,563；autonomy-activity.ts:13-17；activity.ts:55-84 | 后端审计 kind 由 action 映射（decide:* → decide） | 真实接通 | 当前「本页裁决 0 组 / 本页未见裁决」；只过滤当前页前 20 组，历史裁决需分页才能看到。 | — |
| A4 | 加载下一页 | AutonomyOverview.tsx 的 ActivityPager、store.ts | activity-page.ts 的 nextCursor、limit | 真实接通 | 按下一位置只读翻旧，失败保留列表可重试；范围、首屏事件或分页边界变化时丢弃旧窗并提示，不合并晚到的跨窗结果。 | — |
| A5 | 活动断档与只读重新同步 | autonomy.ts、types.ts、ActivityPager、store.ts | activity-page.ts → restartCursor、resumeCursor | 真实接通 | 解析并保留两个位置；断档后可点「重新同步」，优先用 restartCursor，否则无游标重读首页。成功替换旧窗、保留已知截断；失败保留原窗和入口。 | A3；追新仍整页轮询，不用 resumeCursor 翻旧或增量推进。 |
| L1 | 库页读取失败提示（stale 快照） | AutonomyOverview.tsx:344-350；store.ts:86-91 | store.autonomy.stale（上次 live 快照） | 真实接通 | stale 时显示「读取失败，以下为上次快照，数据可能已过期。」 | — |
| L2 | 库健康：当前/上次快照标签 + 最老积压 | AutonomyOverview.tsx:146-151,248-254；route-autonomy.ts:113-114；core app/system.py:292-304,349-363；autonomy-metrics.ts:21-30 | health.backlogState / oldestBacklogHours ← core _backlog（retry + digest backlog_starts） | 明示未知 | 当前「最老积压：未知（缺少队列时间）」；backlogState=unknown。核心 _backlog 读队列时间失败或时间戳异常会返回 unknown。 | 若队列可读但时间戳异常，建议 core 透出具体原因码，而非统一 unknown。 |
| L3 | 库健康环图/有效占比/图例（healthComposition：分段圆环、图例数量+占比+条、结论） | AutonomyOverview.tsx:189-241,243-271；route-autonomy.ts:60-69；autonomy-metrics.ts:21-31；core app/system.py:307-346,421-422 | health.effectiveFacts/isolated/disputed/dormant + comparable + metadataVerified | 真实接通 | 当前 comparable=false、total=null，环图与占比整体不渲染，退化为独立计数。core _inventory_counts 因 dormant/inventory_index 不完整返回 null；route 统一归因 not_reported；UI 说明「部分分类计数未知（快照未上报），无法计算有效占比。」 修复后：生产库环图/占比/图例恢复（有效 2161、休眠 0、隔离 0、争议 2、总计 2163）；余数显示 <0.1%，99.9% 不再误报 100%。 | —（生产已修复；不可比时仍分级降级为独立计数） |
| L4 | 库健康 有效（effectiveFacts）独立计数 | AutonomyOverview.tsx:161-187,263-265；route-autonomy.ts:63,108-110；autonomy-metrics.ts:24 | core inventory_snapshot effectiveFacts ← _inventory_counts（需 isolated/disputed/dormant/active 全完整） | 明示未知 | 当前「未知（快照未上报）」；实为 core 计数不完整。 | 同 L3；建议显示为「库存计数不完整（dormant 映射不可用）」而非「快照未上报」。 |
| L5 | 库健康 休眠（dormant）独立计数 | AutonomyOverview.tsx:161-187；route-autonomy.ts:67,108-110；core app/system.py:313-316,336-345；core app/govern/forget.py:162-192 | core dormant_facts ← B17 休眠回执映射 | 真实接通 | 当前「未知（快照未上报）」；dormant_facts 在映射缺失/异常时抛错被 _inventory_counts 吞掉→None。 修复后：生产 dormant 从 null 变为 0（旧归档隔离，不伪造回执）；不可比时仍明示未知。 | —（生产已修复） |
| L6 | 库健康 隔离（isolated）独立计数 | AutonomyOverview.tsx:161-187；route-autonomy.ts:67,108-110；core app/system.py:309-312,336-345；core app/govern/queue.py:224-248 | core inventory_groups ← quarantine 回执 + conflicts 队列 | 真实接通 | 当前「0 条」；条宽隐藏（值为 0）。 | — |
| L7 | 库健康 争议（disputed）独立计数 | 同 L6 | 同 L6 | 真实接通 | 当前「2 条」，分布条 100%。 | — |
| L8 | 库健康 索引活跃行（effective）独立计数 + 刻度条 | AutonomyOverview.tsx:161-187,263-265；route-autonomy.ts:16-25,59-60,161；autonomy-index.ts:51-60；core app/system.py:366-399 | observation.active ← SQLite memories WHERE status=active；需 index verified（missing/stale/verifiedAt） | 真实接通 | 当前「2278 行」、刻度 0–3000、条宽约 75.9%；与 status.stats.memories=2632（总行数）口径不同但未展示总存量。 | 若需让用户理解差额，建议同时展示总记忆数/非活跃数或注明口径。 |
| L9 | 库健康 动态口径/不可比说明 | AutonomyOverview.tsx:255-270；route-autonomy.ts:105-114；autonomy-metrics.ts:21-31 | unknown health.comparable / health.inventory / health.effectiveVerification | 真实接通 | 当前显示「部分分类计数未知（快照未上报），无法计算有效占比。」；后端真实 unknown 是 health.comparable=incomparable_inventory 与 health.dormant/effectiveFacts=not_reported，UI 未透出不可比码。 修复后：生产 metadataVerified=true/comparable=true，库页展示同一事实去重口径；不可比/部分数据时仍显示独立计数原因。 | —（已修复） |
| L10 | 库健康 静态口径说明（「同一事实只计一次…」「积压范围…」） | AutonomyOverview.tsx:268-269 | inventory/queues 存在即显示固定文案 | 纯前端 | 文案本身无数据计算，条件来自后端 inventory 元数据。 | — |
| L11 | 召回质量 范围说明（完整/部分/口径未核验） | AutonomyOverview.tsx:273-280,327；route-autonomy.ts:70-76,116；status-snapshot.ts:40-62,111 | recall.window / metadataVerified / reportedPartial | 明示未知 | 当前「仅统计已记录请求 · 口径未核验（召回记录未开启）」。 | 保持原因展示；按 O5 决定是否解耦观测。 |
| L12 | 召回质量 独立计数行（发起/注入/采纳/明确反馈/降级） | AutonomyOverview.tsx:298-311,328；autonomy-metrics.ts:49-63；core infra/store/readonly.py:175-261 | core _recall_summary：requests=recall:initiated 去重；confirmed/adopted/feedback/bySource/degraded | 明示未知 | 当前「发起、注入、采纳、明确反馈：召回记录未开启」；降级「降级情况未知（召回记录未开启）」。 | 同 O5。 |
| L13 | 召回质量 说明（独立统计非漏斗；有反馈时说明次数） | AutonomyOverview.tsx:329-332 | 无（条件文案） | 纯前端 | 当前 rows 全 null 不显示；有值时展示口径说明。 | — |
| L14 | 召回质量 窗口时间（from、to 不含结束、回执截至 asOf） | AutonomyOverview.tsx:333-336；status-snapshot.ts:50-56；core readonly.py:175-222,254-255 | recall.window.from/to/asOf（24h 窗口）← core recall_window | 真实接通 | 当前 window=null 不显示；有窗口时显示时间与回执截至。 | — |
| L15 | 来源贡献 暂不可读标注 + 说明 | AutonomyOverview.tsx:352-363；route-autonomy.ts:75,122-124；status-snapshot.ts:40-62；autonomy-metrics.ts:33-47 | recall.bySource ← core _recall_summary source:* 事件 | 明示未知 | 当前「暂不可读」+「快照未提供分来源统计（召回记录未开启）」。 | 同 O5。 |
| L16 | 来源贡献 数值表（规范记忆注入/知识库注入） | AutonomyOverview.tsx:357-361；core readonly.py:225-261（bySource 260）；autonomy-metrics.ts:33-63；route-autonomy.ts:75 | core _recall_summary bySource → recallMetrics.sourceCounts → recall.bySource | 真实接通 | 当前无回执不渲染；有回执时列两类 injected，按来源内去重不可相加。 | — |
| R1 | 异常与自愈 详情（折叠标题/影响；异常码、影响、开始、自动处置、复查结论、检查范围） | AutonomyOverview.tsx:567-621；route-autonomy.ts:52-55,79-81,101-104,154；route-doctor.ts:103-121,123-178,190-208；core maintain/dispatch.py:53-70；patrol_state.py:31,188 | doctor-<vaultId>.json 的 patrol incidents（core dispatch._publish → route-doctor shapeDoctorResult） | 真实接通 | 代码链路完整；当前 doctor.json=missing_snapshot → anomalies=null，详情分支未渲染。潜在：index-only signals 的 impact 是英文原码（route-autonomy.ts:29-31,81 未映射）。 | 建议给 index-only signals 的 impact 做中文映射，避免出现 incomplete_retrieval 等英文码。 |
| R2 | 异常与自愈 空态（不可读/无异常；上次检查与运行原因） | AutonomyOverview.tsx:612-619；route-autonomy.ts:101,136；route-doctor.ts:57-58,190-208；.evidence/doctor.json | anomalies=null + unknown.anomalies=doctor.reason=missing_snapshot | 明示未知 | 当前「异常记录暂不可读，无法判断是否发生异常或自愈（等下次巡检生成快照）」。 | 保持原因展示；待 patrol 发布后可验证详情态。 |
| R3 | 运行详情 折叠标题/展开开关（details open） | AutonomyOverview.tsx:639-643 | 无 | 纯前端 | 默认展开。 | — |
| R4 | 运行详情 状态 | AutonomyOverview.tsx:644-645；route-autonomy.ts:133；catchup-boot.ts:152-157 | system.state ← catchupObservation / unconfigured | 真实接通 | 当前「空闲」。 | — |
| R5 | 运行详情 模式 | AutonomyOverview.tsx:646；route-autonomy.ts:132；catchup-boot.ts:154,243-244；core catchup.py:152-162,221 | system.mode ← core catchup 报告 effectiveMode（经 catchup-boot receipt） | 真实接通 | 当前「仅检查」（effectiveMode=check）。 | — |
| R6 | 运行详情 配置模式 | AutonomyOverview.tsx:649；route-autonomy.ts:149；index.ts:421；utils.ts:260-261 | cfg.catchupMode ← resolveConfig（宿主配置/环境） | 真实接通 | 当前「仅检查」。 | — |
| R7 | 运行详情 运行来源 + 上次心跳 | AutonomyOverview.tsx:635,650；route-autonomy.ts:137,140；catchup-boot.ts:144-161 | runtime.source=plugin、heartbeatAt=runtime.finishedAt/startedAt | 真实接通 | 当前「插件进程」，上次心跳 12-31 11:45。 | — |
| R8 | 检查与调度 上次检查 | AutonomyOverview.tsx:652-653；route-autonomy.ts:141-143；catchup-boot.ts:128-142；core dispatch.py:53-70 | check.finishedAt ← catchup 报告 check 或 doctor patrol.finishedAt | 真实接通 | 当前 12-31 11:45（due check 完成时间）。 | — |
| R9 | 检查与调度 下次到期 | AutonomyOverview.tsx:655；route-autonomy.ts:144；catchup-boot.ts:103-117,159 | nextWake 插件定时器（每小时复检或 taskDueAt 较早者） | 真实接通 | 当前 12-31 12:45（距上次约 1 小时）。 | — |
| R10 | 检查与调度 重试任务最早到期 | AutonomyOverview.tsx:656；route-autonomy.ts:145；catchup-boot.ts:160；core catchup.py:86-93,111-113,195 | system.taskDueAt ← core 报告 taskDueAt（schedule.next_due_ts） | 真实接通 | 当前 null 被显示「未知（快照未上报）」；check 模式下 taskDueAt=null 通常表示没有待重试任务，不是未上报。 修复后：仅检查模式下空闲且无待重试任务显示「无待重试任务」，不再显示「未知（快照未上报）」。 | —（已修复） |
| R11 | 观测范围 对账覆盖 | AutonomyOverview.tsx:634,658-660；route-autonomy.ts:44-50,88,146；autonomy-index.ts:78-105；core maintain/maintenance.py:44,83-92 | index_meta.capture_coverage_v1（capture-reconcile 写入）→ observation.coverage | 明示未知 | 当前「仅覆盖已接入来源／全局覆盖未知（来源覆盖未确认）」；check 模式不执行 capture reconcile，回执不存在/过期。 | 若需在 check 模式显示覆盖，需要独立刷新 capture 覆盖或明示该模式不生成对账回执。 |
| R12 | 观测范围 活动覆盖起点 | AutonomyOverview.tsx:661；route-autonomy.ts:92,129；autonomy-index.ts:62-76；core audit.py:114-123 | activity_observation.covered_since | 明示未知 | 当前「未知（缺少连续观测记录）」。 | — |
| R13 | 观测范围 最后变化时间 | AutonomyOverview.tsx:662；route-autonomy.ts:93,130；autonomy-index.ts:62-76 | activity_observation.last_change_at | 明示未知 | 当前「未知（缺少已提交的变化记录）」。 | — |
| R14 | 运行页 footer 快照生成 | AutonomyOverview.tsx:665；route-autonomy.ts:127；autonomy-index.ts:126-131 | observation.generatedAt ← SQLite strftime(now) | 真实接通 | 当前 12-31 12:01（本地展示）。 | — |
| R15 | 运行页 footer 上次读到 | AutonomyOverview.tsx:666；store.ts:75,82-85 | 客户端 receivedAt（Date.now()） | 纯前端 | 客户端本地时间，不代表服务端。 | — |
| R16 | 运行页 footer 批次 | AutonomyOverview.tsx:667；route-autonomy.ts:128；autonomy-index.ts:126-131 | observation.batchId ← lower(hex(randomblob(16))) | 真实接通 | 当前 dbf4016a61f99876db8cc4b6db17a15d，每次索引只读事务随机生成。 | — |
| R17 | 运行详情与诊断摘要 | autonomy.ts、AutonomyOverview.tsx | route-autonomy.ts 的运行、覆盖证据及活动数据 | 真实接通 | 展示起止时间、检查模型调用次数、覆盖区间、闭环计数、未解决原因项数与观测时间、本页有效尝试时间摘要。 | A3；缺报或无法核实时显示未知及原因，不推零，不直接展示原始来源或内部原因码。 |
| T1 | 设置卡宿主绑定/注册、加载/只读/不可用/回退态 | client/index.ts:102-106；settings-host.ts:89-97,152-167；SettingsCard.tsx:29-33,108-120；settings-scope.ts:45-47；settings-namespace.ts:56-64,85-92 | 客户端优先用 settingsScope.bind({namespace:NS})，否则适配共享表单 configForms.get(NS)。宿主按顺序尝试 settings.installSettingsSection、settings.installSection、有 fiber 时的 settings.configure({auto:false}, fiber)，最后回退到 ctx.get('installSettingsSection')。 | 真实接通 | 两种绑定均按 canWrite 判定可写性；无可用绑定或绑定失败时显示「当前宿主不支持插件设置卡」。加载中与读取失败分别提示。 | — |
| T2 | 设置页头部「记忆系统设置」/「返回面板」 | SettingsForm.tsx:119-124,206-207 | 无 | 纯前端 | onClose 存在时显示「返回面板」。 | — |
| T3 | catchupMode 到期补跑（select write/check） | SettingsForm.tsx:6-7,29,54-72,130-136,146-168,192-201；settings-validation.ts:20-23,46-72；utils.ts:208-211,260-261；route-settings.ts:48-58,60-70；settings-scope.ts:63-93,103-124 | cfg.catchupMode ← resolveCatchupMode(宿主配置或 UNIFIED_MEMORY_CATCHUP_MODE) | 真实接通 | 当前 check（仅检查），来源 宿主配置，已覆盖，回退值 write；切换到 write 触发二次确认「写入模式会执行生命周期写入」。 | — |
| T4 | recall 自动召回（select auto/always/off） | SettingsForm.tsx:8,30-33,146-168,189；settings-validation.ts:20-23；utils.ts:110-114,266；route-settings.ts:48-58 | cfg.recall ← toRecallMode(宿主配置或 UNIFIED_MEMORY_RECALL) | 真实接通 | 当前 always（每个合格轮次），来源 宿主配置，已覆盖，回退 auto。 | — |
| T5 | recallMinQueryChars 最短查询长度（0–200 整数） | SettingsForm.tsx:8,34；settings-validation.ts:25-30；utils.ts:269；.evidence/settings.json | cfg.recallMinQueryChars ← toInt（默认 6） | 真实接通 | 当前 6（最短 6 字符），来源 自动值，未覆盖。 | — |
| T6 | recallInstructions 注入使用规则（checkbox） | SettingsForm.tsx:8,35,74-87；settings-validation.ts:61；utils.ts:271 | cfg.recallInstructions ← toBool（默认 true） | 真实接通 | 当前 true（已开启），来源 自动值，未覆盖。 | — |
| T7 | recallLimit 每次召回条数（1–20 整数） | SettingsForm.tsx:9,36；settings-validation.ts:25-30；utils.ts:267 | cfg.recallLimit ← toInt（默认 5） | 真实接通 | 当前 6（最多 6 条），来源 宿主配置，已覆盖，回退 5。 | — |
| T8 | recallMaxChars 召回字符上限（200–20000 整数） | SettingsForm.tsx:9,37；settings-validation.ts:27；utils.ts:268 | cfg.recallMaxChars ← toInt（默认 1600） | 真实接通 | 当前 2200（2200 字符），来源 宿主配置，已覆盖，回退 1600。 | — |
| T9 | recallTimeoutMs 召回超时（1000–60000 毫秒） | SettingsForm.tsx:9,38；settings-validation.ts:29；utils.ts:270 | cfg.recallTimeoutMs ← toInt（默认 8000），UI 显示 value/1000 秒 | 真实接通 | 当前 8000（8 秒），来源 自动值，未覆盖。 | — |
| T10 | vaultPath 记忆库路径（text） | SettingsForm.tsx、settings-validation.ts | utils.ts、route-settings.ts 的实际取值分支 | 真实接通 | 路径为空时提示未连接；是否有用户覆盖与运行值来源分别判断。 | 见 T25。 |
| T11 | agentName 提交前缀（text） | SettingsForm.tsx:10,40,147-168；settings-validation.ts:18,56-58；utils.ts:235-246；route-settings.ts:56 | cfg.agentName ← 宿主配置 / UNIFIED_MEMORY_AGENT / profile → dsh-<profile> | 真实接通 | 当前 dsh-desktop，来源 profile，未覆盖；有 AGENT_NAME 前缀校验。 | — |
| T12 | pythonPath Python 可执行文件（text） | SettingsForm.tsx:10；settings-validation.ts:51-55；utils.ts:252-254 | cfg.pythonPath ← 宿主配置 / UNIFIED_MEMORY_PYTHON / python | 真实接通 | 当前 …Python311/python.exe，来源 宿主配置，已覆盖，回退值 python。 | — |
| T13 | corePath Core 路径（text） | SettingsForm.tsx:10；settings-validation.ts:51-55；utils.ts:22,255-259 | cfg.corePath ← 宿主配置 / UNIFIED_MEMORY_COREPATH / DEFAULT_CORE_PATH | 真实接通 | 当前 candidates/p5-0.16.0/.../code，来源 宿主配置，已覆盖，回退值为 profile node_modules 内 core 路径。 | — |
| T14 | 字段来源徽章与「已覆盖」标注 | SettingsForm.tsx、settings-fields.ts | 宿主快照与 /settings 同版来源 | 真实接通 | 区分宿主配置、环境变量、profile 及 T25 的取值分支；兼容旧「自动值」。无同版记录时明确来源未知。 | — |
| T15 | 恢复自动值与回退预览 | SettingsForm.tsx、settings-scope.ts | 宿主用户层、运行层与基础值 | 真实接通 | 恢复只生成待撤草稿；运行层未核实时保留宿主值，隐藏不可靠预览并禁用恢复。 | 确认条件见 T20。 |
| T16 | 环境分组覆盖摘要（N 项已覆盖 / 覆盖情况未知） | SettingsForm.tsx:183-188；settings-scope.ts:57-61 | fields[].overridden | 真实接通 | 当前 2 项已覆盖（pythonPath/corePath）；存在 overridden=null 时明示「覆盖情况未知（宿主未完整上报）」。 | — |
| T17 | 当前有效配置摘要（补跑×召回） | SettingsForm.tsx:133-136,209-211 | 无（由 fields 值派生） | 纯前端 | 当前「补跑仅检查 · 召回每个合格轮次」。 | — |
| T18 | 未保存提示、保存按钮禁用、保存/确认保存/保存中文案 | SettingsForm.tsx:212,229-234；SettingsCard.tsx:38-39,52-56,89 | 无（dirty/saving/confirmWrite） | 纯前端 | 仅保存改动项；写入确认状态纯客户端。 | — |
| T19 | 校验与内联错误（范围/绝对路径/前缀/选项/布尔；错误分组自动展开） | settings-validation.ts:46-72；SettingsForm.tsx:44-46,137-142,157,178,192-194；settings-scope.ts:83-88；settings-namespace.ts:94-106 | 共享 validateSetting（前后端同一规则） | 真实接通 | 宿主 validate 与客户端校验使用同一模块；错误分组 details 自动 open。 | — |
| T20 | 显式保存与撤项回读 | SettingsCard.tsx、settings-scope.ts | 宿主单项设置、撤项或原子批量写入 | 真实接通 | 不拆写批量请求。撤项须回读就绪、修订号有效且前进、用户层确已无覆盖；同值不等于撤项。任一撤项未确认则保留草稿，不报整批成功。 | 未验证宿主落盘和重载。 |
| T21 | 冲突核对与运行值重读 | SettingsCard.tsx、SettingsForm.tsx、settings-host.ts | 宿主当前快照与兼容分支 /settings | 真实接通 | 按当前宿主快照核对草稿不代表重新取数；运行值可单独只读重取，均不自动重放写入。 | — |
| T22 | 取消 / 返回面板按钮 | SettingsForm.tsx:119-124,222-228 | 无 | 纯前端 | onClose 回调由宿主提供与否决定显示。 | — |
| T23 | 11 项设置字段说明 HINTS | SettingsForm.tsx:13-25 | 无 | 纯前端 | 静态说明文案。 | — |
| T24 | 设置分组折叠与摘要（含「召回已关闭，保留原值」） | SettingsForm.tsx:172-202 | 无（由 fields/draft 派生） | 纯前端 | 所有非 common 分组均为 details 折叠；摘要由当前/草稿值计算。 | — |
| T25 | 核心配置文件与内置默认的来源归因 | SettingsForm.tsx、settings-fields.ts | utils.ts 的 readVaultSource、createSourcedConfigResolver → route-settings.ts | 真实接通 | 随取值分支记录来源，不按相同值猜测。区分「核心配置文件」「内置默认」；无文件或无对应项为「未命中」，无法可靠读取为「不可判别」。 | A5；缺少同版来源记录另报「来源未知」，不输出文件位置。 |


## 修复后说明

- 下列生产处置和执行模式来自原审计，不是本轮重新部署或核验的结果。
- 生产库 5 个旧版未映射遗忘归档（29 条带锚点事实）已备份至 `$HOME\.unified-memory\backups\legacy-forget-isolation-20261231-120753` 并隔离到 `50-Agent-Context\记忆遗忘区\legacy-unmapped-20261231\`，未删除、未伪造回执，回滚见该目录 MANIFEST/README。
- 生产仍为 `catchupMode=check`（授权边界）：巡检/召回记录/裁决/隔离复审/向量补齐/通用重试等写入链未在生产执行；隔离宿主已实测 write 模式可运行，切换生产需主人批准。
- 仍待核验：宿主导航和关闭回调的最终落点、设置实际落盘和重载、生产检索各路参与度、线上断档与跨库竞争。未增加治理按钮、改写执行模式或扩大检索范围。

## DEEP 本地截图（2026-12-31）

**模拟宿主，不是生产截图。** 使用 `directions-mock/panel-harness` 的 Chromium、`host.jsx`、浅色主题及浏览器内请求拦截，加载 D4 构建的 `lib/client-ui.js`。视口宽 380 CSS px、DPR 1，固定模拟时间为 2026-12-28 16:30:05（UTC+8）。只在本次运行中调整场景和等待条件，未给组件加样式或替换界面文字。

| 正常响应 · 总览 | 冷启动失败 · 活动 | 有响应但字段未知 · 库 |
|---|---|---|
| ![正常总览，检查通过，有效记忆 97%，反馈覆盖率 82%](images/panel-optimization/deep-rich-overview-light-380.png) | ![活动首读返回 503，提示服务响应异常及自动重试](images/panel-optimization/deep-cold-activity-light-380.png) | ![库页库存口径未核验，注入次数未知，原因是等待宿主回执](images/panel-optimization/deep-sparse-library-light-380.png) |
| `autonomy`：检查通过，展示最近变化。 | 新页面首次 GET /autonomy 返回 HTTP 503；没有旧快照，不显示空活动列表。 | `sparseAutonomy`：请求成功，发起 3 次；缺失回执的注入、采纳等指标标未知而非 0。 |

正常与稀疏样例通过原截图检查。故障注入触发预期的 503 控制台错误和原脚本的 `activity data` 检查（要求正常活动列表）。按冷启条件另验单次 503、原因和自动重试文案、未出现正常列表，复截图与原图逐字节一致。未据此推断服务随后恢复。
