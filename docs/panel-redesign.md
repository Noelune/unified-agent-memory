# Panel redo2：功能、设置与渲染验收

> **历史设计稿说明（2027-01-02）**：本文件保留 redo2 迭代期间的设计与当时验收状态，文中旧导航、旧路由与“待验收/`sync:check` 阻塞”描述不代表最终状态。最终实现为四页观测面板（总览、活动、库、异常与运行），已在真实 DSH Desktop 宿主验收；当前结果见 [panel-optimization-report.md](panel-optimization-report.md) 与 [unattended-autonomy-audit.md](unattended-autonomy-audit.md)。本文件不随 npm 包发布。

**2026-12-27｜redo2 本地实现已完成，待真实 DSH 宿主截图验收。** 打开面板默认显示「待处理 → 库」工作台，查找时结果独占主体。侧栏只开关面板。全量检查仍阻塞于 `sync:check`，不代表已通过合并验收。

当前验收以**第 11.9 节（设置卡）和第 12.6 节（主面板）**为准。第 12.4～12.5 节说明当前布局、操作与回退。第 1～10 节保留改造前的设计和实测记录，不再按四页导航、旧全局设置入口或 PUT 保存流程验收。

## 1. 设计原则

1. **先回答每天的问题，再展示统计。** 默认打开后先看到“是否有事需要我裁决”，而不是图表或配置。
2. **一个信息只有一个主人。** 冲突由“需要你裁决”负责；提交区待晋升量是生命周期健康指标，不再另起一个人工队列。
3. **可写动作必须有真实后端。** 任何按钮都必须对应现有 route/tool 和明确的成功、失败、重试状态；没有生效链路的配置不进入设置页。
4. **设置与运行状态分离。** 设置页编辑有效配置；健康页回答系统是否正常；面板头部只承担版本与更新操作。
5. **不重复请求、不重复展示。** 状态轮询只保留一份共享结果；健康和设置不能各自再读一套相同字段。
6. **保留不等于原样保留。** 对已有功能优先保留用户意图，改掉误导性的入口、重复的数字和无法行动的展示。

## 2. 功能对照表

下表中的短路径均以 `/api/dsh-unified-agent-memory` 为前缀。“浏览器”指第 10 节的隔离挂载，不代表真实宿主或真实写入。

| 原功能 / 需求 | 完成版行为 | 实现入口与验证边界 |
|---|---|---|
| 侧栏入口 | 保留 `sidebar.footer.action`，原 seat id 为 `dsh-unified-agent-memory`。即使有更新，点击也只切换面板。 | `src/client/index.ts`、`MemoryTrigger`；浏览器验证再次点击关闭，未触发安装。 |
| 浮层与键盘 | 保留 `shell.overlay` 和 `dsh-unified-agent-memory-sheet`。视口左下角定位，宽度上限 380px；支持外部点击和 Escape 关闭。 | `MemoryOverlay`、`MemoryPanel`、`src/client/styles.ts`；浏览器验证标题获焦、Escape 返回侧栏及外部关闭。 |
| 状态轮询与摘要 | 共享 `GET /status`；有订阅者时读取，上次请求结束后等待 10 秒再读，最后一个订阅者离开时清理。摘要依次展示裁决、记忆库、健康和累计访问，可跳转到对应页。 | `startPolling`、`PanelSummary`、`panelSummary`；摘要同时使用冲突列表、统计与体检快照，缺失值不作为真实零值。 |
| 版本与更新 | 版本提示和安装分开。面板内展示当前版本、目标版本及重启影响；确认才发 `POST /update`，安装中防重入，结果区提示重启或失败。 | `MemoryPanel`、`runUpdate`；浏览器验证首次点击、取消、确认的请求次数。未实际安装。 |
| 四个标签页 | 初始为“需要你裁决”，其后是搜索、健康、统计。当前标签保存在共享状态中，关闭浮层不等于重置插件。 | `Console`、`TabBar`、`PanelState.shell`；浏览器逐页核对选中态和内容。 |
| 冲突数量与详情 | 角标来自 `GET /preview?view=conflicts` 返回的冲突条目，不取 `pending`。展示当前记忆、来提交及可用的来源提示和 Agent 建议。 | `useConflicts`、`InboxTab`、`conflictSides`；隔离样本为 1 条，不能据此推断未返回的总量。 |
| 取代 / 保留旧 / 共存 | 三个选择先进入确认区。取消不写；确认发 `POST /decide`，同一键提交中拒绝重复写入。成功刷新；普通失败保留原卡，目标已不存在时重读。 | `ConflictConfirm`、`decideConflict`；浏览器抽测一个选择的取消与提交，重复提交另有单元测试。 |
| 搜索、hybrid 与文档 | 回车发 `GET /search`，hybrid 只影响查询，不持久化。命中可展开 `GET /doc` 的只读正文；较旧响应不能覆盖较新目标。 | `SearchTab`、`useSearchRun`、`loadDoc`；浏览器验证未提交提示，真实命中与文档权限需另验。 |
| 健康、体检与修复建议 | 基础事实与 `GET /doctor` 分开；可重新体检、查看命令提示、复制任务包。确认后才交给宿主 Agent，发送成功不等于问题已修复。 | `HealthTab`、`useDoctor`、`useRepair`；浏览器看到健康内容，未发起真实 Agent 会话。 |
| 统计与异常状态 | `GET /stats` 支持 KPI、增长、热门、构成和访问热力图。各页区分读取中、空结果和失败，失败可重试。 | `useStats`、`StatsTab`、`Figures.tsx`；隔离样本实测统计失败与重试入口，不代表有数据图表已视觉验收。 |
| 原只读配置块 | 可写配置移至 `settings.section` 的“记忆系统”和面板内“设置”，两处复用一张表单。版本、健康、索引和统计仍为运行事实。 | `MemorySettingsSection`、`GET /settings`、`PUT /settings`；浏览器数到 11 个字段，详见第 4 节。 |
| 不再提供的功能 | 不把待晋升 backlog 当成人工队列；不提供无执行链路的 `remoteEnabled` 开关；不允许通过面板直接编辑 canonical 文档。 | `applySettingsPatch` 拒绝未支持的键；真实记忆写入仍由既有 route / tool 负责。 |

## 3. 新面板信息架构

### 3.1 入口与默认页

```text
侧栏记忆入口
└── 浮层面板
    ├── 头部：Unified Memory、当前版本、可更新提示
    ├── 需要你裁决（默认）
    ├── 搜索
    ├── 健康
    └── 统计

宿主「设置」页
└── 记忆系统
    ├── 连接与路径
    ├── 写入身份与生命周期
    └── 自动召回
```

默认页仍是“需要你裁决”，因为它是唯一具有用户截止意义的可写工作；没有冲突时显示清晰的空状态，而不是自动跳到统计页。

### 3.2 各页内容顺序

1. **需要你裁决**
   - 顶部：待裁决数量和一句解释。
   - 每条：文档位置 → 当前记忆 → 新提交 → Agent 判断/来源 → 三个裁决按钮。
   - 处理中的条目禁用重复点击；成功后移除并刷新数量；失败保留重试。
2. **搜索**
   - 搜索框和执行状态。
   - `hybrid` 临时开关紧邻搜索框，并明确“仅本次查询”。
   - 结果列表；每条可展开 canonical 文档正文和路径。
   - 搜索失败、无结果、文档不存在必须分别呈现。
3. **健康**
   - 第一行是结论：正常 / 需要处理 / 体检不可用。
   - 其次是 finding 和下一步动作：重新体检、发送给 Agent、复制任务包。
   - 再后是核心指标：记忆数、向量数、提交区待处理数、冲突数等。
   - 最后是少量有效运行摘要：索引状态、catch-up 状态、agent 前缀来源、版本；不放完整编辑表单。
4. **统计**
   - KPI → 增长趋势 → 高频访问项。
   - 构成与访问热力图放入“更多”折叠，首次打开不抢占可视区。
5. **设置页「记忆系统」**
   - 只出现下表中的可生效配置。
   - 每项显示当前值、来源（宿主配置 / 环境变量 / profile / 默认值）和“恢复自动值”。
   - 保存后提示“下次插件启动生效”或“当前进程已重新加载”；不能假装所有字段都能热更新。

