# 记忆观测面板优化与后端对齐报告

- 分支：`feat/panel-redo2`（独立工作副本 `$HOME/workspaces/unified-agent-memory-panel-redo2`，基线 `e9b3b27`；未合并 main、未发版、未打 tag、未改版本号、未推送）。
- 验收宿主：DSH Desktop `0.4.1-alpha.1` 的隔离 profile `memory-panel-eval`（真实宿主 UI + 真实生产 vault 只读数据）；桌面 `desktop` profile 尚未覆盖安装，安装/重启/推送均等待主人点头。
- 结论：生产库真机环图与占比恢复；四页深浅色在真实宿主 1280 宽与 380px 面板下渲染无横向溢出；279px 由同套真实宿主主题 CSS 的隔离 Chromium 验证；设置卡已适配 DSH 0.4.1 的 `configForms` 并实测保存落盘、重开读回、冲突与失败提示；Windows 全量测试全绿。

## 1. 生产库 unmapped legacy 数据

- 数据是什么：`50-Agent-Context/记忆遗忘区/` 顶层的 5 个旧版遗忘归档文件，共 29 条带 `^c-` 锚点的事实（`DSH 插件开发核心规则与避坑指南.md`、`Hermes Provider Fallback 本地熔断机制.md`、`TDAI_TencentDB 记忆架构与迁移.md`、`UI审美准则.md`、`常用路径与环境.md`）。这 29 条均不在当前 canonical、claims 或月度归档中，但也没有 `情境信息/.govern-state/dormancy/<doc>.json` 事务回执。
- 为什么 unmapped：旧遗忘流程只把行搬进 `记忆遗忘区/`；当前的 `forget.dormant_facts()` 为防伪造证据，遇到“有归档、无回执”会抛 `ValueError(unmapped legacy dormancy)`；`system._inventory_counts()` 捕获后把 dormant、effectiveFacts 置 null、comparable=false，环图和占比因此不渲染。
- 处置（隔离保留，不删除、不伪造回执）：先备份 5 个文件及 sha256 清单到 `$HOME/.unified-memory/backups/legacy-forget-isolation-20261231-120753`（manifest.json），再移入 `50-Agent-Context/记忆遗忘区/legacy-unmapped-20261231/`，并在其中写入 README/MANIFEST。生产索引、任何记忆条目、恢复材料都未删除。
- 回滚：把 `legacy-unmapped-20261231/` 内 5 个 `.md` 按原名移回上一级 `记忆遗忘区/`（README/MANIFEST 除外），或从上述备份目录复制回；两条路径均有 sha256 清单可核对。
- 生产 API 复核（同一天，隔离宿主与生产插件均读到）：`isolated=0, disputed=2, dormant=0, effectiveFacts=2161, effective=2278, comparable=true, metadataVerified=true`；总存量 2163，有效占比 99.9%，争议 2 条显示 `<0.1%`，不再显示 100%/0% 的误导值。
- 未迁移进新式 dormancy 的原因：旧归档缺少 origin/position/evidence 事务事实，伪造回执会污染恢复与自动唤醒语义；README 已写清“如需恢复为当前事实，由人工把对应行移回 canonical 笔记并走后续流程”。

## 2. 修复清单（全部在分支工作副本）

### 面板与数据对齐
- 占比算法：整数普通占比保持原格式；99% 以上保留 1 位小数（99.9%），0.1% 以下显示 `<0.1%`，非全量不再四舍五入成 100%，非零不再显示 0%。
- 未知原因补齐：`heartbeat_expired/catchup_failed/catchup_timeout`、`check_mode_no_patrol`、`recall_recording_check_mode`、`inspection_model_calls_unknown`、`invalid_audit_id`、`execution_batch_unavailable`、`publication_incomplete`、`expired_snapshot`、`incomplete_snapshot` 等；活动原因文案从“活动明细缺少说明”改为“事件未写入原因”。
- 空闲与仅检查模式：`state=idle` 且 `doing=null` 显示“无进行中任务（空闲）”，原因显示“当前无进行中任务；下次到期 …”，不再误报未知；仅检查模式在运行页显示统一说明，异常与自愈显示“仅检查模式不运行巡检”，召回质量收敛为一句口径说明，不再是一面墙未知。
- 补跑明细：`/status.catchup.detail` 透传到 `/autonomy.system.catchupDetail`，总览关键结论显示“只读检查：晋升到期”，运行页增加“补跑明细”。
- 活动：消费后端 `resultText`（“晋升 N 条”“仍未恢复 · 已尝试 N 次”等）与 `reasonState`（withheld 显示“原因未展示（已隐藏敏感内容）”）；缺批次关联时明示“部分历史记录缺少批次关联”；新增只读“加载下一页”，消费 `/autonomy?cursor=`，实测 20 组→40 组。
- 时间：空闲说明中的到期时间使用不可断行连字符/空格，`<time>` 禁止折行，279px 下不再把 `12-31 14:37` 从中间拆开。
- 浅色样式：`[data-theme=light]` 改为宿主实际使用的 `body:not([data-ds-dark-theme])`，修复真实宿主浅色下导航选中态样式不生效。
- 异常影响中文化：索引信号 `incomplete_retrieval/stale_retrieval/full_text_unavailable` 显示中文；不改变后端原始码判定。

