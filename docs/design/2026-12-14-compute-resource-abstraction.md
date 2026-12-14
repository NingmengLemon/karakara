# 计算资源的抽象与生命周期

- 状态：设计稿，未实现
- 日期：2026-12-14
- 关联：[engine/app 拆分](2026-12-08-engine-app-refactor.md)、
  [主流程与架构](../current/pipeline.md)、[环境](../current/environments.md)、
  [VOICEVOX ENGINE 对照](../records/2026-12-14-voicevox-engine-reference.md)
- 一句话：把「谁拉起、谁探活、谁关掉、怎么取消」从三个宿主里收进一个池，
  让分离 worker 与对齐服务共用同一套资源模型。

## 1. 范围

这份设计只处理计算资源的**获取与生命周期**：分离 worker 进程、对齐服务进程
（以及将来的其它重依赖后端）。产品层的工程、轨道、打轴、对齐策略都不在范围内。

不做兼容：现在没有外部用户，旧接口直接删，不留别名与过渡层。

## 2. 现在的问题

不是细枝末节，下面五条各自都能独立导致 bug。

**2.1 抽象没有生命周期。** `AbstractStemSeparator` 只声明了 `separate()`
（`packages/karakara-core/src/karakara_core/separator/abc.py`），`usable`、`close`、
`info` 全在具体类 `SubprocessStemSeparator` 上。engine 的池字段直接写死具体类
（`packages/karakara-engine/src/karakara_engine/jobs/runner.py`），依赖倒置在
最需要它的地方失效。任何「管理 worker」的功能都必须先绕过抽象。

**2.2 一个词覆盖两种进程模型。** `karakara_runtime.protocol` 的标题是「分离 worker，
但 `separator_handler` 把 `audio/dest_dir/stems/model/device/model_dir` 写死；对齐服务
是 HTTP、可能在另一台机器、生命周期无人负责。把两者都叫 worker 再统一启停，
抽象会先崩。

**2.3 同一种进程有四种生命周期政策。** CLI 每次运行 close；app 每个分离动作
build/close（每次重付 torch 冷启动）；engine 并发 1 时缓存、并发大于 1 时退回
每 job 独占；core 客户端还自己注册了 `atexit`。四种政策都没有被表达成
「这是常驻资源，谁负责何时回收」。

**2.4 取消语义与池化互相污染。** engine 在 `concurrency > 1` 时放弃池化，注释给的
理由是「取消会关闭它」。因为取消被实现成杀 worker，而 worker 又是可复用资源。
worker 层缺 `busy/idle` 状态，所以只能在池里打补丁。

**2.5 错误与登记表都在混装。** 进程崩溃、协议错误、模型缺失、音轨缺失全归
`StemSeparationError`，调用方只能解析字符串；`backends.py` 同时承担能力表
（语言/粒度/默认模型）、启动表（uv project + module）、地址表（对齐服务 URL），
而池需要的只是一个 `spec`。

## 3. 术语与目标模型

先把词定死，后面不再混用：

| 词 | 含义 |
|---|---|
| **能力（capability）** | 业务契约，只有方法，没有生命周期。`StemSeparator.separate()`、`Aligner.align()` |
| **后端（backend）** | 能力的实现家族，例如 `demucs`、`audio-separator`、`hfa` |
| **spec** | 获取一个后端实例所需的全部参数（后端名、模型、设备、命令或地址、超时） |
| **worker** | 特指分离子进程，经 stdin/stdout 行分隔 JSON 通信 |
| **service** | 特指对齐服务，经 HTTP 通信 |
| **实例（instance）** | 池里的一个可管理对象，`kind` 为 `worker` 或 `service`，两者共用状态机 |
| **池（pool）** | 进程内唯一的实例管理者：按 spec 分配、探活、回收、启停 |
| **租约（lease）** | 一次独占使用。持有期间实例处于 `BUSY`，释放后回到 `IDLE` |

目标结构：

```
调用方（CLI / app / engine）
        │  只接触 capacity 与 pool
        ▼
karakara_core.compute
  spec.py         EndpointSpec：kind + backend + 参数，可哈希、可序列化
  registry.py     后端登记表：能力、默认值、spec 工厂
  endpoint.py     Endpoint 协议：start/stop/probe/status，kind 决定控制能力
  pool.py         Pool：acquire/release/warm/stop/list/close，状态机与 TTL
  errors.py       ComputeError 家族，带 code 与 retryable
        │
        ├── adapters/separator_subprocess.py  实现 StemSeparator + Endpoint
        └── adapters/aligner_http.py          实现 Aligner + Endpoint
        │
        ▼
karakara_runtime.ipc
  envelope.py     请求/响应信封、错误码、版本
  server.py       serve(dispatch)：stdout 守卫、异常兜底、shutdown
  separator.py    分离命令的线格式（客户端与 worker 共用）
```