## 4. 设置清单及生效验证

### 4.1 读写边界

- 宿主入口为 `settings.section`，id 是 `dsh-unified-agent-memory-settings`。面板里的“设置”复用 `MemorySettingsSection`；两处都经 `src/client/settings.ts` 请求同一路由。
- `GET /api/dsh-unified-agent-memory/settings` 经 `buildSettingsPayload` 返回有效值 `value`、来源 `source`、是否覆盖 `overridden` 及删除覆盖后的 `fallback`。下表各行均优先使用宿主插件配置；回退列按从左到右的顺序读取。
- `PUT /settings` 只提交改动的 `values`、要删除覆盖的 `reset` 和风险确认 `confirmWrite`。`src/index.ts` 通过 `ctx.get('configEditor')` 获取宿主编辑器，以 `ctx.fiber.entry` 为目标调用 `configEditor.edit(entry, change)`。编辑器、`edit` 或条目不可用时返回 HTTP 409，不回退到直接更新 fiber，也不另写配置文件。
- `change` 基于宿主传入的最新 `current` 校验并合并改动，保留未修改的配置。“恢复自动值”删除覆盖，不写空字符串。若设置或恢复后将从非写入模式切到 `write`，须按 `current` 的有效值重新检查确认；编辑草稿会撤销此前确认。
- 同一时间只允许一次保存。只有宿主实际调用 `change` 且 `edit` 成功返回，插件才更新本地快照、清除缓存并报告成功。持久化和重新应用由宿主负责；PUT 成功本身不能证明配置已落盘或运行行为已改变。

### 4.2 全部 11 项

“模型样例”来自 `test/route-settings.test.ts` 的受控输入。最后一列是宿主重新应用配置后应检查的行为，不是已在真实环境运行的结果。

| 分组 | 配置键 | 允许值 / 无覆盖时回退 | 模型样例 | 生效观察点 |
|---|---|---|---|---|
| 连接与路径 | `vaultPath` | 绝对路径；`UNIFIED_MEMORY_VAULT` → 用户目录下 `.unified-memory.yaml` 的 `vault` → 未配置 | `C:/changed-vault` | `resolveConfig` 选中目标库；对隔离库执行只读状态检查。 |
| 连接与路径 | `pythonPath` | 可执行文件名或路径；`UNIFIED_MEMORY_PYTHON` → `python` | `python-changed` | `runCore` 以指定解释器启动；用体检确认实际可执行。 |
| 连接与路径 | `corePath` | 绝对目录；`UNIFIED_MEMORY_COREPATH` → 随包的 `core` | `C:/changed-core` | `runCore` 将该目录加入 `PYTHONPATH`；核对模块能加载。 |
| 写入身份与生命周期 | `agentName` | 1–64 字符，字母或数字开头，其余可含点、下划线、连字符；`UNIFIED_MEMORY_AGENT` → profile → `dsh` | `changed-agent` | 核对状态中的提交身份和来源；提交工具使用该前缀。 |
| 写入身份与生命周期 | `catchupMode` | `check` / `write`；`UNIFIED_MEMORY_CATCHUP_MODE` → `write` | `write` | 检查启动时 catch-up 与升级协调的模式；仅在可丢弃的测试库验证写入。 |
| 自动召回 | `recall` | `auto` / `always` / `off`；`UNIFIED_MEMORY_RECALL` → `auto` | `off` | 核对状态中的召回模式；关闭时新消息不发起自动召回搜索。 |
| 自动召回 | `recallLimit` | 整数 1–20；默认 5 | `9` | 核对召回搜索的条数上限，不要求实际命中恰好 9 条。 |
| 自动召回 | `recallMaxChars` | 整数 200–20,000；默认 1,600 | `2400` | 用足够长的命中检查召回内容的字符预算。 |
| 自动召回 | `recallMinQueryChars` | 整数 0–200；默认 6 | `3` | 比较阈值上下的短消息是否进入召回流程。 |
| 自动召回 | `recallTimeoutMs` | 整数 1,000–60,000 毫秒；默认 8,000 | `12000` | 用受控慢响应检查召回子进程的超时参数。 |
| 自动召回 | `recallInstructions` | 布尔值；默认开启 | `false` | 新建会话核对是否注入召回纪律说明。 |

### 4.3 已验证到哪一层

1. **配置模型已验证。** `test/route-settings.test.ts` 的 4 个用例覆盖来源与回退、类型与范围校验、删除覆盖及保留无关配置、非法请求体。全字段用例执行 `applySettingsPatch → buildSettingsPayload → resolveConfig`，逐项断言 11 个有效值、来源为“宿主配置”且 `overridden=true`。模型样例仅测解析，不是可执行路径或推荐配置。
2. **表单回读已抽测。** Chromium 中将 `recallLimit` 改为 9，保存后重新加载测试页并挂载，读回 9。该测试使用内存配置；`test/plugin.test.ts` 使用模拟编辑器验证 PUT 契约。两者都没有写入真实宿主的 profile。

**`PUT /settings` 尚未在真实 DSH 宿主验证。** 验收时按以下步骤区分接口回读、磁盘持久化和运行时生效：

1. 启动隔离的 DSH profile，连接可丢弃的测试库。对照该 profile 的 patch 文件和 `GET /settings`，记录待测项原先是否有覆盖、覆盖值、有效值及来源。
2. 选择与原值不同的合法值（如 `recallLimit=9`），通过表单保存并检查 `PUT /settings` 响应。核对该 profile 的 patch 文件中目标插件条目只改了预期字段，再独立请求 `GET /settings`，检查 `value`、`source` 和 `overridden`。不能只凭 PUT 响应或同进程 GET 判定已持久化。
3. 重新加载插件或重启 DSH，再次 GET 并按 §4.2 的观察点核对实际行为。验证 `recallLimit` 时须开启召回，检查搜索条数上限，而非要求恰好命中 9 条。
4. 无论验收是否通过，都要恢复原覆盖：原有覆盖写回原值，原无覆盖则通过 `reset` 删除测试覆盖。复查 patch 文件及 GET 的值、来源和覆盖标记，必要时重载以恢复原运行状态。

`remoteEnabled` 不在允许列表内；`hybrid` 是查询参数。身份来源、版本、索引、统计、待晋升量与体检结果均为只读事实。

## 5. 组件拆分定稿

组件按“数据来源”和“可写动作”拆分，不按视觉容器重复复制逻辑。所有面板组件只接收已整理的 view model、事件回调和异步状态；组件本身不直接调用 route、不读取宿主全局 DOM，也不各自启动 `/status` 轮询。

### 5.1 面板壳层与共享组件

- `PanelShell`：负责 overlay 的挂载边界、稳定 viewport 锚点、最大高度、滚动容器、点击外部关闭和 Escape 关闭；不决定具体 tab 内容。
- `PanelHeader`：展示产品名、当前版本、更新 badge 和更新动作；安装中的进度、成功后的重启提示、失败后的重试都在此处或其紧邻的 inline notice 呈现。
- `TabBar`：固定四个 tab，维护当前 tab 的可视选中态；`需要你裁决` 的 badge 只读冲突数，不能混入提交区待处理数。
- `AsyncStateView`：统一承载 loading、空状态、失败和重试入口，但文案和动作由业务页传入，不能用一个“暂无数据”覆盖所有语义。
- `InlineNotice`、`StatusPill`、`MetricCard`、`ConfirmDialog`、`CopyAction`：只提供通用交互和视觉，不持有业务数据，不在多个页面复制同一套请求逻辑。

### 5.2 四个 tab

