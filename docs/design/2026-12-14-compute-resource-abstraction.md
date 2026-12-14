# 计算资源的抽象与生命周期

- 状态：设计稿 v2（2026-12-14 评审后修订），未实现
- 日期：2026-12-14
- 关联：[engine/app 拆分](2026-12-08-engine-app-refactor.md)、
  [主流程与架构](../current/pipeline.md)、[环境](../current/environments.md)、
  [日志](../current/logging.md)、[已知限制](../current/limits.md)、
  [VOICEVOX ENGINE 对照](../records/2026-12-14-voicevox-engine-reference.md)
- 一句话：把「谁拉起、谁探活、谁关掉、怎么取消」从三个宿主里收进一个池，
  让分离 worker 与对齐服务共用同一套资源模型。

## 1. 范围

只处理计算资源的**获取与生命周期**：分离 worker 进程、对齐服务（本地或远程、
都作为池里的只读或可管实例）、以及将来其它重依赖后端。产品层的工程、轨道、
打轴、对齐策略不在范围内。

不做兼容：现在没有外部用户，旧接口直接删，不留别名与过渡层。

对齐服务进池的方式是「实例化但不一定能管」：远程地址只做健康探活与请求租约，
本地有 `command` 时才可启停。同机 app 拉起 engine 只在本稿给边界（§9.5），
启动器本身另开一份设计。

## 2. 现在的问题

**2.1 抽象没有生命周期。** `AbstractStemSeparator` 只声明了 `separate()`
（`packages/karakara-core/src/karakara_core/separator/abc.py`），`usable`、`close`、
`info` 全在具体类 `SubprocessStemSeparator` 上。engine 的池字段直接写死具体类
（`packages/karakara-engine/src/karakara_engine/jobs/runner.py`），依赖倒置在
最需要它的地方失效。

**2.2 一个词覆盖两种进程模型。** `karakara_runtime.protocol` 的标题是
「分离 worker 的行分隔 JSON 协议」（`packages/karakara-runtime/src/karakara_runtime/protocol.py`），
`separator_handler` 把 `audio/dest_dir/stems/model/device/model_dir` 写死；
对齐服务是 HTTP、可能在另一台机器、生命周期无人负责。

**2.3 同一种进程有四种生命周期政策。** CLI 每次运行 close；app 每个分离动作
build/close（每次重付 torch 冷启动）；engine 并发 1 时缓存、并发大于 1 时退回
每 job 独占；core 客户端还自己注册了 `atexit`。四种政策都没有被表达成
「这是常驻资源，谁负责何时回收」。

**2.4 取消与池化互相污染。** engine 在 `concurrency > 1` 时放弃池化，理由是
「取消会关闭它」；core 的取消路径直接 `getattr(separator, "close")()` 再 join 2 秒
（`karakara_core/core.py` 的 `_separate_vocals`），绕过了所有外部管理。
`CancelToken` 只有 `is_cancelled`/`wait`，没有订阅机制，持有租约的一方无法把取消
传到正在阻塞的调用上。

**2.5 错误与登记表都在混装。** 进程崩溃、协议错误、模型缺失、音轨缺失全归
`StemSeparationError`，engine 把所有分离错误映射成 `worker_unavailable`、
所有 requests 异常映射成 `aligner_unavailable`
（`packages/karakara-engine/src/karakara_engine/errors.py`）；`backends.py` 同时是
能力表（语言、粒度、默认模型）、启动表（uv project + module）、地址表（对齐服务 URL）。

**2.6 现状里还有三处约束要顺手修。** `build_separator` 无论是否给 `command` 都会
传一个非 None 值，而 `SubprocessStemSeparator` 只在 `command is None` 时才读
`KARAKARA_SEPARATOR_CMD`，所以 CLI、engine、app 三个入口都忽略了这个环境变量，
文档与帮助却还在承诺它；`Cancellation` 没有订阅；engine 的 `cancel()` 在
manager 锁内调用 token。

## 3. 术语与目标模型

先把词定死，后面不再混用：

| 词 | 含义 |
|---|---|
| **能力（capability）** | 业务契约，只有方法，没有生命周期。`StemSeparator.separate()`、`Aligner.align()` |
| **后端（backend）** | 能力的实现家族，例如 `demucs`、`audio-separator`、`hfa` |
| **spec** | 获取一个后端实例所需的全部参数（后端名、模型、设备、命令或地址、超时） |
| **worker** | 特指分离子进程，经 stdin/stdout 行分隔 JSON 通信 |
| **service** | 特指对齐服务，经 HTTP 通信，可以是本机进程或远程地址 |
| **实例（instance）** | 池里的一个可管理对象，`kind` 为 `worker` 或 `service` |
| **租约（lease）** | 一次独占使用。持有期间实例处于 `BUSY`，释放后回到 `IDLE` |
| **池（pool）** | 进程内唯一的实例管理者：按 spec 分配、探活、回收、启停 |
| **特性位** | manifest 里声明的功能开关，例如 `instances`、`shutdown` |

