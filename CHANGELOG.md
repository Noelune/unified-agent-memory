# Changelog

All notable changes to this project are documented in this file.

## [0.16.2] — 2027-01-02 — 面板 R2、无人值守与跨运行时修复

### Added

- 记忆观测面板四页（总览、活动、库、异常与运行）：深浅色主题、活动分页与只读刷新、有效占比、召回/来源证据，以及空闲、未提供与未知原因的分层说明。
- 设置卡适配 DSH `0.4.1` 的 `configForms`：11 项配置、版本栅栏、来源徽章、草稿保留、冲突与失败提示；保留旧 `settingsScope` 回退。新增或完善 `GET /autonomy`、`GET /doctor`、`PUT /settings` 路由。
- 自动治理：`review-classification` 将未归类事实自动迁入对应 canonical 笔记（无法归类默认归入 `工具可用性检查.md`，保留时间戳、来源与块 ID）；冲突保留 24h/7d 复审，7 天后证据仍不足时可安全保留旧值或跳过陈旧项，未来生效项等待生效日。
- `status --snapshot` 只读状态快照：复用既有索引结果，新增 `indexedFiles`、`missingFiles`、`staleFiles` 与 `verifiedAt`；普通 `status` 仍强制校验正文，可发现增量刷新在 24 小时窗口内漏掉的 `mmap` 等长改写。

### Fixed

- 面板关闭后停止轮询；状态查询不再逐篇读盘；`PUT /settings` 改用宿主 `configEditor.edit(entry, change)` 基于最新配置合并写入，缺少编辑器或目标条目时返回 HTTP 409，不再回退直接改 fiber。
- 收敛“未知”展示：宿主不返回的 5 项召回指标改为“未提供（等宿主回执）”；空闲原因、覆盖证据、召回回执缺口与活动页重复说明逐项修复。
- 缺失的 retry/digest 队列文件按空队列处理（仍拒绝损坏队列与符号链接）；doctor 投影转发 `modelCalls`，面板显示真实巡检模型调用数。
- Windows `st_dev` 跨 CPython 运行时归一化，索引、manifest 与锁身份在 3.11/3.14 间稳定；`transcript_version` 支持 vault 根目录 junction。
- Hermes cutover 为外部 duty 保留 Windows 系统环境变量（包括 `ProgramData` 等），并对瞬时失败重试；修复 OpenClaw SSH duty 在精简环境下失败。
- 修复巡检重试、裁决事务、归档整理与面板设置/补跑竞态；重复行清理后自动归类未归类事实的顺序纳入回归测试。

### Changed

- Python core 版本 `0.4.1`；`setup/p5_cutover.py` 的 core/plugin 版本同步为 `0.4.1` / `0.16.2`。
- 兼容声明补充已实测的 DSH `0.4.1-alpha.1` 与 `0.4.1-alpha.2`；自动测试仍锁定 `0.4.0-alpha.1`，`engines.dsh` 保持 `0.3.x/0.4.x`。
- npm 包排除内部运维审计文档（`docs/panel-optimization-*.md`、`docs/panel-redesign.md`、`docs/unattended-autonomy-audit.md`）。

### Verification

- 发布前全量 `npm run check:ci` 通过：Vitest 54 个测试文件、1152 项；Python core 1258 项 OK（6 项按平台条件跳过）；setup tests 111 项；Node contract tests 43 项；`typecheck`、`build`、JS/Python drift 检查与 `audit:package`（308 entries，24 required verified）均通过。

## [0.16.1] — 2026-12-24 — 适配 DSH 0.4.0-alpha.1

### Changed

- 放宽 `engines.dsh` 与 DSH peer 依赖范围，新增对 `0.4.0-alpha.1` 的支持，同时保留 `0.3.0-rc.1` 兼容。
- 开发依赖升级到 DSH `0.4.0-alpha.1` 与 Cordis `~4.2.2-alpha.3`，按 0.4 升级指南核对关联服务键名、事件监听器选项与工具注册接口。

## [0.16.0] — 独立核心运行时与 Hermes 生命周期

- 新增独立 core CLI：显式配置、只读预览、重试队列，以及会话归档交接、块 ID 回填、队列摘要和漂移维护入口。
- Hermes 可将归档候选幂等交给 core；DSH 可使用 `catchupMode: check` 只检查欠跑任务，不执行写入。
- 提供清单校验、隔离预检与回滚工具。发布不会自动注册任务、接管调度或迁移现有部署。
- 加固 journal 恢复、原子写入、Windows 锁回收和测试隔离，保留子卷索引及 JSONL 漂移过滤改进。
- Python core 版本为 `0.4.0`，安装包包含分层子包。本版本仅在 GitHub 发布。

## [0.15.0] — 2026-12-19 — 治理一致性、Hook 安全与面板状态缓存

### Fixed

- 修复待晋升审核与归档之间的并发编辑窗口：未审核的新版本不会被误晋升或误归档，失败后可重新审核。
- 修复跨文档“用新”裁决的持久化恢复：ledger、正典、裁决队列、提交归档和审计记录在异常后可重试并保持幂等。
- 修复传播裁决重新启用已退休中间事实的问题；只沿仍然有效且唯一的后继链处理。
- 修复 Claude Hook 的类型识别、路径迁移、卸载归属和畸形配置保护；支持隔离初始化时不改默认配置/Hook。
- 修复自检待处理计数、全过期晋升状态报告和失败迁移连接资源释放。
- 为面板状态请求增加按 vault 缓存和同 key 并发合并，写操作成功后正确失效缓存；不缓存失败结果。

### Verification

- Python core 全量测试：654 项通过，1 项跳过。
- setup tests：57 项通过；Vitest：937 项通过；Node tests：25 项通过。
- `typecheck`、JS/Python drift、build、package audit 均通过。
- 关键并发、ledger 恢复、传播后继、Hook 迁移和隔离初始化场景均有回归测试。

> 该版本在本地工作树完成验证，尚未提交、推送或发布到 npm；实际发布仍需单独执行发布流程。

## [0.14.2] — 2026-12-15 — 修：webServer 异步启动时面板路由没注册

### Fixed — 面板「裁决队列读不到，记忆核心暂不可用」

实测：模型工具、自动召回、cron 都正常，但面板显示「裁决队列读不到，记忆核心暂不可用」，
直接请求 `/api/dsh-unified-agent-memory/preview?view=conflicts&limit=20` 返回 401
（落到了宿主 `/api` 前缀的鉴权，而不是插件路由）。

- **根因**：DSH 0.3.x 的 webServer 是异步 `listen` 后才变为 ACTIVE 的服务。插件 `apply()`
  只 `inject: ['tools']`，启动时同步调用 `ctx.get('webServer')` 经常拿到 `undefined`，
  命中 `no webServer … browser panel is not mounted` 的提前 `return`——六个工具和召回照常
  注册，但 11 条 `/api/dsh-unified-agent-memory/*` 路由整场都没挂上。
- **修法**：把路由注册收进 `mountRoutes(webServer, hostCtx)`；`ctx.get('webServer')`
  可用就立即挂，否则用 `ctx.inject(['webServer'], child => mountRoutes(child.webServer, child))`
  等服务就绪后再挂（无 HTTP 的 profile 子 fiber 保持 pending，工具不受影响）。
  路由 disposer 仍通过 `ctx.effect` 绑在各自 fiber 上，热重载不会重复注册。
- **回归测试**：`test/plugin.test.ts` 新增
  「mounts the HTTP routes when webServer becomes active after apply」，
  模拟 apply 时 `ctx.get` 返回 undefined、之后 webServer 才可用，断言 11 条路由挂上且释放对称。

## [0.14.1] — 2026-12-14 — 修：升级插件后整条插件不再激活

### Fixed — 热替换/升级时 HTTP 路由重复注册，插件静默不激活

实测路径：把已安装的旧版本换成新版本后，宿主报

```
dsh: warning: 1 entry did not activate
dsh-unified-agent-memory: Error: webserver: duplicate exact route "/api/dsh-unified-agent-memory/status"
```

插件于是完全不加载，六个工具全部消失；禁用再启用也没用，只有重启 DSH 才能恢复。

- **根因**：`webServer.register()` 返回一个 disposer，代码把它丢掉了，注释还写着
  「cordis 会在 fiber 释放时自动清理」。它不会——路由一直留在 webserver 的注册表里，
  直到那个 disposer 被调用。于是插件第二次加载时把同一个 exact 路径又注册一遍，
  宿主判定重复并让整个条目激活失败。
- **修法**：新增 `registerRoute()`，把每个 disposer 通过 `ctx.effect()` 绑到本插件
  的 fiber 上，卸载时对称地注销。`ctx.effect` 用类型守卫读取，测试里那种只提供
  `webServer` 的最小上下文仍然能注册路由。
- **回归测试**：`test/plugin.test.ts` 新增
  「hands every route disposer to the fiber, so a reload cannot duplicate them」，
  模拟 fiber 释放后断言 11 条路由全部注销。测试用的假上下文补上了 `ctx.effect`。

对用户的影响：在此之前，**任何**通过插件管理器升级本插件的操作都会让记忆工具消失，
直到重启应用。0.14.1 起升级即可直接生效。

## [0.14.0] — 2026-12-14 — DSH 0.3.x 适配

### Changed — 只支持 DSH `0.3.x`，对齐 0.3.0-rc.1 的宿主契约

本次把插件从「对齐到 0.2.1-rc.2/rc.3」推进到「对齐 0.3.0-rc.1」。逐条核对了
0.2.1-rc.2 → 0.3.0-rc.1 之间的 15 个升级指南版本段，命中本插件表面的是下面这些。

- **`engines.dsh` 把 0.3.0-rc.1 排除在外，插件会被整包跳过**：原范围
  `^0.1.0-rc.6 || >=0.2.0-rc.1 <0.3.0-0` 的上界 `0.3.0-0` 低于 `0.3.0-rc.1`，因此
  宿主拒绝安装/激活，六个工具全部消失。现改为 `>=0.3.0-rc.1 <0.4.0-0`。
  **上界刻意不写 `^0.3.0-rc.1`**：宿主用 `includePrerelease: true` 匹配，而
  `0.4.0-rc.1 < 0.4.0`，caret 会悄悄放进从未验证过的 0.4.0 预发布；`<0.4.0-0`
  才能排除整个 0.4.0 线。`0.2.x` 用户请留在 `0.13.0`。
- **11 条 HTTP 路由在 0.3.0 下会一律 503**：0.2.2-rc.2 给 WebServer 路由加了
  `auth`，且**默认 `required`**（要求活的 Peer 已认证）。插件这些路由从不依赖
  Peer——它们自带 `guard`/`guardWrite`（loopback 来源、loopback `Host`、
  方法白名单、写路由再叠 Origin/Sec-Fetch-Site），且文档化的本地 CLI 用法根本
  没有浏览器 Peer。现逐条显式声明 `auth: 'anonymous'`，恢复 0.3.0 之前的确切
  暴露面；`StatusRoute` 类型同步补上该字段。
- **`memory_setup` 的交互式审批静默失效**：0.3.0 的 `ApprovalRequest` 必填
  `agent`（服务内部立刻读 `req.agent.session`），且 `displayReason` 变成按 locale
  的映射对象。旧调用既没传 `agent`、又把字符串塞进 `displayReason`，于是服务内
  抛 TypeError、被本工具的 `catch` 吞掉，退化成「审批不可用」的 plan。现改为
  `execute(args, exec)` 取 `exec.agent`/`exec.signal`，`displayReason` 传
  `{ en: reason }`；拿不到 Agent 时不再调用（直接走 plan-only），而不是拿缺失的
  参数去撞服务。
- **参数校验失败被伪装成成功值**：`defineTool` 在 `execute` 内部校验参数，失败抛
  `ToolArgsError`（`INVALID_ARGS`）。`withArgumentGuard` 把包括它在内的所有抛出
  都转成 `{ok:false}` 成功值，于是 harness 既看不到 `isError` 也看不到
  `error.code`，重试分类与遥测永远收不到。现让 `INVALID_ARGS` 原样抛出，其余
  插件内部异常仍降级为可读结果。
- **开发依赖钉在 0.2.1，`tsc` 是对着旧 d.ts 通过的**：上面两条破坏因此不可能被
  类型检查发现。devDependencies 升到 `@deepseek-ai/dsh-tools` /
  `dsh-host-webserver` `0.3.0-rc.1`、`@deepseek-ai/cordis` `~4.2.0`，
  `react`/`@types/react`/`@types/react-dom` 升到 React 19 线（0.3.0 客户端运行时
  是 React 19.3，不再支持 18）；构建目标 `node22` → `node24`。
- **`dsh.client.inject` 写错了语义**：`build.mjs` 把客户端半的 Cordis
  `export const inject = ['slots']` 派生进了这个字段，而 DSH 定义它是「信息性的
  **包名**依赖，不是 Cordis 服务注入」。现改为直接取 `package.json` 的值，
  避免把服务名发布进包名字段；同时按模板补 `immediately: true`。
- **兼容表自相矛盾**：`dsh.compatibility.dshReleases` 只留 `0.3.0-rc.1`，不再
  把 `engines.dsh` 已经排除的旧版本标成 `compatible`。
- 文档同步：`README`/`README.zh` 的环境要求与兼容声明、`docs/DESKTOP.md` 的兼容门
  机制（`engines.dsh` 存在时**单独**决定，peer 范围被忽略）、
  `ARCHITECTURE`/`DEPLOY`/`AGENT-EXPERIENCE`/`DSH-MEMORY-ADAPTERS` 的版本线。

验证（本机，DSH `0.3.0-rc.1`）：`tsc --noEmit` 干净；`vitest` 927 项、
`node --test` 24 项、Python core 606 项、setup 35 项全通过；在独立测试 profile
里 `--dump-config` 能看到插件行，headless 启动完整走到模型调用（无
`entry did not activate` 告警）；激活探针确认 `apply()` 注册了 6 个工具、11 条
路由且全部带 `auth: anonymous`。

### Fixed — 一次真实 vault 上的全量实测：4 个工具调用直接不可用 + headless 全挂

以下每一条都是**实跑真实插件、真实 vault** 时复现的，不是推测。共同点是「静默失败」或「整条路径不可达」，因此测试全绿却没人发现。

- **argparse 吞掉一切以 `-` 开头的自由文本**（4 条工具调用因此完全不可用）：
  `memory_search({query:"--json"})` 返回 `{ok:false}` 且**无任何输出**（查询被当成 `--json` 开关，实际什么都没搜）；
  `memory_show({doc:"-x"})` 让 argparse 直接 `exit 2` + "the following arguments are required: doc"；
  `memory_submit({facts:"- 一条事实"})` —— 而这正是本项目**唯一文档化的提交格式**（每行 `- `）—— 同样被拒。
  修法：所有自由文本一律放在 `--` 之后、所有开关放在 `--` 之前（`buildSearchArgv`/`buildSubmitArgv`/`buildShowArgv`/`buildNoteArgv`/`buildSearchArgs`/`buildDocArgs`/`buildNoteArgs`）。新增 `test/argv-contract.test.ts` 把这条不变式钉死。
- **`--limit` 小数/NaN 直接让 core `exit 2`**：`clampLimit` 原样转发 `8.5`（`Math.trunc` 缺失），`NaN` 更会被 `Math.max` 原样返回。宿主无法把 `exit 2` 与「core 崩了」区分开，于是面板显示「核心不可用」。现在全部取整并夹取，非法值回落默认。
- **`webServer` 被声明成硬依赖 → headless profile 里插件完全不加载**：`dsh-headless` 的 bundle 明写「mounts no Host, HTTP server, Web runtime」，而 `inject: ['tools','webServer']` 会让 Cordis 在缺任一服务时**整个插件不激活**，于是 `dsh --profile headless "<task>"` 一个记忆工具都没有（README 却承诺支持）。改为 `ctx.get('webServer')` 运行时解析：无 HTTP 服务时照常注册六个工具、只不挂路由。`dsh.plugin.json` 已随之重新生成。
- **`/status` 每 10 秒拉起一个 Python 进程**：面板轮询间隔 10s，而每次轮询都 `python -m unified_memory.memory status --json`（起解释器、导入、开 SQLite），桌面端常开即永续空转。现加 30s TTL 缓存，且**只缓存成功读取**——降级值不缓存，core 恢复后下一个轮询就能看见。
- **catchup 的结果谁也看不见**：启动的 `unified_memory.catchup` 一直在跑，但结果只进了 `catchupSummary()` 这个**无人调用**的导出，用户无法区分「今天晋升过了」与「已经失败一周了」。现随 `/status` 发布 `catchup:{ran,detail,at,failed}`，健康面板新增「生命周期」行（旧宿主不发该字段则整行不出现）。同时把 JSON 报告压成 `promote ran · forget skipped · drift skipped` 一句，而不是把整份 JSON 当一行。
- **`memory_show` 的 miss 是空输出**：文本路径下 core 把拒绝原因写 stderr 并 `exit 1`，`runCore` 归一成 `{ok:false, output:''}` —— 模型只看到「失败」，看不到「为什么」。改走 `show --json`，miss 变成 `exit 0` + `reason`，并渲染成同样的 `<memory-data>` 信封（正文按 core 规则转义，`</memory-data>` 无法提前闭合）。
- **`drift:python`（`npm run check` 的最后一道门）在无 PyYAML 的机器上直接失败**，还让用户去 `pip install pyyaml` —— 而本项目的卖点是 stdlib-only core，且 `driftrc.yaml` 是**仓库自带**的文件。`infra/config_yaml.py` 增加 stdlib 子集解析器（块映射、映射序列、引号标量、注释），并**拒绝**子集之外的构造（锚点/别名/flow/block scalar/制表符缩进）而不是猜。修复过程中还抓到该解析器漏掉 `- key: value` 后续同级键的 bug（`env:` 被吞，导致 drift 的 config 检查变成空转）。新增 `core/tests/test_config_yaml_fallback.py`（含与 PyYAML 的逐字段等价性测试）。

一并清理的死代码：`toggleOpen`（无人引用）、`checkVaultHealth`/`upgradeSummary`/`upgradeNeedsAttention`（仅测试引用、生产无调用点）、`/status` 重复的 stats 读取路径。

验证：`npm run check` 除两道**发布状态**门禁外全绿 —— `sync:check` 报「工作树有未提交改动」与「npm 是 0.12.0 而本地已打 v0.13.0 标签」，两条都只在**提交并发布之后**才会消失，与代码正确性无关。测试基线：927 JS + 606 Python + 35 setup + 24 node。

### Fixed — canonical 笔记发现与行尾 stamp 解析（实测于真实 vault）

两处都是**静默失效**：不报错，只是少做事，因此长期没人发现。

- **`CANONICAL_DOCS` 被当作「生命周期要管哪些笔记」的集合**：它是 7 个稳定 id 的固定字典，用于 `memory show <id>` 正确，但作为「所有事实笔记」的枚举就漏了一半——后加的笔记、以及从大笔记按主题拆出的分卷，全部不可见。真实 vault 有 14 篇事实笔记（其中 4 篇是 `50-Agent-Context/工程执行规则/` 下的分卷），旧的固定清单只知道 7 篇。
  新增 `policy.iter_canonical_note_paths(vault)`：扫描 `50-Agent-Context`，跳过原料/归档/队列（`Agent提交区`/`已处理`/`会话归档`/`Hermes会话自动归档`/`记忆遗忘区`/`知识库周报`/`情境信息`），再以 `CANONICAL_DOCS` 兜底，保证裸 vault 也能工作。

- **锚定 `）$` 的 stamp 判断 0 命中**：`STAMP_RE` 用 `search`、不锚定行尾，一直是正确的；但调用方问「这行是否**以** stamp 结尾」时锚定 `）$`，而每条真实事实行在 stamp 之后还带 block id：
  `…（写入 2026-11-20｜来源：Agent提交区/x.md） ^c-bf2782717c574aaf`
  实测 `工程执行规则.md` 中 81 条带写入日期的事实**全部匹配失败**。连锁后果：Hermes 侧 `memory_forgetter` 只认到 8 行 canonical（实际 700+），衰减淘汰形同停摆。
  新增 `markdown.ANCHORED_STAMP_RE` = `STAMP_RE` + 可选 `^c-` block id。

- 两者均为纯新增，未改动任何既有常量或签名；`npm run check` 全绿（598 Python + 24 node 测试）。

### Fixed — 干净 Debian/Ubuntu 安装的两处真实问题（PR #6，已合并）

- **Claude 钩子在 Debian 上全挂**：settings-snippet.json 的钩子命令硬编码 `python`——干净 Debian 13 只有 `python3`，三条钩子全部无法运行（`test_claude_hook_wiring` 4 例 FileNotFoundError）。现 snippet 用 `python3`（Windows 注记保留 `python`），setup 安装器按 OS 自动选对；测试的解析器在 Windows 上还跳过 Microsoft Store 的 `python3` 别名（reparse 点在非交互 spawn 下退 9009——合并后在 Windows 实测抓到并修复）。
- **README quick start 撞 PEP 668**：`pip install -e ./core` 被 externally-managed 环境拒绝；quick start 先建 venv（Windows 路径注记），并把 `memory search` 挪到晋升之后（此前搜不到未晋升事实）。
- **注意**：0.12.0 的 npm 产物先于此合并发布，本批修复随 0.13.0 带入。

