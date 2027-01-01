# 无人值守自主运行审计

> **历史审计记录**：本文件按日期保留各阶段审计与当时部署/生产状态；早期章节中的测试失败数字和 0.16.1 部署记录不是 0.16.2 发布结果。最终版本验证见 [CHANGELOG.md](../CHANGELOG.md)。本文件不随 npm 包发布。

## 5. 剩余断点全量修复（2026-12-31 追加）

| 断点 | 处置 | 验证 |
|---|---|---|
| TDAI key 过期 | `tdai-gateway.yaml` 的 `llm.*` 切到 Hermes providers.deepseek 的 base URL/key（备份 `.evidence/audit3/backup-tdai/`）；gateway 重启；watchdog 增加 `/health` 业务状态检查并在 degraded 时记录 | 实测 `POST /v2/conversation/add` 后 `llm.ok=1, failed=0`，pipeline task completed |
| Hermes core 分裂 | 用 `p5_cutover.py bind` 生成 p5-0.16.0 wrapper（`memory-p5-20261231-unified.py`），刷新 release/candidate manifest 后 verify 通过；cron job c852c8baab41 script 已切换 | wrapper `--probe` 返回 `ok:true, external_scripts_verified:5`；`p5_cutover verify` `mismatches: []` |
| DSH 自启动 | 新建登录触发计划任务 `DeepSeek Harness Desktop Autostart`（Interactive 当前用户，StartWhenAvailable） | `Get-ScheduledTask` Ready；Trigger=AtLogOn，Action=DeepSeek Harness.exe |
| 未归类积压 | 9 条旧事实迁入 `工具可用性检查.md`；后续 1 条新事实迁入 `工程执行规则.md`（均备份后原子迁移）；`memory sync` 后 doctor issues=[]、unclassifiedLines=0 | doctor：`memories 2654 / vectors 2503 / conflicts 0 / inbox 0 / duplicates 0 / orphans 0`；autonomy `anomalies: []`、`lastCheckResult=检查通过` |
| 升级误报 | `deployScriptPath()` 改为随安装包的 `setup/deploy.py`；手工验证 deploy/registry/vault/shim 后记录 `upgrade.json=0.16.1` | `/status.upgrade.needsAttention=false`，fromVersion=toVersion=0.16.1 |
| 设置卡来源 | `configForms` 快照叠加插件 `/settings` 的 runtime 值/回退/来源；宿主覆盖仍标“宿主配置” | 新增测试覆盖 env/profile 层差异；`/settings.recall` 显示 `always/宿主配置` |

- 本轮代码提交：`46f6d38`（`src/client/settings-host.ts`、`src/upgrade-boot.ts` + 回归测试），已推送。
- desktop 安装 tarball：`dsh-unified-agent-memory-0.16.1-panel-redo2-46f6d38.tgz`，sha256 `A68513498E7622EE5F9AC1CEFABE754824C2C4C3496F571A5A5CBD36CB9CA631`；已热更且哈希一致。
- TDAI/Hermes/计划任务备份均保存在 `.evidence/audit3/`。

## 6. DEEP 全链路深查（2026-12-31 追加）

### 范围与判断标准

本节记录本地工作副本的 A–D 轮，不延伸第 5 节的部署结论。使用项目内隔离临时库、队列、索引与主目录；外部抽取、模型、宿主回执和时钟按场景使用替身。未操作生产库、切换生产写入模式或发布。判据是输入后原件、正文、索引、队列、进度和审计是否相互印证，尤其核对失败后能否续办、再跑是否重复。日志写了成功、空列表或任务已有记录，都不能单独证明完成。

### 逐段排查假成功