不新开包：三个宿主本来都依赖 `karakara-core`，单开 `karakara-compute` 只会多一层
版本面。边界改用架构测试守：`karakara_core` 的领域模块不得 import `compute`
与 `adapters`，`compute` 不得 import `app`/`cli`/`engine`，worker 包不得 import
`karakara_core`。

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

`AbstractStemSeparator` 与 `AbstractAligner` 删除，由上面的协议替代。文件式分离契约
（而不是传数组）保留原设计理由：跨进程传整首歌数组不划算，worker 自己解码更省内存。

### 4.2 spec（`karakara_core.compute.spec`）

```python
@dataclass(frozen=True)
class EndpointSpec:
    kind: Literal["worker", "service"]
    backend: str                      # demucs / audio-separator / hfa
    model: str | None = None          # 分离模型；service 忽略
    device: str | None = None         # cuda:0 / cpu；service 忽略
    model_dir: Path | None = None
    command: tuple[str, ...] | None = None   # 显式 argv，覆盖登记表
    url: str | None = None            # service 地址，覆盖登记表默认值
    request_timeout_s: float | None = None
    idle_ttl_s: float | None = None   # 覆盖池默认值

    def key(self) -> tuple: ...       # 参与池键的全部字段
```

`key()` 只包含影响实例身份的字段：`kind/backend/model/device/model_dir/command/url`。
超时与 TTL 不属于身份，改它们不该重建实例，这是现在 `_separators` 的键少考虑的部分。

### 4.3 实例（`karakara_core.compute.endpoint`）

```python
class InstanceState(StrEnum):
    STARTING = "starting"; READY = "ready"; BUSY = "busy"; IDLE = "idle"
    STOPPING = "stopping"; EXITED = "exited"; FAILED = "failed"

@dataclass(frozen=True)
class InstanceStatus:
    instance_id: str
    kind: str
    spec: EndpointSpec
    state: InstanceState
    managed: bool                 # False = 外部的对齐服务，只能探活
    pid: int | None
    url: str | None
    active_leases: int
    started_at: float | None
    last_used_at: float | None
    info: dict[str, Any] | None   # 后端自报：设备、模型、版本
    error: str | None

class Endpoint(Protocol):
    spec: EndpointSpec
    def start(self) -> None: ...              # 未就绪时完成启动与握手
    def stop(self, mode: StopMode) -> None: ...  # GRACEFUL | FORCE
    def probe(self) -> bool: ...              # 存活且可用；不修改状态
    def status(self) -> InstanceStatus: ...
```

`kind == "worker"` 的实例 `managed=True`，支持 start/stop；`kind == "service"` 的实例
默认 `managed=False`，`start()` 只做一次健康探活，`stop()` 抛 `NotManaged`
（跨机服务不能被本机启停）。要管理本地对齐服务，必须显式给出
`command`，此时 `managed=True`。

### 4.4 池（`karakara_core.compute.pool`）

```python
class Pool:
    def __init__(self, *, max_instances_per_spec: int = 1,
                 idle_ttl_s: float = 900.0, grace_s: float = 10.0,
                 registry: Registry | None = None) -> None: ...

    @contextmanager
    def acquire(self, spec: EndpointSpec, *,
                wait_s: float | None = None) -> Iterator[Lease]: ...
    def warm(self, spec: EndpointSpec) -> InstanceStatus: ...   # 幂等
    def list(self) -> list[InstanceStatus]: ...
    def stop(self, instance_id: str, mode: StopMode) -> None: ...
    def close(self) -> None: ...                                # 全部 graceful，超时后 force
```

`Lease` 暴露 `.instance_id`、`.capability`（`StemSeparator` 或 `Aligner`）、
`.cancel()`；`Lease` 是上下文管理器，退出即释放。这一层不感知 job、进度与 HTTP。

## 5. 池的语义

### 5.1 并发

- 默认 `max_instances_per_spec = 1`：一个 spec 一个常驻实例，分离请求串行。
  这是 GPU 显存的正确默认值，不是性能保守。
- 并发高的场景显式调大，并接受「N 份模型驻留」的代价；文档必须写明显存倍数。
- `acquire` 在仅有实例忙碌时等待，`wait_s` 到期抛 `BusyTimeout`；不再有
  「并发大于 1 就退化成每 job 一个进程」的隐藏分支。