### Fixed — upgrade-cleanup 补注册 0.12.0 退役的八个 shim

0.12.0 的 BREAKING 退役删了八个 flat shim（schema/config/embed/drift/health/digest/index/common），但 RETIRED_PATHS 只注册了 0.10.0 的五个——覆盖式升级会把八个 stale 文件留在安装里。flat-core-shims 条目扩至 13 个路径（清理测试同步植 13 验 13）。生产证据：0.10.0 五个 shim 已在真实运行时被 reconcile 扫尾自动清除（dsh 重启触发）。

## [0.12.0] — 2026-11-08

### Added — 每日漂移复核上节奏（catchup drift job）

- `catchup` 在 promote/forget 之后每日执行一次 `verify-drift`（3B）：溯源事实对源会话复核，候选入裁决队列供人工裁决。**默认启用**（参与层哲学），成本有界：`DRIFT_DAILY_LIMIT = 10` 条/天（LLM 花销天花板），戳控于 `调度状态.json` 的 `last_drift`。
- 传输失败（LLM 不可达）**不消耗当日**：`_entail` 返回 (verdict, transport_failed)，报告增 `llmErrors`——「模型判不了」与「模型不可达」被调度器区分，后者下次 catchup 重试；无 key 时相似度预筛仍零成本运行。
- catchup --json 增 `drift` 键（checked / prefiltered / llmChecked / llmErrors / unsupported / enqueued）。`_run_drift_job` / `_enqueue_candidates` 抽取满足预算门。
- 新增 CatchupDriftTest（4 例：首验盖戳 / 同日跳过 / 传输失败重试 / 限额封顶），反证一次。

### Fixed — digest 提取在随附模型+提示词组合下完全失效（P1，真模型验证）

- **症状**：digest 对含明确持久事实的会话恒返回「- (无)」——实测「事实 + 5 组日常对话（195 字符）」即可淹没提取，9000 字真实形状会话提取为零条。每次 digest 消耗游标却零产出。此缺陷从未被测试抓到：单测 mock 掉了 LLM，端到端用的是手写产物。
- **根因**：SYSTEM_PROMPT 把「没有则输出 (无)」的出口放在指令中心且无示例，Qwen2.5-7B 被噪声锚定；换 14B/32B/Qwen3-8B 同提示词同输入即可全提取——是模型能力边界，不是管线缺陷。
- **修复**：①SYSTEM_PROMPT 重写（逐段检查、保留具体数值与路径、即使只有一条也要输出、few-shot 示例），短对话与噪声场景实测改善；②`DEFAULT_CHAT_MODEL` 升至 `Qwen/Qwen2.5-14B-Instruct`（同提示词同噪声下 7B 全漏、14B/32B/Qwen3-8B 全提取；8B 为推理模型，思考 token 2-5 倍消耗会打满 TPM——实测 429，故选非推理 14B，约为 7B 的 2 倍 token 成本）。
- **真模型端到端**：9047 字会话 → 2 块（9547/9047）→ 3 条事实入收件箱（含 3A 溯源头）→ review → 溯源晋升 → verify-drift 全链打通。digest 的核心价值（会话→事实）首次被证明可用。
- 成本提示：每次 digest 调用量 = 块数（6000 字/块），14B 单价约为 7B 两倍——如需回落 7B 需同步接受低提取率，或改用更大窗口/更强模型，属主人决策。

### Removed — 包根只留真实入口：八个兼容转发层退役（BREAKING）

`core/unified_memory/` 包根从 13 个 flat 模块减到 5 个**真实入口**（`memory` / `promoter` 门面、`forgetter` / `catchup` 生命周期 CLI）加文档化入口 `sessiondb` 与既存真实现。实际删除的是八个纯转发 shim，其自身 docstring 承诺的「保留一个 minor」（0.10.0）已到期，且冻结契约（`test_module_surface`）从未把它们列为 surface：

| 旧路径 | 真实模块 |
|---|---|
| `unified_memory.schema` | `unified_memory.infra.store.schema` |
| `unified_memory.config` | `unified_memory.infra.config` |
| `unified_memory.embed` | `unified_memory.infra.providers.embed` |
| `unified_memory.drift` | `unified_memory.app.maintain.drift` |
| `unified_memory.health` | `unified_memory.app.maintain.health` |
| `unified_memory.digest` | `unified_memory.app.ingest.digest` |
| `unified_memory.index` | `unified_memory.infra.store`（17/18 名字）、`domain.markdown`（cjk_tokens / parse_write_stamp / SUPERSEDED_HEADING_RE）、`domain.policy`（classify_type / salience_for / MEMORY_TYPES / SALIENCE / TYPE_RULES）、`infra.vault`（indexed_files） |
| `unified_memory.common` | 名字分散于 `domain.envelope` / `domain.markdown` / `domain.policy` / `infra.config` / `infra.lock` / `infra.schedule` / `infra.vault`——以 common.py 自己的导入清单为映射表 |

- `python -m unified_memory.sessiondb` **保留**（docs/SESSIONDB.md 文档化入口，shim 携带 main 分发）；`python -m unified_memory.memory|promoter|forgetter|catchup` 四个 CLI 入口不变。
- 60+ 文件仅改导入路径，无任何名字换主人；夹具的模块属性重绑（`common.CONFIG_PATH = …`）改写为真实模块属性赋值（裸名改写会静默破坏 scratch 重定向——隔离守卫在迁移中当场拦截了对真实配置的写入）。
- 净 **−430 行**纯间接层；`bench/` 三个脚本与已发布的 hook 运行时（`integrations/hooks/memory_hook.py`）一并切到真实模块。
- 附带减法：`review._best_overlap` 与 `drift_verify._best_anchor` 的重复相似度扫描合并为 `domain/conflict.py::best_similarity`（纯最大值扫描，阈值语义留在各调用方），3 例新测试已反证。

### Fixed — 退役模块的陈旧文档引用清零；两个扫查命令进入对外契约

- 10 处文档/注释仍指向 0.10.0 已删除的 flat 模块（README core 表的 `conflict.py`、JSON-CONTRACT 六处实现指针、ARCHITECTURE 的图与正文、src 两处注释），全部改指真实模块路径；正文里「旧公共导入仍保留」的 0.10.0 后失实句一并更正。
- `scan-conflicts` / `verify-drift` 补入对外契约（§5.5 / §5.6：报告字段、去重与幂等语义、LLM 成本说明、只入队不改 canonical 的保证），并加入 §0 命令表、ARCHITECTURE Interfaces CLI 行与 core/README usage。两个报告形状已与 CLI 实际输出逐字段比对（含缺失源归档进 skipped、候选字段集）。

## [0.11.0] — 2026-11-07

### Added — 已退役 shim 的清理注册（upgrade-cleanup）

- `RETIRED_PATHS` 注册 `flat-core-shims`：0.10.0 BREAKING 删除的五个 B5 re-export shim（`conflict` / `preview` / `stats` / `inbox` / `maintenance`，位于 `core/unified_memory/`）。覆盖式升级（备份 + tarball 覆盖）会把 stale shim 留在安装里；此前的清理机制只认 `home` 下的派生物，够不到包内文件——`CleanupDeps` 增加 `installPath`（调用方 `upgrade-boot` 传入 `INSTALL_ROOT`），退休声明按包内精确路径删除。注册即迁移：下一次运行时升级的 reconcile 扫尾会自动清掉这五个 stale 文件，clean npm 安装与缺失路径静默跳过。此前 RETIRED_PATHS 为空表，本次是该机制的首次真实使用。
- 新增 3 例测试（五 shim 作为数据被清、无 installPath 时惰性、干净安装静默满足）；已做「paths 返回空即变红」反证。

### Added — 长会话分块提取（P0-3 工作包 3C）

- digest 的提取从「取末尾 6000 字符」改为滑动窗口分块：6000 字符/块、块间 500 字符重叠（`_chunk_transcript`），逐块送同一 LLM、跨块按空白归一化精确文本去重（`_extract_facts_chunked`）。`_transcript_of` 不再截断，返回完整脱敏会话；queue / state 两种来源走同一分块管线。长会话头部不再静默丢失——原「丢头无记录」正是语义漂移的燃料。
- 任一块失败即整个单元跳过（不写部分结果、不推进游标/队列 done），与单次路径相同的「无静默丢失」保证；skip 消息带「已送审字符/总字符」（信息性措辞，契约是状态本身）。
- 报告新增 `charsSent` / `charsTotal`（sent 大于 total 的部分 = 窗口间重叠重发，3 块 13000 字会话实测 14000/13000），dry-run 预览行同步显示。
- 新增 `core/tests/test_digest_chunks.py`（5 例：窗口几何与重叠、短文本单块、头部事实恢复 + 字符精确账、跨块回声去重、失败块整单元跳过）；已做「退回尾部截断即 3 红」反证。digest-queue 既有测试的 skip 消息期望同步更新。

## [0.10.0] — 2026-11-07

### Added — 摘要事实可溯源（P0-3 工作包 3A）

- digest 产物头部写入机器可读的来源注释：`<!-- digest-source: <origin> -->`——archive 源为 vault 内归档相对路径，queue 源为会话转录路径，state 源为 `state.db <日>`；晋升后任一事实可回溯到源会话。注释行永远不会被当成事实行（`fact_lines` 显式跳过 HTML 注释——此前会把这行头当事实晋升，已一并修掉）。
- review 逐文件读入来源并入待晋升条目（`溯源` 键），待晋升清单以 `｜溯源:<…>` 字段往返（`write_pending_list` / `parse_pending_list` 位置标记解析）。
- 晋升把来源写成事实行尾的独立括号组 `（溯源：…）`（新 `write_provenance()`）——刻意放在晋升戳**外**：STAMP_RE 的非贪婪 source 组会吞掉戳内新增字段。`strip_suffix` 同时移除该组，去重与索引看到的仍是裸事实（带溯源的事实重新提交仍判 duplicate）。digest 单元改为 `(label, date, transcript, origin)` 四元组。
- 新增 `core/tests/test_provenance.py`（4 例：戳/溯源解析与剥离往返、产物头写入/不写入、digest→review→清单→apply 全链 + 晋升后再提交判 duplicate）；已做「删掉晋升溯源写入即变红」反证。临时 vault CLI 端到端：头部 → 清单 `｜溯源:` → canonical 行尾 `（溯源：会话归档/2026-11-06.md）`。

### Added — 取代后的旧值携带者扫查入队（P1-3）

- 新 `app/maintain/conflict_scan.py::scan_propagation`：以被取代的旧值为种子，用晋升同款规则（`classify_against`）在全库 active 事实中找「同义复述」嫌疑；排除刚写入的后继行；`old_doc` 作为 `跨文档` 字段；命中按 `used` 事件次数降序（复用 `forget_stats`），被引用最多的排最前。只读 canonical，零写入。
- 取代的两个收尾点自动扫查入队：`promote()` 账本收尾（`_ledger_supersedence` / `_enqueue_propagation` 抽取；取代配对扩为 (旧, 新id, 新文) 以便排除自身后继）与 `decide._apply_replace` 的 `用新` 收尾（`_ledger_after_replace` / `_enqueue_carriers` 抽取）。队列条目带 `来源: supersede-scan` 与 `疑似旧值复述: <新 claim id>` 标记；`append_conflict` 增加 `extra`（JSON 逐字合并，未知键对两侧读取器与渲染器均惰性）与 `locked` 参数（vault `file_lock` 不可重入，持锁调用方用 `locked=True`——与 `record_advice`/`remove_conflict` 同款）。
- **只入队不改 canonical**：误报代价是一次人眼，不是一次错误改写。函数预算门抓到三处超 60 行（`_apply_replace` 71 / `promote` 63 / `append_conflict` 66），已抽子函数收口。
- 新增 `core/tests/test_conflict_scan.py::PropagationTest`（4 例：纯扫查选择与排除、promote 链入队+改写体不被改写、used 排序、decide 用新入队）；已做「禁用两处扫查钩即变红」反证。临时 vault CLI 端到端：改用提交 → 旧值入已取代区 → 改写体仍在 active 且入队一条 supersede-scan。

### Added — 冲突队列时间戳与老化可见（N1）

- `append_conflict` 写入 `at`（`YYYY-MM-DD HH:MM`）；`read_conflicts` 对旧格式条目回退到队列文件 mtime，只用于排序与展示、不回写。`_signature` 仍只取三键，去重行为不变。
- `doctor` 的 `conflicts` 段新增 `oldestDays` / `staleCount`，并新增 warn 级 `conflicts-stale`；阈值复用已有的 `STALE_INBOX_DAYS = 7`，不新造数字。
- `promoter --adjudicate` 按 `at` 升序展示，最老在前。
- 新增 `core/tests/test_conflict_queue_age.py`（5 例），含旧格式兼容、幂等、老化报告与排序；已做「删掉实现即变红」反证。

### Added — 已入库事实的跨文档矛盾只读复扫（N2）

- 新模块 `app/maintain/conflict_scan.py`：按 `subject_of` 分组，组内两两复用 `classify_against` 的同一套规则；无主题行走 `lexical_search` top-20 召回。只读 canonical 笔记，只写裁决队列。
- 新子命令 `python -m unified_memory.memory scan-conflicts`，默认 `--dry-run` 只出报告，`--apply` 才入队；命中带 `来源: conflict-scan` / `目标` / `跨文档`，复用 `_signature` 保证重复扫描幂等。
- 报告含 `groups` / `headless` / `candidatePairs` / `hits` / `newConflicts` / `elapsedMs` / `warnings`；单主题组最多扫 200 对，超限只 warn 不阻塞。
- 新增 `core/tests/test_conflict_scan.py`（4 例）：10 对夹具矛盾全命中、10 对 look-alike 零误报、canonical sha256 前后不变、连续 apply 幂等、无主题行不炸；已做「禁用判定即变红」反证与临时 vault 的 CLI dry-run / apply 端到端验证。

### Changed — 五个 B5 兼容垫片退役（BREAKING）

`core/unified_memory/` 下的 `conflict.py`、`preview.py`、`stats.py`、`inbox.py`、`maintenance.py` 是 B5.2–B5.4 拆分时约定「保留一个 minor」的 re-export 垫片，现已到期删除。`core/tests/` 的导入全部切到实现模块，`test_module_surface.py` 的冻结契约收口到仍在的 `memory` / `promoter` 两个垫片。运行时代码、CLI 入口与架构白名单本就不引用这些路径。

**迁移映射**（外部脚本若仍使用旧路径，按表切换即可，函数与常量名不变）：

| 旧路径 | 新路径 |
|---|---|
| `unified_memory.conflict`（纯规则：`classify_against` / `similarity` / `entry_key` …） | `unified_memory.domain.conflict` |
| `unified_memory.conflict`（队列 I/O：`append_conflict` / `read_conflicts` …） | `unified_memory.app.govern.queue` |
| `unified_memory.preview` | `unified_memory.app.query.preview` |
| `unified_memory.stats` | `unified_memory.app.query.stats` |
| `unified_memory.inbox` | `unified_memory.app.ingest.inbox` |
| `unified_memory.maintenance` | `unified_memory.app.maintain.repair` |

已排查本机项目外的引用：仅存在于 0.8.8 备份目录、临时解包副本、历史计划文档与一次性探针脚本中，均为历史快照，不是正在运行的脚本；备份目录保持原样以免破坏快照完整性。

**发布约定**：删除公共导入路径属 breaking change，按 semver 下一个版本为 `0.10.0`。本轮不单独发版——`0.9.3` 刚发布、运行时尚未对齐，且下一批「矛盾复扫 + 队列治理」（N1/N2）会新增 `scan-conflicts` 子命令，与该 breaking 一起发布才值得一个版本。当前 npm 与本机运行时对齐 `0.9.3`。

## [0.9.3] — 2026-11-06

### Fixed — 侧边栏「可更新」按钮的假成功（更新后重启，版本没变）

**症状**：面板显示有新版本 → 点「可更新」→ 徽标变成「重启生效」→ 重启 DSH → 徽标仍然显示「可更新」，`package.json` 里的依赖版本没动。

**根因**：宿主的 `pluginManager.installBundle` **不会因失败而 reject**——它把每个失败折进 resolve 的值里：

```js
{ changed: false, application: 'failed', error: { code, diagnostic? }, stage: 'install' }
```

`application ∈ 'cancelled' | 'failed' | 'applied' | 'restart-required' | 'overridden'`。`applyUpdate` 原来只 `try/catch` 包住这次调用，把「没抛异常」当成「装好了」，于是 pnpm 一次都没跑也照样回答 `status: 'installed', restartRequired: true`（实测 0.1 s 返回）——客户端忠实地画成「重启生效」，重启后什么都没变。

**修复**：

- `applyUpdate` 现在读取 install 结果的 `application`：`failed` 取 `error.diagnostic`（pnpm 原话），没有 diagnostic 就用 `error.code`（`incompatible-version`、`not-bundle` 这类预期拒绝只带 code）；`cancelled` 单独成一句「安装被取消，已恢复改动前的文件」。两者都回答 `status: 'failed'`、`restartRequired: false`。
- 宿主把 `already-installed` 拒绝**以返回值形式**给出（不只是抛异常），remove-then-install 回退现在两种形态都识别，否则桌面端（带 HMR）的常规更新路径会被误报成失败。
- 新增**后置条件校验**：host 说成功之后，用新导出的 `updater.readInstalledVersion()` 重新读 profile 里的 `package.json`。读到的版本 != 目标版本时回答 `failed` 并给出可复制的补救命令（`dsh plugin add dsh-unified-agent-memory@x.y.z --save-exact`），不再画「重启生效」。读不到（文件缺失/解析失败）视为「无法确认」，不据此伪造失败。
- 成功时优先报告 host 声明的 `result.version`（manifest 实际版本），而不是 spec 里请求的版本——pnpm 的 `minimumReleaseAge` 可能把固定 spec 解析到更旧的发布。

**测试**：`test/route-update.test.ts` 从 7 例增到 14 例，覆盖 resolved-failure 的三种 code、cancelled、already-installed 的返回值形态、后置校验的正/负/无法读取三态；`test/updater.test.ts` 补 `readInstalledVersion` 的读盘/缺失/无 version 三例。JS 898 例全绿，`tsc --noEmit` 通过。

### Fixed — `npm run test:node` 会改写开发者本人的 `~/.dsh/AGENTS.md`

**症状**：跑完 `npm run check`，`~/.dsh/AGENTS.md` 和 `~/.codex/AGENTS.md` 的托管段里，vault 路径变成了 `C:/fixture-vault`——一个只存在于测试夹具里的路径。用户的 Agent 从此被指向不存在的记忆库。

**根因**：`startUpgradeReconcile()` 的测试守卫只认两个信号：

```ts
Boolean(process.env.VITEST) || process.env.NODE_ENV === 'test'
```

而 `node --test`（跑 `test/*.test.mjs` 的那套，24 例）**只导出 `NODE_TEST_CONTEXT`**，既不设 `VITEST` 也不设 `NODE_ENV`。于是那套测试里 `plugin.apply(ctx, { vaultPath: 'C:/fixture-vault' })` 触发的 reconcile 一路跑到真实 home，`deploy.py apply` 把托管段按夹具路径重写了。写之前有备份（`AGENTS.md.bak-*`），但没人会去看。

**修复**：`isTestProcess()` 加第三个信号 `process.env.NODE_TEST_CONTEXT !== undefined`，注释里写明这条为什么不是理论风险。

**测试**：`test/upgrade-boot.test.ts` 新增一例，断言「不传 home 时不得对真实 home 动手」。这条例外重要的一点是它自己不会造成它要防的破坏：断言前先把 `USERPROFILE`/`HOME` 指到临时目录，这样守卫一旦回归，破坏落在 `afterEach` 会删掉的目录里，而不是用户家里。实测把修复撤掉时该例会红（`expected { …(3) } to be null`），装回即绿。

### Added

- **OPT-07 提交幂等键**：同一事实文本重复提交时，`memory submit` 直接回答已有文件（`duplicate submission: <文件名> (already in <目录>)`）并记一条 `submit-duplicate` 审计，不再生成第二个 `*.md`；扫描限收件箱+已处理两层、跳过 `README.md`/`前缀登记.md`、上限 500 文件，超限降级为「未命中」由 promoter 复查兜底。语义变化：不同 Agent 提交同一文本收敛到同一个文件，审计里不再有第二条 `submit` 行（改为一条 `submit` + 一条 `submit-duplicate`）。audit 是 hash 链：若回滚本项，已写入的 `submit-duplicate` 行必须保留，否则 `--verify` 断链。
- **OPT-08 升级不再覆盖用户改过的托管段**：`deploy.py apply` 在 `~/.unified-memory/managed-section.json` 按 `<agent>:<路径>` 记录上次写入的 sha256；升级时若段内内容既不等于记录值也不等于本次新默认，判定为用户手改——跳过写入（文件字节不变），结果带 `reason: user-modified-managed-block`，升级报告点名而不再谎称「已是最新」；记录缺失/损坏按全新安装处理（不会永久冻结升级）。`preview`/`rollback`/`selfcheck` 行为不变。

