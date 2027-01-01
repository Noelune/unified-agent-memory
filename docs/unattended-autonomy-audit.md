undefined

## 6. 2027-01-01 拉取安装 0e0a2b0 与凭据恢复

- 从 GitHub 快进 `feat/panel-redo2` 到 `0e0a2b0`（含 `b2a2ac7`、`0e0a2b0`），`npm run typecheck`、`npm run build` 通过。
- 打包并安装 `dsh-unified-agent-memory-0.16.1-panel-redo2-0e0a2b0.tgz` 到 desktop profile；安装后 `lib/client-ui.js` 与仓库构建产物哈希一致。
- 新 core 已同步到生产 `corePath`，刷新 p5 release/candidate manifest，并重新生成、更新 Hermes 统一 wrapper；`--probe` 返回 `ok:true, external_scripts_verified:5`。
- 首轮生产 catchup 失败，定位为 SiliconFlow embedding 凭据失效（HTTP 401），不是新代码回归。替换凭据后（备份在 `.evidence/audit3/backup-siliconflow/`）同步更新了统一记忆与 TDAI embedding 配置；TDAI gateway 重启后 `/health` 返回 `status=ok`。
- 凭据恢复后 `memory sync` 补齐 20 条向量；生产 catchup 恢复为 `retry ok · vectors ready`，`failed=false`。
- 清理了 5 条待核冲突（其中 1 条为旧值已不在 canonical 的过期传播项）与 1 条 inbox；10 条 Hermes 归档碎片迁入 `工具可用性检查.md` 的「未归类迁移 2027-01-01」小节（迁移前备份）。
- 最终生产验收（端口 51313）：`doctor.ok=true`、`issues=[]`、`conflicts=0`、`inbox=0`、`duplicates=0`、`orphans=0`、`unclassified=0`、向量 `ready` 且覆盖 2314/2314；autonomy `anomalies=[]`、`lastCheckResult=检查通过`、`state=idle`；升级 `needsAttention=false`。
- 本轮只执行了 `typecheck`、`build`、安装和生产验证，未重跑全量 JS/Python 测试；新提交自带说明中已记录全量测试并非全绿。
