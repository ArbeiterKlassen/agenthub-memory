# 本地混合检索

默认使用 SQLite FTS5。安装 `pip install ".[semantic]"` 后可选择本机向量重排。自备 BGE small zh v1.5 的 tokenizer.json 和量化 ONNX 文件 model_quantized.onnx，放在默认数据根目录下的 `models/bge-small-zh-v1.5/`，两份 SHA-256 见 [semantic.py](../agenthub_memory/semantic.py)。程序不会下载权重或向外部服务发送查询。缺少文件或校验失败时显式报错。模型许可单独适用。

```sh
python -m agenthub_memory --semantic recall "图注"
python -m agenthub_memory --semantic --retrieval-config settings.toml serve --readonly
python -m agenthub_memory.holdout --fixture tests/fixtures/retrieval_holdout.json
```

```toml
[retrieval]
candidates_per_scope = 256
minimum_score = 0.56
lexical_weight = 0.10
score_window = 0.14
```

每个可见范围取最近 1 至 4096 条，再合并普通检索前十条候选。精确短语优先。其余按向量余弦加查询词覆盖率乘权重排序，低于最低分或落后最佳分超过窗口的结果不返回。三个分数参数接受 0 至 1。替换编码器时通过 Hybrid 的 encoder 参数传入实现 TextEncoder 的本地对象，输出等长单位向量，按新模型重新标定策略。缓存仅保留当前候选向量。交付前重新检查授权、正文和有效期。ChatGPT 云端接口不支持混合检索。

## 首次评测

用内置开发集选定参数，随后在独立编制的合成集上一次测量。两个方法读取同一临时库，每问最多三条。下表给出有答案问题的首条命中数，以及无答案问题中返回任意候选的问题数。

| 方法 | 原词命中 | 改写命中 | 无答案仍返回 |
| --- | ---: | ---: | ---: |
| 关键词 | 18/18 | 10/18 | 18/18 |
| 混合 | 18/18 | 17/18 | 18/18 |

改写问题前三命中分别为 11 和 17。负例询问同主题中资料没有写明的细节。两个方法都无法据相关性判定可回答性。引用前须核对原文是否明确支持结论。样本量小，结果不代表真实库。复用这份公开集调参后需另建独立测试集。省略 --fixture 即可单独测开发集。计时先预热一次，排除模型初始化和预热时间。
