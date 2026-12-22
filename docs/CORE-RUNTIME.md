# Core 独立运行时与核心 CLI

## 1. 运行时与预览

`runtime_layout.py` 没有默认位置，每个命令都必须给 `--root`。

### 独立 launcher dry-run 与 core dry-run 不是同一个能力

- 独立 launcher 的 `--dry-run` 是**隔离副本预览**：把 `50-Agent-Context` 复制到临时目录，在临时 HOME/索引/journal 下运行预览，结束后删除临时目录；它不是 core 自带能力，也不写生产 vault。
- core 的 `promote --dry-run` / `forget --dry-run` 是**核心侧只读预览**：不复制 vault，不写 canonical、`待晋升.md`、冲突队列、journal、索引库、`调度状态.json`、备份或 vault 内任何文件。
- 两者不要混为同一个能力；预览通过不等于生产切换或生产安全。

## 2. 配置：显式路径与优先级

配置文件（`key: value` 小子集）的选择顺序：

1. `--config PATH`（`memory` 的全局选项，也可写在子命令后；`promoter` / `forgetter` / `catchup` 同样支持）
2. 环境变量 `UNIFIED_MEMORY_CONFIG`
3. 默认 `~/.unified-memory.yaml`（旧调用不变）

vault 的选择顺序：`--vault` > `--config` 文件里的 `vault:` > `UNIFIED_MEMORY_VAULT` > 环境变量/默认配置里的 `vault:` > `~/AgentMemory`。

- 选择在**调用时**解析，模块导入时的全局常量不再能覆盖它。
- 显式配置（CLI 或环境变量）是严格的：文件不存在 → `config-missing`；非 UTF-8 或有不是 `key: value` 的行 → `config-invalid`。错误只给文件名和行号，**不回显行内容**（那一行可能就是凭据）。`memory` 新动词以 `untrusted`（exit 3）结束；`promoter` / `forgetter` / `catchup` 也 exit 3。
- 配置里不放凭据。`validate` 对形似凭据的键（`token` / `api_key` / `secret` / `password` …）给出 `secret-in-config` 警告；LLM key 仍走 `SILICONFLOW_API_KEY` 或 `~/.unified-memory/secrets.yaml`。

core 在 vault 外的派生状态（都可用环境变量重定向）：

| 状态 | 默认 | 环境变量 |
|---|---|---|
| 索引库 | `~/.unified-memory/index-<tag>.db` | `UNIFIED_MEMORY_INDEX_DB` |
| 写前日志（journal） | `~/.unified-memory/journal/<tag>.jsonl` | `UNIFIED_MEMORY_JOURNAL_DIR` |
| 重试队列 | `~/.unified-memory/state/queue-<tag>.json` | `UNIFIED_MEMORY_STATE_DIR` |
| hook 队列 | 见 `infra/hookstate.py` | `UNIFIED_MEMORY_HOOK_STATE` |

## 3. 核心 CLI

所有新动词都挂在现有的 `memory` 命令上（`python -m unified_memory.memory`），都支持 `--help`、`--json`、`--config`、`--vault`（`validate` 没有 `--vault`）。

| 命令 | 默认行为 | 写入 |
|---|---|---|
| `memory validate [--strict] [--show-paths]` | 检查配置、vault、journal、claim、重试队列、索引、冲突队列 | 从不写 |
| `memory promote [--dry-run]` | 晋升预览：候选 / 新增 / 取代 / 重复 / 冲突 / 跨文档冲突 / 未分类计数与来源文件名 | 从不写 |
| `memory promote --apply [--sync ADAPTER]…` | review + claim + 晋升 + 归档；`--sync` 在本地提交**之后**运行 post_commit adapter | 锁 + journal + 原子写 |
| `memory forget [--dry-run]` | 遗忘候选计数（索引只读打开） | 从不写 |
| `memory forget --apply [--sync ADAPTER]…` | 把衰减事实移入 `记忆遗忘区/` | 锁 + journal + 原子写 |
| `memory queue` | 重试队列 + 冲突队列（等人工）+ hook 队列 + 中断的 claim | 从不写 |
| `memory retry KEY` / `memory retry --all-due --yes` | 重跑一个条目 / 所有到期条目 | 只写重试队列（+ adapter 自身） |
| `memory maintain archive-handoff\|backfill\|queue-digest\|drift [--apply] [--limit N]` | 归档候选转交与三项附带任务的独立入口，默认只检查 | 仅 `--apply` |
| `memory adapters list` / `memory adapters run NAME` | 列出 adapter 契约 / 运行一个只读 adapter | 从不写 |

