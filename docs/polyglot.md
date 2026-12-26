# 离线多语言语义检索

同一件事在笔记和提问中使用了不同语言，或者英文问句换了说法，可以先试这里的语义配置。它复用本地 Hybrid、权限检查与有界缓存，无需手工定义别名。已有术语可以继续配合[概念词表](multilingual.md)。未指定语义参数时，原有检索行为不变。

## 用已有的模型文件准备配置

在隔离环境安装 `python -m pip install ".[semantic]"`。从[上游模型卡](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2)核对 Apache-2.0 许可与硬件要求。模型有自己的许可，软件发行包不附带权重或分词器，工具不会联网下载。

```sh
python -m agenthub_memory.polyglot files
```

这条命令列出固定版本的公开链接、文件大小和 SHA-256。将[量化 ONNX](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/resolve/e8f8c211226b894fcb81acc59f3b34ba3efd5f42/onnx/model_quint8_avx2.onnx)和[分词器](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/resolve/e8f8c211226b894fcb81acc59f3b34ba3efd5f42/tokenizer.json)按原名放到同一个受信任的本机目录，例如 models/mini。文件合计 127,535,388 字节，约 121.63 MiB。请用支持对应指令集的 x86 CPU。其他平台或模型参考[通用编码器配置](encoders.md)。

```sh
python -m agenthub_memory.polyglot prepare ./models/mini
python -m agenthub_memory.encoder_check --manifest ./models/mini/encoder.toml
```

第一条命令校验两个文件的大小和摘要，再创建 encoder.toml、retrieval.toml、history.toml。已存在且内容相同的配置保持不动。遇到同名异内容文件会停止。建议在副本上调整参数。第二条命令用合成文本检查实际 CPU 推理，应返回 384 维。按[模型说明](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2)采用掩码均值池化和 128 个分词的长度上限，长笔记末尾可能超出模型窗口。

## 查询和回退

在[示例库](../README.md)中审核一条记录“每周三下午在会议室给新员工讲解消防安全。”，然后试用英文检索。

```sh
python -m agenthub_memory --root ./demo-memory --client codex --semantic --retrieval-config ./models/mini/retrieval.toml recall "What day do new staff receive fire safety training?"
python -m agenthub_memory --root ./demo-memory --client codex --semantic --retrieval-config ./models/mini/retrieval.toml --history --history-config ./models/mini/history.toml serve --readonly
```

建议先用保守配置。需要人工复核更多候选时，追加运行 `python -m agenthub_memory.polyglot prepare ./models/mini --wide`，显式选用 retrieval-wide.toml。保守配置与宽召回配置的最低分分别为 0.50 和 0.35，词法权重分别为 0.03 和 0.10。分数仅用于排序。两档都可能在没有答案时选中相近的笔记。另可启用[证据筛选](grounding.md)提高返回要求，仍须核对原文。

长期模式建议传入配套的 history.toml。它把最低词法覆盖提高到 0.8，语义权重设为 1，减少跨语言问题被少数同形词抢占首位的情况。候选来自有限的近期记录以及词法匹配。较早的笔记若缺少共同词汇，仍可能进不了候选集。新配置不迁移数据库。要回退，请恢复原参数并重启相应的本地检索进程。云端接口不支持语义检索。

## 样本与复测

选型和阈值使用另一组 18 条合成记录。开发前冻结的[留出集](../tests/semantic_holdout.py)含 24 条笔记，中、英、日各 8 条。每条对应一个同语言改写、两个跨语言问题以及一个缺少答案的同语言问题。下表来自 1.5 开发期的首次回放，当时包内版本号仍为 1.4.0。各组在同一台 Windows 机器上使用全新临时库，每题最多返回三条。未使用概念词表或证据筛选。英文改写是同语改写的子集。

| 模式 | 同语首位 /24 | 英文改写首位 /8 | 跨语首位 /48 | 正问首条错误 /72 | 缺答案仍返回 /24 |
|---|---:|---:|---:|---:|---:|
| 词法 | 5 | 1 | 2 | 44 | 22 |
| 内置中文 BGE | 18 | 3 | 2 | 37 | 19 |
| MiniLM 保守 | 19 | 5 | 44 | 0 | 9 |
| MiniLM 宽召回 | 22 | 7 | 47 | 1 | 17 |
| 保守加默认长期参数 | 17 | 5 | 40 | 9 | 16 |
| 保守加配套长期参数 | 19 | 5 | 44 | 0 | 9 |

正问未返回候选计作漏召回。保守档共有 9 次这样的漏召回，其中日语同语言首位为 7/8，内置 BGE 为 8/8。样本量较小，主题与实际个人库可能不同。这组样本公开后只供回归，调参后需另留新题评估泛化。

实测环境为 8 核移动 CPU，Python 3.12、ONNX Runtime 1.29.0、tokenizers 0.22.2，CPU 推理算子内线程数为 2。单独进程中保守档引擎加载约 1.17 秒，单次预热约 103 毫秒，随后 96 次查询中位数为 12.91 毫秒，P95 为 15.66 毫秒，累计进程 CPU 用时约 2.53 秒。进程峰值工作集约 665 MiB，内置 BGE 约 133 MiB。模型文件大小无法代表加载峰值。多进程常驻时需分别预留内存，计时与机器负载有关。

1.5.0 候选版在 tokenizers 0.22.2 和 ONNX Runtime 1.29.0 上重新运行了全部六组，上表中的计数一致。改用 tokenizers 1.0.1 和 ONNX Runtime 1.32.0 时，MiniLM 保守档跨语首位命中 45/48、无答案仍有返回 10/24，宽召回档分别为 47/48 和 16/24。升级依赖后应在自己的样本上复测。

从发行源码根目录执行以下命令。每次单独运行一个方案，内置 BGE 需要另行准备其本机文件。脚本汇总计数、时间、模型和题集摘要，不输出问题正文。Windows 若没有 psutil，进程峰值一栏为空。

```sh
python tests/benchmark_polyglot.py
python tests/benchmark_polyglot.py --builtin
python tests/benchmark_polyglot.py --retrieval-config ./models/mini/retrieval.toml
python tests/benchmark_polyglot.py --retrieval-config ./models/mini/retrieval-wide.toml
python tests/benchmark_polyglot.py --retrieval-config ./models/mini/retrieval.toml --history
python tests/benchmark_polyglot.py --retrieval-config ./models/mini/retrieval.toml --history --history-config ./models/mini/history.toml
```