目标结构：

```
调用方（CLI / app / engine）
        │  只接触 capability 与 pool
        ▼
karakara_core/
  capability.py       StemSeparator、Aligner 协议，AlignedWord、LangCode 等纯领域类型
  compute/
    spec.py           EndpointSpec：kind + backend + 参数，可哈希、可序列化
    registry.py       后端登记表：默认值、能力校验、spec 工厂
    instance.py       实例对象与状态机接口，kind 决定能控制什么
    pool.py           Pool：acquire/release/warm/stop/list/close，等待、TTL、取消
    errors.py         ComputeError 家族与错误码
  adapters/
    separator_subprocess.py  实现 StemSeparator 与实例接口（worker）
    aligner_http.py          实现 Aligner 与实例接口（service）
  （其余领域模块保持原处：service、core/pipeline、offset、preprocess、trim、utils）

karakara_runtime.ipc
  envelope.py       请求/响应信封、错误码、版本
  server.py         serve(dispatch)：stdout 守卫、异常兜底、shutdown
  separator.py      分离命令的线格式、字段校验、SeparatorBackend 协议
```

不新开包：三个宿主本来都依赖 `karakara-core`。边界用架构测试守：

- 领域模块（`service`、`core`、`offset`、`preprocess`、`trim`、`utils`）只 import
  `capability` 与同层，不得 import `compute` 与 `adapters`。
- `compute` 只 import `capability` 与 `karakara_runtime`，不 import 宿主。
- `adapters` 只 import `capability`、`compute`、`karakara_runtime`。
- worker 包只依赖 `karakara_runtime`，不得 import `karakara_core`。

`capability.py` 还接收从 `karakara_core.aligner.abc` 搬出来的 `AlignedWord` 与
`LangCode`，从 `aligner/postprocess.py` 搬出来的纯算法（零长度合并、细分）放到
`karakara_core/postprocess.py`，属于领域层。这样迁移 stage 2 不会出现「领域模块
import adapters」的反向依赖。

## 4. 契约

### 4.1 能力层（`karakara_core.capability`）

只声明业务方法，不涉及生命周期：

```python
class StemSeparator(Protocol):
    VOCAL_STEM_NAME: ClassVar[str]
    def separate(self, audio: Path, dest_dir: Path, *,
                 stems: Sequence[str] | None = None) -> dict[str, Path]: ...

class Aligner(Protocol):
    def align(self, audio: NpAudioData | NpAudioSamples, text: str,
              sample_rate: int = DEFAULT_SAMPLE_RATE, *,
              language: LangCode | None = None,
              ja_granularity: str | None = None) -> list[AlignedWord]: ...
```

`AbstractStemSeparator` 与 `AbstractAligner` 删除。文件式的分离契约保留原设计理由：
跨进程传整首歌数组不划算，worker 自己解码更省内存。

### 4.2 spec（`karakara_core.compute.spec`）

```python
@dataclass(frozen=True)
class EndpointSpec:
    kind: Literal["worker", "service"]
    backend: str                      # demucs / audio-separator / hfa
    model: str | None = None          # 分离模型；service 忽略
    device: str | None = None         # cuda:0 / cpu；service 忽略
    model_dir: Path | None = None
    command: tuple[str, ...] | None = None   # 显式 argv；只能来自宿主配置，不能来自 HTTP
    url: str | None = None            # service 地址，覆盖登记表默认值
    request_timeout_s: float | None = None
    idle_ttl_s: float | None = None   # 覆盖池默认值

    def key(self) -> tuple: ...       # 参与池键的规范化字段
```

- `key()` 只含影响实例身份的字段：`kind/backend/model/device/model_dir/command/url`。
  超时与 TTL 改了不该重建实例。`model` 空串归一成 `None`，`url` 去尾斜杠再比较。
- **`command` 不进入任何网络请求体**。它只来自宿主配置（CLI 参数、engine 环境变量、
  app 偏好、登记表默认值）。engine 的 `/v1/instances` 只接受 `backend/model/device/
  model_dir/url`，`url` 还要过登记表白名单（§9.4）。

### 4.3 实例（`karakara_core.compute.instance`）

