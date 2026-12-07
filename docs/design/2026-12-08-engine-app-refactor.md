# Engine / App 拆分设计

- 状态：设计稿，未实现
- 日期：2026-12-08
- 决策：`core + engine + cli + app` 四块；engine 无状态；project 由 app 持有；app 技术栈待定
- 关联：当前行为见 [../current/pipeline.md](../current/pipeline.md)、[../current/aligner.md](../current/aligner.md)、[../current/logging.md](../current/logging.md)；本文只描述准备怎么改
- 前情：全库审查在 2026-12-07 做了一轮，P0「没有词级时间仍算成功」已在 2026-12-08 修复；本文不重复审查结论

## 1. 背景与目标

现在 `packages/karakara` 同时承担领域逻辑、流水线编排、CLI 参数、批处理、交互式 tkinter、后端登记和产物写出。GUI 还在同一个仓库里 import core 内部模块。结果是：

- core 不纯：`argparse`、`print`、`input`、`tkinter`、`sys.exit` 与领域逻辑混在一起；
- CLI 与 GUI 各自复刻一部分编排；
- 没有稳定的 HTTP 契约，新 GUI 只能绑 Python 内部 API；
- 后台任务没有进度、取消、逐行状态的统一出口。

目标是把结构调成 VOICEVOX 的 engine/app 分工：

1. **core** 是纯后端库：领域模型 + 流水线 + 服务层，不依赖 CLI、HTTP、UI。
2. **engine** 是 FastAPI 后端：把 core 暴露成 HTTP/OpenAPI，管理短生命周期的 job，不持有 project。
3. **cli** 是独立命令行：默认进程内直接调 core，保留单文件/批处理体验；可选走 engine。
4. **app** 是独立 GUI：只通过 engine 的 OpenAPI 客户端工作，持有 project 与本地缓存。
5. **workers** 保持独立 project；**runtime** 保持共用底座。

## 2. 非目标

- 不在本轮重写分离/对齐算法，也不改 HFA、Qwen3、Demucs、audio-separator 的模型选择。
- 不把 engine 做成多用户服务：默认 localhost，不做鉴权、账号、配额、数据库。
- 不承诺 Python 包 `karakara` 的 import 兼容；CLI 命令与参数体验另算。
- 不在本文定 app 的框架（Electron / Tauri / Web 都行），只定它需要的契约。
- 不把 GUI 代码迁进 engine；app 与 engine 是两个进程、两个构建。

## 3. 目标结构

```text
CLI（karakara 命令）
  └─ 默认进程内 ──> karakara-core
  └─ 可选 HTTP ──> karakara-engine

App（技术栈待定，独立进程）
  └─ OpenAPI 客户端 ──> karakara-engine
                          └─> karakara-core
                          └─> workers/*（子进程或 HTTP）

karakara-core ──> karakara-runtime
workers/*     ──> karakara-runtime
```

```text
packages/
  karakara-core/       # 纯 Python 库：领域、流水线、服务、报告
  karakara-engine/     # FastAPI 后端：app/、jobs/、schemas/、manifest
  karakara-cli/        # CLI：align / batch / doctor / version
  karakara-runtime/    # 共用底座：路径、日志、worker 协议
app/                   # 新 GUI；技术栈待定，不进 uv workspace
workers/               # 四个独立 worker project，不变
docs/
  current/             # 现状
  design/              # 本类设计稿
  records/             # 实测记录
  archive/             # 历史
```

旧的 `packages/karakara` 与 `packages/karakara-gui` 在迁移完成后删除。`karakara` 命令名保留，Python import 名改为 `karakara_cli` / `karakara_core` / `karakara_engine` / `karakara_runtime`。

## 4. 包与依赖

| 包 | 导入名 | 职责 | 允许依赖 |
|---|---|---|---|
| `karakara-core` | `karakara_core` | 领域模型、流水线、服务、worker 适配、报告 | runtime、llp、numpy、av、requests、标准库 |
| `karakara-engine` | `karakara_engine` | FastAPI 应用、job 管理、schema、OpenAPI、manifest | core、runtime、fastapi、pydantic、uvicorn |
| `karakara-cli` | `karakara_cli` | 参数解析、单文件/批处理、doctor、控制台输出 | core、runtime；可选 HTTP 客户端 |
| `karakara-runtime` | `karakara_runtime` | 仓库定位、日志配置、行协议 | 仅标准库 |
| app | 无 Python | 项目状态、缓存、GUI、OpenAPI 客户端 | engine HTTP |