### Fixed

- **OPT-01（P0）** Vault 里有 1 条待裁决冲突时 `memory doctor` 抛 `TypeError: object of type 'int' has no len()`——CLI 与面板体检页同时拿不到报告，最需要被看见的冲突反而不可见。改为直接格式化计数，附「有冲突」回归用例。
- **OPT-02（P0）** catchup 补跑向 `unified_memory.catchup` 传了未声明的 `--run`（argparse 只认 `--vault`/`--check`/`--json`），argparse 以退出码 2 拒绝而插件只记一行 `catch-up failed`——启动+每小时的补跑从未真正执行，错过的 03:00 晋升与周一 04:00 遗忘不会补。删除该 flag；修复后补跑首次会在真实 Vault 上真正执行晋升与遗忘，首轮结果可由报告的 `jobs` 字段核对。
- **基线修复（非任务书 9 项）**：本分支此前为 core 新增的 `unindexed-notes` 体检项未同步客户端文案，`client-findings.test.ts` 两个用例在基线 commit 上即红；`src/client/view.ts` 补齐该 code 的文案与 hand-off 条目。

### Changed — 文档口径修正（非 API 变更）

- **OPT-03** 检索口径统一为三路（lexical/FTS5 含中英文 bigram、语义向量、内存概念图；RRF k=60，权重 1.0/1.0/0.9；预算为 `estimate_tokens` 启发式估算）；`docs/JSON-CONTRACT.md` 的 `streams` 示例与键说明改为代码实际返回的 `lexical`/`vector`/`graph`——外部消费者此前按文档解析 `bm25`/`trigram` 会读到不存在的键。**文档修正，非 API 变更。**
- **OPT-04** 摄取/晋升口径对齐实现：凭据形状的行整行拒绝落盘（非「摄取前掩码」），脱敏只在 digest 输入与检索输出侧；duplicate 是精确文本判定（review 与 apply 一致），char-bigram ≥0.5 只用于 conflict/supersede 判定；`domain/conflict.py` 注释同步。
- **OPT-05** doctor 检查项与工具数对齐：去掉已退役的 `graph bloat`，按 `_issues()` 实际注册项列清单（`unindexed-notes` 标注为本分支特有）；工具数统一为 6 并列全名（`package.json`/`dsh.plugin.json` 的 description 同步——**文档修正，非 API 变更**）。
- **OPT-06** 写者契约表改真：canonical 写入统一经 `infra.vault.apply` 的四条路径（promoter/forgetter/repair/backfill），已知例外为 `decide` 的裁决替换与 `init_vault` 的模板创建（直接 `atomic_write`）；新增收件箱/审计/调度状态三类状态的唯一写者表；`decide.py` 行为未动（范围外）。
- **OPT-09** `docs/ARCHITECTURE.md` 新增 `## Attention budget` 一节：四条注意力预算原则，每条锚定现有实现路径，纯文档。

## [0.9.2] — 2026-10-31

### Fixed — npm 包内容（0.9.1 的 npm 产物不可用，请直接装 0.9.2）

- **0.9.1 的 npm tarball 缺失整个分层核心**（app/domain/infra/surface 与钩子集成文件不在包里——发布时工作树停在打包修复之前的旧 files 白名单上），装出来的包一跑就 `ImportError`。**0.9.2 从修正后的白名单发布**，发布前对注册表产物做了内容验证与导入冒烟。
- `files` 白名单改为整棵 `core/unified_memory`（否定模式排除 `__pycache__`/`*.pyc`——`.npmignore` 对 `files` 白名单目录不生效，实测验证），并补上 `integrations/hooks` 与 `integrations/claude/hooks`。
- 0.9.1 的 **git 仓库内容本身没有问题**（代码/测试/文档完整）；只有 npm 产物坏。已装 0.9.1 的用户请升级到 0.9.2。

## [0.9.1] — 2026-10-31

### Changed — 参与度层默认启用（不再是自愿开启）

- **block ID 补写自动执行**：每个 vault 一次性的 `backfill-ids` 不再需要手动跑——`memory sync`、`catchup`（dsh 每小时补跑路径）与 `setup init` 在标记缺失时自动执行（marker 防重、幂等、只追加 ID 后缀、走唯一执行器，绝不进入检索读路径）。新晋升的事实本就带 ID；存量事实在升级后的第一次维护路径上自动补齐。
- **Claude Code 钩子默认安装**：`setup init` 与新的 `setup hooks` 把三条钩子幂等追加进 `~/.claude/settings.json`（首次写入自动备份；用户已有钩子原样保留；无法解析的 settings 绝不触碰；`--no-hooks` / `hooks --remove` 随时退出）。手动粘片段仍是等价方式。
- **钩子队列默认排水**：`catchup` 每次运行顺带 `digest --queue`（session transcript → 事实抽取 → 提交区），失败只计报告、绝不拖垮补跑。
- **要退出**：`setup hooks --remove` + `memory sync` 的补写只发生一次（已打标记的 vault 不会再动）。

### Verified

- Python **534** / JS 886 / setup 32 / typecheck / bench 一致 / 快照 46 逐字节 / e2e 46；新增 8 例默认启用行为测试（marker 防重、sync/catchup 触发、幂等安装、用户钩子保全、非法 settings 不触碰）。

## [0.9.0] — 2026-10-31

### Compatibility — dsh `0.2.1-rc.3` 声明兼容（零差异重发布，无需适配）

dsh 在 npm `next` 通道发布了 `0.2.1-rc.3`。对插件运行时触达的全部宿主包（`dsh` 主包、`dsh-tools`、`dsh-host-webserver`、`dsh-plugin-manager`、`dsh-user-approval`）做了 tarball 级 diff：除主包 `package.json` 里 monorepo 内部依赖的版本号批量对齐外，**所有 `lib/` 字节级相同**——这是一次 lockstep 重发布，没有 API 或行为变化。

- `dshReleases` 声明表加 `"0.2.1-rc.3": "compatible"`（build 重新生成 manifest）。
- peer 范围 `>=0.2.0-rc.1 <0.3.0-0` 本就覆盖 rc.3，宿主兼容门无需修改。
- devDependencies 维持锁在 rc.2：tarball 字节相同意味着类型基线不可能漂移，而升级它们需要把 `dsh-tools` 的十条精确版本 peer 链整个钉进 devDependencies——字节相同的前提下只有成本没有收益。
- 验证记录见 [docs/VALIDATION-REPORT.md](docs/VALIDATION-REPORT.md) 的 2026-10-24 节；各文档的版本行同步更新。

### Added — 更新行为的通用清理方案：退役清单 + 垃圾规则（数据驱动）

**判定机制补全。** 此前更新判定（`upgrade.json` 记录的 version/corePath 对比当前构建）和幂等 reconcile 已经存在，但 reconcile 只做"补缺、重写"，**从不删除**——正确地不碰用户文件，错误地也不碰旧版本遗留：`deploy.py` 每次实际变更写一个 `.bak-<时间戳>` 且从不回收（每个涉及托管段改动的版本累积一个/文件）；两处原子写的 temp（`.tmp-deploy` / `.tmp-upgrade`）崩溃残留永久留存；0.8 前的固定名 `index.db` 无人认领。今后任何"某版本改名/删除了文件"的场景都需要临时写迁移代码。

**现在删除也声明为数据。** 新增 `src/upgrade-cleanup.ts`：`RETIRED_PATHS`（退役工件——旧版本写过、本版本不再拥有的确切路径）与 `GARBAGE_RULES`（本项目生成的文件名形态 + 保留策略）。未来的版本要废弃或改名一个工件，**加一行数据即完成迁移**，不写新的更新方案；reconcile 每次启动幂等地应用。规则集：托管段备份每文件保留最近 3 份（mtime 平手时按文件名时间戳决胜，确定性不抖动）；超 24h 的 `.tmp-deploy` / `.tmp-upgrade` 清除；legacy `index.db` 仅当哈希分库后继（`index-<16hex>.db`）已在盘且自身超 30 天时回收；vault 内只扫 `50-Agent-Context/` 下的**点文件 temp**（`.<名>.<8hex>.tmp`），用户笔记与冲突副本永不可能匹配。两条安全底线：只删本项目自己生成的形态；canonical 内容永不进删除范围。

**接入点**：`reconcile()` 在 plan 为 clean 时也跑清理（备份和崩溃残留在一个版本的生命周期内就会积累，不必等下一次版本升级），但清理结果**永不阻断版本记录**——OneDrive 锁住的备份只进 `failed` 清单，不会让下次启动重跑整套 reconcile。

### Added — 每周遗忘开箱即用，错过定时由 dsh 上线补跑

**`setup.py cron` 现在注册两个任务，不是一个。** 每日晋升（03:00 `promoter --auto`）之外，每周遗忘（周一 04:00 `forgetter --apply`）也一次注册到位；Linux/macOS 上 forgetter 不再只是打印一行建议让你自己抄，而是和 promoter 走同一套 `~/.crontab` + `crontab` 安装流程（幂等，重复执行不会堆条目）。

**错过补跑（missed-run recovery）落成了代码。** 此前它是文档里的一条行为要求（"错过定时则下次启动补跑"），各部署自己实现；现在核心自带 `python -m unified_memory.catchup`：每次成功的生命周期运行——无论从 OS cron、dsh 插件还是手动 `--apply` 触发——都会在 `50-Agent-Context/调度状态.json` 盖章，补跑命令对比日程锚点（当天 03:00 / 本周一 04:00）重放恰好过期的那个任务。状态文件放在 vault 里跟着同步走：一台机器的 cron 已经跑过，另一台机器的补跑看到同一天的章就不会重复执行。`--check` 只读报告，默认执行；`--json` 供调度方消费。

**dsh 插件在启动时和每小时调用一次补跑。** 本项目的主要用户跑 dsh、不一定有 Hermes，所以生命周期所有权的默认值从"任一带调度的 Agent"收紧为 dsh：插件新增 `catchup-boot`（仿照 `upgrade-boot` 的 fire-and-forget 模式），`runCore` 增加 `module` 选项以指向 `unified_memory.catchup` 入口。桌面应用一开几天、跨过 03:00 的场景由每小时复查覆盖；vault 未配置时跳过，测试进程里跳过。

**注册出的调度脚本自带 `PYTHONPATH`。** 从源码仓库注册时，生成的 `.bat`/crontab 行把 core 目录写进 `PYTHONPATH`：此前用一个从未 `pip install -e ./core` 的解释器注册，任务会在 03:00 静默死于 `ModuleNotFoundError`（端到端实测复现）。site-packages 安装布局不受影响。

文档同步改写为 dsh 主导的叙事：`README` 决策表第 1 条默认主控 Agent 由"优先 Hermes"改为"默认 dsh（内置补跑）"；`DEPLOY.md` 部署第 5 步与 Full mode、`AGENT-DEPLOY.md` 规则 9 与 Step 0/2、`AGENT-DEPLOY-PROMPT.md` 调度步骤、`setup/README.md`、`integrations/hermes/README.md` 全部对齐。

### Verified

- 核心 389 + setup 32 个既有测试全绿；新增 `core/tests/test_catchup.py`（15 例：锚点计算、due 判定、补跑执行/跳过/失败隔离、盖章、POSIX crontab 安装幂等）与 `test/catchup-boot.test.ts`（4 例：立即触发、无 vault 跳过、单次守卫、失败留痕）。
- Windows 端到端：临时 vault 上 `setup.py init → cron` 真实注册两个 schtasks 任务，提交区写入一条事实后 `catchup --check`（both due）→ `--run`（晋升 1 条、盖章）→ 复查（both not due）；`forget_weekly.bat` 在未安装 core 的解释器下经自带 `PYTHONPATH` 执行成功（exit 0）。测试任务与临时目录已清理。

### Added — 批次 A：止血（12 项修复 + 1 个现场迁移 bug）

- **迁移不再失忆**：`_migrate_schema` 从"版本不符即全表 DELETE"改为增量注册表 + 单事务 + 失败回滚 + `.v<n>.bak` 备份；现场迁移验证还抓到并修掉一个会让所有真实 0.8.8 库升级崩溃的顺序 bug。
- **事实身份**：`id = sha256(doc␟line)`（occurrence 身份）——跨文档同句不再静默合并、删一篇不丢另一篇；v5 迁移折叠遗留重复并重映射引用。
- **围栏统一**：`encode_untrusted` 一处实现，200 条模糊测试钉住"vault 文本永远关不上数据围栏"。
- **中文检索**：三套词法表收敛为一张 `fts_lex`（ASCII 词 + CJK bigram）双语 FTS——旧表 unicode61 对中文恒 0 命中却拿最高权重。
- **审计链**：submit/promote/decide/forget/repair/digest 全接入哈希链，`memory audit [--verify]`。
- **遗忘去毒**：retrieved/used 拆分（v10）——"检索即强化"的正反馈环删除，遗忘只奖励被引用；围栏事实带 `[短id]`，模型回显即记 used。
- **热路径**：查询向量预算 0.8s→0.12s；缓存键改"概念袋"；图流门控（无直击返回空）；预算按价值密度装填。
- 完整清单见 [BATCH-A-REPORT.md](BATCH-A-REPORT.md)。

### Added — 批次 B/C/D/E：地基、置信度、Claim Ledger、参与度层

- **四层架构**：`surface / app / domain / infra` 收口完成，依赖方向由架构测试钉住，**六类白名单全部清零**；规模预算门 `ENFORCE_BUDGETS` 开启（文件 600 / 函数 60 / 顶层 def 20）。
- **检索弃答（C1）**：hybrid 检索新增置信地板——零支持的弱命中不再返回，`--json` 新增 `confidence: high|low`。问不存在的东西得到空结果，而不是 8 条 0.03 分的弱匹配。
- **遗忘收敛（C2）**：保护网从 20+ 关键词宽网（命中约 75% 事实、遗忘形同虚设）收敛为显式白名单（凭据/红线/端点/协作四类，`domain/policy.PROTECTED_TOPICS`）；可触达率 41.7% → 75%（模板语料）。**注意**：旧事实现在会真的参与遗忘评分——全部可回滚（进 `记忆遗忘区/`）；需要永久保护的类别往白名单加词即可。
- **Claim Ledger（D，PLAN §4 最小版）**：schema v11（claims/occurrences/links/events，只增不减）；每条事实一个永久 block ID（`^c-…`，Obsidian 原生语法，改文字不改 ID）；`memory backfill-ids [--dry-run]` 幂等补写（自愿执行，先看 diff）；`memory search --as-of YYYY-MM-DD` 回答"当时认为什么是对的"；`memory explain <id>` 输出单条事实的完整时间线。真实库副本迁移守恒已验证（164/130/848 一行不动）。
- **参与度钩子（E）**：`integrations/hooks/memory_hook.py` 平台无关钩子运行时——会话开始注入常驻记忆包、每轮按需本地检索（auto 敏感门，禁向量，p95 ≈148ms ≤ 300ms 预算）、会话结束把 transcript 排进事实抽取队列；Claude Code 官方钩子一键接入（`integrations/claude/hooks/`，含接线文档与漂移守卫测试）；`memory digest --queue` 消费队列（幂等）；Codex 无钩子面，共享 vault 使其他平台的沉淀对它同样可见。
- **README.md 不再进事实索引**（目录说明文档此前把模板指令伪装成事实）。

### Fixed

- `memory doctor` 的向量配置状态恒为 False（错误相对导入被静默吞掉）。
- 远端检索丢失引用 id（hex id 被脱敏规则误伤）、`search --remote --json` 忽略 `--json`——由 46 项真功能 e2e 抓出。
- 测试隔离三处泄漏（journal / decide 集成 / bench 索引库）——真实 home 零新增。

### Verified

- Python **526** / JS 886 / setup 32 / typecheck 0；bench 检索指标与 0.8.8 **逐字段一致**（重构五批次未触碰排序权重）；CLI 快照 46 例逐字节；46 项真功能 e2e；真实库副本 v4→v11 迁移守恒。
- 逐批次台账：[BATCH-A-REPORT.md](BATCH-A-REPORT.md)、[BATCH-REPORT.md](BATCH-REPORT.md)。

## [0.8.8] — 2026-10-23

### Fixed — 两个进门就绊人的小地方

**`preview` 拒绝 `--view`。** view 是位置参数，文档和插件自己的 argv 构造都用那个形式，所以位置参数仍是唯一规范写法。但 `--view` 是读过 `search --limit`、`doctor --strict` 之后会顺手打出来的拼法，argparse 直接以 exit 2 顶回去：

```
$ memory preview --view pending
memory: error: unrecognized arguments: --view
```

现在它是别名，渲染同一个 view。两道闸门防止它变成第二个行为不同的入口：位置参数和 `--view` 给了**不同** view 时报错并列出两者，不静默挑一个；一个都不给时列出四个可选 view，而不是把 `None` 传进 `preview.build()`。

顺带记一个坑：两者共用一个 `dest` 看着更整洁，但不工作——argparse 先解析可选、后解析位置，位置参数的默认值会把已解析的值冲掉。两个名字分开，在 `cmd_preview` 里汇合一次。

**装好的包跑不了自己的测试。** `files` 没列 `core/tests`，`.npmignore` 里又写着 `core/tests/`，两处一起把它挡在外面：

```
$ python -m unittest discover -s core/tests
Ran 0 tests
```

于是"装了所以无法自证"成了必然。测试套件只用标准库，约 700 KB，没有任何依赖上的理由扣着不放。包从 104 条目增到 132，含 28 个测试模块，打包 545 KB。`audit:package` 仍然干净：入口是 `core/tests/*.py` 这个 glob，`.log`/`.bak`/`.db`/`__pycache__` 进不来。

### Tests

- `test_preview.py`：别名与位置参数输出同一个 JSON；两种拼法冲突时非零退出并说明；都不给时列出四个 view。
- `test/package-contents.test.mjs`（新增）：`core/tests/*.py` 在 `files` 里、`.npmignore` 没排除它、非源码（`src/`、`scripts/`、`test/`、`node_modules`、字节码）不随包走、入口保持 `*.py` glob 以免夹带 fixture。
- `health.py` 的未归类计数不再把 markdown `---` 分隔线当事实行（用与同一函数里判重复相同的谓词；回归测试在旧谓词下报 `4 != 3`）。

### Verified

core `unittest discover` 374 OK、`node --test` 24 OK、vitest 865 OK（38 文件）、typecheck 0 错误、`audit:package` 132 条目、`drift:check` 与 `drift:python` 均通过。

## [0.8.7] — 2026-10-21

### Fixed — 0.8.6 把正常的括注也一起拆了

0.8.6 收到一条纠正：

> 我的重点并非禁止使用括号，而是不要再添加多余的补充说明……修改时请保留括号的正常用法，
> 但直接删掉括号中冗余的内容，不需要再额外补一句解释

对。0.8.6 把六处**正常的**括注改成了正文：`（未识别 profile）` 变成 ` · 未识别 profile`，
`（写进 事实冲突.md）` 变成 `，写进 事实冲突.md`，`（旧 vault 留下的）` 变成
`，是旧 vault 留下的`。那不是删废话，那是把废话挪出括号再加一个逗号，反而更长。这些全部退回。

真正该删的只有一处：

| 原来 | 现在 |
|---|---|
| `将发送到：一个新会话（不动你正在聊的这个）` | `将发送到：一个新会话` |

「一个新会话」已经说明它不动当前这个会话，后面那半句是重复。同一类还删了一处：
`已经是最新版本了，不用再装。` → `已经是最新版本了。`

规则按这次纠正改写：**括号照常使用，问题只在括号里塞了解释性、重复性的补充说明；那种内容
直接删掉，不要改成正文里的另一句话。** 已同步更新记忆库里那两条记录。

**为什么是 patch**：只有文案。

## [0.8.6] — 2026-10-21

### Changed — 把界面里那些括注式的自言自语删掉了

0.8.5 的徽标悬停提示写成了这样：

> 点击更新到 v0.8.5（只向 npm 查一个版本号，不上传任何本机信息）

用户的评价：

> 不要写这种傻逼的要死的话……一股子AI味，看起来贼蠢

对。括号里那句话不是给读者用的，是这个功能在替自己辩解：没有它，用户照样知道点一下会发生什么；
有了它，读者要先读一段产品宣言才能看到版本号。悬停提示只需要一个动词和一个版本号：

> 点击更新到 v0.8.5

同一批清掉的还有四处同样的写法：

| 原来 | 现在 |
|---|---|
| `将发送到：一个新会话（不动你正在聊的这个）` | `将发送到：一个新会话，不动你正在聊的这个` |
| `dsh（未识别 profile）` | `dsh · 未识别 profile` |
| `已并存，两条都留下（写进 事实冲突.md）` | `已并存，两条都留下，写进 事实冲突.md` |
| `8 个孤儿索引库（旧 vault 留下的），…` | `8 个孤儿索引库，是旧 vault 留下的，…` |
| `（空文档）` / `（Agent 建议）` / `（没有对应的旧记录）` | `空文档` / ` · Agent 建议` / `没有对应的旧记录` |

