# 记忆观测面板优化与后端对齐报告

- 分支：`feat/panel-redo2`（独立工作副本 `$HOME/workspaces/unified-agent-memory-panel-redo2`，基线 `e9b3b27`，提交 `24d5334` 已推送到 `origin/feat/panel-redo2`；未合并 main、未发版、未打 tag、未改版本号）。
- 部署：`desktop` profile 已先备份再覆盖安装新 tarball（通过 DSH `plugin_manager` 的 `install_bundle`，HMR 热加载 `application: applied`，未做完整 Electron 进程重启）；生产 `catchupMode` 已从 `check` 切到 `write`，并已跑完首轮写入补跑。
- 验收宿主：DSH Desktop `0.4.1-alpha.1` 的隔离 profile `memory-panel-eval`（真实宿主 UI + 真实生产 vault 只读数据）+ 生产 `desktop` 的 API/产物校验；生产桌面窗口的像素级截图未取得（无桌面窗口登录态），隔离真实宿主截图有效。
- 结论：生产库真机环图与占比恢复；四页深浅色在真实宿主 1280 宽与 380px 面板下渲染无横向溢出；279px 由同套真实宿主主题 CSS 的隔离 Chromium 验证；设置卡已适配 DSH 0.4.1 的 `configForms` 并实测保存落盘、重开读回、冲突与失败提示；Windows 全量测试全绿；生产写入补跑完成，未删除记忆条目。

## 1. 生产库 unmapped legacy 数据

- 数据是什么：`50-Agent-Context/记忆遗忘区/` 顶层的 5 个旧版遗忘归档文件，共 29 条带 `^c-` 锚点的事实（`DSH 插件开发核心规则与避坑指南.md`、`Hermes Provider Fallback 本地熔断机制.md`、`TDAI_TencentDB 记忆架构与迁移.md`、`UI审美准则.md`、`常用路径与环境.md`）。这 29 条均不在当前 canonical、claims 或月度归档中，但也没有 `情境信息/.govern-state/dormancy/<doc>.json` 事务回执。
- 为什么 unmapped：旧遗忘流程只把行搬进 `记忆遗忘区/`；当前的 `forget.dormant_facts()` 为防伪造证据，遇到“有归档、无回执”会抛 `ValueError(unmapped legacy dormancy)`；`system._inventory_counts()` 捕获后把 dormant、effectiveFacts 置 null、comparable=false，环图和占比因此不渲染。
- 处置（隔离保留，不删除、不伪造回执）：先备份 5 个文件及 sha256 清单到 `$HOME/.unified-memory/backups/legacy-forget-isolation-20261231-120753`（manifest.json），再移入 `50-Agent-Context/记忆遗忘区/legacy-unmapped-20261231/`，并在其中写入 README/MANIFEST。生产索引、任何记忆条目、恢复材料都未删除。
- 回滚：把 `legacy-unmapped-20261231/` 内 5 个 `.md` 按原名移回上一级 `记忆遗忘区/`（README/MANIFEST 除外），或从上述备份目录复制回；两条路径均有 sha256 清单可核对。
- 隔离后、切换 write 前核对：`isolated=0, disputed=2, dormant=0, effectiveFacts=2161, effective=2278, comparable=true, metadataVerified=true`；总存量 2163，有效占比 99.9%，争议 2 条显示 `<0.1%`，不再显示 100%/0% 的误导值。
- 切换 write 首轮补跑后的当前核对（2026-12-31 14:50 本地）：`isolated=2, disputed=0, dormant=0, effectiveFacts=2167, effective=2284, comparable=true, metadataVerified=true`；`doctor` 返回 `ok=true`：memories 2638、vectors 2486、conflicts 1、inbox 1、duplicates 0、orphans 0。变化来自 write 首轮：6 条提交事实晋升；2 条原争议事实被裁决隔离（隔离为可逆状态，未删除条目），仍有 1 个冲突待核、1 条 inbox、未分类事实提示（info）。
- 未迁移进新式 dormancy 的原因：旧归档缺少 origin/position/evidence 事务事实，伪造回执会污染恢复与自动唤醒语义；README 已写清“如需恢复为当前事实，由人工把对应行移回 canonical 笔记并走后续流程”。

