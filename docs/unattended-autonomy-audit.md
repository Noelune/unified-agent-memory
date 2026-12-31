# 记忆系统前端对齐与无人值守审计（2026-12-31）

- 审计范围：`unified-agent-memory-panel-redo2`（分支 `feat/panel-redo2`，基线 `912d0b9`）+ 生产 `desktop` profile + Hermes/TDAI 侧只读核查。
- 审计方式：三份只读子审计（前端/后端、运行时、无人值守）+ 生产 API 只读复核 + 修复后的隔离回归与生产热更新验证。原始证据在 `.evidence/audit2/`（`ui-audit.md`、`runtime-audit.md`、`autonomy-audit.md`、`raw/*.json`、复现脚本与输出）。
- 结论：前端没有“空按钮”，但确实存在多条会误导用户的假成功/假失败路径；本轮已修复其中可直接落代码的部分，并完成生产热更新。仍有 4 条非本仓库可自行闭环的人工/结构断点，见文末。

## 1. 已修复的“假运行 / 假成功 / 假失败”

| 编号 | 问题 | 修复 | 回归证据 |
|---|---|---|---|
| R7/UI | 待复审冲突每轮被写成 `repair failed / recheck_failed`，活动页显示“修复失败” | `dispatch.py`：`status=pending and result=ran` 且 action 在 `GOVERNANCE` 时不再发 failed 回执；`decide:暂缓` 仍是唯一裁决记录 | `test_auto_adjudication.test_deferred_conflict_is_not_recorded_as_a_failed_repair` |
| R2 | `catchup --check` 对缺失/未初始化 vault 返回 `complete` + 退出 0 | `catchup._check_due()` 校验 vault 与 `50-Agent-Context`，缺失返回 `error=vault-missing` + `check.result=failed`（CLI 退出 1） | `test_catchup.test_check_mode_fails_instead_of_passing_for_a_missing_vault` |
| R3/UI-05 | 定时补跑运行中 API 报 `state=stale / reason=heartbeat_expired / doing=null` | `catchup-boot.ts` 定时器触发时先把 `nextWake` 推到未来槽位，再启动本轮 pass | `catchup-boot` 新增“hourly pass in flight”测试 |
| R4/UI | 新一轮补跑失败/超时仍沿用上一轮 check，`/autonomy` 把旧 `lastCheckResult` 冒充当前结论 | 失败/超时分支不再继承旧 check；只有本轮 `receipt()` 里合法的 check 才保留 | `catchup-boot` 新增“failure clears previous check”测试 |
| R1/UI | 启动时 `no-vault`/`invalid-mode` 会把补跑调度永久停死，`memory_setup` 后同会话不恢复 | `startMemoryCatchup()` 只在 blocked 检查通过后才置 `started/owner/scope`；`refreshConfig()` 重新调用 `startMemoryCatchup` | `catchup-boot` 新增“starts on a later call”测试 |
| R5 | 设置变更清空 catchup 历史并把下次补跑推迟到 1 小时后 | `refreshCatchupScope(cfg, immediate=true)`：scope 变化时立即 `setImmediate` 触发一次补跑 | `catchup-boot` 新增“kicks an immediate pass”测试 |
| R6 | retry 依赖锁争用返回 `busy` 被吞成 `nothing_due`，检查不拉 partial | `tasks.retry()` 单独统计 busy 并返回 `deferred/partial`；`_jobs_complete` 因此不再视其为完成 | `test_retry_dispatch.test_busy_dependency_is_reported_and_scheduled_not_hidden` |
| R8 | retry 失败后不返回 `next_due_ts`，5 分钟退避被拖到下一次小时轮 | `tasks.retry()` 在有 due 项时用 `retry_deadline()` 重新计算 `next_due_ts`；busy 项取 `now+60s` | `test_retry_dispatch.test_retry_failure_publishes_its_backoff_deadline` |
| UI-01 | 搜索命中“打开”对子目录/知识库笔记必失败（`/doc` 只认顶层笔记） | `vault.resolve_indexed_note()`：按唯一 basename 解析已索引子目录笔记，`memory show` 在顶层失败后回退到它；同名不唯一仍拒绝；`not-found` 文案不再断言“文件不在库里” | `test_show_arbitrary` 新增子目录命中/同名拒绝两条测试 |
| UI-02 | DSH 0.4.1 `.volatile()` 字段只更新引用并发 `loader/volatile-update`，插件运行时仍用 `apply()` 时的旧 `cfg` 快照（设置卡“已保存”但实际不生效） | `apply()` 监听 `loader/volatile-update`，触发 `refreshConfig()` → 重新 `resolveConfig` + `refreshCatchupScope` + `startMemoryCatchup` + 清统计/召回缓存 | `plugin.test` 新增 volatile-update 后 `/status.catchupMode` 变化测试 |
| UI-03 | 设置卡“恢复自动值”在真实宿主语义下必报冲突/失败（宿主把 `unset` 规范成继承值） | `accepted()` 接受两种成功形态：user 键消失，或 user 值等于 base 且 revision 前进 | `client-settings` 新增 host-normalized restore 测试 |
| UI-06 | 写模式空闲时 `system.reason` 被巡检原因“补跑巡检”覆盖，隐藏下次到期 | `route-autonomy` 不再把 patrol reason 填进 live runtime 的 reason；空闲时显示“无进行中任务；下次到期 …” | `route-autonomy` 更新既有断言 |
| UI-07 | 畸形 200（无 scopeId）在解析前清空最后可用快照 | `loadAutonomy` 只在收到有效新 `scopeId` 时重置；无 scopeId 的 200 先交给 `parseAutonomy` 校验 | 既有 polling 测试保留原语义；新增注释与修复逻辑 |
| UI-08 | 活动分页断档会丢弃已加载页 | `ActivityPager.load()` 在 `activity===null` 时保留 `older` 与当前游标，允许重试 | 既有分页测试 + 代码注释说明 |
| UI-10 | 设置卡 `close` 宿主 prop 未接线，“返回面板/取消”永不出现 | `SettingsCard` 消费 `close` prop 并等价 `onClose` | typecheck + 既有卡片测试 |
| R9/UI-09 | 面板直接展示英文内部 token（`promote partial` 等）和英文 scope | `catchupDetailLabel` 与 `SCOPE_LABELS` 中文化写模式补跑明细/异常范围 | `client-autonomy` 更新既有断言 |
| QUERY timeout | 向量召回每次未命中缓存都被 0.12s 超时丢弃（实测供应商 0.27–0.32s），`/search` 与 recall 全部退化为词法且显示 `query_unavailable` | `QUERY_TIMEOUT_S` 0.12s → 1.0s（~3x 余量，仍远小于 8s 召回/15s 批处理预算）；`test_hot_path` 改为断言 `[0.5, 2.0]` | `test_hot_path` / `test_embed_circuit` |
| 面板搜索 | 面板从未请求 `hybrid=1`，且宿主 hybrid 结果字段 `line` 被 `snippet` 校验拒绝；实际一直是本地 FTS | 客户端 `runSearch` 固定带 `hybrid=1`；`normalizeSearchResults()` 统一 `line`→`snippet`，宿主与客户端共用 | `route-search` / `client-store` 新增 hybrid payload 测试 |