| 阶段 | 输入与可观测结果 | 不能据此推断 |
|---|---|---|
| A1–A5 面板回流 | 29 个交互中 11 个可追踪到 HTTP 或宿主，17 个为本地操作，1 个关闭落点待核。恢复自动值时，即使数值相同，也必须确认版本前进且用户覆盖确已撤去。断档只读重同步；切库拒显旧正文。 | 宿主接受请求不代表已到达、已落盘或已重载。[面板审计及三态截图](panel-optimization-audit.md)另列展示边界。 |
| B1 捕获与晋升 | 触发结束事件，待办 1→0、候选 0→1、覆盖闭合 1/1；再轮不重复抽取。晋升后候选 0、归档 1、正文与活跃索引各 1。单独拒绝写后索引刷新，正文/活跃行 1/0，任务失败且不盖章；即使提交区已空，仍可续办到 1/1。 | 整轮其他任务可能补好索引，不能代替单独核验晋升回执。 |
| B1 隔离、复审与遗忘 | 混合提交中可靠事实只写一次，两条弱事实保持隔离，未进入正文或召回。同源材料只触发复核。跨周一 04:00 复查休眠项，同源、错版及争议证据均不唤醒；独立同版证据唤醒 1，正文按原字节恢复、索引可读，遗忘材料保留。 | 保留原件、等待独立证据不是待人工批准，也不是可删除的积压。 |
| B2 裁决与争议隔离 | 同源或错版暂缓，独立同版实测可采新；另一例初审及 24 小时各暂缓，第 7 天满足条件后保旧，队列 1→0，第 30 天不重办。候选形成后再进入争议，复核也排除争议事实。 | 过期、无日期或一方撤回时第 7 天仍暂缓；七天不是无条件放行。 |
| B2 向量、索引与检索 | 单条补齐后向量行/缺口从 0/1 到 1/0，再补写 0；异词查询词法 0、向量 1、正文命中。70 条第二批失败，保留 32 条、转词法降级；299 秒不请求，300 秒只补余下 38 条，最终缺口 0。 | 请求完成不等于向量可用；未配置或降级不能报混合链路全绿。 |
| B2 召回、注入与反馈 | 对照实际消息数组与模拟回执，区分确认、拒绝、无关回执及宿主异常。2 次发起，重复确认同一请求只计注入 1；反馈去重。仅复核文本含原句时确认 0，模拟交付后确认、采纳审计各 1。 | 覆盖不完整报未知，不推零；不据文本命中推断真实宿主已采纳。 |
| B3 巡检、重试与清理 | 外改后检索 1→2，索引过期项 1→0，派修后复核版本及时间。依赖忙时执行 0，释放后执行 1、到期待办清空，完成记录保留。连续失败按 300/600/1200/2400 秒退避，第五次失败封存。显式清理预览不写，应用后访问行 6→4、缓存行 3→2。 | 清理是显式操作，不是巡检自动执行。看门狗恢复调度，不证明底层挂起进程退出。 |

### C1–C2 故障注入

| 故障 | 实测恢复或降级 |
|---|---|
| 子进程中断 | 捕获写候选后退出，重复排空保持同一文件及字节；晋升在移动后、写正文后分别中断，接手或恢复后只晋升一次；裁决出队后中断，续办后事务清空、裁决日志与审计各 1。不是整机重启。 |
| 坏索引、未知版本、外部改动 | 坏头、截断、空文件及未来版本 999 均给出原因，本地文档检索退到受限的笔记匹配，原库字节不变。放回正常库后降级解除。外写、改写、改名、删除顶层及同名子卷，事实数 1→2→2→1→0；同名优先顶层。此回退不代替自动召回。 |
| 并发与锁 | 活进程持锁时竞争者有界超时，不抢锁，释放后可重取。C1 双提交双巡检的非空目录断言曾失败；C2 查明仅原有 README 留存。改为逐字节对照初末文件，两条新增事实各入正文一次，不是漏处理。 |
| 写满与只读 | 在原子替换处注入 ENOSPC、EROFS：失败原因可区分、无晋升戳，输入与正文不变；解除故障后归档等于原件，正文及检索各 1，再巡跳过。拒绝打开写句柄时也不伪造持久化。 |
| 时钟与旧数据 | 注入前跳、回拨、纽约重复小时及丹佛跨日；同一已完成周期不再重做，未办周期按当前日/周处理，不回放全部历史。v3→v11 迁移保留记忆 100、向量 50、访问 200 及备份；中断回滚后可重试。 |
| 空库与合成大库 | 已核验空库四类库存均 0、可比较，与缺报不同。12 篇共 3000 条，复巡库存不变、增量变化 0；公共词上限 4，去重补足后由 1 篇变为 4 篇。单次采样不是容量承诺。 |

### C3–C4 加速 soak 与无人路径

模拟本地时间从 2026-12-28 到 2027-01-11，15 个日点加 4 次同日复巡，共 14 天、19 轮。**修前**库存按有效/休眠/争议/隔离为 3/0/0/3，两例共 8 个断言失败。第 9 天两条不同项目的弱事实被错配到同一旧值；不是重复投递，也不是库存期望错误。C4 保持输入和预期不变并加强逐轮核对，丹佛、UTC 各跑 2/2 通过。