### 5.2 状态机

```
STARTING ──> READY ──> BUSY ──> IDLE ──> STOPPING ──> EXITED
                └──> FAILED（启动失败或探测失败）
```

`BUSY`/`IDLE` 由租约计数决定，不由 worker 自报：worker 是单线程循环，在两次请求之间
没有可观测的「空闲」信号，客户端才是状态的权威。

### 5.3 崩溃与探活

- `acquire` 前调 `probe()`；分离 worker 用进程退出码与 `ping`，对齐服务用 `GET /health`。
- `probe()` 失败：该实例标 `FAILED`、移出池，按同一 spec 新建一个再返回租约。
- 请求中途崩溃抛 `Crashed`，**不自动重试**：分离一次可能几分钟，重试会把一次失败
  变成两倍的等待；是否重试由调用方决定（engine 的 job 失败，CLI 可加 `--retry`）。

### 5.4 空闲回收

- 池持有 `idle_ttl_s`，后台线程每 `min(ttl, 60)/2` 秒扫一遍，超时且无租约的实例
  走 graceful stop。
- 默认 900 秒：既避免「一次分离后模型常驻到进程结束」，也避免重对齐时重新加载。
- `idle_ttl_s=0` 表示不回收，只有测试与显式预热场景才这么用。

### 5.5 停止

| 模式 | 行为 | 对在跑的请求 |
|---|---|---|
| `GRACEFUL` | 拒新租约；等租约计数归零；发 `shutdown`、关 stdin、等待 `grace_s`；超时转 force | 正常完成 |
| `FORCE` | 立刻终止进程树；实例标 `EXITED` | 抛 `Stopped` |

`stop()` 对忙实例返回「已受理」，状态经 `list()` 观察；不阻塞 HTTP 线程等待模型退出。

### 5.6 取消

取消不是池的职责，但池提供唯一正确的实现路径：

- `Lease.cancel()` 等价于对该实例执行 `FORCE`，在跑的请求会以 `Stopped` 结束。
- 分离无法在进程内中断（demucs 是阻塞调用），所以「取消一次请求」的代价就是
  「丢掉一个热 worker」。这一点写进文档，不做协议级 cancel 的假接口。
- 对齐服务同理：客户端关连接，远端推理继续跑完。engine 的取消语义因此表述为
  「不再等待」，而不是「停止计算」。
- 为了让取消能触达正在跑的分离阶段，`CancelToken` / `Cancellation` 增加
  `subscribe(callback)` 与 `unsubscribe`。持有租约的一方注册 `lease.cancel`，
  `KaraokeService` 仍只负责在阶段与行之间检查取消，不反向依赖池。

## 6. 进程模型

### 6.1 启动

- 登记表里的后端用**直连解释器**启动：解析 `repo_path(project)/.venv/{Scripts|bin}/python`
  加 `-m module`；环境不存在时先跑一次 `uv sync --project <dir>`（带超时，失败则
  `StartError`）。不再让 `uv run` 当包装进程：Windows 上杀包装进程不保证杀到
  python 子进程，这是孤儿 worker 的主因。
- `command` 显式覆盖时按用户给的 argv 起，文档注明此时进程树清理由用户负责。
- 统一传环境变量：`KARAKARA_LOG_LEVEL`、`KARAKARA_LOG_FILE`、`KARAKARA_WORKER_TAG`
  （日志里区分实例）。
- Windows 用 `CREATE_NO_WINDOW`，POSIX 用 `start_new_session=True`；stdout 是协议通道，
  stderr 继承父进程。

### 6.2 握手

- 启动后第一条请求是 `ping`，返回 `{"protocol": 1, "backend": "...", "pid": ...}`。
- 版本或后端不匹配即 `StartError`，实例不进入 `READY`。没有兼容层，不匹配就是错的。
- `info` 仍是显式命令，池在 `warm` 成功后缓存一次，供 `list()` 展示设备与模型。

### 6.3 关闭

1. 发 `shutdown`，等一行响应。
2. 关闭 stdin（EOF 兜底），等进程退出，最多 `grace_s`。
3. `terminate()`，再等 2 秒。
4. `kill()`，再等 1 秒；仍在则认为系统有问题，抛 `StopFailed` 并记录 pid。

池在 `close()` 里对全部实例按此执行；`atexit` 只保留一处兜底（池的 `close`），
并明确注释它是最后手段，不是生命周期政策。

## 7. 线格式

`karakara_runtime.ipc` 重写，一个信封两种用途：

