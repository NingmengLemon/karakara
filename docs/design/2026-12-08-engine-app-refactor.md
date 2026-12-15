# Engine / App 拆分设计

- 状态：设计稿；阶段 1（core 服务化）与 app 骨架、engine align 骨架已落地；CLI 收回 core 与命令集收缩尚未做
- 日期：2026-12-08
- 决策：`core（含 CLI）+ engine + app`，runtime 为共用底座；engine 不保存工程但管理进程内计算资源；工程由 app 持有；app 技术栈已选 PySide6；CLI 作为 `karakara_core.cli` 附加能力，只保留行级歌词逐字化
- 计算资源与访问路径按 [2026-12-14-compute-resource-abstraction.md](2026-12-14-compute-resource-abstraction.md) 修订：app 只经 engine HTTP 使用计算资源，CLI 内嵌 core
- 产品目标：[2026-12-12-product-goal.md](2026-12-12-product-goal.md)
- 关联：当前行为见 [../current/pipeline.md](../current/pipeline.md)、[../current/aligner.md](../current/aligner.md)、[../current/logging.md](../current/logging.md)、[../current/offset.md](../current/offset.md)；本文只描述准备怎么改
- 前情：全库审查在 2026-12-07 做了一轮，P0「没有词级时间仍算成功」已在 2026-12-08 修复；本文不重复审查结论

## 1. 背景与目标

拆分前，`packages/karakara` 同时承担领域逻辑、流水线编排、CLI 参数、批处理、交互式 tkinter、后端登记和产物写出。`packages/karakara-gui` 是一个只调全局偏移的临时工具，还在 import core 内部模块。

产品目标：app 为主，CLI 只保留「行级 LRC -> 逐字 LRC」。这要求结构做四件事：

1. **core 的领域层是纯后端库**：领域模型、流水线、服务层、报告，不依赖 CLI、HTTP、UI；`karakara_core.cli` 是 core 内独立的外层入口，只调用公共 API。
2. **engine 是 FastAPI 后端**：把 core 暴露成 HTTP/OpenAPI，管理短生命周期的 job 与进程内资源池，不持有工程。
3. **cli 是窄命令行**：位于 `karakara_core.cli`，只做单文件/批量的行级歌词逐字化，外加 `doctor`/`version`；默认进程内调 core，不要求 engine。
4. **app 是主产品**：多轨时间轴、波形、预览、手动打轴、工程与缓存都由 app 持有；它始终通过 engine HTTP 取计算能力与资源操作，不进程内调 core 计算；纯手动路径可以完全不用 engine。

workers 保持独立 uv project；runtime 保持共用底座。

## 2. 非目标

- 不在本轮重写分离/对齐算法，也不改 HFA、Demucs、audio-separator 的模型选择。
- 不把 engine 做成多用户服务：app 控制面只监听回环，不做用户账号、配额、数据库；节点面的预共享令牌不属于用户鉴权体系。
- 不承诺旧 `karakara` import 路径的兼容；CLI 命令与参数体验另算。
- 不在本文定 app 的框架（PySide6 / Electron / Tauri / Web / 原生都行），只定它需要的契约。
- 不在本文展开 app 的交互细节；产品路径、界面模型、编辑能力见[产品目标](2026-12-12-product-goal.md)。
- 不把 GUI 代码迁进 engine；app 与 engine 是两个进程、两个构建。
- 不做视频剪辑器，也不做完整 DAW；预览区不是合成器。

## 3. 目标结构

```text
app（主产品；PySide6，独立进程）
  ├─ 本地：音频播放、波形、工程、撤销、LRC 序列化
  └─ OpenAPI / HTTP + SSE ──> karakara-engine
                                ├─> 池与本地启动器 ──> 本地计算节点
                                └─> HTTP ──> 远程计算节点

karakara_core.cli（karakara 命令，core 的附加能力）
  └─ 进程内 ──> karakara-core 公共 API（临时池）
                  └─> HTTP 计算节点（本地拉起或已有）

karakara-core ──> karakara-runtime
workers/*     ──> karakara-runtime
```

```text
packages/
  karakara-core/       # 纯 Python 库：领域、流水线、服务、报告、序列化、cli/ 子包
  karakara-engine/     # FastAPI 后端：app/、jobs/、schemas/、manifest
  karakara-runtime/    # 共用底座：路径、日志、节点协议基础类型
app/                   # PySide6 GUI；workspace 成员，桌面产物独立打包
workers/               # 独立 uv project，提供 HTTP 计算节点
docs/
  current/             # 现状
  design/              # 本类设计稿
  records/             # 实测记录
  archive/             # 历史
```