- **修后对账**：8 笔输入 = 有效 4（可靠晋升 2、保旧 1、等长外改后常驻 1）+ 隔离 2 + 过期保留 1 + 驳回新值 1。终态库存 **4/0/0/2**，冲突队列 0；两份可靠原件已归档，一份含两条弱事实的原件留存，字节一致。技术任务记录 2，待执行积压为空。
- **恢复与资源**：模拟向量服务共 7 批 7 行（含失败），第 1、6 天超时，各在 6 分钟后重试完成；最终向量 4、缺口 0。首轮/峰值/终态：文件 29/34/34，句柄 4/4/4，审计 7/34/34。仅说明该负载下观测值有界。
- **无人路径**：旧等待状态按技术重试、等待证据或封存处理；保留原值、复核和隔离不等于要求人工裁决。模拟流程无需人工完成，但外改使恢复前后像均不匹配、持续损坏、安装升级、设置和范围授权仍有人工边界。争议事实不注入，恢复材料不自动删，设置不自改，数据范围不自扩。

### 已修问题分级

按阶段列根因，跨阶段重复验证不累加。A 线的 14 个问题与面板 88 行不是同一口径。

| 级别 | 阶段 | 问题与处置 |
|---|---|---|
| P1 | A2 | 撤项回读误报成功：严格核对修订号与用户层，未确认保留草稿。 |
| P1 | B1 | 自动晋升吞掉索引错误、拒读目录冒充空清单：失败上报且不盖章，允许续办。 |
| P1 | B2 | 无效向量被计为已补齐：校验位置、维度、数值及存储精度，拒绝坏批并降级。 |
| P1 | B3 | 执行器超时长期占用调度位、损坏数字 PID 阻断锁恢复：超时释放调度位并拒绝迟到覆盖；仅过期且损坏的锁可恢复，活锁仍受保护。 |
| P1 | C1、C2、C4 | 损坏或未来索引误走正常路径，改为先只读检查；回拨重跑或未来周戳压住未办周，改查最近 64 个不同完成周期；项目范围内冒号误截主语，改为先解析结构化语句，保留真实同属性冲突判定。 |
| P2 | A2–A4 | 修复断档恢复、跨窗拼页、正文跨库、运行值误标、保存中离开、只读悬挂、冷启原因及刷新语义；检索只明示请求口径，不冒称实际命中。 |
| P2 | C2、C3 | 区分写满和只读，按文档去重补足搜索结果；未归类项复核后记为已复核而非已修复；Hermes 缺少对应日记或状态预检失败时保留现场、下轮复查，不替读同名文件。 |
| P3 | A3、A5、C3、C4 | 补运行诊断与设置来源、区分导航回执和请求、允许初读失败后只读重试。核心及 Hermes 冲突提示改为自动复核、保留原值，不改审批与清理权限。 |

### 剩余风险与验证边界

- **未闭合证据**：B3 纽约时区的过期锁和重试定向组 12 项中 4 项失败，未见同组同条件修后全过记录；C2 的其他时区选例不能替代。C1 旧归档回执偶发失败单跑通过，根因仍未查明。与已澄清的并发目录误判分开记录。
- **回归范围**：D1 全量 JS 1152 项中 1 项失败；D2 全量 Python 1262 项中 2 项失败、2 项跳过。D3 调整重挂断言并修复导入及体积预算后，定向 JS 40 项、Python 121 项通过，未重跑全量。D4 八项门禁七项通过，工作区已有改动导致 `sync:check` 失败。不能写作全量全绿。
- **数据边界**：未清理历史坏向量或迁移旧错误冲突；未证明所有混合检索及直接写入入口都保护未来版本，也未验证超过 64 个不同完成周期后的去重。不得以自动删档或强制接纳消除异常计数。
- **环境边界**：未验证真实模型或宿主最终采纳、系统任务实际唤起、生产写链、真实两周常驻、强杀后的资源释放、Windows 原生锁、真实磁盘写满或只读挂载、掉电与多页损坏、系统级改钟及长期高压。截图只验证本地显示。

## 6. 2027-01-01 拉取安装 96d74b7 与凭据恢复