```jsonc
// 请求
{"id": 1, "cmd": "separate", "params": {"audio": "...", "dest_dir": "...",
                                        "stems": ["vocals"], "model": "...",
                                        "device": "cuda:0", "model_dir": "..."}}
{"id": 2, "cmd": "ping"}
{"id": 3, "cmd": "info", "params": {"model_dir": "..."}}
{"id": 4, "cmd": "shutdown"}
// 响应
{"id": 1, "ok": true, "result": {"stems": {...}, "samplerate": 44100,
                                 "elapsed_s": 12.3, "model": "...", "device": "..."}}
{"id": 1, "ok": false, "error": {"code": "request_failed", "message": "...",
                                 "retryable": false}}
```

错误码固定集合：`invalid_request`、`unknown_command`、`request_failed`、
`internal_error`、`not_implemented`。`retryable` 只描述「同一请求重发是否可能成功」，
不描述池是否重建实例。

分隔命令的字段校验与响应构造放在 `ipc/separator.py`，客户端与 worker 共用一份；
`server.py` 只做信封、stdout 守卫、异常兜底与 shutdown。worker 侧的
`SeparatorBackend` 协议（`info`/`separate`）保留，`list_models` 这类扩展命令改用
注册表而不是 `extra` 参数。

## 8. 三个宿主怎么接

### 8.1 CLI

- 每次运行创建一个 `Pool`，`finally` 里 `close()`。
- `--separator-cmd` 映射到 `spec.command`；其余分离参数映射到 spec 字段。
- 批处理里对同一 spec 反复 `acquire`，天然复用同一个实例，行为与现在一致。
- 不再直接 import `SubprocessStemSeparator`。

### 8.2 app

- `MainWindow` 持有一个进程级 `Pool`，关闭窗口时 `close()`（已有「分离中拒绝退出」
  的前置检查，保留）。
- `SeparateWorker` 改成向池 `acquire`，不再每次 `build_separator`/`close`：连续分离
  多首歌只付一次模型加载。
- 进程内对齐仍走 `vocals=已绑定的叶子轨`，不触发分离，因此不占 pool。
- 池必须线程安全（`QThread` 里 acquire，主线程里 list/close），不依赖 Qt 事件循环。

### 8.3 engine

- `_DefaultServiceFactory` 删除，替换为注入的 `Pool`。job runner 的过程：
  1. 按 options 构造 spec；
  2. `with pool.acquire(spec) as lease:`，把 `lease.capability` 交给 `KaraokeService`；
  3. 把 `job.cancel.subscribe(lease.cancel)` 注册上，退出时退订；
  4. 分离阶段的取消因此能真正打断进程，而不是等 900 秒超时。
- 池默认 `max_instances_per_spec=1`，与当前 `KARAKARA_CONCURRENCY` 解耦：并发 2 意味着
  两个 job 排队等同一个分离实例，而不是两份模型。
- lifespan 关闭池；`/v1/health` 增加 `pool` 摘要（实例数、忙碌数），app 启动探测能看到
  「engine 活着但计算资源没起」。

## 9. engine 的实例接口

挂 `/v1`，只在本机回环下开控制类能力：

| 方法 | 路径 | 语义 |
|---|---|---|
| GET | `/v1/instances` | 全部实例状态；`?kind=worker` 过滤 |
| POST | `/v1/instances` | 按 spec 预热，幂等；`202` 返回状态，`?wait=ready` 可阻塞到就绪 |
| GET | `/v1/instances/{id}` | 单实例状态与最近错误 |
| DELETE | `/v1/instances/{id}?mode=graceful\|force` | 停止；忙实例返回 `202` |
| POST | `/v1/shutdown` | 优雅退出（给启动方用） |

约束：

- spec 在请求体里序列化，字段与 §4.2 一致；后端名、模型名、设备都过登记表校验，
  非法即 `400 spec_invalid`。
- 外部对齐服务（只有 url、无 command）出现在列表里，`managed=false`；`DELETE` 返回
  `409 not_managed`。
- `/v1/shutdown` 只绑回环时可用；响应前先关闭池（保证 worker 不残留）。
- manifest 增加能力位 `instances` 与 `shutdown`，app 用能力判断，不猜版本。

命名用 `instances` 而不是 `workers`：worker 在这个项目里已经是「分离子进程」的专称，
对齐服务是 service，两者共用的是实例。

## 10. 文档与闸门影响

- `docs/current/pipeline.md`：worker 协议一节按 §7 重写；代码布局更新；
  「为什么要拆进程」补上池的职责。