依赖方向必须单向：

```text
core -> runtime
engine -> core, runtime
cli -> core, runtime（可选 engine 客户端）
app -> engine HTTP
workers -> runtime
```

core 不 import FastAPI、pydantic、uvicorn、argparse、tkinter，也不 import engine/cli/app。建议加一个 `tests/test_architecture.py` 用 AST 检查这些边界，防止以后回流。

core 的依赖也要顺手收缩：`pydantic`、`pypinyin`、`zhconv`、`regex`、`eval-type-backport` 不属于 core 的运行时依赖；`soundfile` 只在测试/worker/GUI 用。引擎需要 pydantic，worker 需要各自的重依赖，各自声明。

## 5. core：纯后端

### 5.1 目录

```text
karakara_core/
  domain/
    models.py          # Project/Lyrics 视图、Line/Timeline、RunOptions、RunResult
    reports.py         # RunReport、FileReport、LineReport、ProgressEvent
    errors.py          # KaraokeError 及其子类
  pipeline/
    separate.py        # 人声分离
    preprocess.py
    offset.py
    align.py           # 逐行切段 + 对齐 + zero-length/canonicalise
    serialize.py       # llp 读写
  services/
    karaoke.py         # KaraokeService: separate/analyze/align
    batch.py           # BatchService: 发现、逐文件、逐项报告
  ports/
    aligner.py         # AbstractAligner
    separator.py       # AbstractStemSeparator
    cancel.py          # CancelToken 协议
  infrastructure/
    backends.py        # 后端登记表
    aligner_http.py    # HttpAligner / Q3FA 客户端
    separator_subprocess.py
    debug.py           # AudioDumper
  utils/
    lang.py
    metadata.py
    lrc.py
    io.py
  loss_report.py
```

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
    language: Literal["auto", "zh", "ja", "en", "yue", "ko"] = "auto"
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
    only_lines: list[int] | None = None  # app 重对齐选中行
```

```python
class KaraokeService:
    def separate(self, audio: Path, *, options, progress, cancel) -> SeparateResult
    def analyze(self, audio: Path, lyrics: Lyrics, *, options, progress, cancel) -> AnalysisResult
    def align(self, audio: Path, lyrics: Lyrics, *, options, progress, cancel, vocals: Path | None = None) -> AlignResult
    def align_from_vocals(self, vocals: Path, lyrics: Lyrics, *, options, ...) -> AlignResult
    def estimate_offset(self, audio: Path, lyrics: Lyrics, *, ...) -> OffsetEstimate
```

- `AlignResult` 包含 `Lyrics`、`RunReport`、可选的 `vocals` 路径/临时产物；core 不负责把 LRC 写到用户路径。
- `BatchService` 负责发现配对、调用 `KaraokeService`、逐项收集 `FileReport`；写出交给 CLI（或 engine 的 artifact）。
- `analyze` 返回 app 需要的中间数据：峰值、行区间、人声活动、偏移估计与校验、语言判定、分离信息。具体字段在实现时定，但不应让 app 去读日志。
- `progress` 是 `Callable[[ProgressEvent], None]`；`cancel` 是一个可查询/等待的 token。core 在阶段之间与逐行循环里检查；worker 侧的取消由 engine/适配器负责。
- `RunReport` 至少包含：语言、后端/模型、偏移、分离耗时、每行状态（aligned/preserved/skipped/failed）、跳过原因、单元数、零长度数、trim、首末 token 偏移、覆盖率、警告。P0 的「没有词级时间」错误也走这个报告。
- 错误类型：`InvalidOptions`、`ModelMissing`、`WorkerUnavailable`、`AlignmentEnvironmentError`、`NoWordTimingError`、`Cancelled`。CLI 映射退出码，engine 映射 HTTP，app 映射 UI。

### 5.3 纯后端边界

core 里禁止：

- `argparse`、`click`、`sys.argv`；
- `print`/`input`、`sys.exit`；
- `tkinter`、`interactive.py`；
- 读取 CLI 环境变量来改变行为（配置由调用方传入）；
- 直接 import `karakara_engine` / `karakara_cli` / app。

允许：`logging`（不自配 handler）、文件 IO（读 LRC/音频、写临时产物/批处理结果）、worker 子进程/HTTP 客户端。

## 6. engine：无状态 HTTP 后端

### 6.1 目录

```text
karakara_engine/
  app/
    application.py       # create_app()
    routers/             # meta.py, separate.py, analyze.py, align.py, jobs.py
    dependencies.py      # settings, service, job manager
    schemas.py           # pydantic 请求/响应
    openapi_schema.py
    middlewares.py
  jobs/
    manager.py           # 内存 job 表、队列、并发上限、TTL
    runner.py            # 线程/进程执行、取消、进度
    artifacts.py         # 临时产物、下载、过期清理
  config.py              # 环境变量/默认值
  engine_manifest.py     # 加载/校验 engine_manifest.json
  __main__.py            # uvicorn 入口