```python
class InstanceState(StrEnum):
    STARTING = "starting"; READY = "ready"; BUSY = "busy"; IDLE = "idle"
    DRAINING = "draining"; STOPPING = "stopping"; EXITED = "exited"; FAILED = "failed"

@dataclass(frozen=True)
class InstanceStatus:
    instance_id: str
    kind: str
    spec: EndpointSpec
    state: InstanceState
    managed: bool                 # False = 外部服务，只能探活与取消请求
    pid: int | None
    url: str | None
    active_leases: int
    started_at: float | None
    last_used_at: float | None
    info: dict[str, Any] | None   # 后端自报：设备、模型、版本
    error: str | None

class Instance(Protocol):
    spec: EndpointSpec
    def start(self) -> None: ...                       # 启动或探活，完成握手
    def stop(self, mode: StopMode) -> None: ...        # GRACEFUL | FORCE
    def probe(self) -> bool: ...                       # 存活且可用，不修改状态
    def cancel_request(self) -> None: ...              # 取消当前请求：worker 杀进程，service 关连接
    def status(self) -> InstanceStatus: ...
```

`kind == "worker"` 的实例 `managed=True`，支持 start/stop。`kind == "service"` 默认
`managed=False`：`start()` 只做一次健康探活，`stop()` 抛 `NotManaged`；只有显式给出
`command` 的本地服务才是 `managed=True`。`cancel_request()` 两种 kind 都有：worker
就是 FORCE 停进程，service 是关闭当前 HTTP 会话（远端推理继续跑完，只是不再等）。

### 4.4 池（`karakara_core.compute.pool`）

```python
class Pool:
    def __init__(self, *, max_instances_per_spec: int = 1,
                 idle_ttl_s: float = 900.0, grace_s: float = 10.0,
                 registry: Registry | None = None) -> None: ...

    @contextmanager
    def acquire(self, spec: EndpointSpec, *,
                wait_s: float | None = None,
                cancel: CancelToken | None = None) -> Iterator[Lease]: ...
    def warm(self, spec: EndpointSpec) -> InstanceStatus: ...   # 幂等，见 §9.1
    def list(self) -> list[InstanceStatus]: ...
    def stop(self, instance_id: str, mode: StopMode) -> InstanceStatus: ...
    def close(self, *, timeout_s: float | None = None) -> None: ...  # 幂等
```

`Lease` 暴露 `.instance_id`、`.capability`（`StemSeparator` 或 `Aligner`）、
`.cancel()`。租约是上下文管理器，退出即释放；`cancel()` 在 kind 之间语义不同，
由租约转给 `Instance.cancel_request()`。这一层不感知 job、进度与 HTTP。

## 5. 池的语义

### 5.1 并发

- 默认 `max_instances_per_spec = 1`：一个 spec 一个常驻实例。这是 GPU 显存的
  正确默认值。
- 并发高的场景显式调大，并接受「N 份模型驻留」的代价；文档必须写明显存倍数。
- `acquire` 在仅有实例忙碌时等待，`wait_s` 到期抛 `BusyTimeout`；等待本身可被
  `cancel` 与 `close` 打断：前者抛 `AcquireCancelled`，后者抛 `PoolClosed`。
  `wait_s=None` 表示一直等（可被打断）。取消等待的实现是对条件变量的通知，不做
  轮询。
- 不再有「并发大于 1 就退化成每 job 一个进程」的隐藏分支。

### 5.2 状态机

```
STARTING ──> READY ──> BUSY ──> IDLE ──> STOPPING ──> EXITED
    │           │        │        │
    └───────────┴────────┴────────┴──> FAILED（启动失败 / 探测失败 / 强停）
                              BUSY ──> DRAINING ──> STOPPING
```

| 当前 | 事件 | 下一个 | 说明 |
|---|---|---|---|
| STARTING | 握手成功 | READY | 首个租约到来时直接进 BUSY |
| STARTING | 握手失败/超时 | FAILED | 从池里移除，下次 acquire 重建 |
| READY / IDLE | 发出租约 | BUSY | |
| BUSY | 最后租约释放 | IDLE | |
| BUSY / IDLE | `stop(GRACEFUL)` | DRAINING / STOPPING | 忙则先 DRAINING |
| BUSY | `stop(FORCE)` / `Lease.cancel()` | STOPPING | 在跑请求以 `Stopped` 结束 |
| DRAINING | 最后租约释放 | STOPPING | 由释放方推进 |
| DRAINING | grace 到期 | STOPPING（force） | 由专用回收线程或 stop 调用方推进 |
| STOPPING | 进程退出/探活结束 | EXITED | 从 list 移除 |
| STARTING | `stop` | STOPPING | 启动线程完成后直接收尾，不进 READY |
| FAILED | 新 acquire | 新建实例 | 旧实例不复用 |

`BUSY`/`IDLE` 由租约计数决定，不由 worker 自报：worker 是单线程循环，在两次请求
之间没有可观测的「空闲」信号，客户端才是状态的权威。