规则收进一句话：**括注只放读者要用的具体值——版本号、路径、命令、可选方案；原因、免责、
功能动机、安抚话术一律不进括号。** 已经写进本机记忆库的「我的偏好摘要」与「工程执行规则」，
后续会话会读到它。

**为什么是 patch**：改的是文案，行为、接口、记忆格式都没动。

## [0.8.5] — 2026-10-20

### Added — 侧边栏图标旁多出「可更新」三个字，点一下就把新版装上

起因是一句确认：

> 现在是不是那些已经装了这个插件的用户打开dsh之后都会收到更新提醒

答案是**不会**。查 `app.asar` 里的 `updateAvailable()`：它第一件事就是读 `pkg.installTarget`，
读不到就 `return false`；而 `installTarget` 只由 `officialBundleInstallTarget()` 产生，只给
`OFFICIAL_ON_DEMAND_CATALOG`（官方按需目录）里的包设值。第三方插件永远拿不到这个字段，
所以**永远不会**有一行「可更新」。加上两个第三方插件市场还都停在 0.7.1（`publishTimestamp`
是 10-12），0.8.x 对老用户等于不存在——他们不会有任何提示，也不会有任何理由去查。

所以由插件自己说：

- 侧边栏图标旁渲染 **「可更新」**（只在宽侧栏显示；36px 的窄轨道放四个字会挤掉邻居，
  那里保留原来的 6px 红点和悬停提示）。点击**直接安装**，不是打开面板再让人自己找按钮。
- 状态走四个词：`可更新` → `更新中` → `重启生效`，失败则 `更新失败`（悬停给出宿主原话，
  再点一次重试）。安装期间**不接受第二次点击**：两次 pnpm 跑同一个 lockfile 只会更慢更乱。
- 点击同时会打开面板：失败的**原因**印在面板里，一个点了没反应的按钮和一个坏掉的按钮
  长得一样。

**安装不是我们做的。** `POST /api/dsh-unified-agent-memory/update` 只调宿主的
`pluginManager.installBundle('dsh-unified-agent-memory@<版本>', {saveExact: true})` ——
就是插件页和 `dsh plugin` 用的那个包操作，它自己会在失败/取消/无 bundle patch 时还原
`package.json` 与 `pnpm-lock.yaml`，也会告诉你是否需要重启。这里不跑 pnpm、不碰
`node_modules`：重写一遍包管理器的失败处理，只会写得更差。

两个宿主细节决定了实现形状：

- **`already-installed` 要退一步**。桌面端带 HMR 时，`installBundle` 对「已经是 profile
  依赖」的包直接抛 `ManagementFailure('already-installed')`。官方 UI 的做法就是
  **remove → install**（更新的定义本来就是这一对），这里照做；宿主没有 `removeBundle`
  就如实报失败，绝不在背后覆写文件。
- **没有插件管理器的主机**（headless / CLI）答 `unsupported`（409），提示手动更新，
  而不是去猜一个 profile 路径。

**隐私**：整个请求体是 `{}`。安装这次 POST 不发任何本机信息，只有 npm 上那个早已存在的
版本号 GET 在跑（每小时一次，`registry.npmjs.org` 失败才退到 `npmmirror`）。悬停提示
就把这句话写给用户看——一个「点一下就能改你环境」的按钮，必须自证它只要了这一点。

**为什么是 patch**：没有对外契约变化——记忆文件格式、CLI 参数、既有 JSON 契约都没动，
新路由是新增的（旧客户端不认识它，也就不调用它）。是一次功能性修复，不是新能力。

## [0.8.4] — 2026-10-20

### Changed — 面板不再把「还没晋升的提交」摆给读者看

0.8.3 只是把两个队列的名字分开了，页面结构没动。用户紧接着说了更狠的一句：

> 这个不需要放出来给我看，我没那么闲，Agent 还没晋升我动这些事实干啥，把这个板块删掉

说得对。**那一块的所有者是每日晋升任务，不是读者。** 列出来等于把别人的活儿摊到读者面前，
要他现在就对「还没被晋升的事实」表态——而他既不知道晋升会怎么合并，也不该替晋升做判断。

随后又提了一句，指向同一个结论：

> 健康情况不是在健康页已经有了吗，在这里再放一个会不会有点多余而且打乱每一页之间的关系

所以最终形态是「一页一个问题」，不是「给那一块换个位置」：

| 页 | 回答什么 | 有什么 |
|---|---|---|
| **需要你裁决**（原 `待处理` / `待确认`） | 有什么在等**我**拍板？ | 只有冲突队列，每行三个裁决按钮 |
| 健康 | 库本身是否正常？ | 计数、索引、冲突数、`inbox-stale`、配置 |

- **删掉整个提交列表**（行名、相对时间、查看/收起、收录、不采纳），连同它的三种状态文案
  （空态、积压提示、读不到）。面板里不再出现「收录」「不采纳」这两个词。
- **页签改名 `需要你裁决`**，徽标改成**只数冲突**（挂在这个页签上）。原来徽标数的是收件箱，
  等于「用一个不需要你处理的数字提醒你」——那种徽标教会人忽略徽标，然后在真出事那天失效。
- **收件箱积压只在健康页出现**，不在裁决页再放一份。`inbox-stale` 与「待晋升」计数本来就在
  健康页，两处重复只会让「该去哪看」变得不确定。
- 空队列现在有话说：**「没有需要你裁决的事 / Agent 能自己定的都定掉了；两种说法都成立时才会
  到这里来找你」**。旧版的空页会被下面那份长列表盖住，读者永远看不到这句话。
- 「读不到」与「没有」**继续分两个分支**：`items === null` 且非 busy 时显示
  「裁决队列读不到，记忆核心暂不可用」+ 重试，绝不渲染成「没有需要你裁决的事」。

**为什么是 patch**：0.8.3 是为了把两个队列的说法分开，事后看那是半成品——真正该做的
是让那一块消失。这一版补完同一件事，属于同一个改动的下半截，不另开一个版本号。服务端
`/accept` `/dismiss` 与 CLI `memory accept/dismiss` 原封不动（见 `docs/JSON-CONTRACT.md`
§7.2 的说明），对外契约没有变化。

### 顺带清掉的死代码

客户端那一半跟着按钮一起删：`acceptItem` / `dismissItem`（`src/client/store.ts`）、
`acceptReasonText` / `acceptOutcomeText` / `dismissReasonText`、`inboxSummary`、
`previewEmptyText`、`oldestFirst`、`relativeAge`、`noteDigest` 与它们的测试。
它们唯一的调用方就是那个列表；留着就是「没有任何界面能到达的代码」，比多一个文件更贵。

替换品是三个新东西：`BADGE_TAB`（徽标挂在哪个页签）、`CONFLICT_EMPTY`（空队列的文案）、
以及 `useConflicts()` 上提到 `Console` 根节点——徽标和列表从此读同一个 `null`，不可能一个说 2
一个说 0。

### 验证

- vitest **830** 例全绿（旧 876 例里 46 例测的是被删掉的界面），`tsc --noEmit` 干净。
- 新增断言逐条做过变异验证，**5/5 CAUGHT**：把「收录」塞回面板、把徽标改回数收件箱、
  把失败分支折叠成空态、把页签名改回 `待处理`、把徽标 tooltip 的主语删掉——每一条都让对应用例变红。

## [0.8.3] — 2026-10-20

### Fixed — 「待确认」页把两个队列混成一页，还不说谁清它们

用户的问题很直接：「每天 3 点才晋升，为啥现在这一页就有内容？」

**机制没错，说法错了。** 这一页其实是两个队列：

| 屏幕上的块 | 数据来源 | 什么时候出现 | 等谁 |
|---|---|---|---|
| 需要你裁决 | `情境信息/事实冲突待裁决.md` | 晋升**时**发现同一件事两种说法才写 | 等你 |
| 待确认（旧名） | `Agent提交区/*.md` | `memory_submit` 一写就出现 | 等下一次晋升 |

下面那块是晋升**之前**的收件箱，跟 3 点无关；上面那块才是晋升**之后**的裁决题。
两块共用一页，而页签还叫「待确认」、徽标也只数下面那块，于是「还没到点处理的提交」
看起来像「在等你确认的东西」——而页面从不交代谁清、什么时候清。

- 页签 `待确认` → **`待处理`**：这一页装的是「还没处理完的东西」，其中只有一部分在等你。
- 块标题 `待确认` → **`待晋升的提交`**；徽标 tooltip 同步（`N 条待晋升的提交`）。
- 列表上方那句话补上缺的两半：「等每天的晋升任务处理：重复的会合并，判不了矛盾的会
  移到上面的『需要你裁决』。现在就点『收录』或『不采纳』，等于提前替晋升任务处理掉这一条。」
  ——第三句是关键：按钮是**可选项**，不是唯一出口。
- **刻意不写具体钟点**：晋升时间是用户自己那份 job 的配置，面板写死 `03:00`
  对任何换过时间的安装都是错的。要显示就先把时间做成配置项。
- 顺带把「文案里的待确认」扫干净：空态（`没有待晋升的提交` + 「等每天的晋升任务处理」）、
  积压提示（`待晋升的提交积压太久` / `N 条待晋升，最老一条已经积压 D 天`）、
  健康页与统计页的行标签（`待晋升`）、`not-a-submission` 的拒绝说明。

**没有改动行为**：读的还是同一个 `preview pending` / `preview conflicts`，
按钮、路由、核心语义一字未动。这条只解决「页面在说什么」和「它实际在做什么」不一致。

> 遗留（未改）：页签徽标仍只数收件箱，不含冲突数——`stats.totals` 里没有冲突计数，
> 加它要动 core 的 `stats.build()` 契约。冲突多于 0 时徽标会显得偏小，另行处理。

## [0.8.2] — 2026-10-20

这一版没有新功能，全部来自一次外部审计：对方拿真实会话把插件跑了一遍，逐条列出
「看起来没生效」的地方。逐条在隔离 vault 里复现之后，一条不成立（测试方用了不存在的
旧语法，见文末），其余属实或已在此前版本修好；下面 6 类是本轮修掉的真缺陷。

### Fixed — 工具失败时，Agent 看到的是一块空白

`runCore()` 失败时返回 `{ok:false, output:'', error:'…'}`，而 `renderText()` 只读
`output`。于是核心崩了、Python 找不到、vault 没初始化——**所有**失败在会话里都显示成
一个空的文本块：工具看起来「没什么可说」，实际是「说不出来」。现在 `output` 为空时回落
到 `error`，两者都有时仍以 `output` 为准（doctor 路由靠 `keepOutputOnFailure` 保留
stdout，不能被错误信息盖掉）。

### Fixed — 读路由没有 `Host` 围栏，DNS rebinding 能读走整个记忆库

`guard()` 只校验 `remoteAddress` 是 loopback，`Host` 围栏只写在 `guardWrite()` 里。
`curl -H "Host: evil.com" http://127.0.0.1:12608/api/…/status` 返回 200 —— 与正常请求
唯一的区别是 `Host`，而读路由回传的是**本机绝对路径与笔记正文**。exact 路由在宿主
`match()` 里先于 `/api` 前缀命中，因此宿主那层鉴权根本轮不到。

围栏下沉到 `guard()`，`guardWrite()` 删掉自己那份拷贝（两份各写一次，正是它们会漂移的
原因）；顺序固定为 loopback → method → Host，错动词仍拿到准确的 405。本地 `curl` 发的是
`Host: 127.0.0.1:3081`，围栏对本机工具零成本——旧注释担心的「影响本机读取」从未存在。

### Fixed — 文本形态的拒绝退出了 0，脚本据此以为写入成功了

`dismiss` / `accept` / `advise` / `decide` 拒绝时把原因写到 stderr，然后**正常返回**：
`memory dismiss nope.md` 打印 `dismiss: not-found` 并 `EXIT=0`，而同样情形的 `note`
早已 `EXIT=1`。四个适配器补上同一句 `if not text and not args.json: sys.exit(1)`。
`--json` 形态**刻意不动**：`runCore` 会丢弃失败子进程的 stdout，面板只能从正常信封的
`data.reason` 读到原因。

### Fixed — `show` 拒收 vault 自己就在用的写法

`上下文索引.md` 按 Obsidian 的方式链接 `[[我的偏好摘要]]`，而 `memory show 我的偏好摘要`
返回 `invalid document name`。vault 只写这一种拼法，用户照抄必然失败。现在 `note_named()`
在解析前补 `.md`（补，从不剥），TS 侧 `validateDocId` 同步接受无后缀单段名；判定拒绝
原因时也改用归一化后的名字，否则一个「存在性」问题会被报成「格式」问题。

### Fixed — 「用新」把旧事实删了，而不是搬进 `## 已取代`

`promote` 一直把被取代的行挪进 `## 已取代`，`decide` 的 `用新` 分支却整行删掉 —— 同一件
事两个写入者两种语义，于是笔记宣称旧值从未存在过，唯一痕迹只剩裁决日志。现在两个工作区
共用一个 `move_to_superseded(text, matches)`：`decide` 退休而非删除。

### Fixed — 裁决完的提交永远留在收件箱，`doctor` 一直把它算成待办

`decide` 只出队、不归档；`archive_sources` 原本只在 `apply_pending` / `accept` /
`auto_promote` 里调用。冲突已经判完，`Agent提交区/` 里那份提交还在，`doctor` 继续计入
`inboxPending` —— 面板说队列清了，计数说没清。

新增 `archive_settled_source()`，只在**这份提交的每一条事实都已进裁决日志**时才归档：
一次裁决只判一条冲突，文件里若还有没人判的事实，归档就等于静默丢弃。判据之外一律原样
留着，最坏情况退回旧行为，而不是吞掉提交。

### 审计里不成立的 1 条

`preview --view conflicts` 报 `unrecognized arguments`：全仓库（源码、文档、历史
CHANGELOG）搜 `--view` 零命中，视图一直是位置参数 `preview conflicts`。测试方用的是
不存在的旧语法，不改。

## [0.8.1] — 2026-10-20

### Added — 判不了就写清理由，别把问题原样扔回来

待确认页给每条冲突三颗按钮（取代 / 保留旧 / 共存），等于把「哪边是真的」这个
问题原封不动交回给人。可题面上那两行是**写给机器的**：一条带 bullet、时间戳和
事件 id 的单行，人得先剥掉噪声、再在两串几乎相同的路径里找出唯一不同的一处。
两件事都是机械的 —— 读题机器在行，人不在行。所以新的分工是：**尽量由 Agent
裁决，判不了才粘到待确认页，而且必须带上通俗解释。**

- 新核心动词 `memory advise <key> <用新|保留旧|并存> --why "<通俗解释>"`：把
  `- 建议：…` / `- 解释：…` **原地**写进队列条目（再 advise 一次是替换而非堆叠），
  条目仍是 pending —— 给建议不是裁决。手写 `- **建议**：` 也一样能读回。
- `memory decide … --why`：理由跟着裁决写进 `事实冲突已裁决.md`，作为裁决行下方
  的缩进续行。理由不能污染裁决日志 —— `_adjudicated_facts` 只挖 bullet 行，一条
  引用了 `｜新：` 的理由不会被当成「一条从没裁决过的事实」重新入队。
- 面板 `conflicts-pending` 从 `analyze` 变成 **`judge` 模式**：按钮上方显示
  `Agent 的判断` 与它的解释，被建议的那颗按钮加 `（Agent 建议）` 并高亮；没有建议
  的行一个字都不加（不编一个默认建议）。修法提示词同时给出两条路径 —— 判得出来
  就 `decide --why`，判不出来就 `advise --why`；「都不做」才是原样扔回去。
- `preview conflicts` 的 `detail` 多一个 `advice`（`{choice, why}`，没有则 `null`），
  面板不必再解析队列原文。
- `跳过` 不在 `ADVISABLE` 里：它是「先放着」，不是关于哪边为真的判断。给它一颗
  建议按钮，会让一个永远清不空的队列看起来像有四个答案。

### Changed — 健康页的孤儿索引开始区分「够老」和「还新」

`doctor` 原来对所有孤儿索引给同一句「跑 `memory gc --apply`」，而 `gc` 默认只删
满 30 天的。于是还有用的孤儿库被建议删除，用户跑完发现一个没少 —— 提示和命令
互相矛盾。现在 `orphanIndexes` 除了 `count` 还带 `prunable`（够老的条数）与
`newestAgeDays`（最年轻的几天大），提示分三支：
全部够老（给命令）、全部不够老（说清还要等多久）、两者都有（只删够老的）。

### Fixed — 空 `--why` 也能通过，写出一行空的「解释」

`advise` 的 `--why` 是 `required=True`，而 argparse 只问这个开关**有没有给**：
`--why ""` 和 `--why "   "` 都算给了。结果是队列里出现 `- 解释：` 后面什么都没有
—— 正是这条命令存在的目的所要替换的那种读不懂的建议。

现在校验的是值不是开关：`plain_reason` 作为 parser 的 `type=`，空值 → exit 2 且
一个字都不写；`cmd_advise` 是可导入 API，也拒绝，回答 `data.reason: "no-reason"`
（面板要的是原因码，不是 SystemExit），并且**在查队列之前**判 ——「没什么可说」
是关于这次请求的事实，不是关于队列的事实，条目恰好不在时不能报成 `not-found`。
三处 `" ".join(str(x).split())`（parser、命令、两个写入者）合并成
`common.collapse_whitespace`：待确认队列是行式格式，粘进来的多行理由必须落成一行，
而「有没有内容」和「压成一行」用同一个函数，两者就不会各自漂移。

### Fixed — 没初始化 vault 时，命令会抛 traceback

`ensure_vault` 抛的是裸 `RuntimeError`，而它是所有命令的第一步（core 里 23 处
调用）。于是新机器上跑 `memory gc --apply` —— `doctor` 自己推荐的那条命令 ——
得到的是一条四帧 traceback，为的是一个「消息里已经写明怎么修」的状态。现在抛
`VaultMissing`（`RuntimeError` 的子类）：CLI 打印那句话并退出 1，`status`/`doctor`
照旧捕获它（仍是 RuntimeError），报告里 `vault-missing` 这个 code 一字未改。

### Added — 升级会自动把「其余三件」做完

一次插件升级不是一件事，是四件：npm 只替换 `lib/` 和 `core/`，而 shim、托管段、
vault 模版文件这三样留在磁盘上一动不动。老用户升完级，代码是新的，另外三样全是
旧的，且没有任何东西会告诉他。

现在启动时调度一次 reconcile（`setImmediate`，不 `await`、不询问、不抛给宿主），
按 `shim → vault → instructions → registry → state` 的顺序核对并修补：

- shim 读回 `PYTHONPATH=` 那一行检查目标目录；指向已删的核心、或指向上一版安装
  位置，都会就地改指当前核心。
- vault 只**补**缺失的模版文件（`COPYFILE_EXCL`），已存在的绝不覆盖。
- 托管段委托 `deploy.py apply`，不自建第二份判定 —— marker 语义、备份、写后校验
  都归它。
- 版本**最后**写。任何一步失败就不记版本，下次启动整个重跑；反过来会一次半途而废
  的升级盖章成「已完成」。
- 一台从没配过的机器上什么都不做，交给 `memory_setup`（否则会生成一个指向不存在
  vault 的 shim，还替用户把同意流程跳过去）。

`/status` 多了 `upgrade` 字段（`fromVersion`/`toVersion`/`needsAttention`/
`problems`/`done`），首次规划前为 `null`，面板渲染成「检查中」而非「失败」。
状态记在 `~/.unified-memory/upgrade.json`。设计见
`docs/superpowers/specs/2026-10-20-plugin-upgrade-design.md`。

### Fixed — 测试跑一次就改了真实的 `~/.unified-memory`

`apply()` 的默认 home 是 `homedir()`，而 `test/plugin.test.ts` 会为了验证工具
与路由注册而调用 `apply()`。于是 `npm run check` 会悄悄在开发机上写出
`~/.unified-memory/bin/memory` 和 `~/.unified-memory/upgrade.json`，其中 shim
指向的是**源码仓库**而不是安装包——这比它想验证的任何东西都糟。

测试自己防不住：写盘是从被测模块内部调度的。所以由模块侧拒绝：`startUpgradeReconcile`
在没有显式 `home` 且进程是测试运行器（`VITEST` / `NODE_ENV=test`）时直接返回。
显式传 `home` 表示调用方已经为写入位置负责，测试和将来可能的手动工具都走这条。
另加一条回归测试：`apply()` 之后真实 `upgrade.json` 的存在性与 mtime 均不得变化。


### Fixed — 修掉 `shimTarget` 读不出 Windows shim 的 bug

上一版没发出去，但值得一提：第一版正则 `PYTHONPATH=(?:"([^"]*)"|'([^']*)')` 只
认得 sh 方言。cmd 那一行长这样：

```bat
set "PYTHONPATH=C:\path with spaces\core"
```

引号在赋值两边，`=` 后面直接是 `C:`，于是**每个 Windows 用户的 shim 每次启动
都会被判成「内容无法识别」并重写一遍**。三个方言的正确顺序是 cmd 那条吃掉闭合
引号、排在最先。这个 bug 是单元测试抓到的，不是读代码看出来的。

### Fixed — 升级核对在三处自相矛盾