```

### 6.2 无状态的含义

- engine **不保存 project**：没有 project id、没有音频库、没有长期 LRC 状态。
- 每个请求自带音频（或已分离的人声）与歌词；job 结束后只保留短 TTL 的临时产物，app 下载后自行保存。
- job 表是短生命周期的执行状态，不是项目状态；重启 engine 后旧 job 可以丢，app 需要重试。
- app 负责 project、音频、LRC、vocals、峰值、报告、缓存与撤销。

这是有意的取舍：engine 简单、可重启、可远程；代价是 app 必须自己缓存与重试。为了不让每次重对齐都重新分离，约定的做法是：

- `POST /v1/separate` 产出 vocals 文件，app 下载并按内容哈希缓存；
- 后续 `POST /v1/align` / `/v1/analyze` 可以带 `vocals` 文件，engine 跳过分离；
- app 的缓存键至少包含音频内容、分离后端/模型、预处理配置；预处理变了要重新分离或重新预处理。

### 6.3 API 草案

所有路径带 `/v1`，便于以后演进。默认 `127.0.0.1:8790`（避开对齐服务的 8788）。

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/v1/health` | 存活与版本 |
| GET | `/v1/engine_manifest` | 名称、版本、API 版本、端口、能力、默认值 |
| GET | `/v1/version` | 简短版本信息 |
| GET | `/openapi.json` | OpenAPI |
| POST | `/v1/separate` | 音频 -> vocals artifact；job |
| POST | `/v1/analyze` | 音频/人声 + LRC -> 峰值、行区间、活动度、偏移估计、报告；job |
| POST | `/v1/align` | 音频/人声 + LRC + options -> LRC/JSON/report；job |
| POST | `/v1/estimate_offset` | 只做偏移估计与校验；可并入 analyze |
| GET | `/v1/jobs/{job_id}` | 状态、阶段、进度、错误 |
| GET | `/v1/jobs/{job_id}/events` | SSE 进度事件 |
| POST | `/v1/jobs/{job_id}/cancel` | 取消 |
| GET | `/v1/jobs/{job_id}/result` | JSON 结果（Lyrics/Report） |
| GET | `/v1/jobs/{job_id}/artifacts/{name}` | 下载 artifacts（lrc/vocals/json） |

请求形状：

- `multipart/form-data`：`audio`（或 `vocals`）、`lyrics`（LRC 文本或文件）、`options`（JSON 字符串）。
- `only_lines` 允许 app 只重对齐选中行，返回完整 LRC；没有传则整首。
- 单文件/批处理在 engine 里不做批量目录发现；批量是 CLI 的事。app 需要多文件时自行提交多个 job 或后续加 `/v1/batch`。

job 状态：

```json
{
  "job_id": "...",
  "kind": "align",
  "status": "queued|running|succeeded|failed|cancelled",
  "stage": "separating|preprocessing|offset|aligning|serializing",
  "progress": {"current": 12, "total": 28},
  "message": "aligning line 12",
  "created_at": "2026-12-08T00:00:00Z",
  "finished_at": null,
  "error": null
}
```

