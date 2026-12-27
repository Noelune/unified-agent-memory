# 面板优化证据 · R2

基线 `143552e`（#12，对照 `baf15d8`）。按触发频率、随数据量增长的工作量、维护影响降序排列。实测来自本地合成数据或隔离组件探针，不是线上耗时或预估提速。

## 完成状态

- [x] 第 1 项：面板关闭后仍轮询、缓存过期时逐篇读盘。已在提交 `fe7b510` 中完成，并补充状态快照与轮询回归测试。
- [ ] 第 2–14 项：尚未实施；本文件中的证据与候选记录保留为后续优化清单。

## 高频与全量工作

1. **已完成｜性能｜面板关闭后仍轮询，缓存过期时逐篇读盘。** `src/client/Panel.tsx:485`、`src/client/store.ts:190`、`src/client/store.ts:141`、`src/client/store.ts:35`：侧栏按钮挂载即轮询，上次请求结束 10 秒后再发，与面板开关无关。`src/index.ts:161`、`src/index.ts:197`、`src/index.ts:239`：30 秒缓存未命中才调用核心。`core/unified_memory/app/system.py:269`、`core/unified_memory/app/system.py:274`、`core/unified_memory/infra/store/search_index.py:195`：更新索引后又枚举文件计数；64 篇未变笔记实测枚举 2 次、读取 64 篇、重建 0 篇。`bench/panel_bench.mjs:276`：30 组过期后 8 并发，每组仅启动 1 个子进程，整批 P50/P95 为 965.077/1371.666 ms；顺序命中 P50 为 0.070 ms，未启动子进程。实现提交：`fe7b510`。

2. **性能｜空冲突队列也刷新整库索引。** `src/client/Console.tsx:984`、`src/client/store.ts:953`、`src/route-preview.ts:165`：控制台挂载就请求冲突预览。`core/unified_memory/app/query/preview.py:63` 在分派视图前更新索引，`core/unified_memory/app/query/preview.py:118` 的冲突数据却来自队列文件；`core/unified_memory/app/govern/queue.py:246` 逐行解析后才由调用方截取。实测返回 0 条冲突时，仍读取 64/64 篇未变笔记。

3. **性能｜统计按日汇总前取回全部时间戳。** `src/client/Console.tsx:983`、`src/index.ts:749`：非统计页也启动统计命令。`core/unified_memory/app/query/stats.py:87`、`core/unified_memory/infra/store/stats_queries.py:23`、`core/unified_memory/infra/store/stats_queries.py:40`：活跃记忆和访问记录分别全量取回，再在 Python 中逐行分日。单日 10,000 条访问实测转换日期 10,000 次，只返回 1 个日桶；一次统计打开 6 次连接，均进入 `core/unified_memory/infra/store/schema.py:485` 的结构检查。

4. **性能｜从面板设置返回会重取两份数据。** `src/client/Panel.tsx:445`、`src/client/Console.tsx:983`、`src/client/store.ts:1042`、`src/client/store.ts:1226`：设置与控制台互斥挂载，冲突和统计的挂载逻辑不判断已有结果。搜索页连续挂载两次，第二次统计状态已为成功，仍各发 1 次统计和预览请求。`src/client/view.ts:164` 表明摘要确实使用统计总数，重复的是重新加载，不是首次读取本身。

5. **性能｜健康检查对同一批文件多次遍历。** `src/client/Console.tsx:627`、`src/client/store.ts:1355`、`src/route-doctor.ts:188`：进入健康页即运行检查。`core/unified_memory/app/maintain/health.py:77`、`core/unified_memory/infra/store/ledger.py:104`、`core/unified_memory/app/maintain/health.py:110`、`core/unified_memory/infra/vault.py:324`：索引、台账、重复行和未索引检查各枚举一次。64 篇未变笔记实测 `indexed_files` 调用 4 次、`refresh_doc` 调用 64 次；另有 `core/unified_memory/infra/vault.py:326` 的全库递归查找。

## 渲染与重复工作