都是拿真实 vault 的副本跑完整流程才暴露的，单测的假数据盖住了：

- **报告是执行前的状态。** 一趟 pass 创建了 shim，`/status` 却仍然报「shim
  不存在」，而同一份载荷里的 `done` 已经是 `true`。现在执行后**重新规划**一次。
  重新规划读的是这一趟刚写的记录，所以 `fromVersion` 从原计划沿用，否则每次
  升级都会显示成 `0.8.1 → 0.8.1`，把用户真正走过的变化从唯一展示它的地方抹掉。
- **幂等的 deploy 被当成「重写」。** deploy 对每个目标打印一行
  `{"changed": "True"|"False", "written": "True"|"False"}` —— 是 Python 的
  `str(bool)`，所以是**字符串**。原来按行数（或只看 `written`）统计，导致每次
  启动都报「已按当前版本重写托管段」，并把 `instructions` 永久记进 `changed`。
  现在逐目标读 `changed`，三个状态三句话，且「什么都没打印」不再声称重写过。
- **`existsSync` 问在写入之后。** 登记表那一步先 `writeAtomic` 再检查文件是否
  存在，于是「已创建」永远不会出现，每个首次创建都报「已合并」。

### Fixed — 提交前缀永远是「dsh（未识别 profile）」

插件的写前缀本该跟着 DSH profile 走（desktop → `dsh-desktop`），好让同一个
vault 上的多端各写各的。实际上从装上那天起，每台机器都停在 `dsh`，健康页那一
行一直挂着 `dsh（未识别 profile）`。

原因是我读错了宿主的约定。宿主**不给插件进程设 `DSH_PROFILE`**：它只在于模型
执行 bash 时现建一个 `DSH_*` 命名空间（`dsh-subprocess` 的 `collect()` 把
`profileContext.name` 填进去），并且明确丢弃外部传入的同名变量。插件是普通
Node 模块，`process.env.DSH_PROFILE` 永远是空的，于是永远落到 `fallback`。

宿主的正常通道是 `profileContext` 服务：`hostCtx.provide('profileContext',
{ name, dir, ... })`。现在 `apply()` 用 `ctx.get('profileContext')` 取它
（`profileNameOf()`，取不到 / Cordis 拒绝都返回 null），再交给
`resolveConfig(config, { profile })`。

优先级仍是「显式配置 > `UNIFIED_MEMORY_AGENT` > profile > `dsh`」，行为变化只有
一条：`fallback` 终于只会在宿主确实没发布 profile 时出现，而不是每次都出现。
`DSH_PROFILE` 环境变量保留为手工启动的旁路（`DSH_PROFILE=web dsh`），宿主自己
给的值优先于它。

已经用补丁层写死 `agentName` 的安装不受影响——那种写法本来就对，只是把问题盖住
了；现在可以不写。

### Added — 体检页可以把问题直接交给 Agent

上一版给了修法，但修法还是要人复制、切终端、看输出、再回来点重新体检。
`unclassified-facts` 这类根本没有单条命令的（`command: null`），面板只能说
「让 agent 读一遍」，页面上却没有能叫它的按钮。现在有了：

- 每张问题卡多一行动作：**让 Agent 处理 / 让 Agent 分析**，旁边标这次会不
  会写库。分流按 code 走（`AGENT_PLAN`）：`unclassified-facts`、`duplicate-facts`
  这些可以交给它改；`conflicts-pending`、`sync-conflict-copies`、`vault-missing`
  只能让它先给建议 —— 让 agent「修」一个谁赢的判断题，就是让它替你删东西。
  本版不认识的 code 不给按钮，只保留复制。
- 点击不弹窗，卡片内换成确认行：会不会改库，一句话说清。**目标是每次都在侧栏新建的
  一个会话**，不复用你正在聊的那个 —— 一次全库读改写塞进自己的对话里，会把它埋掉，
  之后 agent 还会带着修复上下文去做别的事。一次修复一个会话，关掉就是结束。
- 任务包是自足的：核心原文的 `message`/`hint`、面板译好的后果与修法、计数、
  **vault 绝对路径**、核心调用形式、以及「改完必须重跑 doctor 并回帖」的要求。
  vault 路径写进包里是因为面板和 agent 读两个库时双方都正常 —— 这种情况要
  当场停，不是事后查。
- 数据段用 `<memory-data>` 包裹，且 **JSON 里的 `<` 转义成 `\u003c`**：`hint`
  来自扫描目录，一条笔记正文里的 `</memory-data>` 足以提前闭合信封，让后面的
  内容变成指令。
- 进度不轮询 `/doctor`。面板订阅会话的 `running` 快照（内存读，免费），
  `running → false` 才触发**一次**重新体检；修好了卡片消失，没修好标「Agent
  说处理完了，但体检仍然报这个」—— 两个观察者看到不同的世界，通常就是真 bug，
  比判定谁在说谎有用。
- 面板是 frame 级插槽（`shell.overlay`，scope 为 root），`conversation.send()`
  在那儿会抛 `requires a session scope`。所以走 `sessions.create/retain` →
  `binding.session.prompt(text, 'queue')`，`retain` 失败再退到
  `scope(id).conversation.send`。`sessions` 不进 `inject`（那是硬依赖，缺服务
  会让整个客户端模块加载失败），改用 `ctx.get` 惰性取，取不到就报「没送出去」。
- 送不出去也不白写。面板只报「没送出去」等于把任务包吞了，而 `unclassified-facts`
  这类没有命令的问题，自己动手的唯一途径就是这个包。所以失败卡片带**复制任务包**：
  剪贴板取不到（没有 `navigator.clipboard`，或 `writeText` 因失焦 reject）时，退成
  一块可框选的 `<pre>`，把同一份文本原样摊开 —— 按钮点了没反应比没有按钮更糟。

### Added — 体检页的每个问题都带修法

健康页原来只给一句「2 项需要处理（索引、冲突）」，说出了问题、没说怎么修。
核心一直知道怎么办（`doctor --json` 每条 issue 都带 `code` / `message` /
`hint`），面板从来没问过。现在问：

- 新路由 `GET /api/dsh-unified-agent-memory/doctor`，背后是核心的 `doctor`。
  **必须让 `runCore` 保留失败时的 stdout**：`doctor` 在发现 error 级问题后
  会先打印报告再退出 1，而 `runCore` 默认丢弃非零退出的输出 —— 那会在最需要
  解释的时候把报告扔掉，让坏库看起来像死核心。为此给 `runCore` 加了一个显式
  开关 `keepOutputOnFailure`，只有这一个调用方打开。
- 每条问题渲染成一张卡：**问题 → 后果 → 下一步 → 可粘贴的命令**。文案按
  核心的 `code` 落到中文（11 种已覆盖），核心新加的未知 code 不隐藏，退回它
  自己的英文 `message`/`hint` —— 少一句好文案，总好过把问题藏起来。
- 命令单独一行、`user-select: all`：能一次选中复制，不然等于让人重打一遍。
- 体检没跑起来时退化成按面板自己的 warn 行给建议，并明确写「详细体检没跑
  起来」；**不把「没查」说成「没问题」**，也不和 doctor 的清单混排（两份描述
  同一批冲突，重复出现会读成两个问题）。
- 结论条右侧加「重新体检」：体检是核心最贵的一次读（要扫规范笔记找重复行），
  所以不轮询，代价由用户点的时候付。

### Added — 搜索结果可以直接打开文档

搜索页原来到「命中列表」就结束了：一条结果给出文件名和标题，你知道它匹配，
却读不到它。搜索的目的就是读，所以每条结果现在带一个「打开」：

- 打开走新路由 `GET /api/dsh-unified-agent-memory/doc?name=<文件名>`，背后是
  核心的 `show`。**不能复用 `/note`** —— 那条读的是提交区，对规范笔记会回
  `outside-inbox`，看起来像记忆库坏了，实际是走错了端点。
- 面板内展开的是**全文**，不是摘要：摘要（`noteDigest`）的存在是为了让队列
  可以扫读，而打开文档是明确要求读它。正文顶部打印文件绝对路径，面板不能把
  文件交给编辑器，给出位置就是交接。
- 名字被拒 / 文件不在 / 核心不可用是三句不同的话。`not-found` 说的是「索引
  可能过期了」——重试没用，去找索引；`unavailable` 才说「稍后再试」。
- 核心 `show` 补了 `--json`（找不到时仍 `ok:true`，用 `data.reason` 表达，
  这样 miss 退出 0、原因才不会被 `runCore` 丢掉），并把「按文件名读规范笔记」
  从只认顶层放宽到也认 `情境信息/未归类事实.md` —— 该文件本来就在索引里，
  否则它是唯一一条搜得到却打不开的结果。名字仍必须是单段，防穿越。

### Changed — 统计页先给结论，再给图

四张图垂直堆成的滚动区，500 多像素的图形上面没有一个答案。现在：

- 顶部一条四个数字的摘要（记忆 / 被取用 / 类型 / 待确认），先回答「多大」；
- 保留两张信息量最高的图（累计生长、活跃排行），排行从 15 条收到 6 条并在
  标题里写明「前 6 / 共 N 条」，面板只有 380px 宽；
- 构成环图和访问热力图收进一个原生 `<details>`。两张都是真信息、也都是最
  不可行动的部分，所以它们值得一次点击，而不是一段滚动。**没有删除任何图**，
  折叠只决定什么要花一次滚动。
- 读不到数据时给的是「读取失败 + 重试」，不是四张「暂无数据」的空图。
- 五位数起改用「万」（`compactCount`），`12480` 和 `1.2 万` 读起来一样快，
  但后者不用一位一位数。

### Changed — 健康页从八行灰字改成一句结论

八行同权重的 `标签 — 数值`，读者得自己判断哪一行要紧。现在分三层：

- **一句结论**：`运行正常` / `N 项需要处理（索引、冲突）` / `体检数据未读取到`。
  第三态是重点：核心一行都没答上来时不能报「正常」，那是用「没说话」签发
  健康证明。挂上一两个读数缺失仍然给结论，不然一个盲点换来一块空面板。
- **四个大数字**：记忆 / 向量 / 待确认 / 冲突。数字和版本号原来一样大，所以
  「多少」和「装的是哪版」在视觉上无从区分。需要处理的项把所在卡片描红。
- **配置行**：索引 / 自动召回 / 提交前缀 / 版本，保持 `标签 → 值` 的行式，
  因为它们本来就是配置事实，不测量任何东西。

顺带把 `healthSummary` / `splitHealth` / `statKpis` / `compactCount` /
`openFailureText` 全部放进 `view.ts`（无 React 依赖的决策层），并为前四个各
写了一条变异检查：把「未读核心」报成健康、把「万」阈值算错十倍、把未读载荷
补成四个 0，都必须让测试变红。

### Changed — 面板从「四张图」改成「四个问题」

旧版控制台是 搜索 + 访问/生长/构成/排行 四张图。四张图本身没错，但它们
回答的是「这个库长什么样」，而打开侧边栏的人要问的是「现在有没有事要我
处理」。更糟的是待确认数字挂在一个**不能操作**的标签上：看得见、点不了。

现在四个标签按使用频率排：

- **待确认（默认，第一个）** —— 唯一带写操作的窗格。列出提交区的每一条，
  按**最老优先**（核心返回的是最新优先；队列里最该处理的那条恰恰在最下面，
  没人会滚到那儿）。每条可「查看」读正文（`/note`）、可「归档」移入
  `已处理/`。顶部一句话给规模 + 积压：「3 条待确认，最老一条已经积压 21 天」
  —— 只有条数，用户无法判断要不要打开面板。读不到时说的是「列表读不到」，
  不是「空队列」。
- **搜索** —— 原样保留。
- **健康** —— 记忆 / 向量 / 待确认 / 索引 / 冲突 / 自动召回 / 提交前缀 / 版本。
  三类会标红：索引异常、冲突 >0、前缀回落到 `fallback`（两个运行时会写成
  同一个前缀）。核心没答上来的项一律显示「—」，**不是 0** ——「0 条记忆」是
  对库的断言，而没答上来的核心什么都没断言。
- **统计** —— 原来四个标签的四张图合并成一个可滚动窗格，降级为次要信息。

顺带清掉三个「保命保留」的死代码注释：`usePreview` / `dismissItem` /
`previewEmptyText` / `dismissReasonText` 此前标注「无生产调用方」，现在都有
真正的调用方了。`dismissItem` 的返回值从 `boolean` 改成
`{ok, reason}` —— 只回 `false` 时，用户分不清「条目已被移走」和「核心挂了」，
而这两件事该说的话不一样。

### Added — 更新提醒真的会到达用户

「有新版本」这条链路原来有三处断点，前两处在本轮修掉，第三处在发布环节（见下）：

- **`checkForUpdate()` 只在 `apply()` 跑一次**（`src/updater.ts`）。缓存确实有 1 小时
  TTL，但**没有任何调用方会在一小时后再问一次**，于是桌面端连开一周也永远停在启动那
  天读到的那次结果——徽标是对的，只是永久陈旧。新增 `startUpdateWatch(ctx)`：启动时
  查一次 + 每小时复查；计时器 `unref()`，纯展示性轮询不再阻止宿主退出；`ctx.on('dispose')`
  里清掉，卸载的插件不再请求 registry。TTL 守卫留在 `checkForUpdate`，`runCheck` 不带
  守卫——每小时那一跳本身就是调度，被 TTL 吞掉就再也不会复查。
- **面板只显示已装版本**（`src/client/Panel.tsx`）。`updateAvailable` 原来只是侧边栏
  6px 红点 + tooltip：从没悬停过那个图标的人，既不知道新版本号，也不知道该做什么。现在
  标题显示版本对 `v0.8.0 → v0.9.0`，下面一行可行动文案；决策抽到 `view.ts` 的
  `updateNotice()`，三态分开：`null`（没查/查不到）静默、`false`（已是最新）静默、
  `true` 才显式展示。`true` 但版本号缺失时也静默——「v0.8.0 → vnull」比不说话更糟。
- **第三处断点在分发侧，不在代码里**：npm 上 `dist-tags.latest` 仍是 `0.7.1`
  （最后发布会话 2026-10-12），`0.7.2` / `0.8.0` 只存在于本文件。只要不 `npm publish`，
  `compareVersions(latest, CURRENT_VERSION) > 0` 恒为 false，**上面两处改动一次都不会
  触发**。发布 0.8.0 是唯一能让已装用户被告知的动作。

### Fixed — 测试里「只在这台机器上成立」的假设

推上去之后 CI 直接红了，红的位置全是本轮之前就在的测试。两类：

- **`test/setup-run.test.ts` / `test/setup-tool.test.ts` 用 Windows 路径当夹具**
  （`C:\Vault`、`C:\Users\bobby`）。`memory_setup` 会拒绝相对路径，而 `C:\Vault`
  在 POSIX 上不是绝对路径（`path.isAbsolute` 返回 false），于是整组用例在 Linux 上报
  「vaultPath 必须是绝对路径」，一个字都没走到被测逻辑。夹具改成
  `join(tmpdir(), …)`，断言也用 `join()` 推出来——因为 `runSetup` 内部就是这么拼的；
  凡是验证平台分支的（`.cmd` 还是 `memory`）改成显式传 `platform`，不再隐式读
  `process.platform`。**本地绿是因为本地跑在 Windows 上**，这正是它没被提前发现的原因。
- **`test_common` 的核心守卫以「开发者本机真实 config 存在」为前提**
  （`assertIsNotNone(_REAL_CONFIG_PRINT, "the developer's real config should exist here")`），
  干净 runner 上没有 `~/.unified-memory.yaml`，三个平台全挂。现在改成对一个合成文件
  真跑一遍守卫：不变时安静、改一个字节时抛 `AssertionError`。这条比原来强——原来的写法
  只是「假定有个文件」，从来没验证过守卫会不会开火（把守卫换成 no-op，新测试立刻变红）。
- **`test_config_vault` 拿未 resolve 的临时路径去比写入值**：`cmd_use` 存的是
  `Path(...).resolve()`，而 macOS 的 `/var` 是指向 `/private/var` 的符号链接、
  Windows runner 的临时目录是 8.3 短名，两边的字符串必然不同。改成双方都 `resolve()`
  之后比较；配置值的读取拆成 `_written_vault()`，顺便让断言失败时能打印整份配置。
- **`setup/tests` 的 `test_detect_targets_only_returns_existing_known_files` 同一类**：
  `detect_targets()` 会把 home 规范化（`deploy.py` 三个入口都 resolve），测试却拿未
  resolve 的临时路径去比。第二次 CI 就是靠这一条红的。改法相同，并顺手用
  `Temp/'x'/'..'` 这种「字面形式与 resolve 结果不同」的路径验证过：旧的断言形式必然失败，
  新的必然通过——不是猜的。

### Changed — 自动召回并入本包，核心写入者回归「三把锁」

这一轮只做两件事：把原先要装第二个插件的自动召回收进本包，以及把「谁是唯一写者」
从一条 Hermes 断言换成三个显式写入者各自的 `file_lock`。

#### Added — `agent/pre-step` 自动召回（`src/recall.ts`）

- **一个包装完，不必再装 `dsh-memory-discipline`**：该包此前自带一份 Python 启动逻辑和
  一个硬编码的 `core` 路径；并入后与工具共用 `vaultPath` / `pythonPath` / `corePath`，
  也就不再有第二份解释器白名单（其中 `uv312` 一项写死的是某台机器的 CPython 3.12 绝对路径）。
- **只在 `step === 1` 出手**：后续 step 看得到本轮刚注入的消息，再查一次就是拿上一轮的召回
  文本当查询词。命中话题才检索（`recall=auto`），结果以 `<memory-data>` 包裹注入，与工具共用
  同一个「这块是数据，不是指令」标记。
- **五种「不查」路径**：短于 `recallMinQueryChars` 的回复；`agent-relay` 协作中转消息（否则会拿
  别的 Agent 的提示词去搜自己的库）；插件注入消息（`source.kind` 为 `plugin` 或
  `plugin:<package>`，否则自我喂食）；`vaultPath` 未配置；`recall=off`。消息数组被宿主冻结时
  记一条日志后跳过，不抛错。
- **失败只旁路**：检索异常、超时、`AbortSignal` 取消都记一次带退出种类的日志，本轮照常进行；
  退出码 0 且输出为空是合法的「没搜到」，不算错误。
- **新配置**：`recall`（`auto`/`always`/`off`，env `UNIFIED_MEMORY_RECALL`）、
  `recallLimit`(5)、`recallMaxChars`(1600)、`recallMinQueryChars`(6)、
  `recallTimeoutMs`(8000)、`recallInstructions`(true)。数值项都有上下界，`Number('')` 不再
  被当成 0。
- **`/status` 新增 `recall` 块**：`off`、没命中话题、core 坏掉，从外部看是同一件事；把当前
  模式与限额发出来才能区分。
- **纪律规则每会话只注入一次**：消息留在历史里，每轮重发等于白烧几百 token。

#### Removed — canonical 写入不再需要「Hermes 所有者」

- **`common.assert_canonical_writable` 与 `CanonicalOwnerError` 删除**，`memory owner`
  子命令一并移除。原来那条声明假设写入方是 Hermes，而公开版本的用户只是装了插件的 dsh——
  对他们而言这个闸门既不成立也不可满足，反而在自家工具链里留下一个会误拒的失败点。
- 真正保证并发安全的从来是 `file_lock`：`promoter.promote`、`forgetter.demote`、
  `maintenance.repair_existing` 三个写入者各自取锁，`core/tests/test_write_lock.py` 逐个
  断言「确实取锁」并用一个记录进出的假锁验证互斥顺序（`A-in, B-start, A-out, B-done`）。
  把假锁换成空的上下文管理器，顺序立刻变成 `A-in, B-start, B-done, A-out`——这条测试是能
  变红的，不是装饰。

#### Docs

- `docs/DSH-MEMORY-ADAPTERS.md` 重写为「一个包 + 两个实现层 + 一个收件箱」，补上召回配置表
  与被并入的旧包名映射；`docs/ARCHITECTURE.md` 的组件表、两份 README 的定位段与仓库结构
  同步更新。`dsh-hermes-memory` 与 `dsh-memory-discipline` 不再作为并列组件出现。

### Added — 首次引导 + 多 Agent 自助接入

- **`memory_setup` 工具（第六个工具）**：装完插件后的第一次使用不再需要克隆仓库、
  也不需要 `postinstall`（pnpm 与插件市场都会拦），因为 core、`setup/setup.py`、
  `setup/deploy.py`、vault 模版本来就在 npm 包里——缺的只是一个会调用它们的入口。
  `memory_setup` 默认**只返回计划不写盘**（建/复用哪个 vault、改哪些已存在的指令文件、
  写哪些附属产物、全程本地不上传不联网），同意后才执行：建/复用 vault → 注入托管段
  （时间戳备份 + 原子替换 + 幂等）→ 写 CLI shim `~/.unified-memory/bin/memory[.cmd]`
  → 在 `50-Agent-Context/Agent提交区/前缀登记.md` 登记本端前缀 → `selfcheck`。
