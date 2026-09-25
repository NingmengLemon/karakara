# 日志

这一页讲一次运行里的输出**分成哪两条通道**、怎么控制它们的详略、以及为什么 worker
那侧要单独处理。想直接看开关清单看 [README 的常用开关](../../README.md#常用开关)。

## 两条通道

| 通道 | 是什么 | 长什么样 | 去哪 |
|---|---|---|---|
| stdout | CLI 的**界面**：进度、`saved: <path>`、批处理汇总 | 纯文本，没有时间戳 | 终端、管道、重定向 |
| stderr | **诊断**：谁在哪一步做了什么、哪一步退让了、逐项失败 | 带时间戳、级别、进程标签 | 终端；`--log-file` 再复制一份到文件 |

几条来自这条划分的结论：

- `--log-level` / `-v` / `--log-file` **只影响诊断流**，不会让进度行变多或变少。
- 逐项的失败（`FAILED <文件>: <原因>`）走诊断流，不走界面流。它是排查依据，
  本来就该和级别、文件一起被控制；`--log-level debug` 时还会带上完整回溯。
- 用 `2>` 把诊断流重定向到文件也可以。`--log-file` 多出来的是：不用记住这件事、
  以及图形界面下没有终端可看（`karakara-gui` 的 stderr 平时根本不可见）。

## 开关

三个入口（`karakara`、`karakara-gui`，以及四个 worker 脚本）共用同一份定义，
所以选项集合永远一致。

| 开关 | 作用 |
|---|---|
| `--log-level {debug,info,warning,error}` | 诊断流级别，默认 `info` |
| `-v` / `--verbose` | 等价于 `--log-level debug`，与上面互斥 |
| `--log-file <路径>` | 把诊断流再写一份到这个文件（追加、UTF-8，目录不存在会创建） |

默认是 `info` 而不是 `debug`：`debug` 会把每一行的切段与对齐细节都打出来，一首几百行的
歌能刷几千行。`info` 下已经能看到「跑到哪一行了」（`aligning line N`）、语言判定、
偏移的最终决定、以及每次降级与告警；`debug` 多出来的是逐行的时间窗细节、偏移判定的
中间量、以及失败时的完整回溯。

## 一行日志长什么样

```
10:46:03 INFO    [main] karakara.core: aligning line 12: sample_point[1234567, 2345678] '……'
```

格式是 `时间 级别 [进程标签] logger 名: 消息`，由 `karakara.logging.LOG_FORMAT` 与
`scripts/worker_logging.LOG_FORMAT` 定义（两份，见下）。

进程标签是必需的：父进程与 worker 的 stderr 混在同一个终端里，没有标签就分不清
一行是谁写的。

| 标签 | 谁 |
|---|---|
| `main` | `karakara`（`karakara.cli`） |
| `gui` | `karakara-gui`（`karakara_gui.cli`） |
| `demucs` / `audio-sep` | 两个分离 worker |
| `hfa` / `qwen3` | 两个对齐服务 |

## 跨进程怎么传

分离 worker 与对齐服务跑在**独立环境**里（PEP 723 内联依赖，见
[environments.md](environments.md)），import 不到 `karakara` 包，因此配置靠两个环境
变量传递：

| 变量 | 含义 |
|---|---|
| `KARAKARA_LOG_LEVEL` | 诊断流级别（名字或数字都行） |
| `KARAKARA_LOG_FILE` | 诊断日志文件（**绝对路径**） |

方向与优先级：

- `karakara` 拉起分离 worker 时**自动**把当前的级别与日志文件传过去。所以
  `-v`、`--log-file` 是覆盖整条链路的，不是只管父进程。
- **父进程没配置过就什么都不传**，不会凭空塞一个默认值进子进程。
- 手动起对齐服务时可以自己指定：`--log-file` 或直接设这两个环境变量
  （对齐服务常常一开就是一整天，日志落文件才留得住）。
- worker 侧 `-v` 与 `KARAKARA_LOG_LEVEL` 同时存在时**环境变量赢**：父进程明确要了
  `warning`，不该被一个子进程的默认值顶掉。

## 代码在哪，为什么有两份

| 位置 | 谁用 |
|---|---|
| `packages/karakara/src/karakara/logging.py` | 核心与图形工具（`setup_logging`、`add_logging_arguments`、`worker_env`） |
| `scripts/worker_logging.py` | 四个 worker / 服务脚本（`setup_worker_logging`、`add_log_file_argument`） |

worker 由 `uv run --script` 在自己的环境里运行（PEP 723 内联依赖），那个环境没有
`karakara` 这个包，所以格式串与两个环境变量名**只能再写一份**。
`tests/test_worker_logging.py` 机械比对
两边的一致性，以及「每个 worker 脚本都接上了这套配置」；漂移了测试会红，而不是等到
看日志时才发现两边格式对不上。

两边的 `setup_*` 都是**幂等**的：重复调用会先摘掉上一次装的 handler。不这么做，
每调一次就多打一行，而症状（输出翻倍）离原因很远。

第三方库的日志被压回 `INFO`（名单在两边各自的 `THIRD_PARTY_NOISE` 常量里，worker
侧更长，因为那边还 import torch / numba / onnxruntime）。调低级别是为了看本项目的
细节，不是看它们的。

## 已知限制

- **父进程与 worker 写同一个日志文件时是各写各的**（各持一个追加句柄，单条记录一次
  `write`）。正常情况下一行是完整的，极端情况下两行可能交错。需要严格按进程看日志时，
  给对齐服务单独的 `--log-file`。
- **uv 自己的输出不走这套**：PEP 723 环境首次准备、依赖安装的提示由 uv 直接写
  stderr，没有时间戳也没有标签。
- **批处理的汇总只走 stdout**（它是结果，不是诊断）。要事后知道「这一批几个成功」，
  看终端输出；日志文件里留下的是逐项失败的明细。