### 设置卡（DSH 0.4.1 兼容）
- 当前宿主已无旧 `settingsScope` 服务；新增 `configForms` 适配（保留旧 `settingsScope` 回退）：按 `NS` 绑定宿主配置表单，`set/unset/mutate` 全部带 `expectedRevision` 版本栅栏，写入被拒时抛出并保留草稿；binder 按 configForms 实例缓存，宿主配置更新时不丢草稿/不重置版本。
- 宿主侧 11 项 Config 字段标记 `.volatile()`，插件入口导出 `Config`，并在宿主提供 `settings.configure` 时注册 `{auto:false}`；`resolveConfig` 解包 volatile 值，保证运行时不受字段包装影响。
- 来源徽章：`configForms` 用户层存在的字段标“宿主配置 · 已覆盖”，继承值标“自动值”；不再满屏“来源未知（缺少当前版本的来源记录）”。
- 实测（隔离宿主 `memory-panel-eval`）：设置卡可见、11 个控件齐全；把 `recallLimit` 从 6 改 7 保存，磁盘 `cordis.patch.yml` 仅该字段 6→7，页面提示“已保存到宿主插件配置。”；新开页面/重开设置读回 7；再恢复 6 并复查磁盘。双页面旧版本草稿保存触发“设置已在其他位置更新，请刷新并核对草稿后再保存。”与“刷新并核对”按钮。宿主拒绝写入时显示“设置保存失败，请刷新后重试。”（证据见 `settings-failure.png`）。

### 测试与 Windows 语义
- 修复 5 处 Windows Python 测试夹具/旧 mock：`provider.log` 与精确字节比较场景显式 LF；`vault_mod.atomic_create` 替代过期 `atomic_write` mock；`test_index` 的 replace 夹具在 Windows 短暂共享冲突时重试夹具自身动作（不吞产品异常）。
- 新增回归：Windows CRLF 重复修复保持 `\r\n`；隔离在子目录的 legacy 归档不再阻塞库存且 dormant=0；占比 99.9%/<0.1%；空闲/仅检查模式文案；`resultText`/`reasonState` 消费；check mode 后端 unknown；`configForms` 版本栅栏/来源适配。

## 3. 前后端对齐审计

完整 88 条审计表见 [panel-optimization-audit.md](panel-optimization-audit.md)。

| 分类 | 修复前 | 修复后 |
|---|---:|---:|
| 真实接通 | 47 | 56 |
| 明示未知（带原因） | 15 | 12 |
| 纯前端 | 15 | 15 |
| 缺口 | 11 | 5 |
| 合计 | 88 | 88 |

剩余 5 个缺口：S6 冷启动失败原因未统一带出；Q6 `hybrid/asOf/limit` 搜索参数未暴露；A5 活动断档 `restartCursor` 无恢复入口；R17 `startedAt/inspectionModelCalls` 等后端字段未全部消费；T25 核心 YAML 与内置默认仍同标“自动值”。

## 4. 十阶段自主闭环审计

详细证据见 `.evidence/autonomy-draft.md`（只读审计报告）。生产部署把 `catchupMode` 固定在 `check`（cutover 安全边界）；`startMemoryCatchup` 只调用 `catchup --check --json`，因此写入闭环在生产不执行；这不是面板打开/关闭导致。隔离临时环境已实测写入模式可跑通 promote/forget/doctor 等链路。