- **同意是显式的、可撤回的、不可伪造的**：走 DSH 原生审批通道（`ctx.approval`）时弹窗
  允许才继续，并把授权落盘（`~/.unified-memory/onboarding.json`，记录 vault 与 scope，
  换 vault 需重新授权）；审批被禁用/无应答方时**不会假装同意**，必须显式 `apply: true`，
  且这次**不写授权记录**，下次仍会再问一次。拒绝时一个字节都不写，`memory_status`
  照常可用只是报「未配置」，手动 `setup.py init` 的旧路径仍然有效。
- **多 Agent 共享同一个框架（不是每个人各装一份插件）**：插件只能自动接管它自己所在的
  运行时，其余运行时通过 ①vault 内的协作规则说明（读哪里、写哪里、前缀怎么定）与
  ②稳定的 CLI shim 接入；shim 不依赖 Python 是否在 `PATH`，也不依赖 checkout 路径。
- **`/status` 载荷新增 `agentName`、`agentSource`、`onboarding`**：`agentSource` 取值
  `config`/`env`/`profile`/`fallback`，其中 `fallback` 表示既没配 `agentName` 也没有
  `DSH_PROFILE`（多端会写成同一个前缀，属可见告警）；`onboarding.granted` 按**当前
  vault** 判定，换 vault 即回到未引导。见 [docs/JSON-CONTRACT.md](docs/JSON-CONTRACT.md) §6。
- **`setup/deploy.py` 的前缀解析**：新增 `resolved_prefix()`，`dsh` 读
  `UNIFIED_MEMORY_AGENT`（由插件经环境变量传入，不用 argv），显式 `--agent` 仍最高优先；
  既有 `dsh-` 开头的文件名不做重命名，只用于「认领归属」。
- **文档**：README 新增「装完之后的第一次使用」；`docs/AGENT-EXPERIENCE.md` 删掉
  「npm-only 安装不含 setup 脚本」这一已过时的错误说法；`docs/JSON-CONTRACT.md`
  增补 `memory_setup` 载荷与「无审批通道不伪造授权」的约定。

- **`memory_setup` 的正文不再渲染成 `[object Object]`**：宿主的 `renderText` 只读 `output` 字段，
  而早期实现只返回 `reason`/`plan`/`steps`，界面（和模型看到的正文）就成了 `[object Object]`，
  恰好把这段必须念给用户听的同意文案吞掉。现在每个分支都带 `output`，结构化字段保留不变。
- **`memory init --vault` 覆盖已有配置时会说出被替换的路径**：写入 `vault:` 本来就是
  这条命令的职责（所有运行时都从 `UNIFIED_MEMORY_VAULT` 或 `~/.unified-memory.yaml`
  解析，不看 argv），但原先静默覆盖，等于把一台本来指向正确 vault 的机器悄悄改到别处。
  现在多打印一行 `note: replaced the configured vault A -> B`；行为不变，只是不再无声。

### Fixed — 第三轮复查（代码围栏、登记表列数与路径边界）

- **I1 旧格式清理会被代码块里的标题骗到（数据丢失）**：`_replace_section` 的旧格式扫描按行找
  「标题含关键词」，却不知道 ```` ``` ````／`~~~` 围栏的存在。用户在指令文件里贴一段示例
  （内容恰好含 `## 统一记忆库`）时，扫描会从围栏**里面**开始、到下一个 `## ` 结束，把示例之后的
  正文整段删掉，还留下一个未闭合的围栏。现在先按围栏做逐行掩码，只认围栏外的标题；围栏内的
  内容不会被当作段落边界。围栏只在**同字符且不短于开头**的标记处闭合（CommonMark
  规则），所以在 `~~~` 块里再贴一段 ```` ``` ```` 来引用 Markdown 也不会提前结束。
- **旧格式编号只认阿拉伯数字 + 点**：模板与用户的习惯里还有 `## 第3节 统一记忆库`、`## (1) 统一记忆库`
  这类写法，它们被当成陌生标题留在原地，于是同一次部署里出现「旧段没删 + 新段又插」两份。
  现在 `_LEGACY_NUMBERING` 覆盖 `1.` / `1)` / `(1)` / `第1节` 等变体。
- **前缀登记表的多余列会被压掉**：`registryRow` 固定输出三格，遇到用户加了第四列（例如「状态」）
  的表时，自己那一行会少一格，`在用` 之类的值随之消失，整张表在渲染上也错位。现在按表头的列数
  补齐，已有行里我们这三格之外的单元格原样带过来。
- **登记表的行尾被整体归一化**：以前用 `existing.includes('\r\n')` 选一个全局行尾再拼全文件，
  混合行尾（两台机器都写过）的文件会被整篇改写。现在按行保留各自的行尾，只有新插入的行用
  表头那行的行尾。
- **同前缀的重复行只会更新第一条**：用户手写的表里同一个前缀出现两次时，第二条保持旧内容，
  下个 Agent 读到的是过期信息。现在所有命中的行都改成同一内容；**不删除**用户写的行。
- **vault 路径含 `#` 会写进一个读不回来的值**：读取端按 `#` 截断配置（配置文件本身可手写注释），
  `C:\notes #2` 会被读成 `C:\notes`。`init` / `use` 现在直接拒绝这种路径并说明原因。
- **半成品 vault 会先征求同意、再在第一步失败**：工具侧只探测 `50-Agent-Context` 目录，
  runner 还要求 `上下文索引.md`，同一个问题两个答案。现在共用 `inspectVault()`，工具在征求同意
  **之前**就按同一句话拒绝，不再要一份注定失败的授权。
- **`memory use` 会收下名不副实的「半成品」库**：插件侧按「有没有 `上下文索引.md`」判定，CLI 只
  看 `50-Agent-Context` 目录在不在，于是手工跑一条 `memory use --vault` 就能把 `vault:` 指到一个
  读起来是空的目录，退出码还是 0、还自称成功。现在 `use` 也要求索引文件存在，否则 `SystemExit`、
  不动配置，并提示移走/改名后重新 `init`。
- **`selfcheck` 失败时不说「已指向新 vault」**：`init` / `use` 已经改了配置，但只有 `instructions`
  失败时才追加提示。现在自检失败也追加；`vault` 步骤自身失败时不加（那时配置还没写）。
- **路径带空格时提示里的命令不能直接粘贴**：`planText` 与 `memory use` 的错误提示现在给路径加引号。

### Fixed — 第六轮复查（围栏判定回到 CommonMark 单一口径）

第五轮为了让「制表符缩进的围栏」也能保护引用，把掩码放宽到认 `\t`。复查证明这个放宽改坏了围栏
配对：掩码只能有一份，而且必须和渲染器一致，否则「多保护一点」会变成删得更多。本轮把掩码收回
CommonMark 规则，并补上 info string 的判定。

- **一条 `\t` 缩进的围栏符号能和真围栏配错对，删掉围栏里的正文**：真围栏里的内容行若以制表符
  缩进开头，第二行会被当成收尾，真围栏提前关闭，下面引用的 `## 统一记忆库` 和正文就成了「旧段落」
  被整个替换。现在 `\t` 按 4 列算——缩进代码块，既不开放也不关闭围栏，用户的引用不再被当作旧段落。
- **同一原因造成的误拒与漏拒**：`\`\`\`` / 示例 / `\t\`\`\`` / `\`\`\`` 的末行被读成未闭合围栏，
  本来能正常部署的文件 exit 2；反过来 `\t\`\`\`md` / 示例 / `\`\`\`` 里那行反引号真的开了围栏，
  以前却把受管段落写进代码块、`selfcheck` 还报 ok。现在前者不拒、后者拒绝并点名围栏所在行。
- **HTML 块里的标题和围栏是文本**：`<pre>`/`<script>`/`<style>`/`<textarea>` 与 HTML 注释一直掩到
  各自的结束标记，其他块级标签掩到空行。以前 `<pre>` 里那句 `## 统一记忆库…` 会被当成旧段落替换，
  顺手删掉 `</pre>`，整段受管内容就变成了原样输出——而 `selfcheck` 还报 ok。
- **行尾只认 CR / LF / CRLF**：`str.splitlines()` 还会在 `\x0c`、U+2028、U+2029 处断行，渲染器不会。
  于是「行中」的文字被当成行首的旧标题，后面的正文被删掉。现在按渲染器的三种行尾切分。
- **反引号围栏的 info string 里含反引号时不是围栏**：`\`\`\`md \`x\`` 在 CommonMark 里是普通
  段落，以前当成未闭合围栏而拒绝部署。现在按段落处理，部署照常。
- **收尾行后面带内容时不算收尾**：`\`\`\` 说明` 在围栏里是内容，CommonMark 只允许收尾行后面有
  空格/制表符。以前把它当收尾，围栏提前结束，后面的引用被当成正文扫描——又是一条删用户文字的路。
- **「多认围栏只会少删文本」这句话是错的**（上一轮文档与 CHANGELOG 的心智模型）：多认还会提前
  关闭围栏（删得更多）并误拒部署。文档改成单一口径，并把代价写在明处：缩进代码块里位于行首的
  `## 统一记忆库…` 在 CommonMark 眼里是真标题，会被当成旧段落替换——要引用标题就用真正的围栏。
  每次写入前的 `.bak-<时间戳>` 备份是这条取舍的兜底。
- **登记表里不带反引号的前缀行认不出来**：`| dsh-desktop- | dsh | 旧值 |` 明显是我们那一行，
  但识别只认带反引号的写法，于是追加出第二行、旧行永远留着，下个 Agent 读到过期说明。现在
  `|` 行里的前缀带不带反引号都认，两种写法改写成同一行。

### Fixed — 第五轮复查（空表追加、分裂行尾与未闭合围栏的剩余分支）

- **登记表只有表头、没有数据行时，新行仍会粘在表头后面**：上一轮的补行尾只作用在「数据行」
  数组的最后一行，而空表的那个数组是空的，于是补行尾没有对象，`| --- | --- | --- || \`dsh-…`
  照样被写出去，第二次运行继续漂移。现在补行尾作用在**真正被追加的位置**（数据行数组，或它
  为空时的表头块），表头单独成表也不再粘行。
- **只按 `\n` 镜像读取端不够：路径里带 U+2028 一类字符时本地检查会放行**：Python 的
  `str.splitlines()` 还在 U+2028/U+2029/U+0085/\v/\f 处断行，`memory use` 会把这种路径写成
  两行、退出码 0，之后 `status` 报 `vault structure: MISSING`，而 TypeScript 端只按 `\n` 切分，
  两侧读法不一致。回读校验改成**与 `parse_config` 同一套切分**（先 `splitlines()` 取首行，再
  按 `#` 截断、去引号）。
- **未闭合围栏开在旧标题之前时，受管段落会被写进代码块**：这种输入下找不到旧标题、走追加分支，
  而追加不看围栏状态——用户读到的是一段示例代码，`selfcheck` 还照样报 ok。现在这种情况
  **拒绝部署**，`ValueError` 里点名围栏所在行，`main()` 已把 `ValueError` 渲染成一行
  `deployment error: <文件>: …`，不再让用户猜是哪个文件。
- **制表符缩进的围栏不算围栏，围栏里的引用会被误删**：`^ {0,3}` 只认空格，`\t\`\`\`` 里的
  `## 统一记忆库（示例）` 会被当成真正的旧标题删掉。第五轮为此把掩码放宽成「` {0,3}` 或 `\t+`」；
  这个放宽本身带来更大的副作用，已在第六轮撤回（见上）。
- **没有收尾竖线的表格行会丢最后一格**：`slice(1, -1)` 把「最后一个竖线」当分隔符，末格被
  当作分隔符丢掉，用户写在第四列（例如「状态：在用」）的内容在改写这行时消失。现在只剥掉
  真正存在的收尾 `|`，末格保留。
- **上一轮「第二次运行是逐字节 no-op」的说法不准确**：追加分支为了让用户最后一行的行尾原样
  保留（混行尾文件里改写最后一行会变成全文件 diff），可能留一个结尾空行，下一次运行才把它
  规整掉并稳定下来。现在文档与测试都按「第二次运行后稳定」来描述，不再承诺第一次就等于第二次。

### Fixed — 第四轮复查（未闭合围栏、共享登记表与探测契约）

- **未闭合的围栏会把后面整篇文件删掉（数据丢失，第三轮引入）**：掩码把「围栏开了没关」一路当成
  围栏内，于是旧段落的收尾扫描找不到下一个 `## `，`end` 直接到文件末尾——用户写在该标题之后的
  所有内容都被当成旧段落删掉（第三轮之前的代码会在下一个标题处停住）。现在开围栏的位置会被记下：
  找旧标题时仍信任掩码（不误删围栏里的引用），找收尾时**不信任未闭合的围栏**，宁可多留文本。
- **4 空格缩进的 ``` 被当成围栏（CommonMark 里那是缩进代码块）**：被误判后它下面真正的
  `## 统一记忆库` 被掩掉，旧段不迁移，同一次部署留下两段同名段落。现在围栏只认 ≤3 空格缩进。
- **登记表是文件最后一块且没有结尾换行时，新行会粘在上一行后面**：追加前先补齐上一行的 EOL，
  否则损坏的那行（6 格）会永久留在两台机器共享的表里（空表的情形见第五轮）。
- **单元格里含 `\|` 时登记表会无限增长**：`cellsOf` 按所有 `|` 切分，把 `\|` 这个转义读成两格，
  于是每跑一次就多带一份尾部单元格。现在只按未转义的 `|` 切分，行内容逐字节稳定。
- **表头认不出来时整份登记表被重建（用户正文丢失）**：例如表头带前导空格。现在无法解析的
  文件一律保留原文、在末尾追加我们的表；下一次运行能找到表头，从此原地更新。
- **手写表缺少 `| --- |` 分隔行时，第一行数据被当成分隔行**：我们自己的行因此永远不被改写，
  只在表尾追加一份同前缀的副本，与「同前缀的重复行会一起改成同一内容」的承诺不符。现在只有
  真的存在分隔行才从表头 +2 开始。
- **`SetupDeps.exists` 缺省时会去探真实磁盘**：注释说「没给就当作不存在」，实现却用 `existsSync`，
  于是同一份测试在有 `C:\Vault` 的机器上会走 `use` 分支、静默不再覆盖 `init`。现在缺省即
  「不存在」，`inspectVault()` 也不再带默认探针（调用方必须说明它知道什么）。
- **以引号结尾的 vault 路径同样读不回来**：读取端除了按 `#` 截断，还会剥掉值两端的引号，
  `notes'` 会被读成 `notes`，而原来的检查只挡 `#`。现在改用**回读校验**——按读取端的规则把值
  解析一遍再和原路径比较，一次覆盖 `#`、引号与将来可能变化的解析规则。
- **`selfcheck` 失败详情里的 `?? exit N` 是死分支**：`failureDetail` 只在退出码为 0 时返回空，
  而那种情况已经走成功分支。回退并入 `problem` 的计算，只为让类型自洽，不再读作「有一个
  `exit 0` 的失败分支」。

### Fixed — 第二轮复查（复用路径的配置持久化等）

- **复用 vault 时没有写配置（最重要）**：`init_vault` 是 `~/.unified-memory.yaml` 的唯一写者，而
  复用路径为了不覆盖用户笔记**跳过**了 `init`——于是 `vault:` 从未落盘，`reload()` 解析出来的
  `vaultPath` 仍是空/旧值：五个读取工具继续回「未配置」，成功提示是假的，PATH 包装器（不设
  `UNIFIED_MEMORY_VAULT`）退回 `~/AgentMemory`。自检之所以没报警，是因为它把
  `UNIFIED_MEMORY_VAULT` 钉死在自己的环境里。现在新增 `memory use --vault <path>`：只改写配置文件
  的 `vault:` 行、**不写库内任何文件**（库结构缺失时直接报错并提示先 `memory init`），复用分支调用它。
- **复用探针比 `ensure_vault` 弱**：只看到 `50-Agent-Context` 目录就认定「已初始化」，半成品或旧结构
  也能报「已完成」。现在要求 `50-Agent-Context/上下文索引.md` 存在；只有同名目录时按「不是完整的
  记忆库」失败并提示移走/改名，绝不用 `--force` 硬覆盖。
- **旧格式标题匹配仍是子串启发式**：标题里只要**出现**关键词就算我们的段落，用户自己的
  `## 关于 50-Agent-Context 的结构` 会被连正文一起删掉。现在要求标题在可选编号之后**以关键词开头**。
- **旧格式迁移后再跑一次会重写文件**：迁移路径保留标题前的空行，标记路径会折叠它，于是第二次部署
  仍有 diff 并多出一个 `.bak-`。两条路径现在共用同一个拼接函数，第二次是逐字节 no-op。
- **混合行尾的文件会被整体归一化**：以前先把全文转成 LF、处理完再转回，纯 LF 或纯 CRLF 文件没问题，
  但混合文件（两台机器各写过）会被整篇改写，在用户仓库里显示成全文件 diff。现在拼接直接在原文上做，
  只有插入的托管段落使用文件的主导行尾。
- **前缀登记表被整份重写**：`mergeRegistry` 从解析出的行重新生成文件，用户加的说明文字、多余列
  以及 CRLF 行尾全部丢失。现在只在表内**原地**改自己那一行（同前缀就地替换，新前缀追加），
  其它行、散文、列数与行尾原样保留。
- 文档与注释同步：`planText` 第 1 步按复用/新建分别显示 `memory use` / `memory init`、第 3 步不再
  写死 `memory.cmd`；`JSON-CONTRACT` §6.2 说明复用分支必须持久化配置、「已指向」提示的适用范围，
  以及半成品 vault 的失败约定；`ARCHITECTURE` 的 CLI 列表补上 `use`。

### Fixed — 首次引导的复查修复（代码评审 C1–C3 / I1–I7）

- **C1（数据丢失）托管段落的旧格式清理会吃掉前面的标题**：早期用
  `(?ms)^## .*?(?:统一记忆|Agent提交区|50-Agent-Context)` 找旧段落，`.*?` 会从**文件里第一个
  `## ` 标题**开始吞，只要中间出现过关键词，就把前面那节（例如 `## 0. 全局`）整段删掉，
  而且标记数量校验照样通过（新段落自带标记）。现在只按行找**标题本身含关键词**的那一节，
  只删它到下一个 `## ` 之间的内容。
- **C2（引导永远失败）指向已存在的 vault 时 `init` 必然拒绝**：`init_vault` 在
  `<vault>/50-Agent-Context` 已存在时直接 `SystemExit("vault already initialized … --force")`，
  而 `--force` 会用模版覆盖用户笔记。复用现成 vault 正是 0.8.0 升级与「我已有 Obsidian 仓库」
  的主路径。现在先探测 `50-Agent-Context`，存在就跳过 `init` 直接进入部署，步骤详情写
  `复用已存在的记忆库`。
- **C3（装完仍不可用）五个读取工具依旧报 not configured**：`configured` 是注册时抓的布尔值，
  `reload` 只改配置对象，所以 setup 成功后必须重启宿主才好；而且 `reload` 还挂在
  「有授权记录」这一条件上，走 `apply: true` 的路径永远不刷新。现在工厂按调用时的
  `cfg.vaultPath` 判定，vault 步骤成功即 `reload`。
- **I1 半途失败会静默把机器指到新 vault**：`init` 成功后若 `deploy` 失败，本机默认 vault 已经
  改指向了，调用方却只看到一句 `deploy failed`。现在失败详情末尾追加
  `；注意：本机默认记忆库(vault:)已指向 <path>`。
- **I2 前缀登记表被整表重写**：`buildRegistry` 从头生成，会把其他运行时（`dsh-web-`、手动登记的
  `codex-`）的行全部抹掉。新增 `mergeRegistry`：解析已有 `| \`前缀\` | 运行时 | 说明 |` 行，
  按前缀 upsert 再重排，别人的行原样保留。
- **I3 有授权记录时 `apply: true` 被吞掉**：短路条件只看「已授权」不看 `apply`，于是消息里
  「补写缺失的文件请传 apply=true」照做也没用。现在只有 `已授权 && !apply` 才短路。
- **I4 审批服务抛错会炸出工具契约**：`approval.request` 原先既没判 `typeof` 也没 try/catch，
  服务在调用中途消失就直接抛。现在两者都有，兜底返回计划并说明「未写入任何文件」。
- **I5 shim 只有 Windows 版、且每次重写**：现在 win32 写 `memory.cmd`，其他平台写
  `#!/bin/sh` 的 `memory` 并 `chmod 0o755`；内容与磁盘一致时跳过写入，不制造无意义的 mtime 变化。
- **I6 托管写入会把 CRLF 改成 LF**（含 `.bak` 备份）：Windows 上的指令文件多半是 CRLF，
  一次部署就等于整文件换行符改写，diff 噪音盖住真实改动。现在按字节读写，原文件是纯 CRLF
  就还原成 CRLF。
- **I7 `notConfigured()` 把用户推去读手册**：提示改成第一步就调 `memory_setup`（不带 `apply`
  只出计划），任务书降为手工替代路径。
- **M1 自检形同虚设**：`memory status` 发现结构缺失时仍然退出 0，只看退出码的自检永远通过。
  现在额外匹配 stdout 里的 `vault structure: MISSING` 判失败。