### 5.3 崩溃与探活

- `acquire` 前调 `probe()`；worker 用进程退出码与 `ping`，service 用 `GET /health`。
- `probe()` 失败：实例标 `FAILED`、移出池，按同一 spec 新建一个再返回租约。
- 请求中途崩溃抛 `Crashed`，**不自动重试**：分离一次可能几分钟，重试会把一次失败
  变成两倍的等待；是否重试由调用方决定。
- 持有租约时 `probe()` 不做额外 HTTP/管道往返，只轻量检查进程存活或连接可用。

### 5.4 空闲回收

- 池持有一个 daemon 回收线程，启动后每 `min(ttl, 60) / 2` 秒扫一遍，超时且无
  租约的实例走 GRACEFUL stop。`close()` 停线程并 join（带超时）。
- 默认 900 秒；`idle_ttl_s=0` 表示不回收，只给测试与显式预热用。
- 回收线程只做状态推进，不阻塞在 `stop()` 的等待上：把实例送进 STOPPING 后由
  下一次扫描或 `stop` 调用推进到 EXITED。

### 5.5 停止与关闭

| 模式 | 行为 | 对在跑的请求 |
|---|---|---|
| `GRACEFUL` | 拒新租约；等租约归零；发 `shutdown`、关 stdin、等待 `grace_s`；超时转 force | 正常完成，最长等 `grace_s` |
| `FORCE` | 立刻终止进程树；实例标 `EXITED` | 抛 `Stopped` |

- `stop()` 对忙实例立即返回 `DRAINING` 或 `STOPPING` 状态，不阻塞 HTTP 线程。
- `close(timeout_s)` 幂等：拒绝新租约并唤醒全部等待者；对全部实例先 GRACEFUL，
  在 `timeout_s`（默认 `grace_s`）内未退出的转 FORCE；不依赖任何事件循环。
- `atexit` 只保留池 `close()` 这一处兜底，注释写明是最后手段。
- 四个宿主在退出路径上显式调用 `close`（CLI 的 `finally`、engine 的 lifespan、
  app 的 `closeEvent` 与 `aboutToQuit`），不把正确性寄托在 `atexit` 上。

### 5.6 取消

取消分两层，两层都要能打断：

1. **等待租约时取消**：`acquire(..., cancel=token)` 在等待循环里订阅 token，
   取消后立刻抛 `AcquireCancelled` 并退出等待。订阅在 `acquire` 入口就建立，
   不等到拿到租约之后。
2. **请求进行中取消**：租约在 `acquire(..., cancel=token)` 时自动订阅，取消回调里
   调 `Lease.cancel()`，转发到 `Instance.cancel_request()`。worker 是 FORCE 停进程，
   service 是关闭当前 HTTP 会话。释放租约时自动退订。

约束与实现细节：

- `Cancellation.cancel()` 只置 Event 并同步调用订阅者，订阅者必须**非阻塞**；
  `Lease.cancel()` 只发信号，不等进程退出。engine 的 `JobManager.cancel()` 改为
  在释放锁之后再调用 `job.cancel.cancel()`，避免订阅者占着 manager 锁。订阅表
  用锁保护，`subscribe`/`unsubscribe` 线程安全，重复取消只触发一次。
- core 里 `_separate_vocals` 的 `getattr(separator, "close")` 路径删除：core 只认
  token，不再直接关任何东西。cancel 订阅已覆盖阻塞中的分离调用。
- 取消优先级：错误浮现时如果 token 已置位，一律转成 `Cancelled(stage, report)`，
  不让 `Stopped` / `Crashed` 盖住真正的取消。engine 把它映射为 job `cancelled`。
- 分离无法在进程内中断（demucs 是阻塞调用），取消一次请求的代价就是丢掉一个热
  worker；这一点写进文档，不做协议级 cancel 的假接口。
- 对齐服务同理：取消只表示「不再等待」，远端推理继续跑完。

## 6. 进程模型

### 6.1 解释器解析与同步

- 登记表里的后端用**直连解释器**启动，不再经 `uv run` 包装：解析
  `repo_path(project)/.venv/{Scripts|bin}/python` 加 `-m module`。若环境变量
  `UV_PROJECT_ENVIRONMENT` 非空，以它为准（路径相对项目目录解析）。
- 每个项目在每个宿主进程里首次启动前跑一次
  `uv sync --project <dir> --frozen --no-dev`（带超时，默认 600 秒，可由
  `KARAKARA_UV_SYNC_TIMEOUT_S` 覆盖），结果按项目缓存。失败细分错误：
  `env_sync_failed`（带 uv 输出尾部）、`interpreter_missing`、`worker_exited`。
