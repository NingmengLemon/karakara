# 主流程与架构

这一页讲清楚两件事：**一次运行里数据怎么流动**，以及**为什么有两块东西跑在别的进程里**。
想直接跑起来看 [README](../../README.md)；想改某个环节，这里有它在代码里的位置。

## 一次运行

```
源音频 ──> 分离人声（独立 worker 进程）──> 预处理 ──┬──> 全局偏移估计
                                                  └──> 逐行切段 ──> 对齐（HTTP 服务）──> 词级 LRC
```

行级 LRC 与音频按**同目录同名**配对；产物默认写成同目录下的 `<名字>.kara.lrc`。

各环节的现状：

| 环节 | 做什么 | 在哪 |
|---|---|---|
| 分离 | 从混音里取出人声轨，写 32 位浮点 WAV 到临时目录 | `separator/`，worker 见 `workers/separator-*/` |
| 预处理 | 响度归一化（默认开）、颤音抑制（默认开）、动态范围压缩（默认关） | `preprocess.py` |
| 全局偏移 | 估计一个常量偏移，过不了校验就不动 | `offset.py`，现状见 [offset.md](offset.md) |
| 逐行切段 | 每行取 `[本行起点, 行尾)`；无显式行尾时取下一行起点 | `core._line_sample_range` |
| 对齐 | 音频片段 + 行文本 → 逐单元 `(文本, 起, 止)` | `aligner/`，现状见 [aligner.md](aligner.md) |
| 产物 | 合并零长度单元后序列化，foobar2000 兼容的逐字标签、3 位小数 | `utils/lrc.py`、`core._merge_zero_length_tokens` |

## 为什么要拆成两个独立进程

分离（Demucs 系）和对齐（HubertFA / qwen3）各自需要 PyTorch 与模型，而主程序不需要。
拆开之后：

- **主环境极小**：运行时依赖闭包只有 11 个包
  （`av / lemony-lrc-parser / karakara-runtime / numpy / pydantic / pypinyin / regex / requests / soundfile / typing-extensions / zhconv`）。
  CUDA 版 PyTorch 单独就占约 2.7GB，装上它主环境会大一个数量级。
- **版本诉求不再打架**：分离侧要 `numpy>=2`、主程序锁 `numpy<2`，进程隔离后各用各的。
- **不强制 GPU**：主进程不初始化 CUDA 上下文；两个 worker 都可以指向另一台机器或另一个环境。

环境怎么准备、CUDA 索引怎么配、改了依赖之后要做什么，见 [environments.md](environments.md)。

## 与分离 worker 的协议

`SubprocessStemSeparator` 用 **stdin/stdout 行分隔 JSON** 跟 worker 说话；stderr 直接继承给
父进程（worker 日志与 Demucs 进度条从那里透出）。父进程还会把当前的日志级别与日志文件
通过环境变量传给 worker，所以 `-v` / `--log-file` 覆盖整条链路；详见
[logging.md](logging.md)。

协议本身只有一份实现（`karakara_runtime.protocol`）：服务端循环、请求校验、计时、错误兜底
都在那里，两个分离后端只实现 ``separate`` 与 ``info``。客户端那半边在
`karakara_core/separator/subprocess.py`。

```jsonc
// 请求
{"id": 1, "cmd": "separate", "audio": "<abs>", "dest_dir": "<abs>",
 "stems": ["vocals"], "model": "htdemucs_6s", "device": "cuda:0"}
{"id": 2, "cmd": "info"}
{"id": 3, "cmd": "shutdown"}
// 响应
{"id": 1, "ok": true, "stems": {"vocals": "<abs>"}, "samplerate": 44100, "elapsed_s": 12.3}
{"id": 1, "ok": false, "error": "<message>"}
```

几条契约，改 worker 时必须守住：

- **进程常驻，模型只加载一次。** 不做「每首歌起一次进程」：冷启动约 2.6 秒（主要是
  `import torch`），几十首的批量会白白多花一两分钟。
- **stdout 只允许出现协议 JSON。** 分离期间 worker 会把 stdout 临时重定向到 stderr，
  免得第三方库乱打印污染通道；父进程对非 JSON 行也会告警跳过。
- **单条请求失败不会杀掉 worker。** `SystemExit` 也会被拦下转成 `ok: false`
  （demucs 缺 `diffq` 时会 `sys.exit(1)`，`except Exception` 抓不到它）。
- **损坏的音频包跳过并告警**，全部包都解不出才报错。
- **退出走 `shutdown` + 关闭 stdin（EOF 兜底）**，不依赖杀进程。
- **单次请求默认 900s 超时**（`--separator-timeout`），一个卡住的 worker 不该让批处理永久挂住。

## 分离后端

`--separator-backend` 只决定用哪个 worker project，主程序不知道后端是什么。

| 后端 | uv project | 说明 |
|---|---|---|
| `demucs`（默认） | `workers/separator-demucs` | 默认模型 `UVR_Demucs_Model_1`，实测比 `htdemucs_6s` 一致更好 |
| `audio-separator` | `workers/separator-audio-separator` | 人声质量取向（MDX-Net / VR-Arch / MDX23C / RoFormer / ensemble），依赖更重，需要 `--separator-model` 指定模型文件名 |

模型目录按**项目根目录**定位，不依赖 CWD。`demucs` 的模型在
`models/sep/Demucs_Models/v3_v4_repo`（该目录是指向 UVR5 GUI 的 junction，**只读**）；
`audio-separator` 的 `--model-dir` 必须是**扁平**目录，UVR5 GUI 的嵌套布局它不认。