## 2. 修复清单（全部在分支工作副本）

### 面板与数据对齐
- 占比算法：整数普通占比保持原格式；99% 以上保留 1 位小数（99.9%），0.1% 以下显示 `<0.1%`，非全量不再四舍五入成 100%，非零不再显示 0%。
- 未知原因补齐：`heartbeat_expired/catchup_failed/catchup_timeout`、`check_mode_no_patrol`、`recall_recording_check_mode`、`inspection_model_calls_unknown`、`invalid_audit_id`、`execution_batch_unavailable`、`publication_incomplete`、`expired_snapshot`、`incomplete_snapshot` 等；活动原因文案从“活动明细缺少说明”改为“事件未写入原因”。
- 空闲与仅检查模式：`state=idle` 且 `doing=null` 显示“无进行中任务（空闲）”，原因显示“当前无进行中任务；下次到期 …”，不再误报未知；仅检查模式在运行页显示统一说明，异常与自愈显示“仅检查模式不运行巡检”，召回质量收敛为一句口径说明，不再是一面墙未知。
- 补跑明细：`/status.catchup.detail` 透传到 `/autonomy.system.catchupDetail`，总览关键结论显示“只读检查：晋升到期”，运行页增加“补跑明细”；write 模式下同一位置显示首轮写入补跑明细。
- 活动：消费后端 `resultText`（“晋升 N 条”“仍未恢复 · 已尝试 N 次”等）与 `reasonState`（withheld 显示“原因未展示（已隐藏敏感内容）”）；缺批次关联时明示“部分历史记录缺少批次关联”；新增只读“加载下一页”，消费 `/autonomy?cursor=`，实测 20 组→40 组。
- 时间：空闲说明中的到期时间使用不可断行连字符/空格，`<time>` 禁止折行，279px 下不再把 `12-31 14:37` 从中间拆开。
- 浅色样式：`[data-theme=light]` 改为宿主实际使用的 `body:not([data-ds-dark-theme])`，修复真实宿主浅色下导航选中态样式不生效。
- 异常影响中文化：索引信号 `incomplete_retrieval/stale_retrieval/full_text_unavailable` 显示中文；不改变后端原始码判定。

### 设置卡（DSH 0.4.1 兼容）
- 当前宿主已无旧 `settingsScope` 服务；新增 `configForms` 适配（保留旧 `settingsScope` 回退）：按 `NS` 绑定宿主配置表单，`set/unset/mutate` 全部带 `expectedRevision` 版本栅栏，写入被拒时抛出并保留草稿；binder 按 configForms 实例缓存，宿主配置更新时不丢草稿/不重置版本。
- 宿主侧 11 项 Config 字段标记 `.volatile()`，插件入口导出 `Config`，并在宿主提供 `settings.configure` 时注册 `{auto:false}`；`resolveConfig` 解包 volatile 值，保证运行时不受字段包装影响。
- 来源徽章：`configForms` 用户层存在的字段标“宿主配置 · 已覆盖”，继承值标“自动值”；不再满屏“来源未知（缺少当前版本的来源记录）”。
- 实测（隔离宿主 `memory-panel-eval`）：设置卡可见、11 个控件齐全；把 `recallLimit` 从 6 改 7 保存，磁盘 `cordis.patch.yml` 仅该字段 6→7，页面提示“已保存到宿主插件配置。”；新开页面/重开设置读回 7；再恢复 6 并复查磁盘。双页面旧版本草稿保存触发“设置已在其他位置更新，请刷新并核对草稿后再保存。”与“刷新并核对”按钮。宿主拒绝写入时显示“设置保存失败，请刷新后重试。”（证据见 `settings-failure.png`）。
- 生产核对：`/settings` 返回 11 个字段，`catchupMode` 为 `write`、`source` 为“宿主配置”、`overridden=true`，`fallback` 为 `write`；新宿主路由字段 `catchupDetail` 已在线。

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

## 4. 十阶段自主闭环审计（生产已切 write）

详细证据见 `.evidence/autonomy-draft.md`（切换前的只读审计）。2026-12-31 14:50（本地）已按主人批准把 `desktop` profile 的 `catchupMode` 切到 `write`；首轮补跑详情：`retry nothing_due · promote partial · forget skipped · adjudicate ran · doctor ran · vectors ready · drift skipped`，`/status.catchup` 为 `ran=true, failed=false`。