- 显式 `command` 覆盖时按用户 argv 起，跳过 uv 同步；此时进程树清理由用户负责，
  文档注明。
- 统一传环境变量：`KARAKARA_LOG_LEVEL`、`KARAKARA_LOG_FILE`、`KARAKARA_WORKER_TAG`。
  日志实现补上 tag 的环境变量覆盖，优先级「显式参数 > 环境变量 > 字面量」，
  `docs/current/logging.md` 的两变量契约与 `tests/test_worker_layout.py` 的固定
  标签断言同步更新。

### 6.2 启动

- Windows：`CREATE_NO_WINDOW`；**用 Job Object**（`CreateJobObject` +
  `AssignProcessToJobObject`，`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`）包住整个
  进程树，由 ctypes 实现；失败时回退 `taskkill /T /F`。`CREATE_NO_WINDOW` 本身
  不创建进程组，不能指望它。
- POSIX：`start_new_session=True`，终止时 `os.killpg` 杀进程组。
- Windows 上 `Popen.terminate()` 与 `kill()` 都是 `TerminateProcess`，只杀直接
  子进程且没有分级差异；分级只存在于「graceful 协议关闭」与「强停」之间。
- stdout 是协议通道，stderr 继承父进程。

### 6.3 握手与模型预检

- 启动后第一条请求是 `ping`，返回 `{"protocol": 1, "backend": "...", "pid": ...}`。
  版本或后端不匹配即 `StartError(code="protocol_mismatch")`，实例不进入 `READY`。
- `info` 仍接受 `model` 与 `device` 参数，做**不加载模型**的可用性检查：模型文件
  存在性、设备是否可用、依赖是否齐。返回体含 `model_available` 与
  `missing` 说明，实现负责把它映射成 `info` 的字段。`warm()` 在握手后调一次
  `info` 并缓存结果，这样 `model_missing` 能在 `StartError` 阶段报出来，而不是
  等到 `separate` 才发现。
- 不做兼容层；协议版本不匹配就是错的。

### 6.4 关闭分级

1. 发 `shutdown`，等一行响应。
2. 关闭 stdin（EOF 兜底），等进程退出，最多 `grace_s`。
3. Windows 对 Job 调 `TerminateJobObject`；POSIX `killpg(SIGTERM)`，再等 2 秒。
4. 仍未退出才 `TerminateProcess` / `SIGKILL`，再等 1 秒；仍在则抛
   `StopFailed(code="stop_failed")` 并记录 pid。

## 7. 线格式

`karakara_runtime.ipc` 重写，信封：

```jsonc
// 请求
{"id": 1, "cmd": "separate", "params": {"audio": "...", "dest_dir": "...",
                                        "stems": ["vocals"], "model": "...",
                                        "device": "cuda:0", "model_dir": "..."}}
{"id": 2, "cmd": "ping"}
{"id": 3, "cmd": "info", "params": {"model_dir": "...", "model": "...", "device": "..."}}
{"id": 4, "cmd": "shutdown"}
// 响应
{"id": 1, "ok": true, "result": {"stems": {...}, "samplerate": 44100,
                                 "elapsed_s": 12.3, "model": "...", "device": "..."}}
{"id": 1, "ok": false, "error": {"code": "model_missing", "message": "...",
                                 "retryable": false}}
```

错误码（线格式与 `ComputeError` 共用一套）：

| code | 含义 | 可重试 |
|---|---|---|
| `invalid_request` | 字段缺失/类型不对 | 否 |
| `unknown_command` | 不认识的 cmd | 否 |
| `protocol_mismatch` | 握手版本或后端不符 | 否 |
| `model_missing` | 模型文件不存在 | 否 |
| `decode_failed` | 音频解码失败 | 否 |
| `out_of_memory` | 显存/内存不足 | 可（换设备或降并发后） |
| `request_failed` | 后端业务失败 | 视后端 |
| `internal_error` | 未预期异常 | 可 |
| `not_implemented` | 后端不支持该命令 | 否 |

客户端侧另有本地产生的错误码，不属于线格式：`spawn_failed`、`env_sync_failed`、
`interpreter_missing`、`worker_exited`、`crashed`、`timeout`、`stopped`、
`busy_timeout`、`pool_closed`、`not_managed`、`stop_failed`。

职责划分：

- `server.py` 只做信封、stdout 守卫、异常兜底（含 `SystemExit`）、shutdown。
  `serve(dispatch)` 的 `dispatch` 是命令表，未知命令回 `unknown_command`。