## 2. 生产闭环操作（本轮实际完成）

- 生产 DSH 已于 15:00 重启（用户操作），端口 `52360`；修复后的包通过 `plugin_manager install_bundle` 热更新（`application: applied`），已安装 `lib/client-ui.js` 与仓库构建产物 sha256 一致。
- 修复后 catchup 于 16:00:17 真实执行：`retry nothing_due · promote skipped · forget skipped · adjudicate skipped · doctor ran · vectors ready · drift skipped`；`system.reason=null`，未再误填“补跑巡检”。
- 冲突 `cfe93fc8114c8d33` 由 Agent 用 `memory decide … 并存` 裁决（理由写入裁决日志），`事实冲突待裁决.md` 归零；残留提交 `dsh-desktop-20261228-170558-01.md` 通过 `memory promote --apply` 归档，`preview pending` 归 0。受影响文件备份在 `.evidence/audit2/backup-conflict/`。
- 生产向量：15:00 后新增事实已自动补齐；本轮裁决后又出现 2 条缺向量，由下一轮 DSH catchup 自动补齐（write 模式自动 embed 已启用）。

## 3. 仍未闭环的结构性 / 人工断点

1. **TDAI 记忆网关 LLM key 已过期（外部凭据）**：`/health` 为 `degraded`，`llm.failed=2`，自 2026-12-27 起 L1/L2 提取连续失败；Hermes `tdai` duty 只看 HTTP 接收成功，因此每日任务仍显示 `ok`。需要人工到 OpenCode 控制台换 key 并重启网关；同时建议把 watchdog/bridge 改成检查 `/health` 业务状态，避免再出现假成功。这是本轮发现的唯一“看似正常实则全程空转”的外部链路。
2. **Hermes nightly core 与 DSH core 分裂**：Hermes cron 仍绑 `p5-0.16.0-nightly1/0.4.0-e4e174c6b044`（83 个模块，缺 adjudication/retry/patrol/dispatch 等 17 个新模块）；DSH 用 `p5-0.16.0/0.4.0-7920eacc293c`（与仓库 100 个模块一致）。建议把 Hermes wrapper/binding 切到同一 release，并统一 `catchup.mode` 语义与锁。
3. **无人启动依赖**：DSH 桌面无登录自启动；Hermes_Gateway 仅登录触发。DSH 关闭时小时级 catchup/patrol/embed/retry/自动裁决停止，Hermes nightly 又没有这些模块。建议给 DSH 增加登录自启动，或给 Hermes 增加小时级 catchup（使用同一 release）。
4. **9 条未归类事实仍待归类**：`review-classification` 目前只检测不迁移，导致 doctor/patrol 永远 partial（连同 2 条信息级 issue）。建议由 Agent/人工逐条归类或扩展 `CATEGORY_RULES`，或把该 backlog 从 partial 判定中单列并加通知。
5. **升级 reconcile 常驻误报（P1）**：`upgrade.needsAttention=true` 因 `corePath/../setup/deploy.py` 在候选 release 目录不存在而永远失败；CLI shim 实际正常。建议改从插件安装根查找 deploy 脚本，或去掉自定义 `corePath` 覆盖。

## 4. 验证与证据

- 本轮回归：JS 全量 54 文件 / 1086 项通过（`.evidence/audit2/test-js-final.log`）；Python core 全量 1226 项 OK（skipped=2，`.evidence/audit2/test-core-final2.log`）；`typecheck` / `build` / `test:node`（41 项） / `audit:package`（304 entries）通过。定向回归覆盖 `test_hot_path` / `test_embed_circuit` / `test_auto_adjudication` / `test_retry_dispatch` / `test_show_arbitrary` / `test_catchup` / `test_architecture`。
- 架构预算回归通过：`tasks.retry` / `dispatch._patrol` 抽出小 helper，未再触发 function/top-level-def 上限。
- 生产 API 原始快照与子审计报告：`.evidence/audit2/{raw/*.json,ui-audit.md,runtime-audit.md,autonomy-audit.md}`。
