# karakara-engine

把 `karakara-core` 的对齐能力暴露成**无状态 HTTP job API** 的 FastAPI 后端。app 通过它
提交音频 + 行级 LRC，轮询/订阅进度，下载逐字 LRC 与逐行报告；engine 自己不保存工程、
音频库或数据库。

设计与取舍见 [引擎拆分设计](../../docs/design/2026-12-08-engine-app-refactor.md) §6；环境与
代码位置见 [environments.md](../../docs/current/environments.md) 与
[pipeline.md](../../docs/current/pipeline.md)。

## 环境与启动

engine 是 **workspace 成员**，与 app/core/runtime 共享根 `.venv`：

```bash
uv sync
uv run karakara-engine
# 等价于
uv run python -m karakara_engine
```

默认 `127.0.0.1:8790`。控制面只能绑定回环地址（`127.0.0.1` 或 `::1`），显式配置
非回环地址会启动失败；跨机计算节点通过单独开启的节点面注册接入。默认持有用户级单实例锁
`runtime/engine.lock` 并原子写出发现文件 `runtime/engine.json`（开发调试多实例可传
`--no-single-instance` 或独立的 `KARAKARA_RUNTIME_DIR`）。

环境变量：

| 变量 | 默认值 | 作用 |
|---|---|---|
| `KARAKARA_ENGINE_HOST` | `127.0.0.1` | 绑定地址 |
| `KARAKARA_ENGINE_PORT` | `8790` | 端口（`0` 表示由内核分配空闲回环端口） |
| `KARAKARA_ENGINE_PORT_FALLBACK` | `0` | 设为 `1` 时，首选端口冲突或落在保留区间自动回退动态端口 |
| `KARAKARA_ENGINE_HANDSHAKE` | `0` | 设为 `1` 时向 stdout 输出一行启动握手 JSON 并重定向 fd 1 到 stderr |
| `KARAKARA_RUNTIME_DIR` | 用户运行时目录 | 锁文件与 `engine.json` 发现目录覆盖 |
| `KARAKARA_LOG_DIR` | 用户日志目录 | owned engine 日志轮转目录覆盖 |
| `KARAKARA_TEMP_DIR` | 系统临时目录下的 `karakara-engine` | job 临时目录根 |
| `KARAKARA_ALIGNER_URL` | 无（走受管本地节点） | 外部对齐服务地址；显式设置时连接外部服务而不拉起本地对齐 worker |
| `KARAKARA_ALIGNER_CMD` | 按后端默认 console script | 显式本地对齐节点启动命令（优先于后端默认 `karakara-align-hfa --port 0`） |
| `KARAKARA_ALIGNER_MODEL_DIR` | `models/aligner/HubertFA` | 对齐（HubertFA）自定义模型目录覆盖 |
| `KARAKARA_CONCURRENCY` | `1` | 同时执行的 job 数 |
| `KARAKARA_MAX_ACTIVE_JOBS` | `16` | queued + running 上限，超出 429 |
| `KARAKARA_JOB_TTL_S` | `1800` | 结束后产物保留秒数 |
| `KARAKARA_ALIGNER_TIMEOUT` | `120` | 对齐 HTTP 请求超时（`<=0` 不超时） |
| `KARAKARA_SEPARATOR_TIMEOUT` | `900` | 单次分离请求超时（`<=0` 不超时） |
| `KARAKARA_SEPARATOR_CMD` | 无 | 显式本地分离节点兜底启动命令（低于按后端专用变量，高于默认 console script） |
| `KARAKARA_SEPARATOR_CMD_DEMUCS` | 无 | Demucs 分离节点专用可执行启动命令 |
| `KARAKARA_SEPARATOR_CMD_AUDIO_SEPARATOR` | 无 | audio-separator 分离节点专用可执行启动命令 |
| `KARAKARA_DEMUCS_MODEL_DIR` | `models/sep/Demucs_Models/v3_v4_repo` | Demucs 自定义模型搜索目录 |
| `KARAKARA_AUDIO_SEPARATOR_MODEL_DIR` | `models/sep-audio-separator` | audio-separator 自定义模型搜索目录 |
| `KARAKARA_WORKER_IDLE_TTL_S` | `900` | 空闲节点实例回收秒数（`0` 不回收） |
| `KARAKARA_SHUTDOWN_GRACE_S` | `15` | 关闭时等待在跑请求完成的秒数 |
| `KARAKARA_NODE_HOST` | 不监听 | 节点面绑定地址；必须与 `KARAKARA_NODE_PORT` 同时配置 |
| `KARAKARA_NODE_PORT` | 不监听 | 节点面端口（`0` 表示自动分配）；显式配置后才开启节点面 |
| `KARAKARA_NODE_TOKEN` | 无 | 节点面预共享令牌；开启节点面时必填，也用于调用远程节点 |
| `KARAKARA_NODE_ALLOWED_HOSTS` | 回环 | 远程节点 URL 的 host 白名单（逗号分隔） |
| `KARAKARA_LOG_LEVEL` | `info` | 诊断日志级别 |
| `KARAKARA_LOG_FILE` | 不落文件 | 额外写一份诊断日志的路径 |

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/v1/health` | 存活、版本与池摘要（实例/忙碌/等待数） |
| GET | `/v1/version` | 名称、版本、API 版本 |
| GET | `/v1/engine_manifest` | `engine_manifest.json`：能力、默认值、端口 |
| GET | `/openapi.json` | FastAPI 生成的 OpenAPI |
| POST | `/v1/align` | multipart `audio` 或 `vocals`、`lyrics`、`options`，返回 202 + job 状态 |
| POST | `/v1/separate` | multipart `audio`、`options`，返回 202 + job 状态 |
| GET | `/v1/jobs/{job_id}` | 状态、阶段、进度、错误 |
| GET | `/v1/jobs/{job_id}/events` | SSE，每行 `data: <json>` |
| POST | `/v1/jobs/{job_id}/cancel` | 协作式取消，返回 202 |
| GET | `/v1/jobs/{job_id}/result` | align: `lrc`/`report`/`duration_ms`；separate: `stems` |
| GET | `/v1/jobs/{job_id}/artifacts/{name}` | align: `lyrics.lrc`/`report.json`；separate: 音轨文件 |
| GET | `/v1/instances` | 实例状态列表；可用 `?capability=separator\|aligner` 过滤 |
| GET | `/v1/models` | 按 `?capability=separator\|aligner&backend=...` 毫秒级扫描对应模型目录，返回可用模型名与默认模型 |
| POST | `/v1/instances` | 预热受管实例，请求体只接受 capability/backend/model/device/model_dir；返回 202（可带 `?wait=ready&timeout_s=`） |
| GET | `/v1/instances/{id}` | 单个实例状态；不存在 404 |
| DELETE | `/v1/instances/{id}?mode=graceful\|force` | 停止受管实例；非受管实例返回 409 `not_managed` |
| POST | `/v1/shutdown` | 请求 engine 优雅退出，带 running job 时在 grace 内返回 202 |
| POST | `/v1/nodes/register`（节点面） | 远程节点注册；需 `Authorization: Bearer <KARAKARA_NODE_TOKEN>` |

`options` 是 `AlignOptionsModel` 的 JSON 字符串，支持 `aligner_backend` /
`aligner_timeout` / `separator_backend` / `separator_model` /
`separator_device` / `language` / `target_lang` / `only_lines` / `ja_granularity` / `offset_ms` /
`estimate_offset` / `min_vocal_activity` / `existing_byword_policy` /
`refine_collapsed_words` / `trim_line_tail`。`metadata_filter` 暂不支持，engine 固定传
`None`。对齐节点地址只能来自 engine 配置（`KARAKARA_ALIGNER_URL` /
`KARAKARA_ALIGNER_CMD`）或节点面注册；HTTP `options` 不接受 `aligner_url`。

所有非 2xx 响应使用同一形状：
`{"code", "message", "retryable", "detail", "remediation"}`；失败 job 的 `error` 还可能
在 core 异常自带报告时附加 `report`。`retryable` 区分可重试错误与需要改配置/输入的错误。

## 当前边界

- 实现 align 与 separate job、实例接口与 `/v1/shutdown`；`analyze` 与工程持久化尚未
  实现。`only_lines` 已支持，只重对齐指定 0-based 行，其余行原样保留。align 上传
  `vocals` 时跳过分离。
- 节点面不随控制面自动开启：必须同时设置 `KARAKARA_NODE_HOST` / `KARAKARA_NODE_PORT`
  与 `KARAKARA_NODE_TOKEN`。注册的远程节点 `managed=false`，通过 `KARAKARA_NODE_ALLOWED_HOSTS`
  白名单校验，命中匹配 spec 的 job 或 `warm` 请求；engine 用节点面令牌调用它们。
  控制面只接受回环来源，非回环来源返回 403 `control_local_only`。
- 单次音频上传上限 512MiB，超过返回 `413 audio_too_large`；上传落在 job 的
  `audio/`（align 的 `vocals` 在 `vocals/`）子目录，LRC 落在 job 根目录。
- 计算池按端点规格复用节点实例，复用时先探活；探活失败标记 `FAILED` 并移出池，受管节点
  按同一 spec 重建。取消本地受管分离节点会强停进程树，对齐请求向节点发协作式取消信号
  （`DELETE /v1/requests/{id}`）；远端节点无法保证立即停止计算。
- job 表在内存里，重启后旧 job 丢失；产物按 TTL 清理，app 需要自己保存结果。
- 默认并发 1；节点实例按规格默认常驻 1 个。本地节点直接执行已同步 venv 的 console
  script，缺入口报 `executable_missing`；运行时不同步环境。