错误响应带可执行的 remediation，客户端必须保留 `detail`：

```json
{
  "code": "model_missing",
  "message": "HubertFA 模型不存在",
  "detail": "models/aligner/HubertFA/model.onnx",
  "remediation": "见 models/aligner/HubertFA/SOURCE.md，或运行 git submodule update --init third_party/HubertFA"
}
```

### 6.4 job、并发与取消

- 默认并发 1：GPU 分离与对齐都会抢显存；后续再加配置。
- 队列在内存里；超出上限返回 429/503，不无限排队。
- 取消是协作式的：core 在阶段/行之间检查；分离 worker 卡在模型里时由 engine terminate/kill，不能让 worker 继续跑。
- 每个 job 用独立临时目录；结束后保留 artifacts 到 TTL（例如 30 分钟），后台清理。
- 进度事件至少包含 stage、current、total、message；SSE 一行一个 JSON，断线不影响 job。
- engine 不做 project 持久化，不做数据库；app 负责保存。

### 6.5 manifest、配置与安全

`engine_manifest.json` 描述 name、version、api_version、port、supported_features、defaults；`/v1/engine_manifest` 返回同一份。app 用它判断能力，而不是猜版本。

配置从环境变量/配置文件读，不从 CLI 读：`KARAKARA_ENGINE_HOST/PORT`、`KARAKARA_TEMP_DIR`、`KARAKARA_ALIGNER_URL`、`KARAKARA_SEPARATOR_CMD`、`KARAKARA_CONCURRENCY`、`KARAKARA_JOB_TTL_S`、`KARAKARA_LOG_LEVEL/FILE`、`KARAKARA_CORS_ORIGINS`。engine 没有 `argparse` 业务参数；`python -m karakara_engine` 只负责启动 uvicorn。

默认 localhost；跨机 `0.0.0.0` 必须文档提示无鉴权。CORS 默认只允许本地 app 的 origin，不默认 `*`。

### 6.6 CLI 与 engine 的关系

- CLI **不要求** engine 在跑：单文件/批处理默认进程内调 core。
- CLI 可选 `--engine-url`，把同一个请求发给 engine；输出与错误映射一致。
- `karakara-engine` 是独立命令，启动 HTTP 服务；不再塞进 `karakara` 命令。
- 这样单文件用户不需要管理服务生命周期，app 用户需要 engine，职责清楚。

## 7. CLI：薄命令层

```text
karakara align   -l song.lrc -a song.flac -o song.kara.lrc [options]
karakara batch   --batch-dir ... --output-dir ... [options]
karakara doctor
karakara version
```

- 默认 `--engine-url` 为空，进程内调 `karakara_core`；提供 `--engine-url http://127.0.0.1:8790` 时走 HTTP。
- 旧命令 `karakara -l ... -a ...` 在迁移期保留为 `align` 的别名，给一个弃用提示；不要突然破坏脚本。
- `--json` 输出 `RunReport`/`FileReport`，方便 CI/调试；人类输出仍然简洁。
- `batch` 的目录发现、配对、逐项错误、`--strict-pairs`、`--fail-fast` 保留；批处理不要求 engine。
- `doctor` 检查模型/submodule、worker 命令、engine `/health`、配置路径；这是新 GUI 之前就需要的。
- 删除 `interactive.py` 与 tkinter；无参数时只打印帮助。文件选择交给 app。

## 8. app：project 持有者

app 的技术栈待定，契约先定：

- app 本地持有 project：音频、LRC、vocals 缓存、峰值、分析结果、逐行报告、用户编辑与撤销。
- app 通过 OpenAPI 生成客户端调用 engine；不 import Python。
- 上传音频/LRC 到 `/v1/analyze` 或 `/v1/separate`；下载 vocals/peaks/report 并缓存。
- 重对齐时带 `vocals` 与 `only_lines`，避免重新分离和全量对齐。
- 用 SSE 显示进度、支持取消、失败重试；job TTL 过期时重新提交。
- app 的 project 文件格式自定（JSON + 音频路径/缓存目录）；不要依赖 engine 保存状态。
- 波形、偏移、逐行锁定/跳过的 UI 由 app 做；engine 只提供数据与计算。
- app 不把日志当接口；一切状态来自 job result/report。

