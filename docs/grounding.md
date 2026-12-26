# 证据筛选与冲突裁决

先用 [README](../README.md) 的临时库例子准备一条已审核记录。默认检索仍会返回相关候选。遇到“相关但回答不了”的问题，可以在本机 CLI 或 stdio 服务显式开启额外筛选。

```sh
python -m agenthub_memory --root ./demo-memory --client codex --grounded recall "文档站的插图优先使用什么格式"
python -m agenthub_memory --root ./demo-memory --client codex --grounded serve
```

可与 `--semantic` 和 `--history` 组合使用。云端 ChatGPT 客户端不开放此选项。原有可见性和私有会话绑定仍然生效。普通筛选仅检查已召回的候选，不会补足到指定条数。[本地联合打分](pairwise.md)还可以扩大初选范围。返回数量始终受请求上限约束。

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
assertions = true
identifiers = true
minimum_confidence = 0.0
explain = true
```

| 选项 | 默认值 | 作用 |
|---|---|---|
| required | 空列表 | 每条记录都要包含列出的全部短语。 |
| typed | true | 检查部分时间、数量、单位、金额与人物问题。 |
| focus | true | 检查问题中的部分关键字段。已有词表可以补充同义词。 |
| assertions | true | 识别部分问题复述、未确认、撤回或只交代进度的材料。询问进展时可返回待定记录。 |
| identifiers | true | 检查问题中的部分代码与版本标识。 |
| minimum_confidence | 0.0 | 排除低于指定置信度的记录，可取 0 至 1。它读的是记录元数据，与模型相关性分数无关。 |
| explain | false | 增加 `evidence_reasons` 原因码列表。列表不附上被拦截的原文、匹配片段或 ID。 |

1.5.0 收紧了 `--grounded` 的默认筛选。追溯旧版本、否定句和不同语言的问法仍可能漏收。需要人工核对时可以在相同授权范围内另外执行普通检索。`candidate` 只说明有可供核实的材料。`missing_quantity`、`missing_unit`、`unconfirmed`、`identifier` 和 `weak_pair` 分别提示数量、单位、事实状态、标识或联合打分未满足要求。

结构化字段名忽略大小写，字段值保留大小写。`功耗=5mW` 和 `功耗=5MW` 会触发冲突。同义记录若采用不同的大小写，也可能需要所有者复核。低置信度并不会自动消除一条仍然可见的相反记录。

## 本机所有者裁决

先备份。延续上面的示例，运行 `python -m agenthub_memory --root ./demo-memory owner`。每次都要显式指定目标库，省略 `--root` 会选择默认库。实际裁决前核对绝对路径。每次通过标准输入传一个 UTF-8 JSON 对象，不带客户端或会话参数。用以下请求获取当前共享记录并逐条核实 ID 与 token。

```json
{"op":"list","space":"global","state":"shared"}
```

只在证据确定后，填入两个不同的 ID 和对应的当前版本。项目库用已登记的项目 ID 代替 global。

```json
{"op":"adjudicate","space":"global","keep":"CURRENT_ID","keep_token":"CURRENT_TOKEN","retire":"STALE_ID","retire_token":"STALE_TOKEN"}
```

裁决在单个事务内检查版本、同键异值与可见受众，保留选中项，将另一项标成过期并记入事件。原文仍留在本地。云端授权、待替换计划或受众不一致需要单独处理。私有会话记录不会由这个命令裁决。查询本身永远不会替你选择胜者。

## 复现一次合成评测

1.5.0 可先运行 `python -B -I -X utf8 tests/evidence_suite.py`，仅需标准库和支持 FTS5 的 SQLite。详见[合成评测](evidence_suite.md)和[同一批问题的取舍](pairwise.md)。以下为较早的固定回归样本。

按[检索配置](retrieval.md)准备本地模型，在发行源码根目录运行以下命令。

```sh
python -m agenthub_memory.holdout --fixture tests/fixtures/grounding_holdout.json
```

1.3.0 开发时单独留出的 24 条合成事实各配有原问、改写、无答案问题。本地固定编码器上，混合与筛选后的原问首位命中均为 24/24，改写均为 16/24。无答案问题返回至少一条候选的次数从 24/24 降至 8/24。该样本已公开，后续可用作回归集。评估新策略泛化能力时应另留未参与调参的样本。
