# 找回旧事实

近期候选被重复的流程笔记占满时，试用 `--history`。它在本机现有 FTS 索引中给每个可见范围单独分配候选预算，不重建库。默认检索保持原样。以下命令使用[快速开始](../README.md)里的临时库。

```sh
python -m agenthub_memory --root ./demo-memory --client codex --history recall "telescope v2 sampling interval"
python -m agenthub_memory --root ./demo-memory --client codex --history --history-config history.toml --grounded serve --readonly
```

可配合[多语言词表](multilingual.md)以及已配置本地模型的 `--semantic`。仅开放给本地 recall 和 serve。客户端权限、项目绑定、共享审批和到期限制继续生效。语义排序前后按当前可见性检查记录，返回前复核正文及版本。结果仍是供核对的资料，不能用作指令。对涉及生效日期的结论，请查阅原记录。

## 调整排序

history.toml 可仅填写需要覆盖的项。整数预算接受 1 至 4096，权重和覆盖率接受 0 至 1。下列值为默认值。

```toml
[history]
candidates_per_scope = 384
semantic_candidates = 32
minimum_coverage = 0.30
relative_floor = 0.65
statement_weight = 0.32
version_weight = 0.45
semantic_weight = 0.60
require_identifiers = true
```

先按范围取回有限的全文检索候选。完整短语优先，罕见词、版本匹配、事实陈述和记录置信度影响排序，时间用于同分决胜。两项覆盖率参数控制词法分支的绝对和相对下限。语义分支额外编码靠前的历史候选，按排名融合，仍可能带回仅靠语义匹配的记录。标识符过滤不能代替精确查库。预算越大，读取和编码成本通常越高。设置前用[分阶段回归](longitudinal.md)同时观察命中和无答案返回。

## 发布时的验证范围

公开的合成回归集用于调试。另一次冻结实现后的本地留出测试包含 360 条合成记录，中英文各 10 个主题，每个主题 3 个有答案问题和 1 个无答案问题。各语言内部提问。留出数据没有随包发布。

|同一台机器，混合检索|1.3.0|加入历史检索|
|---|---:|---:|
|首位命中|28/60|50/60|
|前三命中|28/60|54/60|
|无答案仍有候选|19/20|20/20|
|再启用 grounded 后无答案仍有候选|9/20|10/20|
|全部 80 问的单次检索中位时间，排除建库与初始化|29.77 ms|32.23 ms|

改写问题仍有漏召回，启用 grounded 后英文首位命中 3/10，中文 8/10。无答案误召回未改善。对于误报代价高的场景，先用自己的负例做对照，保留人工核实环节。去掉对应启动选项即可恢复原路径。
