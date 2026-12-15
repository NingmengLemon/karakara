# 日志

这一页讲一次运行里的输出**分成哪两条通道**、怎么控制它们的详略、以及为什么 worker
那侧要单独处理。想直接看开关清单看 [README 的常用开关](../../README.md#cli-常用开关)。

## 两条通道

| 通道 | 是什么 | 长什么样 | 去哪 |
|---|---|---|---|
| stdout | CLI 的**界面**：进度、`saved: <path>`、批处理汇总 | 纯文本，没有时间戳 | 终端、管道、重定向 |
| stderr | **诊断**：谁在哪一步做了什么、哪一步退让了、逐项失败 | 带时间戳、级别、进程标签 | 终端；`--log-file` 再复制一份到文件 |

几条来自这条划分的结论：

- `--log-level` / `-v` / `--log-file` **只影响诊断流**，不会让进度行变多或变少。
- 逐项的失败（`FAILED <文件>: <原因>`）走诊断流，不走界面流。它是排查依据，
  本来就该和级别、文件一起被控制；`--log-level debug` 时还会带上完整回溯。
- 用 `2>` 把诊断流重定向到文件也可以。`--log-file` 多出来的是：不用记住这件事，
  以及长任务关掉终端后日志还能留下。

## 开关

CLI（`karakara`）用 `add_logging_arguments` 的公共定义；三个 worker / 服务只加
`--log-file` 与 `-v`，级别主要由父进程通过环境变量传入。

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
10:46:03 INFO    [main] karakara_core.pipeline: aligning line 12: sample_point[1234567, 2345678] '……'
```

格式是 `时间 级别 [进程标签] logger 名: 消息`，定义在
`karakara_runtime/logging.py` 的 `LOG_FORMAT`（**只有一份**，主进程与 worker 共用）。

进程标签是必需的：父进程与 worker 的 stderr 混在同一个终端里，没有标签就分不清
一行是谁写的。

| 标签 | 谁 |
|---|---|
| `main` | CLI（`karakara_core.cli.cli`） |
| `demucs` / `audio-sep` | 两个分离 worker |
| `hfa` | 对齐服务 |

## 读写丢了什么

`karakara_core.loss_report` 每个文件报两行：读入一行、写出一行。来源是 `lemony_lrc_parser`
从 0.5.0 起给出的结构化报告（读入侧 `ParseReport`、写出侧 `DumpReport`），它把「哪些行被
丢弃 / 哪些逐字标记被忽略 / 哪条行尾推断被丢弃 / 哪些东西写不出来」变成了数据。这件事有
必要自己报，因为 llp 的日志被压到了 `INFO`（见下面「代码在哪」最后一节），它 DEBUG 级别的
逐行细节本来就看不到，而「这份输入一共丢了什么」此前根本没有出口。

四条可能的行：

| 级别 | 什么时候 |
|---|---|
| `debug` | 报告为空：`read <文件>: nothing to report` / `wrote <文件>: lossless` |
| `debug` | 有事件，但都不是损失：两者都带 `nothing lost` 与事件代码计数 |
| `warning` | 读入时真的有声明被丢被忽略：`N declaration(s) dropped or ignored ...`，并附首条事件的可读描述 |
| `warning` | 写出时有重读回不来的事件：`N event(s) that re-reading cannot recover ...` |

级别由**有没有真的丢信息**决定，不照抄 llp 的 `STRICT_ERROR_CODES`。`end-marker-ignored`
（只有时间戳的行补不上行尾）丢的是一个时间点，不丢正文也不丢逐字时间，所以降到 `debug`。
两种实际形态都不带信息：文件开头那种没有正文的占位时间戳行（`[00:00.00]` 后面直接跟第一句
歌词），以及文件结尾重复的结束标记。豁免清单是 `karakara_core/loss_report.py` 的
`BENIGN_PARSE_CODES`，只有两个代码，改它要带实测依据。

实测 6659 个真实 LRC，`end-marker-ignored` 命中 547 个文件（8.2%）、共 1334 条；而重复
那一类（1276 条，分布在 189 个文件里）在 0.5.0rc1 起只进
`ParseReport.end_markers_redundant` 这个计数器，不再是事件，于是那些文件的报告直接变空。
同一份语料里 `strict=True` 拒绝 0 份（0.5.0b3 下是 670 份，全部因为这一个代码）。

序列化侧直接用 llp 的 `DumpReport.lossy`：`bracket-first-tag-adds-token`（首词元延迟的
方括号写法，重读会多一个零文本词元但正文与时间都在）本来就被 llp 排除在有损之外，而它
正是本项目产物的常态（实测 5 个文件、145 条）。

例（一首 53 行的歌，`--log-level debug`）：读入侧那份报告是空的（它的 9 条结束标记都属于
上面说的「重复」），写出侧的 37 条属于不算损失的那一类：

```
DEBUG [main] karakara_core.loss_report: read samples\whisper_a_secret_to_me.lrc: nothing to report
DEBUG [main] karakara_core.loss_report: wrote tmp\e2e_rc1.lrc: 37 structural note(s), nothing lost (bracket-first-tag-adds-token 37)
```

## 跨进程怎么传

分离 worker 与对齐服务跑在**独立环境**里（各自一个 uv project，见
[environments.md](environments.md)）。它们装得到 `karakara-runtime`（只有标准库），
所以代码是共用的一份；但**级别、日志文件与标签**仍然是进程各自的，靠三个环境变量传递：

| 变量 | 含义 |
|---|---|
| `KARAKARA_LOG_LEVEL` | 诊断流级别（名字或数字都行） |
| `KARAKARA_LOG_FILE` | 诊断日志文件（**绝对路径**） |
| `KARAKARA_WORKER_TAG` | 进程标签覆盖（缺省用 worker 自己的字面量） |

方向与优先级：

- `karakara` 通过计算池拉起分离节点/对齐节点时**自动**把当前的级别、日志文件与节点标签
  传过去。所以 `-v`、`--log-file` 是覆盖整条链路的，不是只管父进程。
- **父进程没配置过级别/文件就什么都不传**，不会凭空塞一个默认值进子进程；节点标签由
  池按能力与后端设置（例如 `separator-demucs`）。
- 手动起对齐服务时可以自己指定：`--log-file` 或直接设这些环境变量
  （对齐服务常常一开就是一整天，日志落文件才留得住）。
- worker 侧 `-v` 与 `KARAKARA_LOG_LEVEL` 同时存在时**环境变量赢**：父进程明确要了
  `warning`，不该被一个子进程的默认值顶掉。
- 标签优先级是「显式参数 > `KARAKARA_WORKER_TAG` > worker 字面量」。worker 入口只把
  字面量作为 `default` 传入，所以父进程可以给同一后端的不同节点实例不同标签。

## 代码在哪

只有一处：`packages/karakara-runtime/src/karakara_runtime/logging.py`。

| 入口 | 谁用 |
|---|---|
| `setup_logging` | 主进程：CLI（`tag="main"`）与 engine（`tag="engine"`） |
| `setup_worker_logging` | worker 与服务：级别来自环境变量，脚本自己的 `-v` 只是兜底 |
| `worker_env` | 父进程算给子进程的环境变量 |
| `add_logging_arguments` / `add_log_file_argument` | 两边的 argparse 开关 |

放在 `karakara-runtime` 而不是核心包里的原因：worker 装不下整个核心栈（`karakara-core`；
numpy 的版本诉求与分离侧相反），但这个格式必须与主进程一致，否则同一个终端里两边的行没法
一起读。这个包只有标准库，塞进任何一个重环境都几乎免费。

`setup_*` 都是**幂等**的：重复调用会先摘掉上一次装的 handler。不这么做，每调一次就多打
一行，而症状（输出翻倍）离原因很远。

第三方库的日志被压回 `INFO`（名单是 `THIRD_PARTY_NOISE`，核心侧与 worker 侧的并集：
名单里出现一个没装的包只是多设置一个占位 logger 的级别，代价为零，换来这条纪律只需要
在一处维护）。调低级别是为了看本项目的细节，不是看它们的。`lemony_lrc_parser` 的
`DEBUG` 因此看不到，所以它那些值得知道的东西由上面「读写丢了什么」一节自己报出来。

## 已知限制

- **父进程与 worker 写同一个日志文件时是各写各的**（各持一个追加句柄，单条记录一次
  `write`）。正常情况下一行是完整的，极端情况下两行可能交错。需要严格按进程看日志时，
  给对齐服务单独的 `--log-file`。
- **uv 自己的输出不走这套**（只出现在手动开发命令里）：运行时父进程不调用 uv，
  本地节点直接执行已同步 venv 的 console script。手动用 `uv --project ...` 自检时，
  uv 的提示仍由 uv 直接写 stderr，没有时间戳也没有标签。
- **批处理的汇总只走 stdout**（它是结果，不是诊断）。要事后知道「这一批几个成功」，
  看终端输出；日志文件里留下的是逐项失败的明细。
