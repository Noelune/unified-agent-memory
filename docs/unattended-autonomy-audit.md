# 无人值守自主运行审计

## 5. 剩余断点全量修复（2026-12-31 追加）

| 断点 | 处置 | 验证 |
|---|---|---|
| TDAI key 过期 | `tdai-gateway.yaml` 的 `llm.*` 切到 Hermes providers.deepseek 的 base URL/key（备份 `.evidence/audit3/backup-tdai/`）；gateway 重启；watchdog 增加 `/health` 业务状态检查并在 degraded 时记录 | 实测 `POST /v2/conversation/add` 后 `llm.ok=1, failed=0`，pipeline task completed |
| Hermes core 分裂 | 用 `p5_cutover.py bind` 生成 p5-0.16.0 wrapper（`memory-p5-20261231-unified.py`），刷新 release/candidate manifest 后 verify 通过；cron job c852c8baab41 script 已切换 | wrapper `--probe` 返回 `ok:true, external_scripts_verified:5`；`p5_cutover verify` `mismatches: []` |
| DSH 自启动 | 新建登录触发计划任务 `DeepSeek Harness Desktop Autostart`（Interactive 当前用户，StartWhenAvailable） | `Get-ScheduledTask` Ready；Trigger=AtLogOn，Action=DeepSeek Harness.exe |
| 未归类积压 | 9 条旧事实迁入 `工具可用性检查.md`；后续 1 条新事实迁入 `工程执行规则.md`（均备份后原子迁移）；`memory sync` 后 doctor issues=[]、unclassifiedLines=0 | doctor：`memories 2654 / vectors 2503 / conflicts 0 / inbox 0 / duplicates 0 / orphans 0`；autonomy `anomalies: []`、`lastCheckResult=检查通过` |
| 升级误报 | `deployScriptPath()` 改为随安装包的 `setup/deploy.py`；手工验证 deploy/registry/vault/shim 后记录 `upgrade.json=0.16.1` | `/status.upgrade.needsAttention=false`，fromVersion=toVersion=0.16.1 |
| 设置卡来源 | `configForms` 快照叠加插件 `/settings` 的 runtime 值/回退/来源；宿主覆盖仍标“宿主配置” | 新增测试覆盖 env/profile 层差异；`/settings.recall` 显示 `always/宿主配置` |

- 本轮代码提交：`b434539`（`src/client/settings-host.ts`、`src/upgrade-boot.ts` + 回归测试），已推送。
- desktop 安装 tarball：`dsh-unified-agent-memory-0.16.1-panel-redo2-b434539.tgz`，sha256 `A68513498E7622EE5F9AC1CEFABE754824C2C4C3496F571A5A5CBD36CB9CA631`；已热更且哈希一致。
- TDAI/Hermes/计划任务备份均保存在 `.evidence/audit3/`。