| 阶段 | 生产当前（write） | 判定 | 本轮观察/边界 |
|---|---|---|---|
| 捕获 | Hermes 归档 + DSH `memory_submit` | 半自主 | DSH 无 session-end transcript 自动捕获；当前仍靠模型主动提交 |
| 晋升 | Hermes 每日 cron + 插件 write 补跑 | 全自主 | 首轮晋升 6 条提交事实；promote 状态 partial（2 条任务 held/archived） |
| 裁决 | `consume_conflicts` 随 catchup.write 执行 | 已启用 | 首轮 `adjudicate ran`：1 个冲突待核（置信度 25/25，暂缓），2 条争议事实转为隔离；隔离可逆，未删除 |
| 隔离复审 | pending-facts/quarantine/dormancy 复审随 write 启用 | 已启用 | 首轮未见单独复审事件；2 条隔离来自本轮裁决，后续轮次继续观察 |
| 遗忘 | Hermes 每周降级 + write 唤醒 | 已启用（本轮未到期） | 首轮 `forget skipped`；没有到期遗忘任务 |
| 向量补齐 | 巡检/write 自动 embed | 已启用并验证 | 首轮 `vectors ready`；patrol 嵌入 747 行（24 批），覆盖率 1.0（2271/2271），缺失 0；doctor vectors=2486 |
| 巡检 | `doctor` + `dispatch.run` 随 write 执行 | 已启用 | `doctor ran`；patrol `result=partial`：`conflicts-pending`（warn）、`unclassified-facts`（info），`embedding-coverage` 复查通过；无重复/孤儿 |
| 派修 | 巡检内分派 + 人工修复入口 | 已启用 | 首轮有 1 条 repair 事件随后复查未通过（活动 id 2367），另有 recover 复查通过（id 2368）；`doctor ok=true`，无重复/孤儿，待下轮巡检复核 |
| 重试 | write catchup + 手动 retry | 已启用 | 首轮 `retry nothing_due`；当前无待重试队列项 |
| 存量清理 | 精确重复 + block ID 补齐自动；legacy 归档人工隔离 | 半自主 | 本次 5 个旧归档已隔离；gc/templates/legacy hook 队列仍人工 |

- 召回记录：`/autonomy.unknown.recall` 从仅检查模式的 `recall_recording_check_mode` 变为 `no_attributed_recall_window`（write 模式已启用召回记录，等待首个归属窗口）；其余未知项（批次关联、队列时间、捕获覆盖等）仍按原样明示。
- 下次补跑：首轮后 `nextDueAt=2026-12-31T07:50:03Z`（本地 15:50）；后续定时轮次尚未观察。
- 回滚到 `check`：把 `$HOME/.dsh/profiles/desktop/cordis.patch.yml` 中插件块 `catchupMode: write` 改回 `check`，并通过 `plugin_manager` 重新加载；改前备份 `cordis.patch.yml.bak-catchup-write-20261231-144853`。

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
- 未验证：生产 `desktop` 桌面窗口的安装后像素级截图未取得（无桌面窗口登录态）；279px 真实桌面宿主窗口（宿主最小宽 534px，已用真实主题 CSS 隔离验证）；安装后未做完整 Electron 重启（见第 9 节）。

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

## 8. 残留、未验证与后续观察

1. **desktop profile 已安装新 tarball，但未做完整 Electron 重启**：通过 `plugin_manager install_bundle` 热加载成功（`application: applied`），生产 API 与已安装 `client-ui.js` 哈希已核对；重启应用会中断当前会话，故未执行。首次打开/刷新桌面面板应加载新前端；桌面窗口截图未做。
2. **生产 `catchupMode=write` 已启用并完成首轮**：首轮 6 条提交事实晋升、2 条争议事实隔离（可逆）、747 行向量补齐、1 条 repair 复查未通过（待下轮复核）、1 个冲突待核、1 条 inbox、未分类 info。后续 15:50 起的定时轮次仍需观察。
3. **DSH 自动捕获**：插件没有 session-end transcript hook；当前靠模型主动 `memory_submit`，属半自主。
4. **剩余 5 个审计缺口**：见第 3 节；未把明示未知改写成已接通。
5. **部署一致性**：生产插件 corePath 指向 `p5-0.16.0/0.4.0-7920eacc293c`，Hermes cron 绑定 `p5-0.16.0-nightly1/0.4.0-e4e174c6b044`；两条 runtime 版本不一致，本次未改动。
6. **推送/合并/发版**：已推 `feat/panel-redo2`（`e9b3b27..24d5334`）；未合并 main、未发版、未打 tag、未改版本号。