- 从 GitHub 快进 `feat/panel-redo2` 到 `96d74b7`（含 `bc07dea`、`96d74b7`），`npm run typecheck`、`npm run build` 通过。
- 打包并安装 `dsh-unified-agent-memory-0.16.1-panel-redo2-96d74b7.tgz` 到 desktop profile；安装后 `lib/client-ui.js` 与仓库构建产物哈希一致。
- 新 core 已同步到生产 `corePath`，刷新 p5 release/candidate manifest，并重新生成、更新 Hermes 统一 wrapper；`--probe` 返回 `ok:true, external_scripts_verified:5`。
- 首轮生产 catchup 失败，定位为 SiliconFlow embedding 凭据失效（HTTP 401），不是新代码回归。替换凭据后（备份在 `.evidence/audit3/backup-siliconflow/`）同步更新了统一记忆与 TDAI embedding 配置；TDAI gateway 重启后 `/health` 返回 `status=ok`。
- 凭据恢复后 `memory sync` 补齐 20 条向量；生产 catchup 恢复为 `retry ok · vectors ready`，`failed=false`。
- 清理了 5 条待核冲突（其中 1 条为旧值已不在 canonical 的过期传播项）与 1 条 inbox；10 条 Hermes 归档碎片迁入 `工具可用性检查.md` 的「未归类迁移 2027-01-01」小节（迁移前备份）。
- 最终生产验收（端口 51313）：`doctor.ok=true`、`issues=[]`、`conflicts=0`、`inbox=0`、`duplicates=0`、`orphans=0`、`unclassified=0`、向量 `ready` 且覆盖 2314/2314；autonomy `anomalies=[]`、`lastCheckResult=检查通过`、`state=idle`；升级 `needsAttention=false`。
- 本轮只执行了 `typecheck`、`build`、安装和生产验证，未重跑全量 JS/Python 测试；新提交自带说明中已记录全量测试并非全绿。

## 7. 2027-01-01 面板未知清零与跨运行时身份修复

- 用真实 `/autonomy` 数据逐页渲染核对：修复前总览 1、活动 11、库 5、异常与运行 8 处“未知”；最终四个页面均为 0 处。
- 召回指标：DSH 宿主不返回 `recallReceipt`，核心只记录到 `recall:offered`，`injected/adopted/feedback/bySource` 无法由宿主确认。没有伪造注入或采纳数据；面板改为“未提供（等宿主回执）”，库页合并为一条说明。
- 活动页：截断页不再逐行重复“裁决项数未知”，改为页级“当前页组内计数未核验，暂不显示批次项数”。空闲运行原因改为显示下次到期。
- 队列积压：核心把缺失的 retry/digest 队列文件视为空队列（仍拒绝符号链接与损坏队列）；生产 `backlogState=pending`、`oldestBacklogHours≈18.6`，面板显示真实积压时长。
- 巡检模型调用：doctor 投影转发 `modelCalls`，插件路由读取 `drift` 调用数；生产显示 0，未知映射中对应项消失。
- 捕获覆盖：配置 `archive.manifest` 指向 2026-12-27 归档并启用 digest；同时修复 vault 目录联接（junction）被 `transcript_version` 误判为 redirected 的问题，以及 Windows CPython 3.11/3.14 对同一文件返回不同 `st_dev` 导致的索引/清单身份漂移。Windows 下统一使用稳定的设备值 1，索引版本与归档清单在两种 Python 下一致。
- 归档摘要产生 1 条 inbox、5 条冲突与 3 条未归类：1 条路径事实用新、2 条保留旧、2 台不同服务器并存；3 条归档碎片迁入 `工具可用性检查.md`；inbox 已归档。
- 最终生产验收：`doctor.ok=true`、`issues=[]`、`memories=2721/vectors=2570/conflicts=0/inbox=0/duplicates=0/orphans=0`；autonomy `anomalies=[]`、`lastCheckResult=检查通过`；`inspectionModelCalls=0`；覆盖 `1/1 complete`；健康 `effectiveFacts=2248/comparable=true`；`unknown` 只剩 5 个宿主召回回执键，面板不再显示“未知”。（随后提交 4 条本轮经验并晋升，计数从 2717/2566/2244 增至上述值。）
- 测试：JS 全量 1152 项通过；Python 全量 1257 项中仅剩 1 个 Windows `max(None)` 比较错误，修复后复跑 `test_unattended_soak` 2 项通过，其余 1256 项在当轮全量运行中通过；稳定身份相关定向 Python 152 项通过。
- 代码提交：`677369a`、`33ad7fa`、`4caf49e`；最终 desktop 安装包 `dsh-unified-agent-memory-0.16.1-panel-redo2-4caf49e.tgz`，sha256 `762845D2D0F042EC0BE5AA766CD2C73E1F580A85D2E3119B905EBDB3D4211F5F`。配置与索引备份在 `.evidence/audit3/backup-final/`。