目标形态下 workspace 成员为 app、core、runtime、engine，CLI 是 core 的 `cli` 子包；只有 `workers/*` 因重依赖保持独立 uv project。engine 的 Web 服务栈不算重依赖，与其余成员共享根环境；只有带 CUDA 的 torch、ONNX 等重依赖留在 worker 环境。`karakara` 命令名保留，console script 由 core 提供，Python import 名是 `karakara_core`（含 `karakara_core.cli`）/ `karakara_engine` / `karakara_runtime`；旧 `karakara-gui` 已删除，`karakara-cli` 包与 `karakara_cli` 导入名删除。桌面打包与签名仍按独立产物处理；是否分仓在阶段 6 再评估。

## 4. 包与依赖

| 包 | 导入名 | 职责 | 允许依赖 |
|---|---|---|---|
| `karakara-core` | `karakara_core` | 领域模型、流水线、服务、节点客户端、报告、LRC 序列化；`cli/` 提供命令行入口 | runtime、llp、numpy、av、requests、标准库 |
| `karakara-engine` | `karakara_engine` | FastAPI 应用、job 管理、资源池、节点注册、schema、OpenAPI、manifest | core、runtime、fastapi、pydantic、uvicorn |
| `karakara-runtime` | `karakara_runtime` | 仓库定位、日志配置、节点协议基础类型 | 仅标准库 |
| app | PySide6 | 工程状态、多轨时间轴、播放、缓存、GUI、OpenAPI 客户端 | engine HTTP（计算与资源）；纯领域类型/LRC 序列化可复用 core |

依赖方向必须单向：

```text
core 领域模块 -> runtime
core.cli -> core 公共 API、argparse/sys（不反向被领域模块 import）
engine -> core, runtime
app -> engine HTTP（全部计算与资源操作）
app -> core（仅纯领域类型与序列化，可选；不得 import compute/adapters）
workers -> runtime
```

core 的领域、服务与节点客户端模块不 import FastAPI、pydantic、uvicorn、argparse、tkinter，也不 import engine/app 或 `karakara_core.cli`；只有 `karakara_core.cli` 可以使用 argparse、`print` 与 `sys.exit`。架构闸门在 `packages/karakara-core/tests/test_architecture.py`，用 AST 按模块检查这些边界，防止以后回流。

core 的依赖也要顺手收缩：`pydantic`、`pypinyin`、`zhconv`、`regex`、`eval-type-backport` 不属于 core 的运行时依赖；`soundfile` 只在测试/worker 用。engine 需要 pydantic，worker 需要各自的重依赖，各自声明。

## 5. core：纯后端

### 5.1 目录

```text
karakara_core/
  capability.py        # 业务能力协议、AlignedWord/LangCode 等纯领域类型
  postprocess.py       # 零长度合并、细分等纯领域算法
  compute/             # spec、registry、instance、pool、errors（见计算资源设计 §3）
  adapters/            # separator_http、aligner_http、local_launch
  cli/
    __main__.py        # karakara 命令入口
    cli.py             # argparse、退出码、人类/JSON 输出
    batch.py           # input glob 展开与配对，调用 BatchService
  service.py           # KaraokeService、BatchService（逐文件执行与逐项报告）
  pipeline.py          # 分离/预处理/offset/对齐/序列化编排
  offset.py  preprocess.py  trim.py
  utils/               # lang、metadata、lrc、io
  loss_report.py
```

资源节点层的完整布局与边界以
[计算资源设计](2026-12-14-compute-resource-abstraction.md) §3 为准。

### 5.2 公开 API

core 以 dataclass 暴露服务，不依赖 pydantic：

```python
@dataclass(frozen=True)
class AlignOptions:
    aligner_backend: str = "hfa"
    aligner_url: str | None = None
    aligner_timeout: float = 120.0
    separator_backend: str = "demucs"
    separator_model: str | None = None
    separator_device: str | None = None
    separator_timeout: float = 900.0
    language: Literal["auto", "zh", "ja", "en"] = "auto"
    target_lang: LangCode | None = None
    ja_granularity: str | None = None
    offset_ms: float | None = None
    estimate_offset: bool = False
    min_vocal_activity: float = 0.01
    existing_byword_policy: ExistingBywordPolicy = "realign"
    refine_collapsed_words: bool = False
    trim_line_tail: TrimOptions | None = None
    preprocess: PreprocessOptions = field(default_factory=PreprocessOptions)
    metadata_filter: MetadataFilterConfig = ...
    only_lines: list[int] | None = None  # app 只重对齐选中行
```

```python
class KaraokeService:
    def separate(self, audio: Path, *, options, progress, cancel) -> SeparateResult
    def analyze(self, audio: Path, lyrics: Lyrics, *, options, progress, cancel) -> AnalysisResult
    def align(self, audio: Path, lyrics: Lyrics, *, options, progress, cancel, vocals: Path | None = None) -> AlignResult
    def align_from_vocals(self, vocals: Path, lyrics: Lyrics, *, options, ...) -> AlignResult
```