- `docs/current/environments.md`：补「直连解释器、不再经 uv 包装」与 venv 路径约定。
- `packages/karakara-engine/README.md`：新增实例接口与 shutdown；环境变量表补
  `KARAKARA_WORKER_IDLE_TTL_S`。
- `app/README.md`：分离复用池的行为。
- `docs/current/limits.md`：取消只表示「不再等待」，不是「停止计算」。
- `packages/karakara-core/tests/test_architecture.py`：新增三条规则（领域不 import
  compute/adapters、compute 不 import 宿主、worker 不 import core）。
- `tests/test_worker_layout.py`：worker 只依赖 runtime 的约束不变，新增「worker 不得
  import karakara_core」。

## 11. 迁移阶段

每一步保持 `just check` 绿。

0. **特征测试**：用只依赖标准库的假 worker（可配置延迟、崩溃、慢启动）钉住现有行为：
   CLI 单文件与批处理、engine job 与取消、app 分离、worker 关闭。没有这层，后面每一步
   的行为变化都只能靠人眼。
1. **`runtime.ipc` 重构**：信封、错误码、`ping`、握手；两个 worker 与客户端跟随；
   删除 `runtime.protocol`。行为不变。
2. **能力层与适配器**：新增 `capability` 与 `compute.spec/registry/errors`，
   `separator`/`aligner` 目录改为 `adapters`，删两个 ABC；三个宿主的类型引用切换。
   行为不变。
3. **池落地**：`compute.pool`，engine 的工厂与并发分支删除，app 的每次 build/close 删除，
   CLI 接入；core 的 `atexit` 收敛到池。
4. **进程启动修正**：直连解释器、venv 解析、Windows 无窗口、优雅停止分级。
5. **engine 实例接口与 shutdown**：`/v1/instances`、manifest 能力位、健康摘要。
6. **可选阶段**：本地对齐服务纳管（`command` 形式的 service 实例）；app 拉起 engine
   （另一份设计，见下）。
7. **收尾**：文档、架构测试、机械重命名（`karakara_core/core.py` → `pipeline.py`、
   `service.py` 拆分）单独提交，不与行为改动混在一起。

## 12. 验收

- 行为等价：同一份 vocals 与歌词，CLI 产物逐字节一致；engine 的 job API 路径与响应
  形状不变；app 分离产出的文件集合一致。
- 资源：进程退出后无残留子进程（Windows 与 POSIX 都要测）；重复 `warm` 不重复起进程；
  `idle_ttl_s` 到点回收；`close()` 期间新请求得到明确错误而不是挂死。
- 错误：模型缺失 → `StartError(code="model_missing")` 且带可执行 remediation；
  崩溃 → `Crashed`；超时 → `Timeout`；取消 → `Stopped`；忙等待超时 → `BusyTimeout`。
- 取消：engine job 取消在分离阶段生效（假 worker 延迟 30 秒，取消后 2 秒内 job 变
  `cancelled` 且进程消失）。
- 闸门：`just check` 全绿；架构测试新增规则全部生效（先用已知坏样本自检）。

## 13. 非目标与风险

非目标：跨机器资源调度、远程分离 worker、分布式池、鉴权体系、GUI 资源面板
（最多状态栏一行）、保留旧接口。

风险：

- **Windows 进程树**：即使直连解释器，model 加载阶段仍可能留有线程；杀进程用
  `terminate/kill` 分级，测试里数子进程。
- **venv 路径假设**：`uv sync` 的产物位置是约定而非契约；启动失败要给出清晰错误，
  不能让「找不到解释器」变成空指针。
- **三种线程宿主**：CLI 单线程、app 的 QThread、engine 的线程池。池用
  `threading.Condition`，不依赖任何事件循环；文档与测试都要覆盖。
- **迁移期行为回归**：靠阶段 0 的假 worker 与端到端测试；每个阶段先跑 `just check`。
- **GPU 显存**：默认一 spec 一实例是安全值；调大时要显式提示倍数。

## 14. 未决问题

1. 本地对齐服务是否纳入池（阶段 6 可选）：纳入后 engine 能一键把 HFA 拉起来，
   但「远程服务只读」与「本地服务可启停」要在 spec 里表达清楚。
2. app 拉起 engine 的启动器是否复用本章的 spec 与 `/v1/shutdown`：倾向复用，
   但启动器还要处理端口选择、uv 首次同步、日志归属，建议单独一份设计。
3. `KaraokeService` 是否改成接收 `SeparatorProvider` 而不是分离器实例：当前方案是
   调用方持有租约再传实例，改动最小；若以后要对齐阶段也走池（例如把 alignment 也做成
   job 内的单一资源），再升级成 provider。
