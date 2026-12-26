# AgentHub Memory

在同一台电脑上，让不同 AI 客户端按授权复用项目经验，同时保留会话私密记录。用 Python 命令行管理本地 SQLite 库，通过 MCP 标准输入输出接入客户端，用浏览器在回环地址上审核候选。

[离线文档入口](docs/index.html) · [检索配置](docs/retrieval.md) · [审核与冲突处理](docs/evolution.md) · [定期复核](docs/lifecycle.md) · [备份](docs/snapshot.md) · [轮换](docs/retention.md) · [打包与验证](docs/release.md)

## 用临时数据自检

1.5.0 新增[离线跨语言检索](docs/polyglot.md)和可选的[问题与候选联合打分](docs/pairwise.md)。开启 [`--grounded`](docs/grounding.md) 后，检索会检查未确认的答案、错误版本和同名异值。普通检索配置保持原样。

| 你遇到的情况 | 先试什么 |
|---|---|
| 记得原词，想找旧资料 | [历史检索](docs/history.md)和[分阶段回归](docs/longitudinal.md) |
| 笔记和问题使用不同语言 | [多语言词表](docs/multilingual.md)或本地多语言编码器 |
| 把未定方案当成结论 | 开启证据筛选，按需加 `explain = true` 查看原因 |
| 想知道筛选会漏掉多少答案 | 在临时库跑[230 问合成评测](docs/evidence_suite.md)，用[离线对照页](docs/evaluation.html)比较首位命中、空返回和干扰项 |

1.3.0 新增可选的[证据筛选与冲突裁决](docs/grounding.md)。原有调用保留默认召回方式。搭配本地语义模型时，可以[限制向量缓存并检查自定义编码器](docs/encoders.md)。

使用 Python 3.11 或更高版本。在已激活的虚拟环境中，从已审核的发行源码根目录执行。

```sh
python -m pip install .
python -m agenthub_memory --version
python -m agenthub_memory doctor --stdio
```

自检创建临时合成数据，检查七种客户端标签下的权限和 MCP 握手。真实客户端仍需各自配置、验证。源码中的 `docs/index.html` 可直接用浏览器打开，文档搜索无需联网。

## 从一条候选开始

在一个空目录中依次执行。示例使用独立的 `demo-memory` 数据目录，自检结束后仍保留你在这里写入的内容。

```sh
python -m agenthub_memory --root ./demo-memory --client codex propose "文档站的插图优先使用 SVG。"
python -m agenthub_memory --root ./demo-memory list pending
python -m agenthub_memory --root ./demo-memory panel
```

在面板里核对正文与可见范围，批准后关闭面板进程。在同一目录下查找记录。

```sh
python -m agenthub_memory --root ./demo-memory --client codex recall "插图"
```

MCP 客户端可启动 `python -m agenthub_memory --root /local/demo-memory --client codex serve --readonly`。将示例路径换成上一步目录的绝对路径，使用实际客户端标签。操作员保管管理链接与数据库访问权限。客户端标签用于选择访问策略，同一操作系统用户下的进程仍可直接访问其有权读取的文件。

## 选择存储范围

| 内容 | 使用方式 |
| --- | --- |
| 当前会话的笔记 | 由可信宿主绑定会话后使用 `--bound`，缺少绑定时停止 |
| 单个环境的项目工作笔记 | 在项目根运行 `--client codex --workspace vault --help`，首次使用时核对路径再初始化 |
| 多端都需要的约定 | `propose` 进入待审队列，由本机操作者决定是否共享 |
| 云端只读检索 | 需要单独配置连接并逐条授权，请勿将管理面板暴露给远程客户端 |

检索默认使用词法匹配。若需本地混合检索，可安装 `python -m pip install ".[semantic]"`，按[检索指南](docs/retrieval.md)准备本地模型及配置，将 `--semantic --retrieval-config config.toml` 放在 `recall` 或 `serve` 前。发行包不含模型权重。

## 维护与贡献

升级前创建并演练恢复点。轮换仅在手动运行或主动启动监视进程后工作，旧恢复点移入归档，需另行规划磁盘容量。请用合成数据提交回归测试，避免把真实记忆、数据库、日志和本机配置带入代码库。公开源码的测试与构建流程见[发行指南](docs/release.md)。

项目代码按 [MITNC-1.1](LICENSE) 许可分发。第三方依赖和自行选用的模型分别适用其各自许可。

本仓库自 v1.2.1 起采用 [MIT + No Capture](LICENSE) 源码可用许可（`LicenseRef-MITNC-1.1`）。使用和再分发受第 2 节限制。已发布的 v1.2.0 仍按该版本随附的 MIT 许可分发。
