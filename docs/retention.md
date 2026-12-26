# 本机恢复点与轮换

仅在个人受保护的本地目录中使用。快照含明文记忆和原有权限，禁止放进网盘、共享目录或源码仓库。工具不会安装系统服务或定时任务。直接执行一次 `run` 会在到期时创建快照，`watch` 在前台等待下一次到期，按 Ctrl+C 退出。

## 使用

在项目根或安装包所在的 Python 环境中执行。将示例路径替换为**全新且独立**的目录。已有的任意目录都不能直接接管。首次使用前先检查来源和选择范围。

```sh
python -m agenthub_memory.retention --store /local/memory-cycle run --dry-run
python -m agenthub_memory.retention --store /local/memory-cycle run
python -m agenthub_memory.retention --store /local/memory-cycle list
python -m agenthub_memory.retention --store /local/memory-cycle verify POINT_ID
python -m agenthub_memory.retention --store /local/memory-cycle rehearse POINT_ID
python -m agenthub_memory.retention --store /local/memory-cycle watch --interval 43200 --keep 12
```

`list` 列出活动区和归档区中的恢复点，包含时间戳、目录名及名称中的清单摘要。这个列表不读取数据库正文，也不能证明内容完整。将其中的 `id` 代入 POINT_ID。`verify` 复查清单与全部数据库，`rehearse` 另外在临时目录实跑迁移。每次成功创建时应将 `manifest_sha256` 保存在另一处受信任的本机位置。名称中的摘要可检测意外损坏，但无法鉴别替换整个存储目录的行为。

实际恢复另用 [快照命令](snapshot.md)。将目录 `/local/memory-cycle/active/POINT_ID` 或 `/local/memory-cycle/archive/POINT_ID` 传给 `snapshot restore`，指定独立保存的摘要和新的离线目录。恢复副本会清除云端授权。请先核对项目绑定和已经变更的本机权限，再决定是否切换。

## 策略

| 参数 | 默认值 | 含义 |
|---|---|---|
| `--interval` | 86400 | 距上个成功点的秒数。可接入已有调度器重复触发 run。 |
| `--keep` | 7 | 活动区最近恢复点数。超出的旧点在下次成功创建后移动到 archive。 |
| `--min-free-mib` | 0 | 开始前的剩余空间门槛，单位 MiB。应另为预演及数据库增长留出空间。 |
| `--timeout` | 60 | 传给快照引擎的复制时间预算，秒。预演和 I/O 等待另计。 |
| `--include-private` | 关闭 | 显式纳入会话私库。 |
| `--vault` | 未选择 | 纳入指定本机环境的项目私库，可重复。 |
| `--force` | 关闭 | 仅 run 可用，跳过到期间隔，不跳过安全检查。 |
| `--dry-run` | 关闭 | 仅 run 可用，展示到期和预计归档计划，不创建新目录或写库。 |

默认仅覆盖共享库和项目注册。可在动作名前用 `--root` 指定隔离源目录。每个存储目录绑定首次选择的源路径和私有范围，改变来源或范围须另选目录。改变轮换策略时只需传入新的策略参数，按次生效。多次调用或多台调度器应传相同参数。

## 故障处理

- 本地操作通过系统文件锁互斥。并发访问失败时等待本轮结束再试。不要手动删除标识文件。
- 创建、目录校验与隔离恢复预演均成功后，才将新点发布到活动区。失败时保留旧点。时钟回拨时先核对主机时间。
- 旧点归档前复查哈希、数据库、路径和多余文件。归档失败时新点依然存在，早先已移动的点仍在归档区。对照 `list` 和 `verify` 核对异常点，另行保全数据后再处理。默认不自动删除任何历史恢复点，长期运行需检查磁盘空间。
- `watch` 遇到异常退出，不循环掩盖错误。正常执行返回 0，运行错误返回 1，参数用法错误返回 2，中断返回 130。同一用户可修改整个目录，应用层互斥不替代操作系统权限。
