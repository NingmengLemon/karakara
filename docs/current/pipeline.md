# 主流程与架构

这一页讲清楚两件事：**一次运行里数据怎么流动**，以及**为什么有两块东西跑在别的进程里**。
想直接跑起来看 [README](../../README.md)；想改某个环节，这里有它在代码里的位置。

## 一次运行

```
源音频 ──> 分离人声（独立 worker 进程）──> 预处理 ──┬──> 全局偏移估计
                                                  └──> 逐行切段 ──> 对齐（HTTP 服务）──> 词级 LRC
```

行级 LRC 与音频按**同目录同名**配对；产物默认写成同目录下的 `<名字>.kara.lrc`。

图里的隐式分离是 CLI 与 engine 的路径。app 走同一套 core，区别是分离变成用户显式的
一步（`Track -> Separate Audio...`）：产物成为音频树里的叶子轨，对齐时把歌词轨绑定的
那条叶子作为 `vocals` 传给服务层，core 跳过分离。两种位置的差别见
[app/README.md](../../app/README.md) 与
[design/2026-12-13-audio-tree-text-draft.md](../design/2026-12-13-audio-tree-text-draft.md)。

各环节的现状：

| 环节 | 做什么 | 在哪 |
|---|---|---|
| 分离 | 从混音里取出人声轨，写 32 位浮点 WAV 到临时目录 | `karakara_core/separator/`，worker 见 `workers/separator-*/` |
| 预处理 | 响度归一化（默认开）、颤音抑制（默认开）、动态范围压缩（默认关） | `karakara_core/preprocess.py` |
| 全局偏移 | 估计一个常量偏移，过不了校验就不动 | `karakara_core/offset.py`，现状见 [offset.md](offset.md) |
| 逐行切段 | 每行取 `[本行起点, 行尾)`；无显式行尾时取下一行起点 | `karakara_core.core._line_sample_range` |
| 对齐 | 音频片段 + 行文本 → 逐单元 `(文本, 起, 止)` | `karakara_core/aligner/`，现状见 [aligner.md](aligner.md) |
| 产物 | 合并零长度单元后序列化，foobar2000 兼容的逐字标签、3 位小数 | `karakara_core/utils/lrc.py`、`karakara_core.core._merge_zero_length_tokens` |

## 为什么要拆成两个独立进程

分离（Demucs 系）和对齐（HubertFA）各自需要 PyTorch 与模型，而主程序不需要。
拆开之后：

- **主环境保持精简**：核心运行时依赖只有 6 个
  （`av / lemony-lrc-parser / karakara-runtime / numpy / requests / typing-extensions`），
  app 另外带 `PySide6 / sounddevice / soundfile / charset-normalizer`。
  CUDA 版 PyTorch 单独就占约 2.7GB，装上它主环境会大一个数量级。
- **版本诉求不再打架**：两个分离 worker 的 numpy 诉求相反（demucs 钉 `numpy<2`，
  audio-separator 要 `numpy>=2`），主环境也是 `numpy<2`；进程隔离后各用各的。
- **不强制 GPU**：主进程不初始化 CUDA 上下文；两个 worker 都可以指向另一台机器或另一个环境。

环境怎么准备、CUDA 索引怎么配、改了依赖之后要做什么，见 [environments.md](environments.md)。

## 与计算节点的协议

分离 worker 与对齐服务都是 **HTTP 计算节点**。本地节点由 `SubprocessStemSeparator` 拉起：
父进程读 stdout 的一行启动握手拿到实际端口，之后上传音频、查询信息、下载产物与关闭都走
HTTP；stderr 直接继承给父进程（节点日志与 Demucs 进度条从那里透出）。父进程还会把当前的
日志级别、日志文件与节点 Bearer token 通过环境变量传给节点，所以 `-v` / `--log-file`
覆盖整条链路；详见 [logging.md](logging.md)。

协议常量、错误码、统一错误信封与启动握手的数据结构在 `karakara_runtime.node`；节点服务端在
`workers/*/src/*/server.py`，客户端分别有 `karakara_core/separator/subprocess.py` 与
`karakara_core/aligner/http/client.py`。

公共接口：

- `GET /v1/health`：存活与就绪检查。
- `POST /v1/info`：协议版本、能力、后端、模型与设备可用性检查；不加载模型。
- `POST /v1/shutdown`：本地节点优雅退出。
- `POST /v1/separate`：multipart 上传音频与参数，返回产物描述；产物由
  `GET /v1/requests/{request_id}/artifacts/{name}` 下载，`DELETE /v1/requests/{request_id}`
  释放或取消请求。协议里不出现节点主机路径。
- `POST /v1/align`：multipart 上传音频、文本与对齐参数，返回逐字结果 JSON。
- 所有节点接口都要求 `Authorization: Bearer <token>`；本地节点的 token 由拉起方生成并经
  `KARAKARA_NODE_TOKEN` 传入。
- 错误统一为 `{"error": {"code": "...", "message": "...", "retryable": false}}`。

几条契约，改 worker 时必须守住：

- **进程常驻，模型只加载一次。** 不做「每首歌起一次进程」：冷启动约 2.6 秒（主要是
  `import torch`），几十首的批量会白白多花一两分钟。
- **stdout 只允许出现启动握手这一行 JSON。** 节点启动后把 stdout 重定向到 stderr，
  免得第三方库乱打印污染通道。