- `DecisionTab` → `ConflictList` → `ConflictCard` → `DecisionActions`：卡片负责证据顺序和单条处理态；动作组件只发出 `replace`、`keep`、`coexist` 三种已确认的语义，不自行推断 Agent 建议。
- `SearchTab` → `SearchForm`、`SearchResultList`、`SearchResultCard`、`CanonicalPreview`：搜索表单维护本次查询的输入和 `hybrid` 临时选项；结果卡负责展开一条 canonical 文档，正文读取由共享 store 缓存。
- `HealthTab` → `HealthSummary`、`FindingList`、`FindingCard`、`DoctorActions`、`MetricGrid`、`RuntimeSummary`：健康页只消费 status/doctor view model；`RuntimeSummary` 只读，不复用设置页表单组件。
- `StatsTab` → `StatsKpi`、`TrendChart`、`PopularList`、`MoreStatsDisclosure`：统计组件只展示统计结果；构成图和热力图放入折叠区域，避免首屏加载和视觉噪声。

### 5.3 设置页

- `MemorySettingsSection` 是宿主 settings slot 下的唯一业务入口，内部按“连接与路径”“写入身份与生命周期”“自动召回”分组。
- `SettingsField` 统一渲染 label、当前编辑值、有效值、来源标签、校验消息和“恢复自动值”；不同控件只通过字段 schema 配置，不为每个字段复制保存逻辑。
- `SettingsActions` 负责保存、恢复自动值和生效提示；它只调用宿主配置写入 API 的适配层，不写 `localStorage`、第二份 JSON 或 YAML。
- 设置页与浮层面板共享语义 token 和通知组件，但不共享面板 tab 状态；设置草稿关闭或切换页面时不得悄悄覆盖已保存配置。

## 6. 状态管理定稿

面板使用一个共享 store 作为唯一数据源；页面组件只订阅自己需要的切片。状态按“读快照”“独立异步任务”“本地草稿”分开，禁止用多个互相组合的布尔值表达同一任务的阶段。

### 6.1 状态分区

```text
PanelState
├── shell: { open, activeTab }
├── status: { phase, snapshot, error, fetchedAt }
├── decisions: { conflicts, phaseById, errorById }
├── search: { draftQuery, submittedQuery, hybrid, phase, results, expandedPath, documents, error }
├── health: { doctorPhase, findings, checkedAt, error, agentActionById }
├── stats: { phase, snapshot, error }
└── update: { phase, availableVersion, result, error }
```

- `status.snapshot` 是配置状态、健康摘要和更新提示的共享快照；侧栏触发器和浮层只增加/减少订阅引用，不各自发起轮询。
- 每个异步分区使用 `idle`、`loading`、`success`、`empty`、`error` 等明确阶段；有写入动作时另用 `submitting`、`succeeded`、`failed`，避免 `loading=true` 同时代表读和写。
- `decisions.phaseById`、`health.agentActionById` 和更新任务按目标 id 保存，允许一条卡片处理时不阻塞其他只读内容；同一目标在进行中必须去重并禁用重复提交。
- 搜索的 `draftQuery` 只表示输入框内容，`submittedQuery` 才表示最近一次真实请求；`hybrid` 只随该次请求发送，不进入插件配置。
- canonical 正文按路径缓存，并在路径或内容版本变化时失效；关闭面板不需要清空成功缓存，登出或配置变更时必须丢弃可能失真的缓存。

### 6.2 请求与写入规则

- 打开面板时启动共享 status 轮询，关闭后释放引用；轮询失败保留上一次快照并标记过期，不能把旧数据伪装成实时正常。
- 搜索、文档展开、统计和 doctor 请求都使用 `AbortController` 取消被新请求取代的读操作；取消不显示为用户错误，也不覆盖后来请求的结果。
- doctor 只由“重新体检”显式触发；统计可以按 tab 懒加载，成功结果在当前面板生命周期内复用，失败保留明确重试入口。
- 决策、Agent handoff、安装更新和设置保存属于写入任务；面板关闭不能把已发出的任务标记为成功或取消，重新打开应从结果/状态快照恢复，并显示仍在处理或需要重试。
- 所有 route 结果先由 store 归一为成功/失败/需要重启等业务结果，再交给组件渲染；组件不得根据 HTTP 状态码自行拼接用户文案。

### 6.3 设置草稿状态

设置页单独维护 `loadedValues`、`draftValues`、`dirtyFields`、`validationErrors` 和 `savePhase`。有效值及其来源来自宿主配置读取结果；恢复自动值是删除 override 的字段操作，不是写入空字符串。保存成功后按宿主能力显示“已重新加载”或“重启 DSH 后生效”，不假设所有字段都能热更新。

## 7. 宿主视觉变量与规范定稿

视觉层只依赖宿主 slot 提供的主题/样式接入能力和本地语义变量，不查询宿主全局 DOM，不覆盖宿主全局 CSS。若宿主未提供某个变量，使用面板自己的静态 fallback；fallback 必须保持对比度和可读性，不把未确认的宿主变量名写成硬依赖。

### 7.1 语义变量

面板实现前建立一层本地语义变量，变量名可以按宿主实际主题 API 适配，但组件只能使用以下语义：

- 颜色：`surface`、`surfaceRaised`、`surfaceInteractive`、`border`、`text`、`textMuted`、`accent`、`focus`、`info`、`success`、`warning`、`danger`。
- 尺寸：`space-1/2/3/4/5` 对应 4/8/12/16/24px 间距，正文 13–14px，标题 16px，辅助文字不低于 11px。
- 形状：卡片圆角 8px，控件圆角 6px，分隔线 1px；按钮最小触达高度 32px，键盘焦点必须有独立 outline。
- 层级：overlay 使用宿主允许的局部层级；面板宽度以现有约 380px 为基准并允许小屏缩窄，高度不超过 viewport 减上下安全边距，内容区独立滚动。

### 7.2 交互与可访问性

- 状态不能只靠颜色表达：成功、警告、危险和失败均同时显示文字或明确的状态标签；badge 必须有可读的 `aria-label` 语义。
- tab 使用键盘可达的 button 语义，当前 tab 有选中态；对话框打开后焦点进入标题/确认区域，关闭后返回触发控件，Escape 取消而不执行危险动作。
- loading 使用稳定尺寸的 skeleton 或文字提示，避免面板跳动；设置、决策和 Agent handoff 的提交按钮在进行中显示进度并保留可理解的禁用原因。
- 尊重 `prefers-reduced-motion`，不使用必须依赖动画才能理解的状态变化；长路径、命令和错误信息可选择、可复制，不依赖 hover 才能读取。
- 文本按钮优先于仅图标按钮；若宿主提供图标能力，只作为辅助，不新增图标库或 UI 框架。

## 8. 危险操作确认定稿

确认策略按“是否改变 canonical/lifecycle 状态”和“是否不可由当前页面直接撤回”判断。只读查询、展开、复制、重新体检和失败重试不需要二次确认；所有会改变记忆事实、发起 Agent 任务、安装版本或启用生命周期写入的动作必须让用户在动作发生前看见影响。

| 操作 | 风险 | 确认方式 | 确认内容与完成态 |
|---|---|---|---|
| 冲突“取代” | 高 | `ConfirmDialog` 二次确认 | 显示目标文档、当前记忆和新提交摘要；确认后进入处理中，成功移除该冲突，失败保留原卡片并显示重试。 |
| 冲突“保留旧”/“共存” | 中 | 卡片内显式确认区；不使用隐式单击 | 说明将写入哪种裁决结果；用户确认后才调用 `decide`，结果必须显示成功或失败。 |
| “让 Agent 处理” | 中高 | 发送前确认 | 显示 finding、将发送的任务包和“不会在面板内同步修复”的说明；发送后显示排队/运行/完成/失败/重验不一致。 |
| 安装插件更新 | 高 | `ConfirmDialog` 二次确认 | 显示当前版本、目标版本、可能需要重启；确认后禁用重复安装，成功显示重启提示，失败保留安装入口。 |
| 保存 `catchupMode=write` | 中高 | 保存前风险提示；必要时再次确认 | 明确该模式会执行生命周期写入；用户确认后才保存，保存成功不等于本次写入已完成。 |
| 恢复自动值 | 低 | 不弹模态；若表单有未保存内容先提示离开/丢弃 | 删除对应宿主配置 override，显示回退来源；不写入空字符串。 |

确认对话框必须包含明确标题、影响对象、不可逆/可能延迟的说明、取消按钮和带动作名的确认按钮。取消是默认焦点，确认按钮不能因为 Enter 误触而绕过弹窗；重复点击、关闭面板或网络超时都不能生成第二个写入任务。当前没有真实后端删除链路的动作不得通过 UI “模拟删除”或伪造成功态。