- `ipc/separator.py` 定义重复命令的字段校验、响应构造、`SeparatorBackend` 协议
  （`info`/`separate`）；`list_models` 这类扩展命令由后端自己声明
  `optional` 方法，或由 worker 入口注册进命令表，不再走 `extra` 回调参数。
  `SeparatorBackend` 从 `runtime.protocol` 迁到这里，worker 仍只依赖 runtime。

## 8. 三个宿主怎么接

每个对齐动作都要拿**两个租约**：对齐服务（service，通常 `managed=False`）与
分离 worker（worker，仅在需要的 `vocals` 未提供时）。获取顺序固定为「先 service
后 worker」，释放顺序相反，避免两个 job 交叉等待；两个租约的取消都订阅同一个
token。

### 8.1 CLI

- 每次运行创建一个 `Pool`，`finally` 里 `close()`。
- `--separator-cmd` 映射到 `spec.command`；其余分离参数映射到 spec 字段；
  删除「环境变量作为隐式覆盖」的现状（见 §2.6），改为 CLI 选项与配置显式传入。
- 单文件与批处理：批处理里对同一 spec 反复 `acquire`，天然复用同一个实例。
- 对齐服务也进池取租约，不再直接造 `HttpAligner`。

### 8.2 app

- `MainWindow` 持有一个进程级 `Pool`，在 `closeEvent` 接受路径与
  `QApplication.aboutToQuit` 调 `close()`（幂等）；已有的「分离中拒绝退出」前置
  检查保留，改为检查租约是否仍在。
- `SeparateWorker` 改成向池 `acquire`，不再每次 `build_separator`/`close`：连续
  分离多首歌只付一次模型加载。分离取消（给对话框加取消按钮）不在本稿范围，
  池已经提供能力。
- 进程内对齐同时取 service 与 worker 两个租约；`vocals=已绑定的叶子轨` 时不取
  worker 租约。
- 池是普通线程安全对象，`QThread` 里 acquire、主线程里 list/close，不依赖 Qt
  事件循环。

### 8.3 engine

- `_DefaultServiceFactory` 删除，替换为注入的 `Pool`。job runner：
  1. 按 options 构造 service 与 worker 两个 spec（worker 视 `vocals` 可选）；
  2. 注册 job 取消订阅，再 `with pool.acquire(...) as lease:`（订阅在 acquire
     之前建立，等待期也能取消）；
  3. 把两个 `lease.capability` 交给 `KaraokeService`；
  4. 退出时释放租约并退订。
- 池默认 `max_instances_per_spec=1`，与 `KARAKARA_CONCURRENCY` 解耦：并发 2 意味着
  两个 job 排队等同一个分离实例，而不是两份模型。
- lifespan 关闭池（幂等）；`/v1/health` 带池摘要（实例数、忙碌数、等待者数）。
- 取消在分离阶段生效的实现是：manager 锁外触发 token，租约回调 FORCE 停 worker，
  阻断中的调用抛 `Stopped`，runner 看到 token 已置位转 `Cancelled`，job 变
  `cancelled`。

## 9. engine 接口

### 9.1 实例接口

| 方法 | 路径 | 语义 |
|---|---|---|
| GET | `/v1/instances` | 全部实例状态；`?kind=worker\|service` 过滤 |
| POST | `/v1/instances` | 请求体 `{kind, backend, model, device, model_dir, url}`；预热，幂等 |
| GET | `/v1/instances/{id}` | 单实例状态与最近错误 |
| DELETE | `/v1/instances/{id}?mode=graceful\|force` | 停止；默认 graceful；忙实例返回 202 与状态 |
| POST | `/v1/shutdown` | 触发优雅退出 |

- `POST` 默认 `202` 加状态；同 spec 已有实例时直接返回同一 id。可选
  `?wait=ready&timeout_s=<n>`：在 HTTP 线程池里等就绪，成功 200，超时 202 加当前
  状态，不阻塞事件循环。失败（`model_missing` 等）返回 200 加 `state=failed`
  与 `error`，或者按错误码映射成 4xx/5xx，二选一后固定下来写在 schema 里。
- 实例 id 是**进程内**标识：engine 重启后旧 id 404，客户端需要重新 `POST` 或
  依赖 spec 幂等键。engine 必须单 uvicorn worker 进程；多进程会各自持有一份池，
  这属于部署错误，启动时打印警告。
- 外部 service（只有 url）只有在被 `POST`、`warm` 或首次 job 使用时才进列表，
  `managed=false`，`DELETE` 返回 `409 not_managed`。
- 池 `warm` 返回 `max_instances_per_spec > 1` 时命中的第一个实例；要指定哪个
  只能 `GET /v1/instances` 后按 id 操作。`FAILED` 实例在 `POST` 时自动重建。

### 9.2 shutdown