## 9. 数据与契约

### 9.1 核心 DTO

- `AlignOptions`：第 5 节的字段；所有选项显式，默认值集中在一处。
- `ProgressEvent`：`stage`、`current`、`total`、`message`、`line_index`、`line_text`。
- `LineReport`：`index`、`text`、`status`、`reason`、`start_ms`、`end_ms`、`units`、`zero_length`、`trimmed`、`first_token_start`、`last_token_end`、`coverage`、`warnings`。
- `RunReport`：`language`、`backend`、`model`、`offset_ms`、`separation_elapsed_s`、`counts`、`lines`、`artifacts`、`error`。
- `AlignResult`：`lyrics`、`report`、`vocals_path?`、`duration_ms`。

### 9.2 API 序列化

- engine 用 pydantic 模型映射 core dataclass；不要直接序列化 llp 的 `Lyrics` 内部对象。
- LRC 文本作为 artifact/`text` 字段返回，同时返回结构化的行/词元供 app 使用。
- OpenAPI 由 FastAPI 生成，提交 `openapi.json` 快照；测试比较生成结果与快照，防止无意改契约。
- app 用 TypeScript/其它语言的 OpenAPI 生成器；CLI 的 HTTP 模式用同一个契约（可用手写轻客户端，但必须由契约测试覆盖）。
- API 版本放 `/v1` 与 manifest 的 `api_version`；破坏性变更升 `/v2` 或加能力标志。

## 10. 数据流

### 10.1 CLI 单文件

```text
CLI 读 LRC/音频 -> core.karaoke.align(options)
  -> 分离（worker）-> 预处理 -> offset -> 逐行切段 -> 对齐（HTTP worker）-> 合并/序列化
  -> RunResult(lyrics, report)
CLI 写 .kara.lrc，打印摘要/错误
```

### 10.2 app

```text
app 上传 audio + LRC -> engine /v1/separate 或 /v1/analyze
  -> job 进度/SSE -> 下载 vocals/peaks/report -> app 缓存
app 用户调偏移/编辑行/锁定
app 上传 vocals + LRC + options -> /v1/align（only_lines 可选）
  -> job 结果 -> app 保存 LRC/report
```

### 10.3 批处理

```text
CLI batch -> 发现配对 -> core BatchService（逐文件，串行/后续可选并行）
  -> 每文件 RunResult/FileReport -> CLI 写文件 + JSONL/摘要
```

engine 不做批处理目录发现；如果以后 app 需要批量，另开 `/v1/batch`，仍然是请求级的 job，不引入 project 状态。

## 11. 测试与闸门

- core：纯单元测试；不启动 HTTP/FastAPI；worker 用 fake；报告/进度/取消有测试。
- engine：FastAPI `TestClient` 真 multipart；job 生命周期、SSE、取消、错误映射、artifact TTL；OpenAPI 快照。
- cli：进程内核心测试 + 可选 HTTP 客户端契约测试；退出码、JSON 输出、`--engine-url`。
- app：E2E 用真实 engine + 样本；CI 可选。
- workers：现有测试保留；契约测试加真 multipart，不只调路由函数。
- 架构闸门：`tests/test_architecture.py` 检查 core 不 import argparse/tkinter/FastAPI/engine/cli；app 不 import Python；engine 不 import cli。
- 质量闸门：`just check` 扩到 core/engine/cli/runtime/workers；加 timeout、coverage 门槛、OpenAPI 快照检查、Windows CI。
- 现有 `test_docs` 继续查链接；设计稿实现后把行为写进 `docs/current`，把迁移历史写进 `docs/archive/changelog.md`。

## 12. 迁移阶段

每一步都保持 `just check` 绿，不做大爆炸重写。

### 阶段 0：P0 与 characterization（已完成 P0）

- 已修「没有词级时间仍算成功」。
- 后续补 characterization：现有 CLI 行为、产物字节、错误退出码。

### 阶段 1：core 服务化（行为不变）

