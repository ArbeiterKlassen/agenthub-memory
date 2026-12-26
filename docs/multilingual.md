# 离线多语言概念检索

同一台设备在采购记录里叫 “telescope”，在实验笔记里写作“望远镜”时，可以给两个词指定同一个概念。词表只在启动时从本机读取。使用这个功能无需联网、下载模型或重建数据库。

## 准备一份小词表

从[临时库例子](../README.md)开始，新增并审核一条记录“望远镜 采样间隔 25 秒”。在受信任的本地目录保存 UTF-8 文件 instruments.toml。

```toml
max_probes = 6

[[concept]]
terms = ["telescope", "望远镜", "望遠鏡"]

[[concept]]
terms = ["sampling interval", "采样间隔", "測定間隔"]
```

```sh
python -m agenthub_memory --root ./demo-memory --client codex --lexicon instruments.toml recall "telescope sampling interval"
python -m agenthub_memory --root ./demo-memory --client codex --lexicon instruments.toml --history --grounded recall "望遠鏡の測定間隔"
python -m agenthub_memory --root ./demo-memory --client codex --lexicon instruments.toml --grounded serve --readonly
```

返回内容保留原始文字和出处。命令行和 stdio 支持同一个选项。只读服务仅查询可见的共享记录。词表由本地操作员提供，MCP 调用者不能替换。更新词表后重启对应服务。ChatGPT 云端接口不支持此选项。

每个概念用一个 `[[concept]]` 表示。词表文件上限为 64 KiB，支持 1 至 128 组，每组填写 2 至 8 个词，每词最多 60 个字符。至少需要两个字母、汉字或数字，纯数字和部分常见问句虚词不接受。全半角、大小写和多余空格归一后不允许重复。重叠词优先选择起点最靠前的最长短语。比如 “point cloud” 和 “cloud” 分属两组时，前者不会触发后者。

## 扩展和排序

1. 查询未匹配任何组时，直接沿用原检索。匹配时运行一次主检索，并根据 `max_probes` 最多追加 1 至 8 次本地全文检索，默认上限为 6。设置上限时权衡查询开销和覆盖率。
2. 多个组尽量按相同语言顺序填写。检索先尝试相同顺位的别名组合，再轮流尝试单个别名。组合过长会跳过。开启 `--history` 后，补查沿用长期检索的词法策略。开启 `--semantic` 时，额外探针不会重复调用模型。
3. 每次最多取 10 条，候选需覆盖查询涉及的全部概念。除部分虚词外，未映射的限定词仍要求原文出现，日期、编号等数字标记也会核对。相同范围、ID、原文的记录按每次命中排名的倒数求和，平分时按首次命中顺序排列。最后按当前权限、有效期、内容与出处重新核对，受原条数和 3000 字符上限约束。
4. 配合[证据筛选](grounding.md)时，问题焦点可以匹配等价词。必需短语、数量和时间证据依然在原文检查。词表不会合并异语键名、裁决冲突或自动发布记录。

词表适用于已知术语。对生僻表达、日语连续假名的切分、否定句和同词多义的处理有限。未登记的限定词可能导致漏召回。一个常见词对应多个概念时，应改用具体短语，或按项目分别配置。候选仍需查证。

## Python 示例

```python
from pathlib import Path
from agenthub_memory.grounding import select
from agenthub_memory.history import History
from agenthub_memory.multilingual import Lexicon, Multilingual
from agenthub_memory.pool import Pool

pool = Pool("codex", root=Path("demo-memory"))
lexicon = Lexicon.load(Path("instruments.toml"))
engine = Multilingual(pool, lexicon, engine=History(pool))
query = "telescope sampling interval"
print(lexicon.expand(query))
result = select(pool, engine.recall, query, matcher=engine.supported)
```

省略 `engine` 时使用原词法检索。传入其他引擎时必须绑定同一池。客户端、项目或会话绑定改变后请新建引擎。

## 用合成数据复现

在发行源码根目录执行以下命令，脚本只操作临时数据库。

```sh
python -m unittest discover -s tests -p test_multilingual.py
python -c "import sys; sys.path.insert(0,'tests'); from test_multilingual import measure; print(measure())"
```

样例有 6 个仪器和 3 个属性。每个仪器只记录两个属性，语言轮换。对每一对仪器、属性，分别用中英日三个短语查询。正例检查首位 ID，缺失属性检查前三条是否为空。

| 模式 | 同语种首位命中 | 跨语种首位命中 | 缺失属性返回空 |
|---|---:|---:|---:|
| 默认词法 | 12/12 | 0/24 | 3/18 |
| 词法加示例词表 | 12/12 | 24/24 | 18/18 |

这是覆盖全部测试术语的合成回归例。它检验词表连通性和属性过滤，无法估计开放领域的跨语言准确率。实际配置请用未参与词表编写的问题另做评测。