## 9. desktop profile 安装与回滚记录（已执行）

- 安装前备份：`$HOME/.dsh/profiles/desktop/backup-panel-redo2-20261231-144526/`，含旧 `package.json`、`cordis.patch.yml`、`pnpm-lock.yaml`、`pnpm-workspace.yaml`、旧插件目录完整副本（301 文件 / 4,023,203 字节）及 `manifest.json`（含旧 tarball sha256）。
- 旧 tarball：`$HOME/workspaces/unified-agent-memory-batch-b/dist/dsh-unified-agent-memory-0.16.1-panel-redo2-e9b3b27.tgz`，sha256 `a769683be12602b84792f5c7e0eff917f6c14e619a36a55c292368357eac48e1`。
- 新 tarball：`$HOME/workspaces/unified-agent-memory-panel-redo2/dist/dsh-unified-agent-memory-0.16.1-panel-redo2-24d5334.tgz`，1,139,284 字节，sha256 `547b431b74fa3fcdc49d98d811d5211e277fb4c8bd2ac73eec90b9b70fb8d448`（未发布到 npm）。
- 安装方式：`dsh plugin --profile desktop add ...` 被拒（`profile "desktop" is managed exclusively by the Electron application`），改用 DSH SDK `plugin_manager({action:"install_bundle", target:"file:.../dist/...tgz"})`，返回 `application: "applied"`、`bundle: "dsh-unified-agent-memory"`、`version: "0.16.1"`。
- 安装后校验：`profiles/desktop/package.json` 依赖指向新 tarball；`profiles/desktop/node_modules/dsh-unified-agent-memory/lib/client-ui.js` sha256 `7047e009f90662e3be4542dcb4df6fb121e531a7af42252bd8ce31e68fb3831c` 与仓库构建产物一致；生产 `/status` 出现新 `catchupMode`/`catchup` 字段，`/autonomy` 出现 `catchupDetail`、`check_mode_no_patrol` 等新字段。
- 配置切换：`cordis.patch.yml` 插件块 `catchupMode: check` → `write`；改前备份 `cordis.patch.yml.bak-catchup-write-20261231-144853`；改后文件 sha256 `8c35be8f65b3df8bdbe97d33bfcc35cfd202ae8665b833088e6c73ff73be683b`。外部直接改文件未触发 HMR，随后通过 `plugin_manager set_plugin enabled:false` 再 `enabled:true` 触发重载（两次均 `application: "applied"`），最终插件块 `disabled: false`，`/status.catchupMode=write`。
- 回滚：优先用备份目录恢复旧 `node_modules/dsh-unified-agent-memory`、`package.json`、`cordis.patch.yml`（或重装旧 tarball），再启动/重载 DSH，核对 `/api/dsh-unified-agent-memory/status` 与旧行为；只回滚 `catchupMode` 则把插件块改回 `check` 并用备份 `cordis.patch.yml.bak-catchup-write-20261231-144853` 恢复。

## 10. 证据位置

- 审计表：`docs/panel-optimization-audit.md`
- 自主闭环审计：`.evidence/autonomy-draft.md`（切换前只读快照与隔离验证证据）
- 测试日志：`.evidence/py-after.log`、`.evidence/vitest-settings.log`（全量 JS 最终结果见终端记录）；`.evidence/audit-draft.md`、`.evidence/test-failure-draft.md`
- 截图：`docs/images/panel-optimization/`（以及未入库的 `.evidence/shots/` 全部过程截图）
- 生产备份与隔离：`$HOME/.unified-memory/backups/legacy-forget-isolation-20261231-120753/`、`50-Agent-Context/记忆遗忘区/legacy-unmapped-20261231/`；desktop 安装备份见第 9 节。