- 在现有包里加 `RunOptions`/`RunResult`/`RunReport`/`LineReport`/`ProgressEvent`/`CancelToken`。
- `gen_kara` 外层改成 `KaraokeService.align`，旧函数保留兼容包装；CLI 改用服务。
- 把 `interactive` 从 core 调用链移出；core 不再 `input`/`print`/`sys.exit`。
- 测试：报告/进度/取消/失败路径；现有 563+ 测试全绿。

### 阶段 2：拆 `karakara-core` 与 `karakara-cli`

- 新建 `packages/karakara-core` 与 `packages/karakara-cli`，移动代码；更新 workspace/依赖。
- CLI 保留 `karakara` 命令与旧参数别名；删除 `interactive.py`。
- 架构闸门：core 无 CLI/HTTP/UI import；CLI 只 import core 公开服务。
- 删除 `packages/karakara` 旧包。

### 阶段 3：engine 骨架

- 新建 `karakara-engine`：`health`/`engine_manifest`/`version`/`openapi.json`；`jobs` 管理；一个最小的 `/v1/align`（同步/短任务）先跑通。
- 使用 `TestClient`；OpenAPI 快照；`karakara-engine` 命令。
- 不引入 project 状态；artifact 临时目录。

### 阶段 4：engine 完整 job API

- `/v1/separate`、`/v1/analyze`、`/v1/align`、`/v1/jobs`、SSE、cancel、artifacts、TTL；错误映射。
- 并发 1；worker 超时/取消；日志与请求 ID。
- CLI `--engine-url` 走同一契约；app 契约冻结并生成客户端。
- E2E：sample 的 separate -> analyze -> align。

### 阶段 5：新 app

- 技术栈确定后新建 `app/`（或独立仓库），只依赖 OpenAPI 客户端。
- project 文件/缓存/波形/偏移/逐行编辑/进度/取消。
- E2E 用真实 engine + sample；旧 GUI 删除。

### 阶段 6：收尾

- 依赖收缩、死代码清理、CI/coverage、justfile/docs、发行说明。
- 评估是否把 engine/app 分仓；当前先 monorepo。

## 13. 风险与开放问题

- **app 技术栈未定**：Electron/Tauri/Web 影响构建、进程管理、文件系统访问；engine 契约不受影响。
- **无状态 engine + app 缓存**：app 必须自己缓存 vocals/peaks/report；缓存键与清理策略要定，否则重复分离与磁盘膨胀。
- **大文件上传**：本地 20MB 级音频/人声可接受；远程/移动端要另设计分片或本地路径模式。
- **进度/取消**：SSE 比 WebSocket 简单，够用；取消在推理内部只能杀 worker，不能中断单次 ONNX 推理。
- **OpenAPI 客户端**：Python/TS 两套生成器，版本与快照要钉住；生成物是否入库要定。
- **API 版本**：`/v1` 与 manifest `api_version`；破坏性变更的兼容策略。
- **CLI 兼容**：旧 `karakara -l ...` 保留多久；`--json` 的 schema 稳定性。
- **Windows-only**：CI 至少 Windows；engine/app 是否要跨平台，取决于 app 选型。
- **安全**：默认 localhost；跨机 `0.0.0.0` 无鉴权；CORS 默认收紧。
- **分离确定性与缓存**：app 缓存 vocals 后，重对齐不再受 run-to-run 分离差异影响；缓存键要包含预处理配置。

## 14. 验收标准

- `karakara_core` 不 import argparse/tkinter/FastAPI/engine/cli；架构闸门通过。
- `karakara` CLI 在**不启动 engine**的情况下完成单文件与批处理，行为/退出码与现在一致（除已修复的 P0 错误）。
- `karakara-engine` 启动后 `/openapi.json`、`/v1/engine_manifest`、`/v1/health` 可用；一个 sample 能走 separate/analyze/align job 并下载 artifact。
- app 能用生成的客户端完成一次端到端：上传、进度、取消、offset、逐行编辑、重对齐、保存。
- `just check` 覆盖 core/engine/cli/runtime/workers 且全绿；Windows CI 跑同一套。
- `docs/current` 记录实现后的行为；`docs/archive/changelog.md` 记录阶段迁移；本文在实现完成后归档或标注为已完成。