- `AlignResult` 包含 `Lyrics`、`RunReport`、可选的 `vocals` 路径/临时产物；core 不负责把 LRC 写到用户路径。
- `BatchService` 负责逐文件执行、调用 `KaraokeService`、逐项收集 `FileReport`；input glob 展开与同目录同 stem 配对在 `karakara_core.cli.batch`，写出交给 CLI。
- `analyze` 返回 app 需要的中间数据：音频时长/采样率、峰值包络、行区间、人声活动、偏移估计与校验、语言判定、分离信息。具体字段在实现时定，但不应让 app 去读日志。
- `progress` 是 `Callable[[ProgressEvent], None]`；`cancel` 是一个可查询/等待的 token。core 在阶段之间与逐行循环里检查；worker 侧的取消由 engine/适配器负责。
- `RunReport` 至少包含：语言、后端/模型、偏移、分离耗时、每行状态（aligned/preserved/skipped/failed）、跳过原因、单元数、零长度数、trim、首末 token 偏移、覆盖率、警告。P0 的「没有词级时间」错误也走这个报告。
- 错误类型：`InvalidOptions`、`ModelMissing`、`WorkerUnavailable`、`AlignmentEnvironmentError`、`NoWordTimingError`、`Cancelled`。CLI 映射退出码，engine 映射 HTTP，app 映射 UI。

### 5.3 手动路径不进入 core

app 的工程模型、多轨、撤销栈、手动打轴都在 app 侧，不塞进 core。即使 app 选 Python 栈，也只在纯领域类型与序列化上复用 core；计算一律经 engine HTTP，不把工程状态塞回 core。core 只负责：

- 解析/序列化歌词；
- 分离、分析、对齐；
- 报告、进度、取消。

粗打后逐字化时，app 把当前行时间写成 LRC 再请求对齐；core 不需要知道“用户刚刚拖了哪个片段”。这样 core 保持纯后端，app 也保留自己的编辑模型。

### 5.4 纯后端边界

以下禁令适用于 core 的领域、服务与节点客户端模块，不适用于外层入口 `karakara_core.cli`：

- `argparse`、`click`、`sys.argv`；
- `print`/`input`、`sys.exit`；
- `tkinter`、`interactive.py`；
- 读取 CLI 环境变量来改变行为（配置由调用方传入）；
- 直接 import `karakara_engine` / app，或领域模块 import `karakara_core.cli`。

`karakara_core.cli` 只允许 import argparse、sys 与 core 公共 API，负责参数解析、输入
匹配、输出与退出码；它不得被领域模块、engine 或 app import。

允许：`logging`（不自配 handler）、文件 IO（读 LRC/音频、写临时产物/批处理结果）、计算节点 HTTP 客户端与本地启动器。

## 6. engine：HTTP 后端与资源管理

### 6.1 目录

```text
karakara_engine/
  __main__.py            # uvicorn 入口
  config.py              # KARAKARA_* 环境变量与默认值
  engine_manifest.py / .json  # 加载、校验与 manifest 本身
  errors.py              # 错误码与统一 JSON 形状
  options.py             # align 选项在请求与 core 两侧的转换和校验
  schemas.py             # pydantic 请求/响应
  app/
    application.py       # create_app()、lifespan、体积与并发中间件
    dependencies.py      # settings、job manager、资源池
    error_handlers.py    # {"error": {code, message, detail, remediation, retryable}}
    routers/             # meta.py、align.py、jobs.py、instances.py（separate.py / analyze.py 未实现）
  nodes.py               # 远程节点注册表、令牌校验、节点探活
  jobs/
    artifacts.py         # lyrics.lrc / report.json 落盘
    manager.py           # 内存 job 表、并发上限、TTL、取消
    models.py            # job 状态与终态集合
    runner.py            # 调 core、资源池与计算节点、写 artifact
```

### 6.2 工程无状态与资源状态

- engine **不保存工程**：没有工程 id、没有音频库、没有长期 LRC 状态。
- 每个请求自带音频（或已分离的人声）与歌词；job 结束后只保留短 TTL 的临时产物，app 下载后自行保存。
- job 表是短生命周期的执行状态，不是工程状态；重启 engine 后旧 job 可以丢，app 需要重试。
- engine 的进程内资源池与节点表是运行期资源状态，不持久化；重启后丢弃，不影响 app 的工程状态。
- app 负责工程、音频、LRC、vocals、峰值、报告、缓存与撤销。

这是有意的取舍：engine 简单、可重启、可远程；代价是 app 必须自己缓存与重试。为了不让每次重对齐都重新分离，约定的做法是：

- `POST /v1/separate` 产出 vocals 文件，app 下载并按内容哈希缓存；
- 后续 `POST /v1/align` / `/v1/analyze` 可以带 `vocals` 文件，engine 跳过分离；
- app 的缓存键至少包含音频内容、分离后端/模型、预处理配置；预处理变了要重新分离或重新预处理；
- 对齐是确定性的：同一份 vocals + 同一份 LRC + 同一组选项，结果应逐字节一致；这保证导出可复现。
- 局部重对齐只替换选中行，依据是 `only_lines` 契约与 app 的锁定过滤；与对齐确定性无关。