**想比较分离质量**时用 `scripts/compare_separators.py`：它量泄漏、区间对比度、人声占位率三个
代理指标（没有干净人声的真值，所以不假装能算 SDR），所有配置共用同一个固定偏移以免被偏移
估计的差异污染。已测结果与失效过的度量见
[records/2026-09-12-separator-ab.md](../records/2026-09-12-separator-ab.md)。

## 代码布局

仓库是 **uv workspace 管理的 monorepo**。两件事分开看：谁是可一起开发的包（工作区成员，
共享根 `.venv`），谁是需要独立环境的进程（各自一个 project）。后者是那几个 worker、
PySide6 app 与 FastAPI engine；它们的环境怎么来见 [environments.md](environments.md)。

```
packages/karakara-core/     纯后端（发行版 karakara-core，导入名 karakara_core）：流水线、服务、报告
packages/karakara-cli/      CLI（发行版 karakara-cli，导入名 karakara_cli）：参数、批处理、交互模式
packages/karakara/          兼容 shim（发行版 karakara）：只转发 karakara.batch 与 karakara.utils.io
packages/karakara-gui/      图形工具（发行版 karakara-gui，导入名 karakara_gui）
packages/karakara-runtime/  共用底座（只有标准库）：仓库定位、日志配置、行协议
packages/karakara-engine/   HTTP 引擎（独立 uv project，自己的 lock 与 .venv）：align job API
app/                        PySide6 打轴 app 骨架（独立 uv project，自己的 lock 与 .venv）
workers/separator-demucs/   重依赖的 worker 各自一个 uv project（自己的 lock 与 .venv）
workers/separator-audio-separator/
workers/aligner-hfa/        两个对齐服务（同一套 /align 契约，各自一份实现）
workers/aligner-qwen3/
scripts/                    开发与评估脚本 + check_all.py（一次跑完所有环境的闸门）
justfile                    常用命令（`just` 列出全部）
tests/                      仓库级检查：文档链接、入口一致性、worker project 的结构闸门
```

CLI 只做参数解析与装配，流水线逻辑在 core，批处理发现与逐项编排在 CLI，因此都能被直接测试。
命令名 `karakara` 由 `karakara-cli` 提供（`uv run karakara`，等价于 `python -m karakara_cli`）。

`packages/karakara` 是过渡 shim：只保留 `karakara.batch` 与 `karakara.utils.io` 两条 import
路径，分别转发到 `karakara_cli` / `karakara_core`；它**没有 console script**，避免抢
`karakara` 命令。测试暂时仍集中在 `packages/karakara/tests`，import 已指向新包，见
[limits.md](limits.md)。

| 位置 | 职责 |
|---|---|
| `karakara_cli/cli.py` | 参数表 + 单文件/批处理两种模式的编排 |
| `karakara_cli/__main__.py` | `python -m karakara_cli` 入口 |
| `karakara_core/core.py` | 流水线主体：预处理 → 偏移 → 逐行切段 → 对齐 → 产物 |
| `karakara_core/service.py` | 服务层：`KaraokeService.align`、`AlignOptions`、`AlignResult` |
| `karakara_core/reports.py` | 进度事件与逐行/整次运行报告 |
| `karakara_core/errors.py`、`karakara_core/cancel.py` | 服务错误类型与取消协议 |
| `karakara_core/backends.py` | 后端登记表（分离/对齐）、默认地址、对齐后端的语言能力 |
| `karakara_cli/batch.py` | 批处理：配对发现、跑一组输入、逐项回收 |
| `karakara_core/loss_report.py` | 把 llp 的读写报告汇总成「这次读/写丢了什么」的日志（见 [logging.md](logging.md)） |
| `karakara_core/offset.py` | 全局偏移估计与两道校验 |
| `karakara_core/preprocess.py` | 归一化 / 颤音抑制 / 可选压缩 |
| `karakara_core/aligner/` | 对齐器契约与 HTTP `/align` 客户端（两个后端共用） |
| `karakara_core/separator/` | 分离器契约与子进程 worker 适配 |
| `karakara_core/utils/` | 音频 IO、LRC 读写、语言判定、元数据过滤 |
| `karakara/` | 兼容 shim：`karakara.batch` / `karakara.utils.io` 的转发层，无 console script |
| `karakara_runtime/` | 核心与 worker 共用的底座（独立发行版，只有标准库）：仓库定位、日志配置、worker 行协议，见 [logging.md](logging.md) 与 [environments.md](environments.md) |
| `karakara_engine/` | 无状态 HTTP 后端（独立 uv project，`packages/karakara-engine`，默认 `127.0.0.1:8790`）：`/v1/align` job、状态/SSE、取消、`lyrics.lrc` 与 `report.json` artifact；不持有工程，见 [engine README](../../packages/karakara-engine/README.md) |
| `karakara_cli/interactive.py` | 交互模式的文件对话框（tkinter，只在交互模式 import） |
| `karakara_gui/cli.py` | 图形工具的入口（命令名 `karakara-gui`，见 [offset-gui.md](offset-gui.md)） |
| `karakara_app/` | app 骨架：工程/撤销、LRC、音频、时间轴、主窗口、进程内 `KaraokeService` 对齐；入口 `uv run --project app karakara-app`，见 [app/README.md](../../app/README.md) |
| `workers/*/` | 重依赖的 worker 与服务：**独立 uv project**（各自 lock 与 `.venv`），通过路径依赖共用 `karakara-runtime`；启动命令由 `karakara_core/backends.py` 的登记表给出 |
| `scripts/check_all.py` | 一次跑完所有环境的闸门（ruff + 每个环境各自的 ty 与 pytest）；project 清单按目录扫描 |
| `third_party/` | 上游代码的 git submodule（HubertFA；权重在 gitignored 的 `models/`） |