## 9. 空状态与错误状态定稿

空状态表示请求成功但没有对象；错误状态表示请求或后端动作失败；未配置、未索引、文档缺失和权限/路径错误也必须分别说明。每个状态都给出下一步动作或明确告诉用户当前没有可做的事，不用空白区域或统一的“暂无数据”。

| 场景 | 状态文案方向 | 可用动作 |
|---|---|---|
| 无冲突 | “当前没有需要你裁决的冲突”并解释提交区数量不计入 badge | 进入搜索或健康页；不自动跳 tab。 |
| 冲突读取失败 | “冲突列表暂时不可用”并保留上次成功时间（若有） | 重试；不显示旧冲突为最新结果。 |
| 搜索初始 | 说明输入关键词后执行；不显示假结果 | 聚焦搜索框。 |
| 搜索无结果 | “没有匹配的记忆”并显示实际查询词 | 修改关键词、切换本次 `hybrid` 选项后重试。 |
| 搜索失败 | 区分 core 不可用、参数错误和网络/route 失败（若后端提供原因） | 重试；必要时跳转健康页查看下一步。 |
| canonical 文档缺失 | 结果仍保留命中摘要，但标注正文不存在 | 复制路径或打开路径；不把缺失误报成搜索失败。 |
| 健康无 finding | 显示“体检通过”及检查时间 | 提供重新体检；不显示“修复”按钮。 |
| 健康未配置/未索引 | 明确缺少的路径、索引或 setup 前置条件 | 跳设置页或复制具体任务包；不把它归类为普通空数据。 |
| doctor 失败 | 显示体检不可用及原因摘要 | 重试、复制任务包；不渲染空 finding 列表。 |
| 统计无数据 | 说明尚无足够访问/增长数据 | 保留空图表占位和健康入口；不把零值伪装成趋势。 |
| 统计读取失败 | 显示统计暂不可用 | 重试；其他 tab 不被一并置错。 |
| 更新不可用 | 不常驻“已是最新”噪声；需要时显示简短状态 | 无动作或继续使用当前版本。 |
| 更新安装失败 | 明确目标版本和失败摘要 | 重试安装；不显示成功或要求重启。 |
| 决策/Agent handoff 失败 | 保留原对象和用户已选动作，说明未确认落库 | 重试；不得把按钮变成已完成态。 |
| 设置未覆盖 | 显示有效值、来源和“自动”状态 | 编辑 override 或恢复自动值。 |
| 设置校验失败 | 在字段旁说明范围、路径或互斥规则 | 修正字段；保存按钮保持可见但不可提交。 |
| 设置保存失败 | 明确宿主配置未写入 | 重试或放弃草稿；不清空用户输入。 |

状态优先级固定为：提交中的写入态 > 当前请求错误 > 成功空态/有数据态；旧快照只作为“上次成功于……”的辅助信息，不能覆盖当前错误。所有失败状态都必须是局部的：搜索失败不遮蔽健康页，单条冲突失败不清空其他冲突，统计失败不影响默认裁决页。

## 10. 渲染验证与验收记录

### 10.1 自动化结果（2026-12-27）

| 检查 | 结果 | 能证明什么 |
|---|---|---|
| `npm run typecheck` | 通过 | 源码类型检查通过，不等于浏览器交互通过。 |
| `npm run test:js` | 45 个文件、960 项全部通过，29.65 秒 | 含配置模型、客户端状态与视图、路由及契约测试。源码断言不代替 DOM 渲染。 |
| Chromium 隔离挂载 | 四个标签可选中；11 个设置控件；未捕获页面异常 0 个 | 实际执行 React 组件、浏览器事件和请求拦截；未运行完整 DSH。 |

### 10.2 浏览器实测与复现方法

在 1024 × 768 的 Chromium 页面中，用临时测试容器实现 `slots.inject/register`，调用 `src/client/index.ts` 的 `apply`，把注册得到的侧栏、浮层、设置组件分别挂载到三个容器。用 Playwright 拦截接口，提供一条冲突、可用更新及受控配置；所有写请求只计数并返回样例结果。测试工具不属于项目运行时依赖，也不是 `npm run test:js` 的一部分。

| 操作 | 实际观察 |
|---|---|
| 打开侧栏，依次选择搜索、健康、统计、需要你裁决 | 初始焦点在面板标题；四次切换目标的 `aria-selected` 均为 `true`。分别看到搜索提示、健康内容、统计失败与重试、1 条冲突。 |
| 选择一项裁决，按 Escape，再选择并确认 | 确认区先聚焦取消；Escape 只收起确认区，写请求为 0。确认后 `/decide` 共 1 次，刷新后样例冲突消失。 |
| 按 Escape 关面板，重新打开后再点侧栏，另一次点击面板外 | Escape 关闭并把焦点交回侧栏；重复点击侧栏和外部点击均关闭面板。 |
| 点击头部更新，按 Escape，再打开并确认 | 首次打开与取消均未请求 `/update`；取消后面板仍在，焦点返回更新按钮。确认后 `/update` 共 1 次。 |
| 在宿主设置容器编辑、保存、重载测试页 | 渲染 11 个字段；`PUT /settings` 共 1 次。重挂载后 `recallLimit` 为 9。 |

### 10.3 真实宿主待验收

- 在 DSH 的实际侧栏、浮层和设置页重复上表操作，确认三个注册位、宿主快捷键、焦点与关闭行为没有冲突。用窄窗口、长内容和深浅主题检查遮挡、滚动、焦点轮廓和对比度。
- 按第 4.3 节验证宿主配置持久化、插件重载和业务生效。检查拒绝写入与保存失败时的提示及草稿，再验证恢复自动值。
- 使用隔离库补验真实搜索命中、只读文档、正常统计图表与体检重试。真实裁决、更新安装、生命周期写入和 Agent 交接必须另行确认，不以拦截请求的成功响应作为执行证据。

## 11. redo2 设置卡迁移定稿

**设置卡本地实现已完成，待真实 DSH 宿主截图验收。** 6a/6 已核对注册、namespace 和写入路径；6b/6 的 `npm run check` 在 `sync:check` 因工作区非干净而停止，其余阶段单独补跑通过。第 11.1 节仅记录旧实现，实机按第 11.9 节验收。

### 11.1 迁移前的注册与读写路径

- `src/client/index.ts` 通过 `slots.inject` 等待全局 `settings.section`，再注册 `MemorySettings`（id `dsh-unified-agent-memory-settings`，顺序 35，标签“记忆系统”）。它和面板内的“设置”都渲染 `src/client/Panel.tsx` 的 `MemorySettingsSection`。
- `src/client/settings.ts` 的 `loadSettings` / `saveSettings` 访问 `/api/dsh-unified-agent-memory/settings`。`src/index.ts` 的 GET/HEAD 调用 `buildSettingsPayload`：用原配置解析 `value`，再从副本移除 11 项覆盖解析 `fallback`。`overridden` 看原配置是否有该键；`source` 按宿主配置、环境变量、宿主 profile、自动值标注，不是另一套有效值解析器。
- 迁移前的 PUT 经写入检查后最多读取 16 KiB。`parseSettingsBody` 只接受改动对象 `values`、待删除键名数组 `reset` 和布尔确认 `confirmWrite`。`ctx.get('configEditor')` 取得编辑器，`configEditor.edit(ctx.fiber.entry, change)` 把最新 `current` 交给 `applySettingsPatch`：先删除再赋值，保留无关配置，拒绝未知键。回调比较变更前后的**有效**生命周期模式，进入 `write` 而未确认则拒绝。
- 超限返回 413；格式或字段错误返回 400；并发保存、缺编辑器或条目、未确认、编辑器跳过回调或写入失败返回 409。只有回调执行且编辑成功后才更新 `settingsConfig`、清统计缓存并回读。这里没有直接更新工具和召回持有的 `cfg`，不能把回读成功当作运行时已重载。

### 11.2 11 项写入校验与有效值