### 6.3 API 草案

所有路径带 `/v1`，便于以后演进。默认 `127.0.0.1:8790`（避开对齐服务的 8788）。

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/v1/health` | 存活与版本 |
| GET | `/v1/engine_manifest` | 名称、版本、API 版本、端口、能力、默认值 |
| GET | `/v1/version` | 简短版本信息 |
| GET | `/openapi.json` | OpenAPI |
| POST | `/v1/separate` | 音频 -> vocals/伴奏等 artifact；job |
| POST | `/v1/analyze` | 音频/人声 + LRC -> 时长、峰值、行区间、活动度、偏移估计、分析结果；job |
| POST | `/v1/align` | 音频/人声 + LRC + options -> 结构化歌词、LRC、report；job |
| GET | `/v1/jobs/{job_id}` | 状态、阶段、进度、错误 |
| GET | `/v1/jobs/{job_id}/events` | SSE 进度事件 |
| POST | `/v1/jobs/{job_id}/cancel` | 取消 |
| GET | `/v1/jobs/{job_id}/result` | JSON 结果（Lyrics/Report） |
| GET | `/v1/jobs/{job_id}/artifacts/{name}` | 下载 artifacts（lrc/vocals/instrumental/peaks/json） |
| GET | `/v1/instances` | 资源实例列表与状态 |
| POST | `/v1/instances` | 预热本地受管实例；请求体不接受 command/url |
| GET | `/v1/instances/{id}` | 单实例状态与最近错误 |
| DELETE | `/v1/instances/{id}?mode=graceful\|force` | 停止受管实例；非受管实例返回 `409 not_managed` |
| POST | `/v1/shutdown` | engine 优雅退出 |

实现状态（2026-12-14）：只有 `/v1/health`、`/v1/version`、`/v1/engine_manifest`、
`/v1/align` 与 `/v1/jobs/*`（含 `/events`、`/cancel`、`/result`、`/artifacts`）落地；
`/v1/separate`、`/v1/analyze` 未实现。§6.2 里「后续 `align` 可以带 `vocals` 跳过分离」
也没有实现，app 已分离的 stem 目前无法通过 engine 复用。

请求形状：

- `multipart/form-data`：`audio`（或 `vocals`）、`lyrics`（LRC 文本或文件）、`options`（JSON 字符串）。
- `lyrics` 始终是完整 LRC；`only_lines` 只列出本次要重对齐的未锁定行，core 对未列出的行原样保留，所以索引基准不会缺行。没有传 `only_lines` 则整首。
- `lyrics` 用 app 当前编辑后的行时间，因此「粗打后逐字化」不需要额外的行区间字段。
- `separate` 至少返回 `vocals`；能同时返回 `instrumental` 时一起返回。多歌手/多 stem 是后续能力，先把响应结构留成 `stems`。
- 单文件/批处理在 engine 里不做批量目录发现；批量是 CLI 的事。app 需要多文件时自行提交多个 job。

job 状态：

```json
{
  "job_id": "...",
  "kind": "align",
  "status": "queued|running|succeeded|failed|cancelled",
  "stage": "separating|preprocessing|offset|aligning|serializing",
  "progress": {"current": 12, "total": 28},
  "message": "aligning line 12",
  "created_at": "2026-12-12T00:00:00Z",
  "finished_at": null,
  "error": null
}
```

错误响应带可执行的 remediation，客户端必须保留 `detail`：

```json
{
  "error": {
    "code": "model_missing",
    "message": "HubertFA 模型不存在",
    "detail": "models/aligner/HubertFA/model.onnx",
    "remediation": "见 models/aligner/HubertFA/SOURCE.md，或运行 git submodule update --init third_party/HubertFA",
    "retryable": false
  }
}
```

### 6.4 job、并发与取消

- job 并发上限由 `KARAKARA_CONCURRENCY` 控制，与每个 spec 的节点实例数解耦；GPU 分离与对齐都会抢显存。
- 队列在内存里；超出上限返回 429/503，不无限排队。
- 取消是协作式的：core 在阶段/行之间检查；本地受管分离节点卡在模型里时由 engine 强停进程树（不占用 GRACEFUL 的 grace_s）；远程注册节点只能发取消，不能在远端强杀；对齐节点取消只停止等待。
- 每个 job 用独立临时目录；结束后保留 artifacts 到 TTL（例如 30 分钟），后台清理。
- 进度事件至少包含 stage、current、total、message；SSE 一行一个 JSON，断线不影响 job。
- engine 不做工程持久化，不做数据库；app 负责保存。

### 6.5 manifest、配置与安全

`engine_manifest.json` 描述 name、version、api_version、port、capabilities、defaults；
`/v1/engine_manifest` 返回同一份。app 用它判断能力，而不是猜版本。

配置从环境变量读，不从 CLI 读：`KARAKARA_ENGINE_PORT`、`KARAKARA_NODE_HOST/PORT`、
`KARAKARA_NODE_TOKEN`、`KARAKARA_TEMP_DIR`、
`KARAKARA_ALIGNER_URL`、`KARAKARA_NODE_ALLOWED_HOSTS`、`KARAKARA_CONCURRENCY`、
`KARAKARA_MAX_ACTIVE_JOBS`、`KARAKARA_JOB_TTL_S`、`KARAKARA_ALIGNER_TIMEOUT`、
`KARAKARA_SEPARATOR_TIMEOUT`、`KARAKARA_LOG_LEVEL/FILE`。engine 没有 `argparse` 业务参数；
`python -m karakara_engine` 只负责启动 uvicorn。`KARAKARA_SEPARATOR_CMD` 的隐式覆盖删除，本地节点命令由宿主
配置显式传入，不属于 app 的 HTTP 请求体。节点启动只执行已同步环境的 console script 或显式 `command`，不调用 uv、不自动同步环境。
`KARAKARA_NODE_TOKEN` 同时用于节点注册校验和 engine 调用远程节点；token 不进入
spec、API 响应或日志。

控制面只能绑定回环地址，端口由 `KARAKARA_ENGINE_PORT` 选择，不接受非回环监听；
app 控制面路由只接受回环来源。远程计算节点的注册由独立节点面监听
（`KARAKARA_NODE_HOST/PORT`）提供，显式开启并要求 `KARAKARA_NODE_TOKEN`，不走 app
控制面。CORS 中间件与 `KARAKARA_CORS_ORIGINS` 尚未实现；节点 URL 由
`KARAKARA_NODE_ALLOWED_HOSTS` 白名单约束。

## 7. CLI：只保留行级歌词逐字化

```text
karakara align   -l song.lrc -a song.flac -o song.kara.lrc [options]
karakara batch   "songs/**/*.lrc" [--output-dir ...] [options]
karakara doctor
karakara version
```

- CLI 是 core 的附加能力，入口为 `karakara_core.cli`，console script 由 `karakara-core`
  提供；不保留独立的 `karakara-cli` 包与 `karakara_cli` 导入名。
- `align` 与 `batch` 只做「音频 + 行级 LRC -> 逐字 LRC」。这是 CLI 唯一的产品能力。
- 默认进程内调 `karakara_core`，不要求启动 engine，也不提供 `--engine-url` 模式。engine 是 app 的后端，不是 CLI 的运行前提。
- CLI 不调用 engine 的 HTTP API；它的临时池通过 core 的节点 HTTP 客户端访问计算节点。
- 旧命令 `karakara -l ... -a ...` 在迁移期保留为 `align` 的别名，给一个弃用提示；不要突然破坏脚本。
- `--json` 输出 `RunReport`/`FileReport`，方便 CI/调试；人类输出仍然简洁。
- `align` 默认输出 `<lyrics>.kara.lrc`，可用 `-o` 覆盖；缺少必填输入或输出冲突时非零退出，不弹交互提示。
- `batch` 的输入是命令行给出的 glob 模式，由程序展开后按同目录同 stem 配对 LRC 与音频，
  排除 `*.kara.lrc`；未配对或同名音频不唯一的项默认跳过并汇总，`--strict-pairs`
  时失败。`--output-dir` 与 `--fail-fast` 保留，不再提供目录扫描器与 `--batch-dir`。
- `doctor` 检查模型/submodule、节点可执行入口、配置路径；缺失时给出安装/同步提示但不自动执行；不要求 engine 在跑。`version` 只有一个 core/CLI 版本。
- 删除 `interactive.py` 与 tkinter；文件对话框和 `input()` 补全都删除。无参数时只
  打印帮助。文件选择、工程、时间轴编辑都交给 app。
- 旧 `karakara-gui` 已删除；app 里的手动微调取代它的偏移对照用途。

## 8. app：主产品与工程持有者

app 的技术栈已选 PySide6，契约仍先定。产品与交互见[产品目标](2026-12-12-product-goal.md)。

- app 本地持有工程：音频、多轨时间轴、LRC、vocals 缓存、峰值、分析结果、逐行报告、用户编辑与撤销。
- app 始终通过 engine 的 HTTP/OpenAPI 取计算能力与资源操作；即使选 PySide6 也使用 HTTP 客户端，不进程内调 core 计算，不持有 `Pool`。app 不 import engine 服务端实现或 cli。
- app 可以通过 `/v1/instances` 预热、查看、停止本地受管实例；`command` 只来自宿主配置（CLI 参数、engine 环境变量、登记表默认值），`url` 只来自 engine 配置或节点面注册，二者都不通过 app 的 HTTP 请求传递，外部节点不能经 `/v1/instances` 接入。
- 上传音频到 `/v1/separate`，上传音频/LRC 到 `/v1/analyze`；下载 vocals/peaks/report 并缓存。
- 重对齐时带 `vocals` 与 `only_lines`，避免重新分离和全量对齐；`lyrics` 仍完整，锁定行不列进 `only_lines`。
- 用 SSE 显示进度、支持取消、失败重试；job TTL 过期时重新提交。
- app 的工程文件格式自定（JSON + 音频路径/缓存目录）；不要依赖 engine 保存状态。
- 多轨时间轴、波形、预览、偏移、逐行锁定/跳过、手动打轴、撤销/重做都由 app 做；engine 与 core 只提供数据与计算。
- 纯手动路径不依赖 engine：engine 停止、模型缺失、没有 GPU 时仍能建工程、打轴、导出。
- app 不把日志当接口；一切状态来自 job result/report。

app 技术选型至少要满足：

- 多轨波形与片段的高性能绘制、缩放、命中测试；
- 低延迟音频播放、定位、循环、变速；
- 本地文件系统访问、原子写入、工程自动保存；
- 键盘优先的编辑操作与撤销栈；
- 能生成/维护 OpenAPI 客户端；
- Windows 上可打包，是否跨平台由选型决定。

## 9. 数据与契约

### 9.1 核心 DTO

- `AlignOptions`：第 5 节的字段；所有选项显式，默认值集中在一处。
- `ProgressEvent`：`stage`、`current`、`total`、`message`、`line_index`、`line_text`。
- `LineReport`：`index`、`text`、`status`、`reason`、`start_ms`、`end_ms`、`units`、`zero_length`、`trimmed`、`first_token_start`、`last_token_end`、`coverage`、`warnings`。
- `RunReport`：`language`、`backend`、`model`、`offset_ms`、`separation_elapsed_s`、`counts`、`lines`、`artifacts`、`error`。
- `AlignResult`：`lyrics`、`report`、`vocals_path?`、`duration_ms`。
- `AnalysisResult`：`duration_ms`、`sample_rate`、`peaks`、`line_windows`、`vocal_activity`、`offset_estimate`、`language`、`separation`。

### 9.2 API 序列化

- engine 用 pydantic 模型映射 core dataclass；不要直接序列化 llp 的 `Lyrics` 内部对象。
- LRC 文本作为 artifact/`text` 字段返回，同时返回结构化的行/词元供 app 使用。
- OpenAPI 由 FastAPI 生成，提交 `openapi.json` 快照；测试比较生成结果与快照，防止无意改契约。
- app 用 OpenAPI 生成器或手写 HTTP 客户端调用 engine；即使 app 是 PySide6，也只通过 HTTP 使用计算与资源。CLI 不调用 engine 的 HTTP API；它的临时池通过 core 的节点 HTTP 客户端访问计算节点。
- API 版本放 `/v1` 与 manifest 的 `api_version`；破坏性变更升 `/v2` 或加能力标志。

### 9.3 LRC 序列化

若 app 不是 Python 栈，app 侧必须能独立序列化 LRC；若选 PySide6，可复用 core 的序列化。为保证与 CLI/engine 一致：

- LRC 方言以当前 CLI 产物为准，用共享的 golden fixtures 固定；
- 同一份结构化歌词，core/engine 与 app 导出的 LRC 必须逐字节一致；
- 新增格式先写 fixtures，再写实现；
- 不允许 app 与 core/engine 各有一套“差不多”的序列化。

## 10. 数据流

### 10.1 CLI 单文件

```text
karakara_core.cli -> 读 LRC/音频 -> core 公共 API 创建临时池并 align(options)
  -> 分离（HTTP 节点）-> 预处理 -> offset -> 逐行切段 -> 对齐（HTTP 节点）-> 合并/序列化
  -> AlignResult(lyrics, report)