- **单条请求失败不会杀掉节点。** `SystemExit` 也会被拦下转成错误信封
  （demucs 缺 `diffq` 时会 `sys.exit(1)`，`except Exception` 抓不到它）。
- **退出走 `POST /v1/shutdown`**，超时后才强停进程。
- **单次请求默认 900s 超时**（`--separator-timeout`），一个卡住的节点不该让批处理永久挂住。

## 分离后端

`--separator-backend` 只决定用哪个 worker project，主程序不知道后端是什么。

| 后端 | uv project | 说明 |
|---|---|---|
| `demucs`（默认） | `workers/separator-demucs` | 默认模型 `UVR_Demucs_Model_1`，实测比 `htdemucs_6s` 一致更好 |
| `audio-separator` | `workers/separator-audio-separator` | 人声质量取向（MDX-Net / VR-Arch / MDX23C / RoFormer / ensemble），依赖更重，需要 `--separator-model` 指定模型文件名 |

模型目录按**项目根目录**定位，不依赖 CWD。`demucs` 的模型在
`models/sep/Demucs_Models/v3_v4_repo`（该目录是指向 UVR5 GUI 的 junction，**只读**）；
`audio-separator` 的 `--model-dir` 必须是**扁平**目录，UVR5 GUI 的嵌套布局它不认。

包级容错只有 demucs 后端有：它按包解码，坏包跳过并告警，全部包都解不出才报错；
audio-separator 后端整文件解码，文件坏了就是整条失败。

**想比较分离质量**时用 `scripts/compare_separators.py`：它量泄漏、区间对比度、人声占位率三个
代理指标（没有干净人声的真值，所以不假装能算 SDR），所有配置共用同一个固定偏移以免被偏移
估计的差异污染。已测结果与失效过的度量见
[records/2026-09-12-separator-ab.md](../records/2026-09-12-separator-ab.md)。

## 代码布局

仓库是 **uv workspace 管理的 monorepo**。两件事分开看：谁是可一起开发的包（工作区成员，
共享根 `.venv`），谁是需要独立环境的进程（各自一个 project）。后者是那几个 worker 与
FastAPI engine；它们的环境怎么来见 [environments.md](environments.md)。

```
packages/karakara-core/     纯后端（发行版 karakara-core，导入名 karakara_core）：流水线、服务、报告
packages/karakara-cli/      CLI（发行版 karakara-cli，导入名 karakara_cli）：参数、批处理、交互模式
packages/karakara-runtime/  共用底座（只有标准库）：仓库定位、日志配置、节点协议数据
packages/karakara-engine/   HTTP 引擎（独立 uv project，自己的 lock 与 .venv）：align job API
app/                        PySide6 打轴 app（workspace 成员，与根共享 .venv）
workers/separator-demucs/   重依赖的 worker 各自一个 uv project（自己的 lock 与 .venv）
workers/separator-audio-separator/
workers/aligner-hfa/        对齐服务（/v1/align 契约，HFA 推理）
scripts/                    开发与评估脚本 + check_all.py（一次跑完所有环境的闸门）
justfile                    常用命令（`just` 列出全部）
tests/                      仓库级检查：文档链接、入口一致性、worker project 的结构闸门
```

CLI 只做参数解析与装配，流水线逻辑在 core，批处理发现与逐项编排在 CLI，因此都能被直接测试。
命令名 `karakara` 由 `karakara-cli` 提供（`uv run karakara`，等价于 `python -m karakara_cli`）；
core/cli 的测试分别在 `packages/karakara-core/tests` 与 `packages/karakara-cli/tests`。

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
| `karakara_core/aligner/` | 对齐器契约与 HTTP `/v1/align` 客户端（HFA 服务） |
| `karakara_core/separator/` | 分离器契约与本地 HTTP 节点客户端 |
| `karakara_core/utils/` | 音频 IO、LRC 读写、语言判定、元数据过滤 |
| `karakara_runtime/` | 核心与 worker 共用的底座（独立发行版，只有标准库）：仓库定位、日志配置、节点协议数据，见 [logging.md](logging.md) 与 [environments.md](environments.md) |
| `karakara_engine/` | 无状态 HTTP 后端（独立 uv project，`packages/karakara-engine`，默认 `127.0.0.1:8790`）：`/v1/align` job、状态/SSE、取消、`lyrics.lrc` 与 `report.json` artifact；不持有工程，见 [engine README](../../packages/karakara-engine/README.md) |
| `karakara_cli/interactive.py` | 交互模式的文件对话框（tkinter，只在交互模式 import） |
| `karakara_app/` | app（产品本体，workspace 成员）：工程/撤销、LRC 导入导出、两层音频树与显式分离、歌词轨绑定、时间轴（标尺播放头、波形、行/词块）、TextDraft 与 Tap Workspace、逐行报告；对齐默认走进程内 `KaraokeService`，可切 engine HTTP。轨道头音频轨是 `E`/`S`，歌词轨是 `H`/`S`；入口 `uv run karakara-app`，见 [app/README.md](../../app/README.md) |
| `workers/*/` | 重依赖的 worker 与服务：**独立 uv project**（各自 lock 与 `.venv`），通过路径依赖共用 `karakara-runtime`；启动命令由 `karakara_core/backends.py` 的登记表给出 |
| `scripts/check_all.py` | 一次跑完所有环境的闸门（ruff + 每个环境各自的 ty 与 pytest）；worker project 按目录扫描，engine 是固定路径 |
| `third_party/` | 上游代码的 git submodule（HubertFA；权重在 gitignored 的 `models/`） |