- `__main__.py` 从 `uvicorn.run(...)` 改成保存 `uvicorn.Server(uvicorn.Config(...))`
  到 app state，`/v1/shutdown` 只置 `server.should_exit = True` 并返回 `202`，
  不在请求线程里关池。
- lifespan 的收尾顺序：拒绝新 job（新提交 503）→ 取消 queued job → 等 running
  job 到 `KARAKARA_SHUTDOWN_GRACE_S`（默认 15 秒）→ 取消仍在跑的 → `pool.close()`
  （幂等，带超时）→ 结束。
- 重复调用 `/v1/shutdown` 幂等；已退出后请求自然失败。

### 9.3 manifest 与 health

- manifest 增加特性位 `instances`、`shutdown`，`/v1/engine_manifest` 原样返回。
- `/v1/health` 增加 `pool` 摘要（实例数、忙碌数、等待者数），不暴露 spec 细节。
- app 的能力判断与启动探测在阶段 5 一并接入：读取 manifest 的特性位决定是否显示
  相关操作，`EngineClient.health()` 才有调用方。

### 9.4 控制面安全

- 控制类路由（`POST/DELETE /v1/instances`、`/v1/shutdown`）要求请求来源是回环
  地址，并且 engine 绑定的 host 也是回环；否则 `403 control_local_only`。
  「监听 `0.0.0.0` 时没有鉴权」的既有约束不因这些路由而改变。
- 反向代理在本机会把来源变成回环，这一点写进文档，不提供假安全感。
- HTTP 请求体不接受 `command`；`url` 必须通过 `KARAKARA_ALIGNER_ALLOWED_HOSTS`
  白名单（与现有 `options.aligner_url` 复用同一校验），拒绝非 http/https 与带
  凭据的 URL。

### 9.5 与 app 拉起 engine 的边界

app 拉起本地 engine 是后续的独立设计，默认手动启动，不自动。本稿只承诺它需要的
三样东西：spec 的可序列化描述、`/v1/shutdown` 的优雅退出语义、manifest 的特性位。
端口选择、uv 首次同步、日志归属、进程复用策略留给那份设计。

## 10. 文档与闸门影响

- `docs/current/pipeline.md`：worker 协议一节按 §7 重写；代码布局更新；池的职责。
- `docs/current/environments.md`：补「直连解释器、不再经 uv 包装」、`uv sync` 的
  触发与超时、`UV_PROJECT_ENVIRONMENT`。
- `docs/current/logging.md`：补 `KARAKARA_WORKER_TAG` 的优先级与两变量契约的变化。
- `docs/current/limits.md`：取消语义按 kind 分开写（service 是「不再等待」，
  worker 是杀进程、丢热实例），并更新 `engine` 只支持 align job 的现状。
- `packages/karakara-engine/README.md`：实例接口、shutdown、健康摘要、新的环境变量
  （`KARAKARA_WORKER_IDLE_TTL_S`、`KARAKARA_SHUTDOWN_GRACE_S`、
  `KARAKARA_UV_SYNC_TIMEOUT_S`）。
- `app/README.md`：分离复用池、退出时关池。
- `packages/karakara-core/tests/test_architecture.py`：新增三条规则（领域不 import
  compute/adapters、compute 不 import 宿主、worker 不 import core）。
- `tests/test_worker_layout.py`：worker 只依赖 runtime 的约束不变，日志标签断言随
  `KARAKARA_WORKER_TAG` 调整。
- `docs/current/limits.md` 里「`KARAKARA_SEPARATOR_CMD` 承诺」被删除后在 CLI 帮助
  与文档里同步改掉。

## 11. 迁移阶段

每一步保持 `just check` 绿；每一步结束都能独立回滚。

0. **特征测试与注入缝**：加只依赖标准库的假 worker（可配置慢启动、延迟、崩溃、
  派生孙进程）。先在 `build_separator`/spec 构造处加一个可注入的 spec/command
  缝，让 CLI、engine、app 都能走假 worker，并把「不被测试覆盖的真实协议链路」
  补上。明确列出「必须保持不变」与「阶段 3 有意改变」的两份测试清单；现有
  `test_runner.py` 的并发每 job 独占与 `test_cli.py` 的批处理复用列入后者。
  同时把 `KARAKARA_SEPARATOR_CMD` 的坏行为重置成显式配置传参。
1. **`runtime.ipc` 重构**：信封、错误码、`ping`、握手、命令表；两个 worker 与
   客户端跟随；删除 `runtime.protocol`。行为不变。
2. **能力层与目录拆分**：先把 `AlignedWord`/`LangCode`/postprocess 迁到
   `capability.py` 与 `postprocess.py`，再只把 HTTP 与子进程实现搬到 `adapters/`，
   删除两个 ABC；三个宿主的类型引用切换。行为不变。
