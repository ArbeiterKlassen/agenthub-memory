# 构建、安装与回退

适用 Python 3.11 及以上。项目按 [MITNC-1.1](../LICENSE) 许可分发。本地命令 `stage` 与 `verify` 只整理、核对文件和生成校验结果。向托管平台或软件仓库发布前，请另行确认授权、依赖许可、源码内容及目标版本。

**推送版本标签会触发发布。** 在启用随附 GitHub Actions 工作流的仓库中，推送 `v*` 标签会启动测试和版本核验。通过后，工作流会创建 GitHub Release 并附带 sdist、wheel 和 `SHA256SUMS`，不会上传 PyPI。日常分支推送与拉取请求只运行检查。演练时在本地使用 `verify --tag`，无需创建或推送标签。建议在仓库中限制版本标签的创建与修改权限。

## 在隔离环境构建

在源码根目录使用新建并已激活的虚拟环境。以下目录相对于源码根目录，首次使用时应为空或尚未创建。重复演练时请换一个新目录。

```sh
python -m pip install build
python scripts/release_check.py stage --out ../memory-public
python -m build ../memory-public --outdir ../memory-dist
python scripts/release_check.py verify --dist ../memory-dist --tag v1.2.1
```

用本次构建的版本替换示例标签。保存两个包的 SHA-256、解释器版本、依赖版本与测试结果。检查清单、比较文件和查找常见敏感模式只能覆盖已知风险。对外分享前仍需人工核对正文、截图及示例。

| 位置 | 包含内容 |
| --- | --- |
| 暂存源码 | 显式列入清单的源码、公开文档、测试和合成留出集，以及构建文件、忽略规则和 CI 工作流 |
| sdist | 公开源码与构建元数据，供独立复建 |
| wheel | 运行时代码、面板资源、许可与安装元数据 |

保留工作目录中的本机运维手册、客户端设置、宿主专用适配器、依赖这些适配器的测试、私有笔记、模型文件、数据库、备份及归档。不要直接打包整个工作目录。新增可公开文件时逐项更新 `MANIFEST.in`。

## 干净安装与测试

另建并激活空虚拟环境，切换到不包含源码的目录。按实际位置调整以下相对路径。

```sh
python -m pip install ../memory-dist/agenthub_memory-1.2.1-py3-none-any.whl
python -m pip check
python -m agenthub_memory --version
python -m agenthub_memory doctor --stdio
```

在暂存源码目录运行独立回归。环境需要安装上面的 wheel 及其依赖。为兼容不同版本的测试客户端，CI 同时安装 HTTP 测试依赖。

```sh
python -m pip install httpx starlette uvicorn
python -B -X utf8 -m unittest discover -s tests -p "test_*.py"
```

自检使用合成临时库，覆盖七种客户端标签下的引擎行为和标准输入输出握手。接入真实客户端前，单独复验其工具列表、可见范围和历史会话恢复。混合检索需要额外依赖及自备的本地模型，按[检索指南](retrieval.md)独立测试。报告中注明跳过的测试与未验证的平台。

## 升级与回退

升级前记录旧版号、数据目录与授权范围。先[建立快照](snapshot.md)，另存摘要并完成恢复演练。升级后用独立测试记录确认审核、查询、私有隔离及云端授权。若要回退，先停止写入，保留当前库，再将已验证的旧版快照恢复到新目录，使用相匹配的旧版代码复查后切换。不要直接覆盖正在使用的数据库。

[文档首页](index.html) · [本机恢复点轮换](retention.md)
