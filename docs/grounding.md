# 证据筛选与冲突裁决

先用 [README](../README.md) 的临时库例子准备一条已审核记录。默认检索仍会返回相关候选。遇到“相关但回答不了”的问题，可以在本机 CLI 或 stdio 服务显式开启额外筛选。

```sh
python -m agenthub_memory --root ./demo-memory --client codex --grounded recall "文档站的插图优先使用什么格式"
python -m agenthub_memory --root ./demo-memory --client codex --grounded serve
```

可与 `--semantic` 组合使用。云端 ChatGPT 客户端不开放此选项。原有可见性和私有会话绑定仍然生效。筛选仅检查已召回的候选，不会补足到指定条数。

| evidence_status | 如何使用 |
|---|---|
| candidate | 查看 untrusted_data 并核对来源，尤其是金额、时间和单位 |
| empty | 没有召回可见记录 |
| insufficient | 候选缺少需要的证据 |
| conflict | 可见范围内发现同键异值，先核实再回答 |
| changed | 检查时记录内容或权限变化，重新查询 |

后四种状态都返回空候选。对结构化的“字段名=值”等记录，同键检查还会扫描当前可见的其他记录，可能增加大型库的读取时间。任一候选出现冲突时，整次筛选都暂停返回正文。自然语言中的任意矛盾无法靠字段比较穷尽。不同数据库的查询也不提供跨库原子快照。

## 自定义证据

在子命令前加 `--grounded --evidence-config evidence.toml`。下例要求每一条候选都含有指定短语，适合限定主题的调用。通用检索可省略 required。

```toml
[evidence]
required = ["文档站"]
typed = true
focus = true
```

typed 检查部分时间、数量、单位和备选项提示，focus 检查部分问题焦点。两者默认开启。完整问题已出现在候选中时，会跳过这两项启发式检查。筛选仍可能误收和漏收，尤其是改写、否定句和不同语言的问法。

## 本机所有者裁决

先备份。在同一个数据根目录运行 `python -m agenthub_memory owner`，每次通过标准输入传一个 UTF-8 JSON 对象。不要带客户端或会话参数。用以下请求获取当前共享记录并逐条核实 ID 与 token。

```json
{"op":"list","space":"global","state":"shared"}
```

只在证据确定后，填入两个不同的 ID 和对应的当前版本。项目库用已登记的项目 ID 代替 global。

```json
{"op":"adjudicate","space":"global","keep":"CURRENT_ID","keep_token":"CURRENT_TOKEN","retire":"STALE_ID","retire_token":"STALE_TOKEN"}
```

裁决在单个事务内检查版本、同键异值与可见受众，保留选中项，将另一项标成过期并记入事件。原文仍留在本地。云端授权、待替换计划或受众不一致需要单独处理。私有会话记录不会由这个命令裁决。查询本身永远不会替你选择胜者。

## 复现一次合成评测

按[检索配置](retrieval.md)准备本地模型，在发行源码根目录运行以下命令。

```sh
python -m agenthub_memory.holdout --fixture tests/fixtures/grounding_holdout.json
```

1.3.0 开发时单独留出的 24 条合成事实各配有原问、改写、无答案问题。本地固定编码器上，混合与筛选后的原问首位命中均为 24/24，改写均为 16/24。无答案问题返回至少一条候选的次数从 24/24 降至 8/24。该样本已公开，后续可用作回归集。评估新策略泛化能力时应另留未参与调参的样本。