3. **池落地，按宿主拆三步**：
   - 3a CLI 接入池（含 service 租约），删除 core 的 `close` 取消路径与 atexit。
   - 3b engine 接入池，删除 `_DefaultServiceFactory` 与并发分支，取消订阅接到
     manager 锁外。
   - 3c app 接入池，`closeEvent` 与 `aboutToQuit` 关池。
4. **启动修正**：直连解释器与 `UV_PROJECT_ENVIRONMENT`、`uv sync` 缓存与错误细分、
   Windows Job Object / POSIX 进程组、优雅关闭分级、`KARAKARA_WORKER_TAG` 日志。
   这一步前先补平台集成测试（真实 uv 包装与 venv 的行为、孙进程清理）。
5. **engine 实例接口与 shutdown**：`/v1/instances`、`/v1/shutdown`、uvicorn Server
   句柄、健康摘要、manifest 特性位、app 能力判断与启动探测。
6. **可选阶段**：本地对齐服务纳管（`command` 形式的 service 实例）；app 拉起 engine
   按 §9.5 另开设计。
7. **收尾**：文档、架构测试、机械重命名（`karakara_core/core.py` → `pipeline.py`、
   `service.py` 拆分）单独提交，不与行为改动混在一起。

## 12. 验收

- 行为等价：同一份 vocals 与歌词，CLI 产物逐字节一致；engine 的 job API 路径与响应
  形状不变（新增实例接口除外）；app 分离产出的文件集合一致。
- 资源：进程退出后无残留子进程（Windows 与 POSIX 都测，含假 worker 派生孙进程）；
  重复 `warm` 不重复起进程；`idle_ttl_s` 到点回收；`close()` 期间新请求得到
  `PoolClosed` 而不是挂死；close 幂等。
- 错误：`model_missing` 能在 `warm` 阶段报出（worker 的 `info` 预检）；
  `crashed`/`timeout`/`stopped`/`busy_timeout`/`stop_failed` 各有确定性来源；
  engine 的错误映射覆盖 §7 的每个码，并带 `retryable` 与 remediation。
- 取消：等待租约中取消 → `AcquireCancelled` 立刻返回；分离中取消（假 worker 延迟
  30 秒）→ 2 秒内 job 变 `cancelled` 且 worker 进程消失；对齐请求中取消 → 请求
  线程退出，服务端不受影响；取消优先级正确（`Cancelled` 不被 `Stopped` 盖住）。
- 控制面：非回环来源访问控制路由返回 403；请求体带 `command` 被拒绝；`url`
  不在白名单被拒绝。
- shutdown：有 running job 时 `/v1/shutdown` 在 grace 内返回 202，lifespan 完成
  取消、关池、进程退出；重复调用幂等。
- 闸门：`just check` 全绿；架构测试新增规则先用已知坏样本自检。

## 13. 非目标与风险

非目标：跨机器资源调度、远程分离 worker、分布式池、鉴权体系、GUI 资源面板
（最多状态栏一行）、保留旧接口、分离取消的 UI 按钮。

风险：

- **Windows 进程树**：Job Object 的 ctypes 实现需要平台测试；`taskkill` 回退在
  受限环境可能不可用。真实 worker 是否派生孙进程仍未核实，假 worker 的孙进程用例
  先覆盖住。
- **uv 环境解析**：`UV_PROJECT_ENVIRONMENT` 的路径语义、uv 版本差异、多个宿主进程
  同时首次 `uv sync` 同一项目的并发行为，都需要实现前用当前 uv 版本实测确认。
- **三种线程宿主**：CLI 单线程、app 的 QThread、engine 的线程池；池用
  `threading.Condition`，回调必须非阻塞，测试覆盖等待中被取消与被 close 打断。
- **迁移期行为回归**：靠阶段 0 的假 worker 与端到端测试；每个阶段先跑 `just check`。
- **GPU 显存**：默认一 spec 一实例是安全值；调大要显式提示倍数。
- **控制面**：回环限制挡不住本机反向代理，文档写明。

## 14. 未决问题

1. 本地对齐服务是否在阶段 6 纳管（`command` 形式的 service 实例）：能力上本稿
   已经预留，是否现在就做留给实现顺序决定。
2. app 拉起 engine 的启动器：复用本稿的 spec 序列化与 `/v1/shutdown`，端口选择、
   uv 首次同步、日志归属另开设计，默认手动启动。
3. `KaraokeService` 是否改成接收 `SeparatorProvider` 而不是能力实例：当前方案是
   调用方持有租约再传实例，改动最小；若以后要对齐阶段也做更细的资源调度，再升级。