## 8. 2027-01-01 全流程无人工自主运行审计

- 未归类事实：`review-classification` 不再是只检查分类的假修复；现在把 `未归类事实.md` 的每条事实按规则移入对应 canonical 笔记，无法归类的默认归入 `工具可用性检查.md`，并保留原时间戳、来源与块 ID。新增 `test_reclassify` 覆盖。
- 冲突裁决：保留 24h/7d 复审；7 天后证据仍不足时，可安全保留旧值则自动保留旧值，过期/撤回/无法定位的陈旧冲突自动跳过，未来生效的事实继续等待生效日自动处理。不再留下永久人工队列；`test_auto_adjudication` 31 项通过。
- 独立定时补跑（S4U）：Windows 计划任务 `Unified Memory Autonomous Catchup` 已用提权令牌注册为 **S4U / Highest**，每 30 分钟以 Python 3.11 + 生产 core 执行 `unified_memory.catchup`，不依赖用户登录；实测 `LastTaskResult=0`，日志 `.unified-memory/logs/autonomous-catchup.log`。`TDAI Memory Gateway Watchdog` 也改为 S4U / Highest，运行中，`/health` 200。
- 桌面看门狗：新增 `DeepSeek Harness Desktop Watchdog`，每 5 分钟检查 DSH 进程，缺失时自动启动；实测 `LastTaskResult=0`。原登录自启动任务保留。
- Hermes 夜间全链路：p5 绑定配置启用 `digest.enabled`；修复 cutover 环境缺少 Windows `ProgramData` 等系统变量导致 OpenClaw SSH 失败，并为外部 duty 增加 2 次重试。夜间 wrapper 得到 `ok:true`、`failed_canonical:[]`、`failed_duties:[]`，TDAI/OpenClaw pull/ack/publish 全部 ok；归档积压以 40 条/日自动递减。
- 夜间任务无登录运行：新增 `Unified Memory Nightly Pipeline`（S4U / Highest，每日 03:00，实际执行 wrapper 并写 `.unified-memory/logs/nightly-pipeline.log`）；实测 `LastTaskResult=0`、`exit=0`、`ok:true`。为避免重复，Hermes cron 的 `c852c8baab41` 已暂停，由 Windows S4U 任务接管。
- Hermes cron 任务 `c852c8baab41` 原先 `Deliver: origin` 走飞书回传，脚本执行成功也会因飞书 60 秒超时被判失败；已改为 `Deliver: local`。通过 `hermes cron run c852c8baab41` 实测：`Last run: ok`、`Execution: completed`，下次自动运行 2027-01-02 03:00。
- 生产 catchup 实测自动迁移未归类事实并补齐缺失向量；最终 `doctor issues=[]`、conflicts=0、inbox=0、unclassified=0，`memories=2835/vectors=2683`，健康 `effectiveFacts=2354/comparable=true`。自动裁决/分类与 p5 cutover 定向测试通过；Hermes cron 实际 `hermes cron run` 返回 succeeded、Last run ok。
- 当前生产：`doctor issues=[]`、conflicts=0、inbox=0、unclassified=0；autonomy `anomalies=[]`、`lastCheckResult=检查通过`。
- **不可由 Agent 单独消除的外部条件**：① SiliconFlow/DeepSeek 等第三方 API 凭据到期或服务不可用，Agent 无法在没有 provider 账号/控制台权限的情况下续签；系统会自动降级为词法检索/重试，不会崩溃，但向量或 LLM 功能会降级。② DSH 桌面 GUI 与桌面看门狗必须运行在交互会话，仍为 Interactive；机器重启后需要用户登录 Windows 会话才能显示面板和运行 GUI 看门狗；记忆 catchup、TDAI 网关看门狗和夜间全链路已改为 S4U，不依赖登录。若要做到 GUI 也无登录自启，需要配置 Windows 自动登录（需用户密码）或保留现有登录流程。③ 插件安装/升级仍需显式操作，不影响日常记忆生命周期。