| 阶段 | 生产实际 | 判定 | 授权边界/原因 |
|---|---|---|---|
| 捕获 | Hermes 归档 + DSH `memory_submit` | 半自主 | DSH 无 session-end transcript 自动捕获；Claude/Hermes 有自动链 |
| 晋升 | Hermes 每日 cron（03:01） | 全自主（Hermes 链） | 插件自身 check 模式不写 |
| 裁决 | `consume_conflicts` 仅 catchup.write | 等人/自动未启用 | 需主人批准解除 check 边界；`/decide` 等面板路由为只读 405 |
| 隔离复审 | pending-facts/quarantine/dormancy 复审仅 catchup.write | 等人/自动未启用 | 同一 check 边界；`memory forget --apply` 不调用 `review_dormant` |
| 遗忘 | Hermes 每周降级全自动，唤醒需 write | 半自主 | 降级已自动；dormancy 唤醒未启用 |
| 向量补齐 | 仅手动/patrol | 等人/自动未启用 | 生产 active 2278 中 749 条缺向量；需授权自动 embed |
| 巡检 | 仅 catchup.write `dispatch.run` | 等人/自动未启用 | 生产 doctor snapshot 为 missing_snapshot |
| 派修 | 仅巡检内分派；Hermes 仅 repair-existing | 等人（完整派修） | 无巡检 findings；存量精确重复清理已自动 |
| 重试 | 仅 catchup.write / 手动 retry | 等人/自动未启用 | 生产无 `~/.unified-memory/state` 队列消费者 |
| 存量清理 | 精确重复 + block ID 补齐自动；legacy 归档人工隔离 | 半自主 | 本次 5 个旧归档已隔离；gc/templates/legacy hook 队列仍人工 |

生产切换 `catchupMode=write` 会立即允许自动写入记忆（裁决、隔离复审、向量、巡检、重试），属于需要主人明确点头的授权动作；本次未擅自切换。

## 5. 测试结果（Windows 真机）

| 检查 | 结果 |
|---|---|
| `npm run test:js` | **54 文件 / 1086 项全部通过**（基线 1 项失败） |
| `python -m unittest discover -s core/tests`（`npm run test` 等价） | **1219 项 OK（skipped=2）**（基线 5 项失败；新增 2 项 Windows/legacy 回归） |
| `python -m unittest discover -s setup/tests` | **111 项 OK** |
| `npm run build` | 通过（host/client/utils 产物与声明） |
| `npm run typecheck` | 通过 |
| `npm run test:node` | **41 项全部通过** |
| `npm run audit:package` | `ok: 301 entries (24 required verified)` |

说明：一次与 Python 全量并行的 JS 全量运行出现 3 个 5s 超时，单独重跑全绿；最终结果取无并发争用的完整通过。宿主题 token/对比度自动断言仍因 Node 侧不能解析宿主主题包而条件跳过；深色/浅色验收改用真实宿主渲染（见下）。

## 6. 视觉验收

- 真实 DSH 宿主（隔离 profile、生产 vault 数据、380px 面板、1280×900 视口）：四页浅色/深色共 8 张，`scrollWidth == clientWidth`、无子元素横向溢出；见 `docs/images/panel-optimization/final-realhost-{light,dark}-{overview,activity,library,runtime}.png`。
- 279px 窄宽：用户已说明真实宿主最小宽限制，使用隔离 Chromium + 从本机 DSH app.asar 提取的真实宿主主题 CSS（`base.css`、`design-platform.css` 等）+ 同一套生产数据/同一组件源码；四页深浅色均无横向溢出；导航在 <300px 自动变 2×2，时间不再断行；见 `updated-{light,dark}-w279-*.png`。
- 设置证据：`settings-saved.png`（保存成功、来源徽章、自动值回退预览）、`settings-conflict.png`（双页面旧版本冲突提示）、`settings-failure.png`（宿主拒绝写入失败提示）。
- 修复前对照：`baseline-light-overview.png`、`baseline-light-library.png` 保留在工作证据目录，可见当时的 100% / 0% 误导占比与未知墙。
- 未验证：真实桌面 `desktop` profile 的覆盖安装后截图（待批准安装）；279px 真实桌面宿主窗口（宿主最小宽 534px）。