`--dry-run` 与 `--apply` 互斥；`--sync` 必须配 `--apply`；`retry` 既没有 key 也没有 `--all-due --yes` 时 exit 2。

### 状态与退出码

| status | exit | 含义 |
|---|---|---|
| `ok` | 0 | 完成 |
| `nothing_due` | 0 | 没有要做的事 |
| `failed` | 1 | 未预期的异常（类型与脱敏后的消息在 `errors`） |
| （用法错误） | 2 | argparse / 参数组合错误 |
| `untrusted` | 3 | 配置缺失或损坏、vault 不存在或未初始化、重试队列损坏 |
| `partial` | 4 | 部分完成：来源因冲突待裁决被保留、归档失败、来源已变化、adapter 失败、LLM 部分失败 |
| `locked` | 5 | 30 秒内拿不到 vault 锁 |
| `unavailable` | 6 | 能力在本运行时不可用：adapter 骨架、无 LLM key 的 queue-digest / drift |

`--json` 输出一行信封：`{"ok", "command", "status", "exit_code", "data", "errors"}`（键排序）。人类可读输出与 JSON 都不含事实正文和凭据；路径会被替换为 `<vault>`、`~` 或 `<path>`，只有 `validate --show-paths` 会打印完整路径。

注意：旧动词（`status`、`search`、`audit`、`decide` …）保持原有行为与退出码；其中 `status` 与 `audit` 会刷新 vault 外的派生索引。

### `promote --dry-run` 的只读保证

预览不写 canonical、`待晋升.md`、冲突队列、journal、索引库、`调度状态.json`、备份或 vault 里的任何文件，也不复制 vault、不“先写后回滚”：

- review 走 `dry_run=True`：跳过 `update_index`，冲突只计数不入队；
- 跨文档冲突改为对已索引笔记的活跃事实做全量扫描（原来靠 FTS 召回，预览时不能刷新索引）；
- 遗忘预览用 `infra/store/readonly.py` 打开索引：没有 `-wal` 时用 `immutable=1`，有 `-wal` 时用 `mode=ro`，没有库则按关键词回退，永不建库；
- 若 journal 有未提交的意图，预览照实报告 `journal_pending_intent: true`，此时计数基于磁盘上的残留，下一次 `--apply` 会先回滚再规划。

测试对 vault、索引目录、journal 目录、状态目录、hook 目录做整目录字节 + mtime + 目录快照，并用旧的写入式 review 作正对照（它会改索引与冲突队列，快照能发现）。

### 写入路径

`--apply` 的 canonical 写入都经过 `infra.vault.apply`：vault 锁 → journal 恢复 → 过期检查/重规划 → journal intent → 逐文件原子写（临时文件 + fsync + rename）→ journal commit。`repair-existing` 额外把整篇笔记备份到 `情境信息/_repair_backup_<时间戳>/`。不走 journal 的只有元数据：`调度状态.json` 的日戳（原子写）、冲突队列（vault 锁 + 去重）、审计日志（哈希链）、重试队列（状态目录锁 + 原子写）。

恢复机制覆盖三类异常：

1. `promote --apply` 现在在 review **之前**回滚未提交的 journal 意图并恢复中断的 claim。原来 review 把残留当作“重复”，什么都不计划，回滚后来源照样归档——事实丢失。
2. `journal.recover` 改为原子、字节一致的还原（原来 `write_text` 在 Windows 上把 LF 写成 CRLF，且非原子）。
3. Windows 上锁持有者的存活探测改用 `OpenProcess` / `GetExitCodeProcess`。原来 `os.kill(pid, 0)` 在 Windows 上不是探测（信号 0 即 `CTRL_C_EVENT`），对已死进程抛出的错误被当成“仍存活”，崩溃留下的锁永远不会被回收。