- **M2 相对路径会在宿主的 cwd 里建库**：`memory_setup` 现在要求绝对路径，否则直接返回
  `ok: false` 并说明怎么改，一个字节都不写。
- **M5 `relToHome` 前缀误判**：`C:\Users\bobby` 会被当成 home `C:\Users\bob` 内部路径，
  渲染出 `by/.dsh/AGENTS.md`。现在只在分隔符边界上剥离。

### Fixed — 提交前缀不再硬编码

- **`memory_submit` 把身份写死成 `dsh`**：插件层（`src/tools.ts`）原样调用
  `--agent dsh`，而 core 的 `memory submit` 早已支持任意 agent 名。后果是同一台
  机器上多个 dsh 运行时共用一个 vault 时（桌面端 `desktop`、浏览器端 `web`、
  `tui`、`headless`……）全部写成 `dsh-<时间戳>.md`，既无法按前缀隔离，也追不出
  是哪一端写的；同一个桌面端里 Lead 与 teammate 并行写时同样无法区分。
  现在前缀取自 `agentName` 配置：`config.agentName` → `UNIFIED_MEMORY_AGENT`
  → `dsh-<DSH_PROFILE>` → `dsh`。宿主每次都会设置 `DSH_PROFILE`，因此零配置
  即得 `dsh-desktop` / `dsh-web` 等可辨前缀；不设该变量的环境仍回落 `dsh`，
  升级不会改变既有安装的文件名。
- **配套**：新增纯函数 `buildSubmitArgv`（与 `buildSearchArgv` /
  `buildPreviewArgv` 同构），argv 契约可单测而无需启动 Python core；
  `scripts/drift-check.mjs` 把 `agentName` 与 `UNIFIED_MEMORY_AGENT` 纳入必须
  存在的键，防止将来又退回硬编码。文档同步：`docs/DESKTOP.md` 配置项一节、
  `docs/AGENT-DEPLOY.md` 的 dsh 规则层模板（前缀写 `dsh-<profile>`）。

## [0.8.0] — 2026-10-18

以真实 Obsidian vault（460 条事实 / 20 份 canonical 笔记）为基准做的
正确性、性能与可观测性升级。原有接口全部保持兼容；Python 测试 174 → 198 全绿。

### Fixed — 真实写入格式（最重要）

- **Hermes 方言完全无法解析**：core 只认 `（写入 …｜来源：Agent提交区/x.md）`，
  而 Hermes 实际写入的是 ``（写入 …｜来源：[[Agent提交区/x.md]]，事件 `…`）``
  与 `（来源：[[Hermes会话自动归档/…]]）`。真实 vault 的 460 行里 **0 行**能解析出
  日期/来源，导致按写入时间的遗忘、来源归因、去重全部失效。现由
  `common.parse_stamp()` 统一覆盖两种方言；实测 83/83 条带来源的行全部解析成功。
- **`｜有效至` 历史版本仍被当作当前事实召回**：索引现在把它们标记为
  `superseded`，检索默认不返回；`strip_suffix()` 也会移除
  `事件`/`使用 N 次`/`有效至` 后缀，去重与冲突检测不再被后缀干扰。
- **Forgetter 的 bullet 前缀 bug**：`parse_line()` 保留了 `- ` 前缀，导致
  `memories.line` 永远匹配不上，`importance`/`access_count` 实际从未生效。
- **中文持久主题不受保护**：`PROTECTED_RE` 只有英文关键词，路径/配置/服务器/
  凭据等中文事实会被误遗忘；已补齐中文词表。
- **笔记编辑会清空强化历史与向量**：重建一条笔记时所有行的
  `access_count`/`created_at` 被重置为 0/今天，`embeddings` 也被整批删除，
  迫使付费重新嵌入。现在仅对消失的行清理，保留行的统计数据与向量原样保留。
- **Promoter 的锁内去重从未生效**：比较时一侧带 `- ` 前缀、另一侧不带，
  重复事实仍可能被写两次；现在两侧统一取 bare fact，且同一目标笔记批量写入一次。
- **Digest 游标在写收件箱失败时仍前进**：提炼出的事实会永久丢失；现在写失败
  不推进游标，下次重试。
- **`fts_search` 中文无结果、英文只回文件名**：改为先用记忆行级流排序并返回
  命中行作为 snippet，doc 级 FTS 仅作兜底。

### Added

- **中文 bigram BM25 召回流**：`fts_mem_bigram` 把中文切成重叠 bigram
  （ASCII 词小写），`memory search` 与 `--hybrid` 都能命中“记忆/路径/环境”
  这类 2 字查询；混合检索从 4 路变 5 路。
- **`memory doctor`**：只读健康报告（索引规模、收件箱最老积压、冲突、精确重复行、
  向量覆盖率、图谱边数、OneDrive 冲突副本、孤儿索引库），带 `--json`/`--strict`，
  问题分级 error/warn/info。
- **`memory gc`**：只清理派生数据——孤儿索引库（源 vault 已不存在且超过 N 天）、
  过期 `access_log`、过期查询向量、重建有界图谱、VACUUM；默认 dry-run，
  `--apply` 才执行，`--keep-orphans` 可只做图谱/VACUUM。
- **查询向量缓存**：`query_cache` 复用 7 天内同一查询的向量，重复主题的
  hybrid 检索从约 550ms 降到约 250ms。
- **OneDrive/Dropbox 冲突副本识别**：`note 2.md`、`note-副本.md`、
  `conflicted copy` 不再进入索引；`doctor` 报 error 提示人工合并。
- **时序语义**：`｜有效至` 行索引为历史版本；Forgetter 用 `access_log` 的最近
  访问时间而不是 `updated_at` 计算衰减，最近检索过的事实不会被误降级。

### Changed — 性能与并发

- **有界概念图谱**：旧实现给一行内所有概念两两连边，真实 vault 454 条记忆产生
  206,831 条边、26 MB 数据库；现在每行最多 16 个概念、每个概念最多 8 个邻居、
  全局最多 5,000 条边，实测降到 5,000 边 / 5.5 MB（-79%）。
- **图谱召回改倒排索引**：`expand_search` 从 O(N²) 的“每个直接命中 × 每条记忆”
  改为一次倒排构建，查询复杂度与命中数线性相关。
- **SQLite WAL + busy_timeout=5s + synchronous=NORMAL**：检索/控制台读取不再因
  晋升写入报 `database is locked`。
- **混合检索只在 vault 变化时补向量**：不再每次搜索都调用一次 embedding provider。
- **Token 预算按真实 token 估算**：CJK 1 字≈1 token、ASCII 4 字≈1 token，
  修复旧实现把中文预算放大约 4 倍的问题。
- **上下文注入只注入事实行**：`inject_context.py` 按事实行 + `--max-chars`
  全局预算选取，剥掉写入/来源后缀，避免小预算被标题和散文占满。

### Tests

- Python `unittest`: 197 tests（新增 23 项：Hermes 戳解析、`｜有效至`、访问计数/
  向量跨编辑保留、bigram 检索、冲突副本过滤、图谱上界、查询缓存、GC 孤儿库、
  doctor 错误分级、digest 游标、promoter 去重）。
- 既有后端门禁保持全绿：`npm run typecheck`、`test:js`（421）、`test:node`（21）、
  `setup/tests`（5）。

### Hermes-side pipeline (external, aligned in the same pass)

The live Hermes deployment keeps its own scripts under
`HERMES_HOME/scripts/`. They were aligned to the same hygiene contract in this
release (see `integrations/hermes/README.md`):

- new `memory_hygiene.py` shared by promoter/forgetter/inject/export/status;
- fixed `SOURCE_SUFFIX_RE` so ordinary `（写入 …｜来源：[[…]]）` lines are
  recognised (they were silently skipped by the forgetter);
- forgetter now skips `｜有效至` history, backs up + atomically rewrites, and
  scans only `50-Agent-Context` (not `20-Knowledge` guides);
- auto-versioning backs up before rewrite;
- context injection strips provenance suffixes;
- Supermemory/mem0/OpenClaw exports filter history, 已取代 sections and
  sync-conflict copies;
- `hermes_memory.py` points at current canonical files and searches current
  facts only.

## [0.7.2] — 2026-10-18

适配 DSH `0.2.1-rc.2`（桌面端 44.7.0 附带的运行时）。**插件代码零改动**：上游这一版只在
`dsh-tools`、`dsh-host-webserver`、`dsh-client-ui-slots` 上做加法，本插件用到的
`defineTool`、`ctx.tools.register`、`webServer.register({kind:'exact'})`、`slots.inject`
签名全都没变。同一台机器上被宿主按 peer 范围整体跳过的插件（例如 `dsh-turn-rewind`、
`dsh-vision-toolkit`）是它们自己的声明没跟上，与本项目无关。

### Changed

- `devDependencies` 的 `@deepseek-ai/dsh-tools` / `@deepseek-ai/dsh-host-webserver` 钉到
  `0.2.1-rc.2`，`@deepseek-ai/cordis` 升到 `^4.0.5`（上游把 `~4.0.4` 提到了 `~4.0.5`）。
- `package-lock.json` 重建：CI 走 `npm ci`，锁文件与 `package.json` 不一致会直接装错版本。
  重建是全新解析，顺带把 `vitest` 4.1.11 → 4.1.12、`rolldown` 1.2.9 → 1.2.14、
  `@types/node` 等开发依赖挪到各自 range 内的最新版，属于锁文件的正常刷新。
- `compatibility.dshReleases` 增加 `"0.2.1-rc.2": "compatible"`（`package.json` 与
  `dsh.plugin.json` 两处必须一致，drift-check 会比对）。
- 文档里的「验证目标」统一改为 `0.2.0-rc.2` / `0.2.1-rc.2`：`0.1.5-rc.2` 仍在 peer 范围内，
  但本轮没有复测，因此不再声称「已验证」。

### Added (tests)

- `test/version-sync.test.mjs`：`devDependencies` 钉住的 DSH 版本必须出现在两张兼容表里，
  否则红灯。此前兼容表纯属注释性质，升版后没人检查，声明落后于实际验证也发现不了。
- `test/web-ui-contract.test.mjs`：客户端 bundle 的**真实加载**用例——在 `vm` 里模拟
  `window.__ModuleLoader__`，跑 factory 拿到模块对象，再喂一个 `slots` 桩，断言
  `sidebar.footer.action` 与 `shell.overlay` 两个座位确实被注册、且都拿到 React 组件。
  在这之前只靠正则确认字符串存在，客户端契约变了也看不出来。

## [0.7.1] — 2026-10-13

在真实桌面端上安装 0.7.0 后实测发现的三个问题。**建议从 0.7.0 升级**：其中第一条会让
「已配好 vault 的安装」看起来完全没配置。

### Fixed

- **`vaultPath` 解析与 core 不一致（用户可见）**：插件此前只读自己的 cordis 配置，而 core
  的 vault 解析顺序是 `UNIFIED_MEMORY_VAULT` → `~/.unified-memory.yaml` 的 `vault:` →
  内置默认值。于是「用 `setup.py init` 初始化过、但没在插件里填 `vaultPath`」的安装会出现
  **自相矛盾**：侧边栏控制台正常显示真实数据（437 条记忆 / 364 向量），而 5 个模型工具全部
  回答 `not configured`——控制台与 agent 对同一台机器给出不同结论。
  现 `resolveConfig` 完整复刻 core 的优先级（cordis 配置 → 环境变量 → core 配置文件），
  并导出 `readCoreConfigVault()` 供测试；空字符串不再遮蔽低优先级来源。
- **npm 包缺少 `setup/` 与 agent 模板**：`files[]` 未收录 `setup/*.py` 与
  `integrations/{codex,claude}`，因此 npm 安装的用户**无法初始化 vault**（`setup.py init`
  不存在），也无法拿到 `AGENTS.md` / `CLAUDE.md` 模板——而文档有 12 处引用这些脚本。
  现已全部随包发布（包条目 92 → 99），并新增 `setup/README.md` 说明各脚本用途。
  实测：从安装位置运行 `setup.py init` 可正常建库（8 份 canonical 笔记 + 两份 agent 模板）。

### Changed

- `docs/DEPLOY.md` 新增「§0 你是哪种安装」对照表，说明 npm 安装与 git clone 各含什么、
  `<pkg>` 指代哪个目录，以及 core **无需 pip install**（插件自动把内置 `core/` 加入
  `PYTHONPATH`）。
- `docs/DESKTOP.md` 新增「§4b 插件还附带什么」：列出包内 `core/`、`vault-template/`、
  `setup/`、`integrations/`、`docs/` 的用途与从安装位置直接建库的命令。

### Fixed (tests)

- 降级路径测试改为**密闭执行**：`resolveConfig` 现在会读 `~/.unified-memory.yaml`，使原测试
  在「本机已配 vault」时失败、在 CI 上却通过（典型的环境依赖型测试）。现改为在子进程中以
  空 `HOME`/`USERPROFILE` 运行，任何机器上都成立。

## [0.7.0] — 2026-10-13

DSH `0.2.0-rc.2` / 桌面端适配版本。**兼容性声明修复是必须升级的理由**：0.6.0 在
DSH `0.2.0-rc.2` 上会被宿主整体跳过（工具与路由都不注册）。

### Added — DSH 0.2.0 / 桌面端适配

- **桌面端支持（DeepSeek Harness Desktop）**：新增 `docs/DESKTOP.md`，说明桌面端使用
  **独立的 `desktop` profile**（而非 `profiles/web`），因此 Web 端装的插件在桌面端不可见。
  安装**只能走桌面端自带的插件管理器**：`dsh plugin --profile desktop …` 会被 CLI 直接拒绝
  （`profile "desktop" is managed exclusively by the Electron application`），该拒绝不可用
  命令行绕过（`manageDesktopProfile` 是仅桌面端载体可传的程序化参数，无对应旗标或环境变量）。
  文档另含 `vaultPath` 配置、验证步骤与「安装卡死」的排查手册。
- DSH `0.2.0` 兼容性闸门说明：宿主在**导入插件前**校验其 `@deepseek-ai/dsh*` peer 范围，
  不匹配的组合包会被**整体跳过**（工具与路由都不注册，UI 无任何报错）。该机制与
  `compatibility.json` 精确版本豁免的用法一并记录在 `docs/DESKTOP.md`。
- `engines.dsh` 与 `dsh.manifestVersion` 声明（DSH 0.2.0 起的包清单字段；目前仅声明、
  不参与强制校验）。

### Changed — DSH 0.2.0 / 桌面端适配

- **兼容性声明修正（关键修复）**：`peerDependencies` 中两条 `@deepseek-ai/dsh*` 范围由
  `^0.1.0-rc.6` 改为 `^0.1.0-rc.6 || >=0.2.0-rc.1 <0.3.0-0`。原范围**不匹配** `0.2.0-rc.2`
  （预发布版本不落入上界为 `0.2.0` 的 caret 范围），在 DSH `0.2.0-rc.2` 上会导致插件被静默
  跳过——五个工具与六条 HTTP 路由全部不注册。
- 开发依赖对齐到真实目标版本：`@deepseek-ai/dsh-tools`、`@deepseek-ai/dsh-host-webserver`
  升至 `0.2.0-rc.2`，`@deepseek-ai/cordis` 升至 `^4.0.4`。这些包自带精确锁定的 peer 集合
  （`dsh-llm`、`dsh-agent`、`dsh-ptc-runtime`、`dsh-sandbox` 等），需整套同版本共存。
- `build.mjs` 的进度日志改走 **stderr**：新增 `prepack` 后，构建输出会污染
  `npm pack --json` 的 stdout，使 `audit:package` 以 JSON 解析错误失败。
- 兼容目标文档（`README.md` / `README.zh.md` / `docs/ARCHITECTURE.md` /
  `docs/AGENT-EXPERIENCE.md` / `docs/DEPLOY.md` / `docs/DSH-MEMORY-ADAPTERS.md`）由单一
  `0.1.5-rc.2` 改为「`0.1.5-rc.2` 与 `0.2.0-rc.2` 两条版本线」。
- `dsh.plugin.json` 改为**完全由 `build.mjs` 从 `package.json` 与源码派生**，不再手工维护；
  `entry.inject` 直接从 `src/index.ts` 的 `export const inject` 读取。此前该文件已漂移：
  `entry.inject` 写的是 `['tools']`，而代码实际是 `['tools','webServer']`。
- 更新检查（`src/updater.ts`）新增 **npmmirror 回退**：主源 `registry.npmjs.org` 在国内网络
  经常超时，镜像可用时仍能拿到版本号；镜像也失败时保留既有状态而不是写入「未知」。

### Fixed — DSH 0.2.0 / 桌面端适配

- **七个死测试**：`test/*.test.mjs` 既被 `vitest.config.ts` 排除，也没有任何 npm script 或
  CI 步骤执行，其中两个文件仍在对重构前的 API 断言（`plugin.default`、可选的 `webServer`、
  四个工具、`contextPath`、`memoryUiStatus`），实际 9 项中 7 项失败且长期无人发现。现按当前
  契约重写，并新增 `npm run test:node` 纳入 `npm run check`（排在 `build` 之后，因为它断言的
  是构建产物）。
- `drift-check.mjs` 的工具名清单补上 `memory_preview`（此前只校验 4/5 个工具），并新增对
  `dsh.plugin.json` 的 `compatibility` / `entry.inject` / `client.platform` 的独立复算比对
  （即使没跑构建也能抓到漂移）。
- **版本比较器重写**（`src/updater.ts`）：原实现用 `replace(/[^0-9.]/g, '')` 剥掉预发布标识，
  导致 `0.6.0-rc.1` 与 `0.6.0` 判为**相等**——跑预发布的用户永远收不到正式版已发布的提示。
  现按 SemVer 实现（预发布低于正式版、数字标识符低于字母标识符、短标识符列表更低、
  忽略 build metadata）。
- **`remoteEnabled` 字符串布尔陷阱**（`src/utils.ts`）：原用 `Boolean(value)`，而
  `Boolean('false') === true`——配置文件或环境变量里写 `'false'` 会**静默打开**远程索引。
  现改用 `toBool()`，接受 `1/true/yes/on` 与 `0/false/no/off`，无法解析时回退默认值而非猜测；
  并新增 `UNIFIED_MEMORY_REMOTE` 环境变量支持。
- `sync-check.mjs` 的汇总行把退出码当作问题计数，两条错误会打印「1 issue(s) found」；
  现独立计数。
- CI（`.github/workflows/ci.yml`）补上 `npm run test:node`（排在 `build` 之后），死测试不再
  可能无声复发；`sync:check` 改为 `continue-on-error`（发布中途「已打 tag 未发布」是合法状态，
  不应卡住 CI）。
- `package.json` 新增 `prepack`，使从干净 checkout 发布时必定带上 `lib/` 产物
  （此前无任何 prepare/prepack 脚本，直接 `npm publish` 会发出不含构建产物的包）。
- **CI 的 `npm ci` 修复**：`vitest` 内嵌的 `vite@8` 把 `esbuild` 声明为**可选 peer**
  （`^0.27.0 || ^0.28.0`），npm 11 生成的锁文件因此留下了 26 个 `@esbuild/*@0.28.2`
  平台包、却没有对应的 `esbuild@0.28.2` 本体条目；npm 10（CI 版本）据此判定锁文件不一致，
  报 `Missing: esbuild@0.28.2 from lock file` 并直接失败——这正是上一次 v0.6.0 提交
  CI 变红的原因。现将根 `esbuild` 升到 `^0.28.2`，让根依赖与 vite 的 peer 由同一版本满足，
  悬空条目消失。已用 **npm 10.9.9 实际复现并验证** `npm ci` 通过。

### Notes — DSH 0.2.0 / 桌面端适配

- `dsh.plugin.json` 与 `dsh.compatibility.dshReleases` 在 DSH `0.2.0` 中**已无任何读取方**
  （宿主改读 `package.json` 的 `peerDependencies`）。文件暂时保留以免影响第三方市场读取方，
  但不再作为兼容性权威来源；真实兼容性以 `peerDependencies` 为准。
- `npm run sync:check` 仍会报红：registry 上是 `0.5.2`，本地已打 `v0.6.0` tag 但从未发布。
  这是发布状态事实而非缺陷，`npm publish` 后即消失。

### Added

- **记忆库可视化**：控制台从「四 Tab 列表」改为「搜索 + 四张图」（搜索 / 访问 / 生长 / 构成 / 排行）。
  四张图全部由 core 新增的 `stats` 聚合命令驱动，**一次请求喂满四个 pane**。
  - **访问日历热力图**：按星期×周铺开，颜色深浅表示当日访问量。
  - **记忆生长曲线**：按天累计的记忆总数，带日期跨度标注。
  - **构成环图**：`type` 七类占比，右侧图例带百分比。
  - **访问排行条**：被召回次数 Top-N 横向条形。
  四个图共用**同一条降级路径**：读不到数据时统一显示原因，绝不画出空白图形。
- 记忆库可视化：core 新增 `stats --json` 聚合命令（`core/unified_memory/stats.py`），
  七键载荷 `daily` / `access` / `types` / `importance` / `top` / `span` / `totals`，**全部只读 SELECT**。