## 7. 代码减法

先量后删（基线 `e9b3b27` → 当前）：

| 范围 | 之前 | 之后 | 变化 |
|---|---:|---:|---:|
| `src/**/*.ts(x)` | 12827 | 12812 | **-15** |
| `test/**/*.ts(x)/mjs` | 16572 | 16462 | **-110** |
| `core/**/*.py`（含新增测试） | 47079 | 47109 | +30（仅测试） |
| `setup/**/*.py` | 6319 | 6319 | 0 |

- 删除死代码：`src/client/types.ts` 未使用的旧 Status/Stats 类型 -102 行；`src/client/agent-bridge.ts` 无生产调用者、仅测试覆盖的会话 handoff 桥 -194 行（保留 `clientService`/上下文两函数）并删除 `test/client-agent-bridge.test.ts`（-202 行）；`src/client/settings.ts` 已无调用者的旧 HTTP `loadSettings`/`SETTINGS_URL` -29 行及对应测试。合计源码删除约 325 行。
- 新增功能与适配约 310 行（活动游标分页、check-mode/空闲语义、`configForms` 0.4.1 适配、volatile 解包、新测试辅助），因此 `src` 净 -15 行；没有把新增功能复制到多层。

## 8. 残留、未验证与待批准

1. **desktop profile 未覆盖安装**：当前仍用旧 tarball；新代码只在隔离 profile 验证。需要主人批准后备份、打包、安装、重启再验收。
2. **生产 `catchupMode=check`**：自动裁决/隔离复审/向量补齐/巡检/派修/重试仍被授权边界锁住；切换 write 需批准。
3. **DSH 自动捕获**：插件没有 session-end transcript hook；当前靠模型主动 `memory_submit`，属半自主。
4. **剩余 5 个审计缺口**：见第 3 节；未把明示未知改写成已接通。
5. **部署一致性**：生产插件 corePath 指向 `p5-0.16.0/0.4.0-7920eacc293c`，Hermes cron 绑定 `p5-0.16.0-nightly1/0.4.0-e4e174c6b044`；两条 runtime 版本不一致，本次未改动。
6. **推送/合并/发版**：未执行，等待批准。

## 9. desktop profile 安装与回滚预案（批准后执行）

- 现状：`$HOME/.dsh/profiles/desktop/package.json` 将 `dsh-unified-agent-memory` 指到 `$HOME/workspaces/unified-agent-memory-batch-b/dist/dsh-unified-agent-memory-0.16.1-panel-redo2-e9b3b27.tgz`；`cordis.patch.yml` 已有插件配置（`corePath` 为生产常驻 core 副本，`catchupMode: check`）。
- 安装前备份：整目录复制 `profiles/desktop/node_modules/dsh-unified-agent-memory`、`profiles/desktop/package.json`、`profiles/desktop/cordis.patch.yml` 到 `profiles/desktop/backup-panel-redo2-<timestamp>/` 并记录 sha256；同时保留现有 tarball。
- 安装：本分支 `npm pack --pack-destination <临时目录>` 生成新 tarball（不发布），按既有安装方式替换依赖并保留 `cordis.patch.yml` 现有配置；启动 DSH 体检日志、四页真机截图、设置保存回读。
- 回滚：停 DSH → 用备份目录恢复旧插件目录/`package.json`/`cordis.patch.yml`（或重装旧 tarball）→ 启动 DSH → GET `/api/dsh-unified-agent-memory/status` 核对版本 0.16.1 与旧行为。

## 10. 证据位置

- 审计表：`docs/panel-optimization-audit.md`
- 自主闭环审计：`.evidence/autonomy-draft.md`（生产只读快照与隔离验证证据）
- 测试日志：`.evidence/py-after.log`、`.evidence/vitest-settings.log`（全量 JS 最终结果见终端记录）；`.evidence/audit-draft.md`、`.evidence/test-failure-draft.md`
- 截图：`docs/images/panel-optimization/`（以及未入库的 `.evidence/shots/` 全部过程截图）
- 生产备份与隔离：`$HOME/.unified-memory/backups/legacy-forget-isolation-20261231-120753/`、`50-Agent-Context/记忆遗忘区/legacy-unmapped-20261231/`