CLI 写 .kara.lrc，打印摘要/错误，关闭临时池
```

### 10.2 CLI 批处理

```text
karakara_core.cli -> 展开 input glob -> 同目录同 stem 配对 -> core BatchService
  -> 每文件 AlignResult/FileReport -> CLI 写文件 + JSONL/摘要 -> 关闭临时池
```

### 10.3 app：aligner 先行

```text
app 上传 audio -> /v1/separate；上传 audio + LRC -> /v1/analyze
  -> job 进度/SSE -> 下载 vocals/peaks/分析结果 -> app 缓存
app 用户检查报告、调偏移、编辑行
app 上传 vocals + LRC + options -> /v1/align
  -> job 结果 -> app 应用逐字时间 -> 用户微调 -> 导出
```

### 10.4 app：粗打后逐字化

```text
app 用户在时间轴上打行级时间（不需要 engine）
app 把当前行时间写成完整 LRC，选中若干未锁定行 -> /v1/align（lyrics 完整，only_lines 只列选中行）
  -> engine 只对这些行切词 -> app 替换选中行，保留未选中行与锁定行
```

### 10.5 app：纯手动

```text
app 用户在时间轴上打行/词时间（不需要 engine）
  -> app 一致性检查 -> app 自己序列化 LRC -> 导出
