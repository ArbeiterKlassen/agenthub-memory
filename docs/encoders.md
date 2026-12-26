# 离线编码器、缓存与迁移

默认词法检索不依赖模型。启用混合检索时，内置配置沿用 BGE small zh v1.5 的固定摘要与 CLS 池化。原有 `[retrieval]` 仍可使用，无需迁移数据库。新增的向量缓存只在进程内生效，不会写入私有正文、查询、向量或索引文件。

## 调整缓存

```toml
[retrieval]
cache_entries = 512
cache_bytes = 16777216
# encoder_manifest = "./models/encoder.toml"
```

两个上限均为非负整数，任一设为零就关闭跨请求缓存。条数约束对象数量，字节数只计算常驻向量数据。每个分量使用 8 字节，512 维向量需要 4096 字节。估算总内存还应计入字典、键、解释器、模型和单次候选批次。单次候选数量由 `candidates_per_scope` 和词法候选共同决定，缩小缓存不会截断检索结果。

每个 `Hybrid` 实例只服务一个客户端、项目、会话和固定编码器。命中依赖范围、记录 ID 和正文摘要。每次请求都会重新获取可见记录，编码后再核对一次。优先保留词法候选，再按可见列表的顺序保留最近记录。未命中项才重新编码，查询每次单独编码。记录被撤销、过期或退出候选集后，会在下一次检索中移出缓存。失败时清空缓存，切换模型或宿主绑定时创建新实例。宿主可在退出会话时主动调用 `engine.clear_cache()`。这只释放进程中持有的引用，不能保证操作系统立即清零内存。

## 换用多语言模型

在独立虚拟环境中安装 `python -m pip install ".[semantic]"`。从可信来源准备已获授权的 ONNX 单文件模型与对应的 tokenizer.json，核对上游 SHA-256。将两者与 `encoder.toml` 放在同一目录，取消上面配置的最后一行注释。相对路径从检索配置文件所在目录解析。下面的摘要和前缀是占位示例，使用前按模型说明替换。

```toml
[encoder]
model = "model.onnx"
tokenizer = "tokenizer.json"
model_sha256 = "替换为模型的六十四位十六进制摘要"
tokenizer_sha256 = "替换为分词器的六十四位十六进制摘要"
pooling = "mean"
query_prefix = "query: "
document_prefix = "passage: "
max_length = 256
batch_size = 12
# output = "last_hidden_state"
```

运行时采用 CPU 推理。模型须接受 int64 类型的 `input_ids` 和 `attention_mask`，可额外接收 `token_type_ids`。默认选用首个输出，也可在 `output` 指定名称。对于形状为批次 × 序列长度 × 维度的输出，`cls` 取首位置，`mean` 按注意力掩码求平均。对于批次 × 维度的句向量输出，选择 `sentence`。三者都会进行单位化。使用与模型训练一致的填充、截断和前缀设置。配置文件不支持 URL、可执行 Python 模块或外置权重分片。

## 在接入前诊断

```sh
python -m agenthub_memory.encoder_check
python -m agenthub_memory.encoder_check --manifest ./models/encoder.toml
python -m agenthub_memory --semantic --retrieval-config settings.toml serve --readonly
```

前两条命令分别测试内置与自选编码器，只使用合成文本，不打开记忆库。最后一条会启动实际的只读 MCP 服务，确认配置后再运行。诊断成功时返回维度、批量样本数和纳秒计时。失败时返回非零退出码、阶段和异常类型。原生库也可能自行写入标准错误，请勿直接对外共享日志。

| 阶段 | 核对项 |
| --- | --- |
| load | 虚拟环境依赖、模型文件名、固定摘要、输入与输出名称 |
| encode | 输出形状、掩码、批大小、截断设置、非零且有限的单位向量 |
| 诊断成功但召回下降 | 语种覆盖、查询与文档前缀、池化方式以及新模型的分数分布 |

迁移时先在临时库比较旧版、新版的同一组字面、改写、跨语种与无答案问题。使用开发集标定阈值，冻结配置后再测独立留出集。诊断仅确认接口和向量形状，无法证明多语言语义质量。若需回退，恢复旧配置、旧模型与已核验的依赖环境，重启服务即可。切换编码器不会重写数据库。

## 在 Python 中替换编码器

下面的 `pool` 为已绑定本机权限范围的 `Pool`，`local_model` 为自行实现的离线对象。其 `encode(texts)` 须按顺序返回每条文本的等长单位向量，可选的 `encode_query(query)` 直接返回单个查询向量。没有后者时会调用 `encode([query])`。显式传入的对象优先于配置文件。

```python
from collections import deque
from agenthub_memory.ranking import RetrievalPolicy
from agenthub_memory.semantic import Hybrid

recent = deque(maxlen=50)
engine = Hybrid(pool, RetrievalPolicy(cache_entries=128),
                encoder=local_model, observer=recent.append)
hits = engine.recall("设备维护")
```

观测默认关闭。每次请求完成后，回调在锁外收到 `ok` 和 `elapsed_ns`。耗时含等待锁的时间。成功时增加 `candidates`、`cache_hits`、`encoded`、`cache_entries`、`cache_bytes` 与 `returned`。事件不包含正文、查询、向量、路径、标识符或异常消息。回调异常不会改变检索结果。计数和耗时也可能反映工作节奏，请按需保留在本机。

[检索指南](retrieval.md) · [文档首页](index.html)