## 4. 重试队列（`memory queue` / `memory retry`）

每个条目由幂等键 `sha256(kind + 规范化 JSON payload)[:24]` 唯一确定，字段：`key`、`kind`（如 `adapter:tdai-sync`）、`payload`（只放引用：文件名、计数、id，不放事实正文）、`status`、`error_class`、`reason`（脱敏，≤200 字）、`first_at`、`last_attempt_at`、`next_attempt_after`、`attempts`、`max_attempts`。

| status | 来源 | `retry` 怎么处理 |
|---|---|---|
| `retryable` | `transient` 错误 | 退避（5 分钟起翻倍，封顶 6 小时）后重跑；第 5 次失败转 `failed_permanent` |
| `waiting_human` | `needs_human` 错误 | 拒绝，等人工（冲突走 `memory decide`） |
| `failed_permanent` | `permanent` 错误或达到上限 | 拒绝，需重新提交输入 |
| `done` | 成功 | 不再运行；之后同一失败也不会把它重新打开 |

同一输入重复失败只更新一个条目（`attempts + 1`），队列不会无限增长。`memory queue` 只读，并顺带列出它不拥有的队列：冲突队列（`waiting_human`）、待 digest 的 hook 队列、中断的 claim。**没有任何自动裁决。**

## 5. 可选 adapter 契约

core 不 import Hermes / DSH / TDAI / OpenClaw（测试做静态扫描）。外部系统一律是 `app/lifecycle/adapters.py` 里注册的 adapter，每个声明：

- `name` / `version`（自己的契约版本，另有整体 `schema_version = 1`）；
- `mode`：`read_only`（从不写）或 `post_commit`（只在本地写入**已提交**后运行；失败进重试队列，**绝不回滚本地写入**）；
- `timeout_s`：工作线程上的墙钟上限（超时会被报告为 `transient`，但线程无法被强杀）；
- `inputs` / `outputs`：必需的请求键 / 保证的响应键（缺输入或响应越界 → `permanent`）；
- 错误类：`transient` / `permanent` / `needs_human` / `unavailable`；
- 幂等键：`adapter:<name>` + `{version, request}`，已成功的请求不会重发。

| adapter | 模式 | 实现 |
|---|---|---|
| `session-archive-candidates` | read_only | **真实现**：读 `会话归档/` 与旧名 `Hermes会话自动归档/` 日归档里的“候选长期事实”，返回位置与键，不写收件箱 |
| `repair-existing` | read_only | **真实现**：core 自己的 repair 预览（apply 仍是 `promoter --repair-existing`） |
| `tdai-sync` | post_commit | 骨架 → `unavailable` |
| `openclaw-pull` | read_only | 骨架 → `unavailable` |
| `openclaw-ack` / `openclaw-publish` | post_commit | 骨架 → `unavailable` |
| `hermes-side-duties` | post_commit | 骨架 → `unavailable`（TDAI 保活、周一 forgetter 等其余职责） |

`unavailable` 不进重试队列。`adapters run` 只运行 read_only adapter；已实现的 post_commit adapter 只能经 `--apply --sync` 触发。`session-archive-candidates` 仍只列出候选；要将候选交给核心，可运行 `memory maintain archive-handoff --apply`（确定性文件、保留来源、幂等跳过、失败重试），不依赖该只读 adapter。`integrations/hermes/side_duties.py` 仍是隔离入口，可通过显式配置让 Hermes 入口复用已有的 TDAI/OpenClaw 通道。

## 6. backfill / queue-digest / drift 的独立入口

`catchup.run` 把这三项捆在一次运行里；也可分别检查或执行每项维护任务，互不影响：

