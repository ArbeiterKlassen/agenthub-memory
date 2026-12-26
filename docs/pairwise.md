# 在本机对问题与候选联合打分

当多条记录都与问题有关，只有少数能支撑答案时，可以在 `--grounded` 内加一道本地重排。先按正常权限召回，排除未确认或明显不合题意的记录，再把问题和每条候选一起输入模型。模型只给相关性分数。具体数字、主体和版本仍需要核对原文。

## 准备与回退

在隔离环境运行 `python -m pip install ".[semantic]"`。本例使用 [BGE reranker base](https://huggingface.co/BAAI/bge-reranker-base) 的[固定版本 ONNX 转换](https://huggingface.co/Xenova/bge-reranker-base/tree/280bcc27a84e0b898c251e06fddb25171bd9b101)。按模型自身的许可使用。工具不下载文件，发行包不含权重。

把已核实的 [model_int8.onnx](https://huggingface.co/Xenova/bge-reranker-base/blob/280bcc27a84e0b898c251e06fddb25171bd9b101/onnx/model_int8.onnx) 与 [tokenizer.json](https://huggingface.co/Xenova/bge-reranker-base/blob/280bcc27a84e0b898c251e06fddb25171bd9b101/tokenizer.json) 放在同一受信任的本地目录中。两个文件分别为 278,825,308 和 17,098,079 字节。使用以下 `evidence.toml`。配置文件与模型放在同一级目录，避免与召回模型的同名分词器混用。

```toml
[evidence]
explain = true

[pair]
model = "model_int8.onnx"
tokenizer = "tokenizer.json"
model_sha256 = "2059d8ef0b6e935b4845e11b38c9af9e9e2e7b91f69fc99efe03254e0a7da8d3"
tokenizer_sha256 = "48564c5c7d3fa64d85d95e65414a542385f88b0f128fd8d4163fd7a57f2be05c"
minimum_logit = 0.0
logit_window = 3.0
candidates = 5
```

以下命令使用本地示例库。`--grounded` 可配合词法召回独立使用。需要向量召回时另加 `--semantic` 及对应的[检索配置](retrieval.md)。

```sh
python -m agenthub_memory --root ./demo-memory --client codex --grounded --evidence-config ../models/pair/evidence.toml recall "文档站的插图优先使用什么格式"
python -m agenthub_memory --root ./demo-memory --client codex --grounded --evidence-config ../models/pair/evidence.toml serve --readonly
```

删去 `[pair]` 段并重启该服务即可回到规则筛选。去掉 `--grounded` 和 `--evidence-config` 可恢复普通检索。无须迁移记录。该功能仅面向本机，不改变云端接口。

## 如何选参数

| 参数 | 默认或要求 | 含义 |
|---|---|---|
| minimum_logit | 必填，有限数 | 模型原始分数的下限。示例中的零只用于复现实验。 |
| logit_window | 可省略，非负数 | 同时要求候选分数距离本批最高分不超过这个值。 |
| candidates | 5，范围 1–10 | 规则筛选后最多给模型几条。小于请求条数时也以此为上限。 |
| batch_size | 5，范围 1–10 | 每批输入对数。 |
| max_length | 256，范围 8–4096 | 问题与笔记的合计分词预算，应符合模型实际位置上限。 |
| output | logits | ONNX 输出名，每对文本对应一个有限标量。 |

同分保留上游顺序。分数不能按概率解释，换权重、量化方式或推理运行时后要重测阈值。长笔记的结尾可能被截断。模型只看通过当前权限核对的候选。打分前后再次检查记录和授权，记录变化会中止结果返回。摘要或接口错误会终止查询。建议同时统计有答案问句的命中、空返回及无答案问句的误召回。

## 同一题库上的取舍

[证据评测](evidence_suite.md)使用 184 条虚构笔记，主集 222 问，另有 8 问跨语探针。下表只列主集。每问至多返回 3 条，均开启历史排序和证据筛选，未加载别名词表。对照使用同一 Windows 机器上的 Python 3.12、tokenizers 0.22.2 和 ONNX Runtime 1.29.0。每个条件在临时库通过 5 项正控和 12 项排除检查。

| 版本与配置 | 有答案首位正确 /127 | 首位无支持 /127 | 有答案却空返回 /127 | 首位正确且整组无已标干扰 /127 | 无答案仍有返回 /95 |
|---|---:|---:|---:|---:|---:|
| 1.4.0 内置 BGE | 86 | 27 | 14 | 58 | 71 |
| 1.5.0 内置 BGE | 78 | 26 | 23 | 54 | 51 |
| 1.5.0 内置 BGE 加上述重排 | 76 | 9 | 42 | 66 | 31 |
| 1.5.0 MiniLM 配套检索与历史配置 | 81 | 16 | 30 | 78 | 41 |
| 1.5.0 MiniLM 加重排，关闭焦点词检查 | 78 | 8 | 41 | 77 | 35 |

内置 BGE 加重排时，历史追溯的 5 个正例全部落空。MiniLM 配套配置使首位正确且整组无已标干扰的次数增多，同时中文正例首位命中从基线的 45/62 降到 35/62。编码器和检索参数一起变化，不能把差异全部归因于模型。比较最后一行时还要考虑 `focus = false` 的影响。为减少误拒，重排需要显式开启。

题库在开发候选冻结后首次使用，公开后用于回归。发布前再次运行四组新配置，每个查询的排序和状态与首次评测一致。请另留真实场景验证集，避免反复在本题库上挑选阈值。

更换运行时后，边界分数可能越过阈值。同一台机器、相同权重与参数，改用 tokenizers 1.0.1 和 ONNX Runtime 1.32.0 后，四组 1.5 候选配置得到以下结果。两项依赖一同升级，这个对照没有分离各自的影响。

| 配置 | 有答案首位正确 /127 | 首位无支持 /127 | 有答案却空返回 /127 | 首位正确且整组无已标干扰 /127 | 无答案仍有返回 /95 |
|---|---:|---:|---:|---:|---:|
| 内置 BGE | 78 | 27 | 22 | 54 | 52 |
| 内置 BGE 加重排 | 77 | 7 | 43 | 66 | 30 |
| MiniLM 配套检索与历史配置 | 82 | 15 | 30 | 78 | 41 |
| MiniLM 加重排，关闭焦点词检查 | 77 | 8 | 42 | 76 | 36 |

复现最后一行时，在与重排模型相同的目录复制上述配置为 `cross.toml`。在它的 `[evidence]` 段中设置 `focus = false`，保留 `[pair]` 段。按[多语言配置](polyglot.md)准备 MiniLM 文件，再从源码根目录执行下列命令。评测脚本要求显式提供 `--semantic` 才加载模型。产品 CLI 也可以对词法检索结果独立启用重排。

```sh
python -B -I -X utf8 tests/evidence_suite.py --semantic --retrieval-config ./models/mini/retrieval.toml --history-config ./models/mini/history.toml --evidence-config ./models/pair/cross.toml --json
```