写入以 `src/settings-validation.ts` 的允许列表和校验为准；读取以 `src/utils.ts` 的 `resolveConfig` 为准。表中回退顺序从**移除对应宿主覆盖后**开始。文本最长 4096 个 UTF-16 码元，不自动去空白；路径只校验格式，不探测文件或可执行性。整数范围含两端，允许数值或非空白、转换后为整数的数字字符串，保存为数字。旧补丁格式把 `null` 和空字符串视为删除覆盖；新卡统一用 `unset` 表达删除。

| 键 | 写入校验 | 无覆盖时的有效值来源（从左到右） |
|---|---|---|
| `vaultPath` | 绝对路径：以 `/`、`\` 或盘符加冒号和路径分隔符开头 | `UNIFIED_MEMORY_VAULT` → Core 配置文件的 `vault` → 未配置 |
| `pythonPath` | 文本，允许可执行文件名或相对、绝对路径 | `UNIFIED_MEMORY_PYTHON` → `python` |
| `corePath` | 与 `vaultPath` 相同的绝对路径规则 | `UNIFIED_MEMORY_COREPATH` → 随包 `core` 目录 |
| `agentName` | 1–64 位，首位为 ASCII 字母或数字，其余还允许点、下划线、连字符 | `UNIFIED_MEMORY_AGENT` → `dsh-<profile>`（宿主 `profileContext.name` 优先，其次 `DSH_PROFILE`）→ `dsh` |
| `catchupMode` | 仅 `check`、`write`，区分大小写 | `UNIFIED_MEMORY_CATCHUP_MODE` → 未指定才默认 `write`；非法值解析为 `invalid`，不启动写入 |
| `recall` | 仅 `auto`、`always`、`off`，精确匹配 | `UNIFIED_MEMORY_RECALL` → `auto` |
| `recallLimit` | 整数 1–20 | 5 |
| `recallMaxChars` | 整数 200–20,000 | 1,600 |
| `recallMinQueryChars` | 整数 0–200 | 6 |
| `recallTimeoutMs` | 整数 1,000–60,000（毫秒） | 8,000 |
| `recallInstructions` | 仅布尔值，不接受字符串 | `true` |

`UNIFIED_MEMORY_CONFIG` 可指定 Core 配置文件，未指定时读用户目录的 `.unified-memory.yaml`。显式指定的文件读取失败要报告错误，不能静默换用默认文件。运行时对已有配置更宽容：`recall` 去首尾空白并转小写，非法值回到 `auto`；数字可截断、限幅，布尔值可兼容旧表示。**这些读取规则不能代替写入校验。**

### 11.3 宿主与浏览器接入

- **宿主半**：`NS` 与 `cordis.patch.yml` 的 entry id 同为 `dsh-unified-agent-memory`，不是原全局分区 id。调用 `installSettingsSection(ctx, NS, Config, config, { validate, setSource, onChange })`。`Config` 只声明表中 11 项；`validate` 执行同等严格的校验。`setSource` 复用 `resolveConfig`，传入与运行时相同的环境和 `profileNameOf(ctx)`，分别解析有、无用户覆盖的有效值。不能先填 schema 默认值遮住环境或 profile，也不能把推导值写成用户覆盖。`onChange` 用最新配置同步运行时并清理相关缓存；只在启动时执行的行为仍须注明生效时机。
- **浏览器半**：按宿主声明的插槽二选一注册，见第 11.7 节。DSH 0.4.0-rc.1 已移除 `@deepseek-ai/dsh-client-ui-settings-plugins`，由 `@deepseek-ai/dsh-client-ui-settings-general` 声明 `settings.section` 并提供 `settingsNavigation`。因此 `package.json` 的 `dsh.client.inject` 与 `build.mjs` 同步的 `dsh.plugin.json` 的 `client.inject` 只替换这一项包名。包名声明不是 Cordis 服务注入；浏览器模块仍只要求 `slots`，不按版本分支。

### 11.4 快照、写入与确认

1. 用 `namespace = NS` 调用 `settingsScope.bind({ namespace })`。从同一份 snapshot 读取三层：`value` 是卡面展示的当前有效值，`base` 是去掉用户覆盖后的基线，用于预览恢复结果，`user` 是显式覆盖。按 `user` 是否含键判断覆盖，不能比较值是否等于基线，也不能把 `false` 或 `0` 当成缺失。
2. 只对改动项调用 `scope.set`，恢复自动值调用 `scope.unset`，不回写整份 `value`。两者都用草稿所依据的 `revision` 做版本校验（revision fencing）。成功后采用新快照和新版本；版本冲突时停止写入，重读并保留草稿供核对，不用新版本盲目重放旧改动。
3. **卡内保留生命周期写入确认。** 从非 `write` 切到有效 `write` 时，首次保存只提示影响，显式再次确认才提交；包括 `unset` 后回到环境值或默认 `write`。修改草稿、恢复字段或版本变化都使旧确认失效，须按最新有效值重新判断。确认不是第 12 个设置键，保存成功也不表示已执行生命周期写入。
4. **回退边界**：只切换卡片挂载位置和导航目标，不在面板内另建表单。两种入口均使用同一 scope；`/settings` 只读，保存失败也不改走旧 PUT。

### 11.5 第 3/6 步：宿主接线和只读边界

- 插件启动时注册一次，不依赖 HTTP 服务，也不把 `settings` 加入必需注入。适配层通过 `ctx.get` 查找 `settings.installSettingsSection`、提供方的 `settings.installSection` 或独立的 `installSettingsSection`，只调用一个。能力缺失或注册抛错时只记一条不含配置值的警告，工具和召回照常加载。有 `settings` 服务但没有安装方法的宿主也只读，不能仅凭宿主版本或服务名判断可写。
- `setSource` 接收原始配置或其取值函数，按运行时相同的环境和宿主 profile 计算 `value`，移除 11 项覆盖后计算 `base`。两层只投影这 11 项，不能把推导值写回。提供方 `installSection` 若返回的是补齐默认值的快照，适配层从该 namespace 的 `describe()` 描述符取 `user`，叠加原始入口配置；解绑后回到入口配置。此接口的校验失败用抛错表示，不能忽略 `validate` 的失败结果。
- `onChange` 按最新完整配置替换覆盖，原地更新工具、召回和 `/status` 共用的运行配置，更新 `/settings` 回读并清统计缓存。`memory_setup` 重载也从最新覆盖重新解析。变更不会立即补跑升级或生命周期任务；已启动的定时任务下次执行前重新检查库路径和模式，启动时未创建的定时任务需重载插件。
- **所有宿主统一拒绝旧 PUT**：`GET`/`HEAD` 保留；通过原有本机和同源检查的 `PUT` 返回 `405`、`Allow: GET, HEAD` 和“设置写入已迁移到宿主的插件设置卡”提示，不解析正文，不调用配置编辑器。即使 namespace 暂时不可用也不开放 PUT，以免绕过新卡的版本检查和写入确认，或在宿主服务恢复时出现两个写入口。

### 11.6 第 4/6 步：浏览器设置卡

- `SettingsCard` 接收可选的 `settingsScope`，挂载后绑定 `NS`，订阅读取三层快照，卸载时退订。未提供服务、绑定失败或 namespace 不可用时提示回退，不请求旧写接口。没有有效版本或持久化写权限时只读。
- 两种插槽共用 `SettingsCard` 和 `SettingsForm`；字段定义、校验与宿主共用，不在浏览器引入宿主配置解析器。恢复时用 `base` 预览，缺少该值则阻止提交；清空输入不是恢复。只有从非 `write` 进入有效 `write` 才需再次确认，恢复同样适用。
- 首次编辑固定草稿版本。单项提交前核对最新版本，调用 `scope.set` / `scope.unset`，宿主队列负责写入时的版本检查；混合修改用 `scope.mutate(ops, revision)` 原子提交，缺批量能力时提示分开编辑，不拆成多次写入。提交返回后核对新版本和 `user` 中的实际结果，不把正常返回当成已经持久化。冲突保留草稿，点击“刷新并核对”才采用最新版本，不自动重放。

### 11.7 第 5/6 步：注册、跳转与回退

- `src/client/index.ts` 用 `slots.spec('settings.plugin.item')` 探测声明，不以已注册条目数推断空槽不存在。有声明时沿用 keyed 卡（`key`、`locale` 均为 `NS`）；否则通过 `slots.inject` 等待 `settings.section`，以 `dsh-unified-agent-memory-settings`、顺序 35 注册。沿用“记忆系统”便于老用户按原分类名查找。侧栏和浮层不变。
- 两种条目都通过 `inject()` 取可选的 `settingsScope`。缺少绑定服务或读取失败时，卡片显示原有不可用提示；没有第二套保存、校验或冲突处理逻辑。
- 齿轮优先用 `pluginNavigation.openItem(NS)` 定位已登记且有绑定服务的插件卡。不能直达时用 `settingsNavigation.open({ section })` 打开已登记的全局分类：独立卡为 `dsh-unified-agent-memory-settings`，旧插件卡所属分类为 `plugins`。不向宿主传未知分类，避免误开默认页。
- 只有导航成功才关闭面板。两条路径都不可用、返回 `false`、抛错或异步拒绝时，在面板顶栏提示失败，可重试或手动进入全局设置。真实宿主的落点与可写能力仍需分别复验。

### 11.8 第 6a/6 步：全仓静态核对

- **注册**：`test/client-settings.test.ts` 与产物契约 `test/web-ui-contract.test.mjs` 分别覆盖两种宿主，每次只注册一张卡；`test/client-panel.test.ts` 检查齿轮失败提示和重试成功后的关闭行为。第 11.1 节为迁移前记录，不恢复面板内表单。
- **标识**：`src/settings-fields.ts` 定义的 `NS` 与 `cordis.patch.yml` 的 entry id 同为 `dsh-unified-agent-memory`。宿主安装、卡片 `key` / `locale`、scope 绑定和面板跳转共用该值；浮层 id 的 `-sheet` 后缀不属于 namespace。
- **写入**：设置只经该 namespace 的 `scope.set`、`scope.unset` 或 `scope.mutate` 提交。浏览器无 PUT 回退；宿主只有一处设置路由，PUT 通过安全检查后返回 `405`（`Allow: GET, HEAD`）并结束。旧的 `parseSettingsBody`、`applySettingsPatch` 仅保留定义和测试，不接入路由。

### 11.9 真实 DSH 宿主验收清单（待验）

使用隔离 profile 和可丢弃的测试库。记录宿主版本、原始覆盖和有效值，保留脱敏截图及核对结果；结束后恢复原配置。以下各项均不能用模拟服务或同进程回读代替。

- [ ] **设置卡出现**：有 keyed 槽时仅在插件页显示一张卡，否则仅在全局设置 → 记忆系统显示一张卡。核对 11 项与第 11.2 节一致，齿轮打开对应位置并关闭浮层。
- [ ] **保存落盘**：将 `recallLimit` 改为不同的合法值并保存。检查该 profile 的磁盘配置，只有目标插件的预期字段改变；核对卡片和 `GET /settings` 的有效值、来源及覆盖标记。另用过期版本提交，确认提示冲突且不覆盖较新的值。
- [ ] **重载生效**：重载插件或重启 DSH，重新打开卡片并独立回读。开启召回，用足量匹配数据验证实际召回条数上限随设置改变，不能只看保存提示。
- [ ] **恢复默认**：选择“恢复自动值”，核对 `base` 预览，保存后确认磁盘中删除该覆盖而非写入空值或固定默认值。重载后值和来源应符合环境、profile 或默认回退规则。直接修改或恢复导致从非 `write` 进入 `write` 时，均须再次确认才可提交。
- [ ] **导航回退**：插件卡不能直达时打开相应全局分类；全局导航也失败时面板不关闭，顶栏有提示，齿轮可重试。让宿主拒绝一次保存，确认不会改发 PUT；直接对旧接口发起符合安全检查的 PUT 应返回 `405` 且配置不变。

## 12. redo2 主面板

**8b/8｜主面板本地实现已完成，待真实 DSH 宿主截图验收。** 第 12.1～12.3 节是 1a/8 改造前的测绘，保留旧组件名和当时的行号供追溯。新信息架构见第 12.4 节，功能对照见第 12.5 节，实机按第 12.6 节验收。

### 12.1 四个 tab 从哪里取数

`types.ts:263` 的 `PanelState` 由 `store.ts` 共享。`shell.activeTab` 初值为 `inbox`，`setOpen` 只改开关。`Panel.tsx:151` 的 `MemoryPanel` 通过 `useMemoryState` 启动共享 `GET /status` 轮询：立即读一次，每次结束后等 10 秒，最后一个轮询订阅者卸载时清理。加载中沿用上次数据，失败清空并提示。侧栏 `MemoryTrigger` 只订阅，不启动轮询。

面板正文在 `PanelSummary` + `Console` 和面板内设置表单之间切换。`Console.tsx:979` 在选择 `TAB_PANE` **之前**各调用一次 `useConflicts`、`useStats`，并接收面板传下来的 `status.data`。切 tab 只换当前子页，不重拉这两份数据；关闭再打开或从面板内设置返回会重新挂载 `Console`。摘要只读快照，不发请求。

`Console.tsx:72` 的 `ConflictsFeed` 提供 `items / busy / error / reload`，`StatsFeed` 提供 `data / status / reload`。不要混淆 `ConsoleStatus.stats`（`ConsoleStats`，来自 `/status` 的记忆、向量、待晋升三数）和独立的 `StatsFeed.data`（`StatsData`，来自 `/stats` 的序列与总量）。

| 当前 tab / 组件（`Console.tsx`） | store 数据与触发点（短路径同第 2 节） | 页面消费与局部状态 |
|---|---|---|
| 需要你裁决 `inbox` · `InboxTab`（`Console.tsx:310`） | `useConflicts` → `loadConflicts` → `GET /preview?view=conflicts&limit=20` → `conflicts.list`；`decideConflict` → `POST /decide` → `conflicts.decisions[key]`。 | 列表、角标和健康页共用返回的有效条目。确认选择、拒绝原因和回执在页内；仍挂载时成功或 `not-found` 重读队列，普通失败留卡。不是通用 `previews` 或待晋升列表。 |
| 搜索 `search` · `SearchTab`（`Console.tsx:501`） | `search.draftQuery`、`hybrid` 是输入；非空回车经 `useSearch` / `useSearchRun` 发 `GET /search?q=…`，开启时附 `hybrid=1`。`submittedQuery`、`results` 留在 store。 | `Hit` 按已提交词高亮文档名。展开才由 `loadDoc` 读 `GET /doc?name=…`，不是 `/note`。展开目标、按文档名缓存的正文和路径、正文忙碌与失败状态都在页内，卸载即失；查询和正文各自防旧响应覆盖。 |
| 健康 `health` · `HealthTab`（`Console.tsx:625`） | `status.data` + 同一 `conflicts.list` 生成基础行。进入该页挂载 `useDoctor` 即读 `GET /doctor` → `doctor`，也可手动重跑或由 `useRepair` 触发复查。 | `healthRows` → `healthSummary`、`splitHealth`。详细体检成功用 `healthFindings(issues, counts)`，加载中不列问题，不可用才用 `rowFindings`。`repairs` 按问题键留在 store，跟踪与复查由页内 hook 驱动；已发给 Agent 不等于已修复。 |
| 统计 `stats` · `StatsTab`（`Console.tsx:941`） | `useStats` → `loadStats` → `GET /stats` → `stats.data`。控制台挂载就读，失败可重试，不等点击统计。 | `statKpis` 和 `GrowthChart`、`TopBars`、`BreakdownDonut`、`CalendarHeatmap` 共用一份数据。后两张在“更多”中，展开不另取数。 |

### 12.2 摘要、角标、健康指标和统计的重复数字

`Panel.tsx:69` 的 `PanelSummary` 把 `status`、`conflicts.list`、`stats`、`doctor` 交给 `view.ts:98` 的 `panelSummary`。四个按钮依次为“需要裁决”→ 裁决、“记忆库”→ 健康、“系统健康”→ 健康、“累计访问”→ 统计。下表列出跨页出现的位置，不表示它们同时可见。

| 数字 | 显示位置 | 实际口径与边界 |
|---|---|---|
| 冲突条数 | 摘要“需要裁决”、裁决 tab 角标、非空队列卡头、健康“冲突” | 同一 `conflicts.list.data.length`。默认请求 20 条，过滤无有效键的行，不用响应 `count`，不能推断全库总量。角标仅正数显示；成功为空时摘要和健康写“无”，队列显示空态。未读或失败也无角标，但不是零，健康显示 `—`。体检问题文案另取 `doctor.data.counts.conflicts`。 |
| 记忆数 | 摘要“记忆库”主值、健康“记忆”、统计“记忆” | 摘要优先 `status.data.stats.memories`，没有可用的状态统计时回退 `stats.data.totals.memories`；健康只取前者，统计只取后者。两次读取的时间可能不同。 |
| 向量数 | 摘要“记忆库”副文案、健康“向量” | 同上，字段为 `vectors`。统计有 `totals.vectors` 可供摘要回退，但没有向量 KPI；体检的记忆数、向量数也不是健康格的数据源。 |
| 待晋升数 | 健康“待晋升”、统计“待晋升”、积压问题文案 | 分别取 `status.data.stats.pending`、`stats.data.totals.inbox`、体检 `inbox-stale` 对应的正数 `counts.inbox`。含义相关但快照独立，均不是人工裁决数，不相加。 |
| 累计访问 | 摘要“累计访问”、统计“被取用” | 都取 `stats.data.totals.accesses`，不是按日访问序列的长度。统计“类型”取 `types.length`，没有对应摘要。 |
| 健康问题数 | 摘要“系统健康”副文案、健康页“项需要处理”、详细问题卡 | **不是同一计数**。有状态快照时，摘要按索引异常或体检 `error` / `warn` 判“需处理”，副文案只数后两类问题；未取得成功体检且无上述异常时为“基础正常”。健康页标题数的是 `healthRows` 中的警告行，多条冲突只占一行。成功体检的卡片还包括 `info`；修复中、复查新增数另计。 |

摘要缺值按 `summaryValue` 区分“读取中”“不可用”和 `—`。库及访问摘要和统计 KPI 用 `compactCount`，健康格用原数，显示格式不同不代表数据不同。版本号也同时出现在面板头和健康“运行与配置”；侧栏的 `updateBadge` 表示更新阶段，不是队列角标。

### 12.3 可复用部分与需要重组的视图模型

`view.ts` 中，`PanelTabView` 和 `PanelSummaryItem` 把显示内容绑定到 tab；`HealthRow` 同时表示数字和运行配置，`splitHealth` 再按键分组；`StatKpi` 已是格式化后的显示值。需要重组的是这些展示模型与导航的关系，不是把底层的 `ReadState` 合成一个加载状态。

| 边界 | 可复用的现有实现 | 当前耦合点 |
|---|---|---|
| 壳层与导航 | `MemoryTrigger`、`MemoryOverlay`、`MemorySheet`、`MemoryPanel` 的焦点、关闭、更新确认和第 11 节设置回退；`updateNotice` / `updateBadge` / `updateLine`。 | `types.ts:198` 的 `PANEL_TABS`、`shell.activeTab` → `CONSOLE_TABS`、`TAB_LABEL`、`BADGE_TAB`、`panelTabs` → `TabBar`、`TAB_PANE`；`PanelSummary` / `openSummaryTab` 也依赖 `setActiveTab`，队列标题借用 `TAB_LABEL.inbox`。这些都不是业务数据。 |
| 搜索与裁决 | `Hit`、`highlightParts`、`conflictSides`、`factLine`、来源提示、建议、`ConflictConfirm` 和裁决结果文案；共用 `Empty`、`Skeleton`、`Failure`。 | 这些组件多为 `Console.tsx` 内部函数，不是独立导出。`SearchTab` 同时持有输入区、命中区和正文状态；`InboxTab` 同时持有队列壳、卡片与确认态。不能把切页卸载时清掉的状态误当成 store 缓存。 |
| 健康与统计 | `healthFindings` / `rowFindings`、`FindingCard`、`RepairStatus`、`CopyBrief`、四张图及 `compactCount`。 | `panelSummary`、`healthRows` / `splitHealth` / `healthSummary`、`statKpis` 各自选数、分组或判定健康。重组时须区分基础事实、体检结论、修复进度和统计快照，保留各自的未读、失败、空值和重试语义。 |
| 样式 | `styles.ts` 的 `PANEL_CSS` / `adoptStyles`，浮层、搜索、卡片、确认、问题、图表及异步状态样式。 | `.dsh-memory-summary` 是四列，`.dsh-memory-tabs` / `.dsh-memory-pill` 绑定旧导航；`.dsh-memory-kpis` 和 `.dsh-memory-metrics` 共用两列规则。`sheet` 与 `pane-scroll` 都有纵向滚动规则。 |

**现有测试锚点**（`test/`）：`client-console.test.ts:132`、`:416`、`:1532`、`:2125` 固定四页顺序、角标来源、导航接线和摘要；`:729`、`:902`、`:1020` 覆盖健康分组、KPI 和组件与样式双向检查。`client-panel.test.ts`、`client-polling.test.ts` 覆盖壳层、确认和轮询；`client-store.test.ts` 覆盖请求、竞态和空值；`client-findings.test.ts`、`client-repair-state.test.ts`、`client-figures.test.ts` 分别约束问题回退、复查和图表降级。结构断言描述的是旧界面，并非新版验收结果。

### 12.4 主面板新信息架构定稿（1b/8）

移除摘要条和四个 tab。打开面板默认看到工作台，直接处理问题或查看库；查找时只替换搜索框下方的主体，不再切页。

| 位置 | 工作台 | 查找模式 |
|---|---|---|
| 头部 | 只留标题、版本与更新、设置入口 | 不变 |
| 头部下方，常驻置顶 | 搜索框与仅本次查询生效的 `hybrid` 选项 | 同一搜索框，可改词或清空 |
| 主体 | 先「待处理」，后「库」，只有这两段 | 搜索结果与只读文档阅读占据整个主体，不在结果下方续排工作台 |

**进入与退出查找。** 聚焦空框不切换；输入非空白内容即进入查找模式，不必等回车或等到有结果。回车仍提交查询，未提交时提示如何搜索，不把旧命中当成新结果。保留命中高亮、按需展开正文和路径；无结果、查询失败、正文缺失或加载失败分别说明，正文失败不丢命中。按 `Esc` 或清空至空白即清除查询、收起阅读区并回到工作台，迟到的响应不得把用户带回查找模式。`Esc` 每次只处理一层：先取消当前行内确认，再退出查找，工作台下才关闭浮层。

#### 待处理：一条按严重度混排的队列

- 原裁决页的每条冲突是一张卡，与原健康页的 doctor findings 一起按「错误 `error` → 警告 `warn` → 提示 `info`」排列。人工裁决按警告级排，同级先冲突，各来源内保持原顺序。体检对同一批冲突的汇总不另造一批裁决卡；保留其诊断说明和可用动作，不复报数量。待晋升不是人工裁决。
- 默认只展开排序后的首条，其余折叠。折叠时仍显示来源、标题、严重度和处理状态文字，可逐条展开。冲突展开后对照当前记忆和新提交，查看文档位置、来源与建议，再裁决；体检项展开后看原因、命令提示，可复制任务包、交给 Agent、跟踪进度和复查。已发送不等于已修复。
- **空队列只留一句健康结论和「重新体检」**，例如「体检通过，当前没有待处理事项。」仅在冲突和体检均成功为空、基础状态也无异常时这样显示。读取中、不可用或未配置要写明原因，不报健康；保留已读到的卡片、局部重试和基础检查回退。队列非空时也可重新体检。

#### 库：从总量到明细

1. **KPI**：记忆、向量、待晋升、累计访问和类型数。前三项优先用状态快照，缺值分别回退到统计的 `totals.memories`、`totals.vectors`、`totals.inbox`；累计访问取 `totals.accesses`，类型数取 `types.length`。
2. **增长趋势 → 高频访问项**：默认可见；构成图与访问热力图放在「更多」中，默认折叠。统计区分加载中、无数据和读取失败；失败可就地重试，不遮挡待处理。
3. **运行与配置**：只读摘要，保留索引、生命周期执行状态和 Agent 前缀来源等运行事实。这里不重复版本、库数字或整张设置表单；编辑从头部「设置」进入，沿用第 11 节的插件卡跳转和全局分类回退。

#### 全面板规则

- **同一指标的数字只出现一次。** 版本归头部，库总量归 KPI，趋势和分项归对应图表。冲突逐卡列出，不再设摘要数或角标。「待处理」段标题只计当前可见卡片，不是全库冲突总数；积压等诊断只写问题和行动，不复述 KPI。不能把受限列表长度、体检计数和待晋升数相加，也不能用零代替未知。
- **状态必带文字。** 包括折叠卡、加载、空态、失败、处理进度和结果；颜色、图标和动画只能辅助。局部失败就地说明并提供可用的下一步。
- **现有行内确认（inline confirm）全部保留。** 首次点击只展开原位确认，取消不执行，明确确认后才提交，处理中防重复，失败保留重试。展开、查找、复制和重新体检不增加确认。

| 入口 | 确认与结果 |
|---|---|
| 头部 · 安装更新 | 就地展示当前版本、目标版本与重启影响；成功提示重启。侧栏仍只开关面板。 |
| 冲突卡 · 取代 / 保留旧 / 共存 | 三种裁决都须确认对象和选择，保留拒绝原因输入。成功或目标已不存在时刷新队列，普通失败留在原卡。 |
| 体检卡 · 让 Agent 处理 | 发送前展示问题、任务包和影响；发送后保留进度和复查入口，以复查结果判断是否修复。 |
| 设置卡 · 启用生命周期写入 | 从非 `write` 进入有效 `write`（含恢复自动值）仍须再次确认；编辑、恢复或版本变化使原确认失效。 |

### 12.5 主面板功能对照清单（6b/8）

默认工作台在同一滚动区依次显示「待处理」「库」。下表对照旧入口与当前实现，依据是源码和本地测试，不代表真实 DSH 宿主已验收。

| 原功能 → 当前入口 | 如何操作、看结果 | 失败、退出与回退 | 核对位置（`src/client/`） |
|---|---|---|---|
| 裁决 → 待处理 | 展开冲突卡，对照双方事实、来源和建议。取代、保留旧、共存均在原卡确认；保留拒绝原因输入。 | 取消不提交；成功或目标已不存在时重读，失败留卡。队列读取失败可原位重试，不影响库。 | `Console.tsx` 的 `PendingSection`、`ConflictDetails`、`ConflictConfirm` |
| 搜索 → 常驻框 | 空框聚焦不切换，输入非空白内容后查找独占主体。回车提交，保留 `hybrid`、命中高亮和按需展开的只读正文、路径。 | 区分零命中、查询失败和正文不可读。清空或 `Esc` 回到两段工作台；迟到响应不恢复旧结果。 | `search-mode.ts`、`Console.tsx` 的 `SearchBar`、`SearchResults`、`SearchHits` |
| 健康 → 空状态 + findings | 冲突与体检都成功且为空、基础检查正常且无处理中任务时才报健康。否则按严重度混排问题卡和冲突卡，冲突汇总不重复计数。可重新体检、复制任务包、确认交给 Agent、查看进度和复查。 | 加载、未配置或读取失败不报健康；详细体检不可用时保留基础检查和已读冲突。复制不发送，发送不算修复。 | `pending-queue.ts` 的 `pendingQueue`、`Console.tsx` 的 `FindingActions`、`RepairStatus` |
| 统计 → 库 | 记忆、向量、待晋升、累计访问、类型数 → 增长趋势 → 高频访问项；「更多」默认折叠构成和访问热力图。其后是只读「运行与配置」。 | 状态与统计独立降级，未知值显示 `—`。统计失败可在库内重试，不阻断裁决或隐藏已知运行事实。 | `library-model.ts` 的 `libraryModel`、`Console.tsx` 的 `LibrarySection`、`Figures.tsx` |
| 设置 → 插件卡或全局分类 | 点击头部「设置」，优先定位本插件卡；支持查看有效值、覆盖来源、修改和恢复。进入有效 `write` 前仍需确认。 | 不能直达时转到全局对应分类；仍失败则留在面板并提示，不回退到旧写接口。 | `Panel.tsx` 的 `showSettings`、`settings-host.ts`、`SettingsCard.tsx`；宿主待验项见第 11.9 节 |

回归入口（`test/`）：`client-pending-section.test.ts`、`client-search-panel.test.ts`、`client-pending-queue.test.ts`、`client-library-section.test.ts`、`client-panel.test.ts` 和 `client-settings-card.test.ts`。`client-console.test.ts` 防止旧导航、摘要和指标模型回流；`client-store.test.ts` 检查冲突、统计和体检读取的卸载保护。

### 12.6 真实 DSH 宿主截图验收清单（8b/8，待验）

**本地验证边界。** 7b/8 在隔离 Chromium 中检查了深浅主题、窄窗和四图尺寸，使用模拟数据。8a/8 的 `npm run check` 在第 3 阶段 `sync:check` 因工作区非干净退出 1；前两阶段通过，第 4～9 阶段单独补跑通过。四组测试共 2280 项，2278 通过、0 失败、2 条件跳过。以上既不是整链通过，也不是实机验收。

使用隔离 profile 和可丢弃的测试库。每项记录宿主与插件版本、提交、主题、窗口尺寸、操作、实测结果和脱敏截图编号；切换或重试要保留前后对照。真实裁决、安装更新、发送任务和启用写入须另获确认，未执行或无法复现的部分注明原因并保留待验，不以确认框截图代替执行结果。

- [ ] **工作台与更新**：从侧栏打开，头部只有标题、版本与更新、设置入口；搜索框常驻，下方同一滚动区先「待处理」后「库」，无页签、角标和顶部摘要条。截取有更新时的版本、重启影响和取消后的状态，确认取消不安装。
- [ ] **健康与混排**：分别截取健康空队列和冲突、体检问题并存的队列。仅在两路成功为空、基础正常且无处理中任务时显示健康结论和「重新体检」。混排按严重度排序，同级冲突优先，默认只展开首卡；折叠仍有状态文字，段标题只计卡片，冲突汇总不重复计数。
- [ ] **裁决与 Agent**：逐一核对取代、保留旧、共存的原卡确认对象、取消和防重复提交；获准执行后核对队列刷新或原卡报错。复制任务包不发送，交给 Agent 前可预览和取消，发送后对照进度与复查结果，不将已发送视为已修复。
- [ ] **查找与返回**：空框聚焦或纯空白仍是工作台；输入非空白即独占主体，回车才查询。截取未提交、`hybrid` 查询、高亮命中、只读正文与路径，区分零命中、查询失败和正文不可读。清空恢复两段，迟到结果不回填；`Esc` 每次只处理一层：取消确认、退出查找、关闭浮层。
- [ ] **库与图表**：对照测试库核实记忆、向量、待晋升、累计访问、类型数。截取增长趋势、高频访问项和「更多」默认折叠及展开后的构成、访问热力图。末尾「运行与配置」只读，不复报版本号或库总量；空数据不画虚假峰值。
- [ ] **局部失败与恢复**：核对加载、未配置和读取失败不误报健康，未知值为 `—` 而非零。冲突和统计分别原位重试，失败不遮住另一段；体检不可用保留基础检查，状态与统计任一路失败仍展示另一路的有效数据。
- [ ] **设置入口**：从头部定位本插件卡或对应全局分类并关闭浮层；导航均不可用时留在面板并提示。按第 11.9 节另存五项证据，不能只截插件列表或保存提示。
- [ ] **主题、窄窗与键盘**：深浅主题分别检查 380px 单列和更窄窗口，覆盖长版本、长标题、图例及确认框。滚动到底仍可操作，无横向截断；焦点可见，查找、开合和进度不只靠颜色区分，宿主快捷键不抢焦点。