- 记忆库可视化：新增宿主读路由 `GET /stats`（第 6 条），**唯一不压平 core 信封**的读路由，
  客户端直接消费 core 的原生七键结构，少一层需要同步的映射。
  契约见 `docs/JSON-CONTRACT.md` §7.2 / §7.4。
- 记忆库可视化：客户端新增纯几何模块 `src/client/charts.ts`（零依赖：日历网格、折线路径、
  环图扇段、条形行），四张图的 SVG 几何全部由它产出，可脱离 React 单测。
- 记忆控制台：浏览器面板从「系统状态窗」改为控制台（当时为四 Tab），
  全部数据来自真实 core 调用，命中词高亮，可切换 hybrid 混合检索。
- 记忆控制台：新增五条宿主 HTTP 路由。读路由 `GET /search`（`q` 必填、`hybrid=1` 可选）、
  `GET /preview`（`view` ∈ pending/recent/forgetting/conflicts）、`GET /note`（`name` 为提交区内文件名），
  写路由 `POST /dismiss`（仅将提交区条目移入 `已处理/`，不删除、不改写）。
- 记忆控制台：core 新增 `note`（读单条提交正文）与 `dismiss`（唯一写命令，提交区条目移入 `已处理/`）
  子命令，新增 `core/unified_memory/inbox.py`；两者沿用统一信封 `{ok, command, data}`，
  并新增 `data.reason` 失败枚举（`invalid-name` / `not-found` / `outside-inbox` / `io-error:*`）。
- 记忆控制台：抽出宿主共享 HTTP 工具 `src/routes.ts`（loopback 判定、方法白名单、`no-store` 头、
  查询参数解码、带字节上限的请求体读取），五条路由复用同一基线。
- P0(U-2): `memory_search` 工具支持 hybrid/format/budget 参数，消除 ARCHITECTURE 文档漂移。
- Phase 1：`memory status/search/preview --json` 机器可读契约（统一信封 `{ok, command, data}`），
  JSON 模式下 vault 派生字段逐条打 `untrusted: true`，文本模式保留 `<memory-data>` 包裹。
  详见 `docs/JSON-CONTRACT.md`。
- Phase 1：`memory_preview` 工具与四个只读治理视图（pending / conflicts / forgetting / recent）。
- Phase 1：中文检索新增 trigram FTS 表（`tokenize='trigram'`，独立于既有 `fts`/`fts_mem`），
  作为 RRF 第四路召回；短于 3 字的 CJK 查询（如 `记忆`）回退到子串扫描。
- Phase 1：`/status` 路由新增只读 `index` 与 `stats` 字段（`memories`/`vectors`/`pending`）。

### Changed

- 记忆控制台：五 Tab（搜索 / 访问 / 生长 / 构成 / 排行）。原「待处理」「库全貌」「系统」
  三个列表 Tab 及其专用样式**已删除**；待处理计数移到「搜索」Tab 的小徽章上
  （悬停提示「31 条待处理」），因为它是控制台里唯一非图形的 pane，
  数字挂在那里才不至于被误读成图表数据。
- P0(U-1): `dsh.plugin.json` 的 version/description 由 package.json 单一事实源回填（build 自动完成），drift-check 硬校验版本一致。
- P0(S-1): CI 增加 Windows 测试 runner 与完整 JS 检查 job（typecheck/drift/sync/vitest/build/audit）。
- Phase 1：记忆面板客户端重构为分组卡片（黑灰白/银系、卡片层次、无裸 JSON）。
- 记忆控制台：`preview` 名字校验强化（提交区文件名白名单 + 解析后路径前缀双重校验），
  读单条提交与移入 `已处理/` 共用同一套校验，避免符号链接把内容带出提交区。

### Fixed

- **记忆控制台（可视修复）**：`Panel.tsx` 的更新圆点用了宿主**从未声明**的 token
  `--dsw-alias-err`，该属性一直是透明——圆点从来就没画出来过。改为宿主真实声明的
  `--dsw-alias-state-error-primary`。
- **记忆控制台（可视修复）**：四张图渲染的 17 个 class 名在 `styles.ts` 里**一条规则都没有**，
  于是排行条的 `<i style="width:96%">` 因 `inline` 元素**同时忽略宽和高**而完全画不出来、
  环图图例退化成项目符号——而当时 **393 个测试与冒烟脚本全绿**。现补齐规则并新增契约测试：
  `test/client-figures.test.ts` 遍历 `Figures.tsx` 渲染的每个 class，要求 `styles.ts` 有对应选择器；
  删掉任一条规则、或新增一个未样式化的 class，都会变红。
- **记忆控制台（正确性修复）**：日历热力图的星期轴原本用的是**数组下标**而非真实星期。
- **记忆控制台（正确性修复）**：日历热力图在**首个日期非法时会级联成 NaN**，让整张图消失
  （只守了逐项的 `at`，没守起点；而起点本身又是"末尾日期"的种子，所以坏一处塌全图）。
- **记忆控制台（正确性修复）**：`stats` 聚合里 `_scalar` 曾用 `except Exception: return 0`
  把真实错误——例如表缺失——静默折成 0。现直接删掉该 `except`：读不到就该报错，不该假装是 0。
- **记忆控制台（正确性修复）**：`loadStats()` 会在 core 侧改键名时画出**一张空图**，
  而 `totals.memories` 仍是非零——用户看到「记忆库是空的」这句他无法自行察觉的谎话。
  现加键存在性检查：七个键缺一即判 `error`，而**齐全的全空数据仍是 `ok`**（真的空库不是错误）。
- 记忆控制台（安全加固）：`POST /dismiss` 的失败语义此前被压平成 `unavailable`——`shapeDismissResult`
  以外层 `ok` 为先决条件，而 core 信封的外层 `ok` 是 `data.ok` 的**副本**（业务拒绝时两层同为 `false`），
  于是「条目已被移走」与「core 不可用」在面板上不可区分。现改为：只要 `data` 存在就按其内容判定，
  仅 `data` 缺失（畸形/非 JSON 输出）才降级为 `unavailable`，失败原因分类得以保留。
- 记忆控制台（安全加固）：`POST /dismiss` 的 argv 曾把 `--json` 放在 `--` 终止符**之后**，
  argparse 把它当作第二个位置参数并以 exit 2 空 stdout 退出，宿主会误判为名字非法而拒绝所有合法提交；
  现改为 `dismiss --json -- <name>`，并保留 `--` 以阻止前导 `-` 的名字被当作 flag。
- 记忆控制台（安全加固）：`POST /dismiss` 的请求体上限按**字节**而非 UTF-16 码元计数
  （CJK 每字符最多 3 字节，用 `.length` 会放过 2–3 倍载荷），并拒绝前导 `-`/`~`、分隔符、`:`、NUL
  及路径穿越形状的名字。
- 修复 `audit-package.mjs` 在 Windows 上的 spawn 失败（经 `process.execPath` 调用 npm-cli.js，不依赖 shell），并豁免 vault-template 归档区 README 占位文档的违禁路径误报。
- Phase 1：`/status` 的 `pending` 计数此前把非有限值悄悄折成 `0`，使「读取损坏」与「确实没有待办」
  不可区分；现与 `memories`/`vectors` 兄弟字段一致——任一计数非有限即整体 `stats` 降级为 `null`。

## [0.5.2] — 2026-09-19

### Fixed

- **The host plugin never applied at all.** `apply` read `ctx.webServer` from
  inside a nested `ctx.inject(['webServer'], ...)` callback, but cordis resolves
  services against the plugin's own declared `inject`, so that read threw
  `cannot get property "webServer" without inject`. The loader failed the entry,
  and none of the four `memory_*` tools nor
  `/api/dsh-unified-agent-memory/status` ever registered. It was invisible from
  outside: the harness booted, no banner appeared, the sidebar button rendered —
  the panel just polled a route that had never existed. `webServer` is now
  declared statically and the route is registered directly, matching the other
  route-registering plugins in this profile.

### Added

- **Loopback-only status route.** The payload carries local filesystem paths
  (vault, python, core) and the harness may sit behind a reverse proxy, so
  non-loopback peers now get 403 and non-`GET`/`HEAD` methods 405.
- **`test/plugin.test.ts`** applies the entry against a context that enforces
  the same undeclared-service guard cordis uses, and covers the tool set, the
  route path, the payload and both guards. It fails against the 0.5.1 code with
  the original error and passes with the fix.

## [0.5.1] — 2026-09-18

### Fixed

- **The client entry is now a Cordis plugin.** `src/client/index.ts` exported
  no `apply`, so the DSH client loader rejected the bundle with
  `invalid plugin, expect function or object with an "apply" method, received
  object` and the harness booted into its "Failed to load plugins" screen. The
  module now declares `inject: ['slots']` and contributes UI from inside
  `apply(ctx)`, which is the shape the client runtime registers.
- **The sidebar trigger actually mounts.** It previously wrote to
  `window.__DSH_SIDEBAR_SEATS__` — a global the harness does not provide — so
  the button never appeared even when the module loaded. It now occupies the
  additive `sidebar.footer.action` seat beside Settings, and skips registration
  cleanly in hosts without a slot registry (headless, mobile shells).
- **Atomic build output.** esbuild results are buffered and published with
  temp file + rename. A profile that installs this package via `link:` with
  live patch reload can no longer observe a half-written `lib/index.js` and
  fail the entry for missing exports.
- **Self-referential `client.inject`.** `dsh.client.inject` listed this
  package's own module id; it now lists nothing, since the bundle loads its own
  client half.
- **Style tag ownership.** `adoptStyles()` gives each `<style>` its own
  instance token instead of removing the first matching tag, so two mounted
  instances (rail and wide sidebar) cannot dispose each other's CSS.
- **Uninstallable dev tree.** `@deepseek-ai/dsh-tools` and
  `@deepseek-ai/dsh-host-webserver` were ranged at `^0.1.0-rc.6`, which spans
  incompatible prereleases: `0.1.0-rc.8` requires peer
  `@deepseek-ai/dsh-llm@^0.1.0-rc.8`, colliding with `0.1.5-rc.2`. `npm install`
  failed with ERESOLVE. `devDependencies` now pin the harness release this
  plugin targets (`0.1.5-rc.2`); the `peerDependencies` ranges stay permissive
  so installs keep resolving against whatever harness the user runs.
- **Corrupt lockfile.** `package-lock.json` had been committed with unresolved
  git merge conflict markers (six blocks, since `0bed915`), so it was not valid
  JSON and `npm ci` refused to run at all. Regenerated from `package.json`.
- **Latent type errors in the tool handlers.** `CoreResult` and `ToolOutput`
  were `interface`s, and TypeScript only infers an implicit index signature for
  object type aliases, so all four `tools.register()` handlers failed
  assignment against the harness contract's `Record<string, JsonValue>`. These
  were never observed because `typescript` was not installed and the build
  swallowed the failure.
- **`sync:check` never checked npm.** It shelled out to `npm view`, which
  cannot be spawned that way on Windows (`npm` is `npm.cmd`, and Node 20+
  rejects a `.cmd` without a shell), and the throw landed in an empty `catch` —
  so the published-version gate always printed "All in sync" while doing
  nothing. It now reads the registry over HTTPS, and an unreachable registry is
  an error rather than a pass. It also no longer calls `process.exit()` after a
  top-level await, which aborted Node on Windows.

### Changed

- `npm run typecheck`, `npm run test:js` (32 tests) and declaration emit now
  actually run; the toolchain they need is installed from the lockfile.
- `exports.types` points at `lib/types/**` again, because those files are now
  genuinely emitted.
- `build.mjs` no longer prints "All checks passed" when declaration emit did
  not run. It reports the skip explicitly, fails under `--strict`/`CI`, and
  asserts that the built client bundle exports `apply`.

## [0.5.0] — 2026-09-15

### Added

- **Drift prevention system**: checks memory structure drift between vault
  template expectations and actual vault layout, with automated correction.
- **In-app update notification**: periodic npm registry check to alert users
  when a new plugin version is available.
- **TypeScript type declarations**: published `.d.ts` bundles alongside the
  compiled output for both host and client entry points.
- **Sync check / pre-push hooks**: prevent version drift between `package.json`
  and `dsh.plugin.json` on every commit and push.

### Changed

- **Migrated from plain JavaScript to TypeScript** — full type coverage across
  host entry (`src/index.ts`), tools (`src/tools.ts`), utilities (`src/utils.ts`),
  and client module (`src/client/`). Build pipeline uses esbuild for both host
  (Node ESM) and client (AMD with ModuleLoader wrapper).
- Hardened the DSH host adapter for DSH `0.1.5-rc.2` / npm `next`: strict
  boolean parsing, bounded and redacted core output, safe degradation when
  optional host capabilities are absent, and disposable HTTP status routes.
- Added a cross-platform, allowlisted deployment helper with preview, atomic
  apply, timestamped backup, rollback, self-check, and lock protection.
- Added public five-Agent experience guidance without local paths, credentials,
  infrastructure identifiers, or session content.
- Updated package boundaries and audit checks so npm dry-runs reject local
  vault, database, session archive, credentials, backup, and log content.
- Bumped `dsh.plugin.json` version to align with `package.json` at `0.5.0`.

### Fixed (DSH STORE compliance)

- Added `dsh.compatibility.dshReleases` with explicit declarations for DSH
  `0.1.5-alpha.2` (unknown), `0.1.5-rc.1` (compatible), and `0.1.5-rc.2`
  (compatible), resolving the "compatibility unlisted" status in the catalog.
- Added `dsh.compatibility.node` range (`>=20`) alongside the existing
  `engines.node` declaration.
- Removed protected `@deepseek-ai/*` package references from
  `dsh.client.inject` in both `package.json` and `dsh.plugin.json`; now uses
  the plugin-owned client module ID (`dsh-unified-agent-memory`) only.
- Versions bumped for DSH STORE fixed-Commit recheck.

### Compatibility

- Primary verification target: DSH `0.1.5-rc.2` / npm `next`, Cordis `4.0.1`,
  Node.js `>=20`. Stable `latest` remains a separately validated boundary.

## [0.3.0] — 2026-08-16

### Added — fused memory architecture (informed by rohitg00/agentmemory & TencentDB-Agent-Memory)

- **`index.py` — memory database (derived copy of the vault)**. Per-vault SQLite
  now holds `memories` (one record per canonical fact line: type / importance /
  status / version / superseded_by / source_agent / created / updated /
  access_count), `embeddings` (Float32 vectors), `access_log`, `graph_nodes` /
  `graph_edges` and `audit`, alongside the legacy `docs`/`fts` tables. Incremental
  rebuild by content digest.
- **`embed.py` — optional semantic vectors**. `memory embed` uses SiliconFlow
  `Qwen/Qwen3-Embedding-4B` (1024 dims) to embed every memory line; API key from
  `SILICONFLOW_API_KEY` or `~/.unified-memory/secrets.yaml`; graceful degradation
  to BM25 when unavailable.
- **`search.py` — hybrid retrieval**. `memory search --hybrid` fuses BM25 +
  vectors + concept graph with weighted RRF, diversifies per note, and caps
  output by a token budget (`--format`, `--budget`).
- **`digest.py` — session summarization (default on)**. Extracts durable facts
  from archived sessions via a lightweight LLM call into the submission inbox;
  cursor-idempotent, `--dry-run` preview, `--off` to disable.
- **`graph.py` — optional concept graph** (ASCII + CJK-bigram co-occurrence)
  feeding the third retrieval stream.
- **Supersession in the promoter**. Replacement cues (“改用/迁移到/instead of”)
  move the superseded old line under a `已取代` section instead of the conflict
  queue; the index marks it `superseded`.
- **Scored forgetting**. `forgetter.py` now uses `importance × (durable floor +
  decay) + access-reinforcement` instead of a plain 90-day rule.
- **Chinese-aware classification** in the promoter (偏好/路径/端口/服务器/规则 …)
  so non-English facts route to the correct canonical note.
- **Canonical filenames aligned to the live vault** (`工具可用性检查.md`,
  `UI审美准则.md`, `Codex-Claude-Hermes协作规则.md`) and the vault template /
  fallback template updated to match.

### Changed

- `core` index/search logic consolidated into `index.py`; `memory.py` delegates
  and keeps its public call shapes (`search_index`, `index_db_for`,
  `update_index`) so the remote server and existing tests keep working.
- **HKMemory SSH recall deprecated and removed.** The external Hermes semantic
  memory provider (`HKMEMORY_SSH_HOST`, `--hk`, the `_hkmemory` SSH bridge) is
  deleted. Its recall role is fully replaced by the fused local hybrid
  retrieval (`search.py`: BM25 + SiliconFlow vectors + concept graph) — the
  same capability the two reference projects provide, but local-first, faster
  and without an SSH/server dependency. The dsh plugin no longer passes
  `--hk`/`noHk`.

## [0.2.1] — 2026-08-15

### Fixed

- `memory search --remote` no longer requires a local vault: a pure remote
  client can query the remote index without any local vault (the local
  fallback still needs one). Reported by Codex review.
- `archive_session.py` appends under the vault file lock so concurrent
  post-turn hooks never drop each other's blocks on the same daily file.

## [0.2.0] — 2026-08-15

### Changed — deployment is now agent-driven (the only supported way)

- **New `docs/AGENT-DEPLOY.md`** — a self-contained deploy task book for DSH:
  full memory rules, per-agent global-instruction specs (dsh / Codex / Claude
  Code / Hermes), write conventions, step-by-step flow, verification checklist
  and pitfalls. On a fresh install DSH reads it and wires every agent itself.
- **`setup.py agents` is deprecated** — scripted writing of global instruction
  files was removed on purpose (each agent's prompt must be tailored to its own
  file format); the command now prints the agent-driven guidance only. The dead
  template/wiring code was deleted.
- **Plugin surfaces deployment guidance**: `memory_status` (and the
  not-configured message) now point DSH to `docs/AGENT-DEPLOY.md` and check the
  vault structure, so a fresh install is self-discoverable.

### Fixed

- **npm package now ships the Python core** (`core/` sources in the tarball).
  `corePath` already defaulted to `<plugin>/core`; previously the tarball did
  not include it, so the four tools failed on a bare npm install. No `pip
  install` is needed for the plugin tools (PYTHONPATH is injected). `.npmignore`
  and a glob-based `files` entry keep `__pycache__`/`.pyc` out of the tarball.
- **npm package ships the full deploy surface**: `vault-template/`,
  `integrations/hermes/` scripts and all docs are now in the tarball, so a bare
  npm install can create a complete vault (`memory init`), run the Hermes-style
  scripts, and resolve the doc links. The agent-driven task book documents the
  npm-only equivalents of `setup.py` (`memory init` / `memory status`).
- Removed stale `pip install unified-agent-memory-core` hints — that package is
  not on PyPI yet; the plugin-bundled core is the supported path.

### Added

- `memory search --remote`: real remote-index client — Bearer-token HTTP query
  against `setup/remote_index_server.py`; falls back to the local index (with a
  stderr note) when unconfigured, unreachable, or the token is rejected.
- `setup/remote_index_server.py`: dependency-free remote index server
  (`GET /health`, `POST /search`, Bearer token).
- `promoter --repair-existing`: conservative canonical hygiene (exact
  duplicates + template placeholders) with automatic backup and `--dry-run`.
- `memory show <doc>`: accept any canonical note under `50-Agent-Context`
  (structured-fact notes) in addition to the built-in ids.
- `integrations/hermes/`: runnable `inject_context.py`, `daily_cron.py`,
  `archive_session.py` scripts (context injection, full daily lifecycle,
  session archiving into `会话归档/`).
- Vault template: `50-Agent-Context/会话归档/` session-archive folder.
- dsh plugin `memory_search`: optional `remote` parameter.

## [0.1.1] — 2026-08-15

### Fixed

- **`file_lock` now prints a one-time "waiting for lock …" notice to stderr**
  while another writer holds the lock, instead of waiting silently for up to
  30 s (the timeout error itself was already clear; the wait in between was not).

### Docs

- **DEPLOY.md: Windows vault-path note** — paths like `/tmp/...` are
  drive-relative on Windows (`C:\tmp\...`); use `C:/...` or `$HOME/...` forms.

## [0.1.0] — 2026-08-14

### Added

- **Dependency-free Python core** (core/): memory init/search/show/submit (local SQLite FTS5 index with <memory-data> output markers), promoter review/apply/auto/adjudicate (classification, dedup, char-bigram conflict detection, file lock + atomic writes, inbox archiving), forgetter (90-day decay, reversible).
- **Vault template** (vault-template/): 7 canonical notes, 提交区 inbox, 情境信息 (pending/conflicts), 记忆遗忘区.
- **dsh plugin** (repo root): memory_search / memory_show / memory_submit / memory_status model tools; graceful degradation when unconfigured; optional sidebar status panel.
- **Integrations**: AGENTS.md (Codex), CLAUDE.md (Claude Code), Hermes hook examples.
- **Setup**: setup.py init/cron/selfcheck; standalone deployment documented (no Hermes required; Hermes dream-cron is just one optional scheduler).
- **Docs**: ARCHITECTURE / DEPLOY (standalone + full mode) / SECURITY; bilingual README.
- **CI**: core unit tests (unittest), gitleaks secrets scan, license check on every push.