| 任务 | 检查（默认） | `--apply` | 无 LLM key |
|---|---|---|---|
| `backfill` | 统计缺块 id 的事实行（纯读） | 经 `infra.vault.apply` 补 id，写完成标记 | 不需要 key |
| `queue-digest` | 统计未 digest 的 hook 队列条目 | `digest(source="queue")`，有跳过则 `partial` | `unavailable`，什么都不消费 |
| `drift` | `verify_drift` 检查 | 同上并把可疑项交人工、写 `last_drift` | `unavailable`，**永不报成功** |

LLM 部分失败时 drift 返回 `partial`，不写 `last_drift`。这些入口都不自我调度。使用 `python setup/lifecycle_runner.py --run-maintenance ...` 作为显式单次、零常驻的维护归属入口：依次运行 `archive-handoff` / `backfill` / `queue-digest` / `drift`，复用实例锁、日志、按任务尝试预算和 30 分钟退避；无 LLM key 的 queue-digest/drift 返回 `unavailable`（runner exit 6）且不消费 hook/调度状态。它不注册 Windows 任务，也不是自动触发器。

## 7. 运行时布局（`setup/runtime_layout.py`）

只用标准库，不建守护进程、不建计划任务：

```
<root>/runtime.json                        {"layout": 1, "current", "previous"}
<root>/releases/<版本>-<内容sha256前12位>/MANIFEST.json   每个文件的 relpath / sha256 / size
<root>/releases/<release>/code/unified_memory/…
<root>/releases/<release>/vault-template/…
<root>/config/  state/  journal/  index/  logs/
```

```
python setup/runtime_layout.py install  --root R [--source-repo REPO] [--json]
python setup/runtime_layout.py verify   --root R [--release ID] [--json]
python setup/runtime_layout.py rollback --root R [--json]
python setup/runtime_layout.py status   --root R [--json]
python setup/runtime_layout.py env      --root R [--json]
python setup/runtime_layout.py run      --root R -- validate --json
```

- `install`：复制到 staging → 写 manifest → rename 进 `releases/` → 校验通过才切换 `runtime.json`（原 current 变 previous）。同一份代码得到同一个 release id，重装是空操作。拒绝安装到非空且没有 `runtime.json` 的目录（exit 3）。
- `verify`：重算全部 sha256，缺失、被改、多出的文件都算失败（exit 1）。
- `rollback`：先校验 previous，通过才交换 current / previous。
- `env` / `run`：给出指向该 root 的 `PYTHONPATH`、`UNIFIED_MEMORY_CONFIG=<root>/config/memory.yaml` 等变量，用 `python -S`（不加载 site-packages）运行 core。`install` 从不写配置，配置由操作者自己放进 `config/`，不含凭据。
- 版本号取 `core/pyproject.toml`；manifest 同时记录 `unified_memory.__version__`（`package_version`）。

## 8. 已知限制

- adapter 超时只能报告，不能杀掉线程。
- `retry` 在队列锁外调用 handler，两个并发 `retry` 可能重复调用同一请求；幂等键与 `done` 状态让结果不重复记录，但外部系统可能收到两次。
- 有冲突待裁决的来源每次 `promote --apply` 都会让结果是 `partial`（exit 4），直到 `memory decide` 处理。
- `catchup.run` 仍是旧行为（不论三项附带任务结果都盖日戳）；独立入口不依赖这一行为。
- 回滚把 CRLF 笔记还原成 LF 文本（journal 记录的是规范化后的文本，与 core 正常写入一致）。
- core 的锁与 journal 不覆盖人工编辑、同步或外部脚本。`side_duties.py` 的通用 TDAI/OpenClaw adapter 仍是骨架。
- `memory doctor` 不改 canonical，但会刷新派生 SQLite 索引和 ledger，**不是严格只读命令**。
- `src/test-env.ts` 的 `isTestProcess()` 只保护测试进程（`VITEST`、`NODE_ENV=test`、`NODE_TEST_CONTEXT`），不是生产开关；统一测试隔离层也只约束本仓库测试入口，测试隔离不等于生产安全。
- DSH 插件在未配置 vault 时可能回落到 `~/.unified-memory.yaml`。仓库测试使用统一隔离层；生产 DSH 的只读补跑由独立的 `catchupMode: check` 配置控制。