```

## 11. 测试与闸门

- core 非 CLI 部分：纯单元测试为主；节点客户端测试用只依赖标准库的假 HTTP 节点，不依赖 FastAPI；worker 业务用 fake；报告/进度/取消有测试。
- `karakara_core.cli`：退出码、JSON 输出、input glob 配对、`align`/`batch`/`doctor`/`version`；不测 engine 模式（不存在）。
- engine：FastAPI `TestClient` 真 multipart；job 生命周期、SSE、取消、错误映射、artifact TTL；OpenAPI 快照。
- app：时间轴/工程/撤销/序列化的单元测试；LRC golden fixtures；手动模式不启动 engine 的 E2E；接 engine 的 aligner 路径 E2E。
- workers：现有测试保留；契约测试加真 multipart，不只调路由函数。
- 架构闸门：`packages/karakara-core/tests/test_architecture.py` 按模块检查：core 领域/服务/节点客户端不 import argparse/tkinter/FastAPI/engine/app/`karakara_core.cli`；只有 `karakara_core.cli` 可 import argparse、使用 `print`/`sys.exit`；app 不得 import `karakara_core.compute`/`adapters`/`karakara_core.cli`，不得创建 `Pool`，纯领域类型与序列化可以复用；app 不 import engine 服务端实现；engine 不 import CLI/app。
- 质量闸门：`just check` 扩到 core/engine/runtime/workers（core 内含 CLI 测试）；加 timeout、coverage 门槛、OpenAPI 快照检查、Windows CI。
- 现有 `test_docs` 继续查链接；设计稿实现后把行为写进 `docs/current`，把迁移历史写进 `docs/archive/changelog.md`。

## 12. 迁移阶段

每一步都保持 `just check` 绿，不做大爆炸重写。阶段 3 与阶段 4 可以并行。
CLI 位置、HTTP 节点、资源池与 app 切换计算路径的执行顺序以
[计算资源设计](2026-12-14-compute-resource-abstraction.md) §11 为单一来源；本节只列产品功能阶段，不单独给这些工作排序。

### 阶段 0：目标、设计与 P0（已完成）

- 产品目标与拆分设计落文档。
- 已修「没有词级时间仍算成功」。
- 后续补 characterization：现有 CLI 行为、产物字节、错误退出码。

### 阶段 1：core 服务化（行为不变，已完成）

- 在现有包里加 `AlignOptions`/`AlignResult`/`RunReport`/`LineReport`/`ProgressEvent`/`CancelToken`。
- `gen_kara` 外层改成 `KaraokeService.align`；旧函数已移除，CLI 改用服务。
- 把 `interactive` 从 core 调用链移出；core 领域层不再 `input`/`print`/`sys.exit`。
- 测试：报告/进度/取消/失败路径；现有测试全绿。

### 阶段 2：core 与 CLI 位置（目标：CLI 收回 core；尚未做）

执行顺序见计算资源设计 §11 的阶段 2。

- 目标形态：CLI 位于 `karakara_core.cli`，console script 由 core 提供；删除
  `karakara-cli` 包与 `karakara_cli` 导入名；workspace 成员为 app、core、runtime、engine，只有 `workers/*` 因重依赖保持独立 project。
- CLI 收缩为 `align`/`batch`/`doctor`/`version`、删除 `interactive.py` 与 tkinter；
  `batch` 改为 input glob 配对，移除目录扫描与 `--batch-dir`；`align` 缺少 `-o` 时
  默认写同目录 `<lyrics>.kara.lrc`，不进入交互。
- 架构闸门改成模块级：领域/服务/节点客户端不 import
  argparse/tkinter/FastAPI/pydantic/engine/app/`karakara_core.cli`；只有
  `karakara_core.cli` 可使用 argparse、`print`、`sys.exit`；engine 不 import CLI/app。
- 旧 `packages/karakara` 兼容层已删除，不再保留 `karakara.*` import 路径；`karakara_cli`
  导入名随收回删除，CLI 测试搬入 core 的 `tests/`。

### 阶段 3：app 骨架与手动路径（骨架已完成，可与阶段 4 并行）

- 开始前定 app 技术栈（PySide6 / 纯 WebUI / Tauri），用可抛弃的交互原型验证多轨时间轴、波形、播放、敲击/拖拽、预览的交互与性能。
- 新建 `app/`：工程模型、轨道模型、时间轴、波形、预览、传输控制、撤销栈。
- 手动打轴：行/词建拆合、拖边界、设到播放头、微调、吸附、循环试听。
- LRC 导入导出与 golden fixtures；工程保存/自动保存/恢复。
- 这一阶段不接 engine，纯手动路径先跑通。

### 阶段 4：engine 骨架与完整 job API（align job 已完成，separate/analyze 未做）

- 新建 `karakara-engine`：`health`/`engine_manifest`/`version`/`openapi.json`；`jobs` 管理。
- `/v1/separate`、`/v1/analyze`、`/v1/align`、`/v1/jobs`、SSE、cancel、artifacts、TTL；错误映射。
- 并发由 `KARAKARA_CONCURRENCY` 控制；节点超时/取消；日志与请求 ID。
- `TestClient` + OpenAPI 快照；E2E：sample 的 separate -> analyze -> align。

### 阶段 5：app 接 aligner（目标：仅 engine HTTP）

app 切纯 HTTP 的执行顺序见计算资源设计 §11 的 3c。

- app 接计算层：全部经 engine HTTP 客户端完成分离、分析、对齐、进度、取消；删除进程内 core 计算路径与池。实例操作随计算资源设计的实例接口落地。
- aligner 先行：逐字初稿、逐行报告、应用/撤销。
- 粗打后逐字化：完整 LRC + `only_lines` 只列选中未锁定行，保留锁定行与未选中行。
- 分离结果缓存；重对齐不重复分离。
- 旧 `karakara-gui` 已删除。

### 阶段 6：格式、多轨与打磨

- 更多导出格式；格式适配层与 fixtures。
- 多歌手、多参考音轨、和声/翻译/罗马音轨。
- 性能、打包、安装、模型分发、错误恢复。
- 评估是否把 engine/app 分仓；当前先 monorepo。

### 阶段 7：收尾

- 依赖收缩、死代码清理、CI/coverage、justfile/docs、发行说明。
- `docs/current` 记录实现后的行为；`docs/archive/changelog.md` 记录阶段迁移。

## 13. 技术风险与开放问题

产品层面的选型、工程格式、多歌手/参考轨问题见[产品目标](2026-12-12-product-goal.md) §14。

- **app 选型**：PySide6 的 Qt Widgets/Qt Quick 取舍、4000 片段下的帧率、打包与签名；Web/Tauri 的音频延迟、WebView2 版本、Python sidecar 生命周期。先用原型验证，不要先押栈。
- **多轨时间轴的工作量**：这是新产品的主体，不是“加一个 GUI”。先用原型验证交互，再决定投入。
- **音频延迟与设备**：PortAudio/WASAPI shared/exclusive、blocksize、USB DAC/蓝牙、换设备后的延迟补偿；报告值不等于端到端实测。
- **LRC 序列化分叉**：app 与 core/engine 两套实现容易“差不多但不一致”；用 golden fixtures 钉住。
- **engine 不保存工程 + app 缓存**：engine 持有进程内资源池，但不保存工程；app 必须自己缓存 vocals/peaks/report，缓存键与清理策略要定，否则重复分离与磁盘膨胀。
- **大文件上传**：本地 20MB 级音频/人声可接受；远程节点通过 HTTP 回传产物，要限制请求体大小与临时文件生命周期，不依赖共享路径。
- **进度/取消**：SSE 比 WebSocket 简单，够用；本地受管分离节点取消直接强停进程树，远程节点只能协作式取消，对齐节点取消只停止等待。
- **OpenAPI 客户端**：生成器、版本与快照要钉住；生成物是否入库要定。
- **API 版本**：`/v1` 与 manifest `api_version`；破坏性变更的兼容策略。
- **CLI 兼容**：旧 `karakara -l ...` 保留多久；`--json` 的 schema 稳定性。
- **Windows-only**：CI 至少 Windows；app 是否跨平台取决于选型。
- **安全**：控制面只监听回环；远程计算节点需要显式开启非回环监听并共享令牌；CORS 默认收紧。
- **分离确定性与缓存**：app 缓存 vocals 后，重对齐不再受 run-to-run 分离差异影响；缓存键要包含预处理配置。

## 14. 验收标准

- `karakara_core` 的领域/服务/节点客户端不 import argparse/tkinter/FastAPI/engine/app/CLI；只有 `karakara_core.cli` 作为外层入口使用 argparse、`print`、`sys.exit`；架构闸门通过。
- `karakara` CLI 由 `karakara_core.cli` 提供，没有独立 `karakara-cli` 包；在**不启动 engine**的情况下完成单文件与 input glob 批处理；除已修复的 P0 错误、CLI 命令收缩、默认输出、去交互和 glob 批处理外，产物行为与现在一致；另有 `doctor`/`version`。
- `karakara-engine` 启动后 `/openapi.json`、`/v1/engine_manifest`、`/v1/health` 可用；一个 sample 能走 separate/analyze/align job 并下载 artifact。
- app 能通过 engine HTTP 完成 aligner 先行与粗打后逐字化两条路径：上传、进度、取消、offset、逐行报告、局部重对齐、保存。
- app 不持有池、不进行进程内计算；所有计算与实例操作经 engine HTTP。
- app 的纯手动路径在 engine 停止时完成建工程、打行/词、撤销、导出。
- app 与 core/engine 对同一份结构化歌词导出的 LRC 逐字节一致（golden fixtures）。
- `just check` 覆盖 core/engine/runtime/workers（core 内含 CLI 测试）且全绿；Windows CI 跑同一套。
- `docs/current` 记录实现后的行为；`docs/archive/changelog.md` 记录阶段迁移；本文在实现完成后归档或标注为已完成。