6. **性能｜单次输入通知多个无关订阅。** `src/client/Console.tsx:556`、`src/client/store.ts:220`、`src/client/store.ts:82`：草稿变化广播给全部监听器。`src/client/store.ts:169` 每次构造新状态对象，`src/client/store.ts:211` 订阅整个面板；控制台及两个数据钩子分别订阅（`src/client/Console.tsx:980`、`src/client/store.ts:1038`、`src/client/store.ts:1222`）。隔离挂载按钮和搜索面板时，输入 1 个字符触发 11 次状态设置，其中 8 个值变更，含按钮和摘要；不是 8 次实际渲染。

7. **性能｜折叠的图表仍按天创建元素。** `core/unified_memory/app/query/stats.py:35`、`core/unified_memory/app/query/stats.py:82` 补齐首末日期之间的空日。`src/client/Console.tsx:966`、`src/client/Console.tsx:970` 无条件挂载折叠区子树，`src/client/Figures.tsx:150`、`src/client/Figures.tsx:179` 对每天计算格子并创建矩形。组件探针传入 1,096 天，未展开即生成 1,096 个矩形元素。

8. **重复工作｜手动刷新连续发布两次加载状态。** 冲突 `src/client/store.ts:1063`、`src/client/store.ts:1045`，统计 `src/client/store.ts:1250`、`src/client/store.ts:1229`，健康检查 `src/client/store.ts:1375`、`src/client/store.ts:1354`：刷新回调先写入加载状态，计数变化后的副作用再写一次。三个钩子分别实测均为 2 次加载通知、1 次请求。

9. **性能｜读取设置时重复同步读配置。** `src/index.ts:803`、`src/route-settings.ts:131`、`src/route-settings.ts:134`：构造当前值和回退值分别解析配置。`src/utils.ts:217`、`src/utils.ts:139` 在缺少显式路径及环境覆盖时同步读文件。空环境、模拟文件缺失时，一次快照实测尝试读取 2 次；显式指定路径时为 1 次。

10. **重复代码｜三套请求有效性判断实现相同。** `src/client/store.ts:752`、`src/client/store.ts:1198`、`src/client/store.ts:1264` 的三个工厂仅名称和类型不同，均以同一布尔状态和释放操作控制结果；冲突、统计、健康检查最终都调用 `src/client/store.ts:761` 的同一判断函数。

11. **重复代码｜设置请求结构校验逐行重复。** `src/route-settings.ts:205` 与 `src/route-settings.ts:228` 起连续 9 行去除行首尾空白后完全一致。`src/index.ts:815`、`src/index.ts:824` 在同一次合法写请求中先解析再应用，两处都校验相同的三项输入。

## 死代码候选

12. **旧预览钩子及其状态写入链。** 对照版本 `baf15d8` 的 `src/client/Console.tsx:537` 曾在健康页调用 `usePreview`；现版 `src/client/Console.tsx:626` 复用父级冲突数据。`src/client/store.ts:781` 已无生产调用，`src/client/store.ts:280`、`src/client/store.ts:298` 的写入仅由该钩子触发。`src/client/store.ts:951` 的冲突加载仍在用预览接口，接口本身不在候选内。

13. **仅测试调用的客户端读取函数和搜索模拟器。** `src/client/store.ts:829` 的 `loadNote` 仅见 `test/client-store.test.ts:261` 等 3 处测试调用；实际展开文档走 `src/client/Console.tsx:537` 的 `loadDoc`。`src/client/store.ts:591` 的 `runSearchSequence` 仅由 `test/client-store.test.ts:519` 调用；生产搜索走 `src/client/store.ts:691` 的 `useSearchRun`。两者与第 12 项钩子均未进入严格构建的客户端产物，影响是源码维护而非包体积。

14. **未调用的日期截取函数。** `core/unified_memory/app/query/stats.py:31` 的 `_day` 只有定义；`core/unified_memory/infra/store/stats_queries.py:30`、`core/unified_memory/infra/store/stats_queries.py:45` 两条分日路径均调用 `core/unified_memory/infra/store/stats_queries.py:15` 的同名实现。
