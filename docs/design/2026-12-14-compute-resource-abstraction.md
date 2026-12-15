# 计算资源的抽象与生命周期

- 状态：已实现（阶段 0 到 8 已落地；第 14 节的 engine 启动器细节另行设计）
- 日期：2026-12-14
- 关联：[engine/app 拆分](2026-12-08-engine-app-refactor.md)、
  [主流程与架构](../current/pipeline.md)、[环境](../current/environments.md)、
  [日志](../current/logging.md)、[已知限制](../current/limits.md)、
  [VOICEVOX ENGINE 对照](../records/2026-12-14-voicevox-engine-reference.md)
- 一句话：engine 管理长期存在的计算资源，CLI 内嵌 core 用完即走，app 只经
  engine 的网络接口使用资源；分离与对齐统一为 HTTP 计算节点。

## 1. 范围

处理计算资源的获取、调用与生命周期：分离节点、对齐节点、池、租约、取消、启停、
本地拉起与远程注册。产品层的工程、轨道、打轴、对齐策略不在范围内。

角色边界：

- **engine** 是 app 的唯一计算入口，也是自身运行期间资源的唯一管理者。
- **app** 只持有工程、界面、播放、手工编辑与本地序列化。app 不持有池，不做进程内
  计算调用，不直接接触节点进程或节点的 HTTP 接口。
- **CLI** 是短生命周期的批处理宿主，入口位于 `karakara_core.cli`，作为 core 的
  附加能力而不是独立发行包。每次运行创建临时池，自己拉起本地节点或连接显式配置
  的已有节点，结束后关闭并释放模型，不依赖 engine。
- 计算节点统一走 HTTP。本地拉起与远程注册只区别「节点从哪里来」，不区别协议。

远程节点只覆盖 engine 能直连的可信局域网或 VPN；不做 NAT 穿透、跨机器调度、
共享文件系统与多用户鉴权体系。

engine 支持两种启动方式：app 拉起并持有，或由用户/系统启动后由 app 连接。
启动器本身的实现另开设计，本文只约束其需要的资源接口。

本文范围内的旧计算资源接口不做兼容：现在没有外部用户，直接删，不留别名与过渡层。
CLI 用户命令的迁移期别名另见 [engine/app 拆分设计](2026-12-08-engine-app-refactor.md)。

## 2. 现在的问题

**2.1 抽象没有生命周期。** `AbstractStemSeparator` 只声明了 `separate()`
（`packages/karakara-core/src/karakara_core/separator/abc.py`），`usable`、`close`、
`info` 全在具体类 `SubprocessStemSeparator` 上。engine 的池字段直接写死具体类
（`packages/karakara-engine/src/karakara_engine/jobs/runner.py`），依赖倒置在
最需要它的地方失效。

**2.2 一种资源有两种协议。** `karakara_runtime.protocol` 是分离 worker 的
stdin/stdout 行分隔 JSON 协议，请求里直接写本机路径；对齐服务则是 HTTP，可能在
另一台机器。两种节点的启动、探活、取消、错误处理因此各写一套，无法用同一条路径
接入远程节点。

**2.3 同一种进程有四种生命周期政策。** CLI 每次运行 close；app 每个分离动作
build/close，每次重付 torch 冷启动；engine 并发 1 时缓存、并发大于 1 时退回每 job
独占；core 客户端还自己注册了 `atexit`。四种政策都没有被表达成「这是常驻资源，
谁负责何时回收」。app 还同时存在进程内 core 与 engine HTTP 两条计算路径，行为容易
分叉。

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
启动表还在运行时承担环境解析与同步，把「安装环境」和「拉起进程」混在一起。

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
| **计算节点（node）** | 提供一个能力的 HTTP 服务进程；分离节点常称为 worker，对齐节点为 aligner |
| **spec** | 获取一个节点实例所需的全部参数：能力、后端、模型、设备、命令或地址、超时 |
| **实例（instance）** | 池里的一个可管理对象，带状态机与 `managed` 标记 |
| **managed** | 池拥有节点进程生命周期时为 `True`，只能探活与调用外部节点时为 `False` |
| **租约（lease）** | 一次独占使用。持有期间实例处于 `BUSY`，释放后回到 `IDLE` |
| **池（pool）** | 进程内唯一的实例管理者：按 spec 分配、探活、回收、启停 |
| **注册（register）** | 外部启动的节点向 engine 声明能力、地址与令牌，成为池里的非受管实例 |
| **特性位** | manifest 里声明的功能开关，例如 `instances`、`shutdown` |

目标结构：

```
app ──HTTP/SSE──> engine ──Pool──> HTTP 计算节点（本地或远程）
                    │
                    └─ 本地启动器 ──> 本地计算节点进程

CLI（内嵌 core + 临时 Pool）──> 本地或配置的 HTTP 计算节点
```

engine 与服务进程是唯一长期持有资源的地方；app 和 CLI 的区别只在 app 不经
engine 无法触达计算，而 CLI 自己就是一个短生命周期宿主。

目标目录：

```
karakara_core/
  capability.py       StemSeparator、Aligner 协议，AlignedWord、LangCode 等纯领域类型
  postprocess.py      零长度合并、细分等纯领域算法
  compute/
    spec.py           EndpointSpec：能力 + 后端 + 参数，可哈希、可序列化
    registry.py       后端登记表：默认值、能力校验、spec 工厂
    instance.py       实例对象、状态机接口、HTTP 节点客户端
    pool.py           Pool：acquire/release/warm/stop/list/close，等待、TTL、取消
    errors.py         ComputeError 家族与错误码
  adapters/
    separator_http.py   StemSeparator 的 HTTP 客户端，分离节点的协议细节
    aligner_http.py     Aligner 的 HTTP 客户端
    local_launch.py     可执行入口定位、本地进程树、启动握手
  cli/                  命令行入口：argparse、input glob 批处理、退出码与人类输出
  （其余领域模块保持原处：service、pipeline、offset、preprocess、trim、utils）

karakara_runtime/
  node.py             节点协议版本、能力名、错误码、manifest 与启动握手的数据结构
  logging.py  paths.py

karakara_engine/
  nodes.py            远程节点注册表、令牌校验、节点探活
  jobs/               JobManager、job runner、artifact
  app/routers/        jobs、instances、meta 等 HTTP 路由

workers/*             每个节点都是 HTTP 服务，仍只依赖 karakara_runtime 和自身依赖
```

不新开包：engine 与 core 同在 monorepo 并共享根 workspace 环境，CLI 作为
`karakara_core.cli` 子包存在；只有 `workers/*` 因重依赖保持独立 project。边界用架构测试守：

- 领域模块（`service`、`pipeline`、`offset`、`preprocess`、`trim`、`utils`）只 import
  `capability`、`postprocess` 与同层，不得 import `compute` 与 `adapters`。
- `compute` 只 import `capability` 与 `karakara_runtime`，不 import 宿主。
- `adapters` 只 import `capability`、`compute`、`karakara_runtime`。
- `cli` 是外层入口，只 import core 公共 API；领域、`compute`、`adapters` 与宿主
  不得 import `karakara_core.cli`。只有 `cli` 可以使用 argparse、`print` 与
  `sys.exit`。
- `app` 不得 import `karakara_core.compute`、`karakara_core.adapters`，不得创建
  `Pool`；复用的纯领域类型与 LRC 序列化不在此限。
- worker 包只依赖 `karakara_runtime`，不得 import `karakara_core`。
- 不再有独立的 `karakara-cli` 发行包与 `karakara_cli` 导入名；`karakara` 命令由
  `karakara_core.cli:main` 提供。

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

    def separate(
        self, audio: Path, dest_dir: Path, *, stems: Sequence[str] | None = None
    ) -> dict[str, Path]: ...


class Aligner(Protocol):
    def align(
        self,
        audio: NpAudioData | NpAudioSamples,
        text: str,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        *,
        language: LangCode | None = None,
        ja_granularity: str | None = None,
    ) -> list[AlignedWord]: ...
```

`AbstractStemSeparator` 与 `AbstractAligner` 删除。能力层的文件式分离契约保留原设计
理由：调用方给的是本地音频与输出目录，网络细节由适配器处理；跨机器时适配器负责
上传输入与取回产物，不把主机路径交给远端。

### 4.2 spec（`karakara_core.compute.spec`）

```python
@dataclass(frozen=True)
class EndpointSpec:
    capability: Literal["separator", "aligner"]
    backend: str  # demucs / audio-separator / hfa
    model: str | None = None  # 分离模型；aligner 忽略
    device: str | None = None  # cuda:0 / cpu；aligner 忽略
    model_dir: Path | None = None
    command: tuple[str, ...] | None = None  # 本地拉起 argv；只能来自宿主配置
    url: str | None = None  # 已启动节点地址；远程或手动启动时给出
    request_timeout_s: float | None = None
    idle_ttl_s: float | None = None  # 覆盖池默认值

    def key(self) -> tuple: ...  # 参与池键的规范化字段
```

- `command` 与 `url` 二选一。给 `command` 表示本地拉起受管节点；给 `url` 表示接入
  已经启动的外部节点。两者都没有时由登记表的默认命令或默认地址补全。
- `key()` 只含影响实例身份的字段：`capability/backend/model/device/model_dir/command/url`。
  超时与 TTL 改了不该重建实例。`model` 空串归一成 `None`，`url` 去尾斜杠再比较。
- **`command` 与 `url` 都不进入 app 的网络请求体**。`command` 只来自宿主配置（CLI
  参数、engine 环境变量、登记表默认值）；`url` 只来自 engine 配置或节点面注册。
  engine 的 `/v1/instances` 只接受 `capability/backend/model/device/model_dir`，节点
  URL 还要过登记表白名单（§9.4）。
- 节点访问令牌属于 engine/CLI 的配置或运行时状态，不放进 spec 的可序列化描述，
  不出现在 HTTP 响应里。

### 4.3 实例（`karakara_core.compute.instance`）

```python
class InstanceState(StrEnum):
    STARTING = "starting"
    READY = "ready"
    BUSY = "busy"
    IDLE = "idle"
    DRAINING = "draining"
    STOPPING = "stopping"
    EXITED = "exited"
    FAILED = "failed"


@dataclass(frozen=True)
class InstanceStatus:
    instance_id: str
    capability: str
    spec: EndpointSpec
    state: InstanceState
    managed: bool  # False = 外部节点，只能探活、调用与断开
    pid: int | None
    url: str | None
    active_leases: int
    started_at: float | None
    last_used_at: float | None
    info: dict[str, Any] | None  # 节点自报：设备、模型、版本、可用性
    error: str | None


class Instance(Protocol):
    spec: EndpointSpec

    def start(self) -> None: ...  # 启动本地节点或探活外部节点
    def stop(self, mode: StopMode) -> None: ...  # 仅 managed 节点
    def probe(self) -> bool: ...  # 存活且可用，不修改状态
    def cancel_request(self) -> None: ...  # 取消当前请求
    def status(self) -> InstanceStatus: ...
```

受管实例由本地启动器创建，持有进程句柄与节点 URL，支持 start/stop。非受管实例由
远程注册或配置得到，只持有 URL 与令牌，`stop()` 抛 `NotManaged`。两者的调用客户端
完全一样，都是同一套 HTTP 计算节点协议。

### 4.4 池（`karakara_core.compute.pool`）

```python
class Pool:
    def __init__(
        self,
        *,
        max_instances_per_spec: int = 1,
        idle_ttl_s: float = 900.0,
        grace_s: float = 10.0,
        registry: Registry | None = None,
    ) -> None: ...

    @contextmanager
    def acquire(
        self,
        spec: EndpointSpec,
        *,
        wait_s: float | None = None,
        cancel: CancelToken | None = None,
    ) -> Iterator[Lease]: ...
    def warm(self, spec: EndpointSpec) -> InstanceStatus: ...  # 幂等，见 §9.1
    def list(self) -> list[InstanceStatus]: ...
    def stop(self, instance_id: str, mode: StopMode) -> InstanceStatus: ...
    def close(self, *, timeout_s: float | None = None) -> None: ...  # 幂等
```

`Lease` 暴露 `.instance_id`、`.capability`（`StemSeparator` 或 `Aligner`）、
`.cancel()`。租约是上下文管理器，退出即释放；`cancel()` 向节点发取消，由适配器
转成 HTTP 请求。这一层不感知 job、进度与 engine 的 HTTP API。

`Pool` 是共享库：engine 在 lifespan 内持有一个长期池，CLI 每次运行创建一个临时池。
app 不实例化 `Pool`。

## 5. 池的语义

### 5.1 并发

- 默认 `max_instances_per_spec = 1`：一个 spec 一个常驻实例。这是 GPU 显存的
  正确默认值。
- 并发高的场景显式调大，并接受「N 份模型驻留」的代价；文档必须写明显存倍数。
- 外部注册节点按已注册的数量进入池，不会为同一 spec 克隆远程进程。
- `acquire` 在仅有实例忙碌时等待，`wait_s` 到期抛 `BusyTimeout`；等待本身可被
  `cancel` 与 `close` 打断：前者抛 `AcquireCancelled`，后者抛 `PoolClosed`。
  `wait_s=None` 表示一直等（可被打断）。取消等待的实现是对条件变量的通知，不做
  轮询。
- engine 的并发与实例数量解耦：job 排队等待租约，而不是并发大于 1 就退化成每 job
  一个进程。

### 5.2 状态机

```
STARTING ──> READY ──> BUSY ──> IDLE ──> STOPPING ──> EXITED
    │           │        │        │
    └───────────┴────────┴────────┴──> FAILED（启动失败 / 探测失败）
                              BUSY ──> DRAINING ──> STOPPING
```

| 当前 | 事件 | 下一个 | 说明 |
|---|---|---|---|
| STARTING | 握手成功 | READY | 首个租约到来时直接进 BUSY |
| STARTING | 握手失败/超时 | FAILED | 从池里移除，下次 acquire 重建或重新注册 |
| READY / IDLE | 发出租约 | BUSY | |
| BUSY | 最后租约释放 | IDLE | |
| READY / IDLE | `stop(GRACEFUL)` | STOPPING | 仅 managed 节点，无租约时直接发 shutdown |
| BUSY | `stop(GRACEFUL)` | DRAINING | 仅 managed 节点，等已发租约在 `grace_s` 内归零 |
| BUSY | `stop(FORCE)` 或本地取消 | STOPPING | 在跑请求以 `Stopped` 结束 |
| READY / IDLE / DRAINING | `stop(FORCE)` | STOPPING | 立即强停 |
| DRAINING | 最后租约释放 | STOPPING | 由释放方推进 |
| DRAINING | grace 到期 | STOPPING（force） | 由专用回收线程或 stop 调用方推进 |
| STOPPING | 进程退出/探活结束 | EXITED | 从 list 移除 |
| STARTING | `stop` | STOPPING | 启动线程完成后直接收尾，不进 READY |
| FAILED | 新 acquire | 新建实例 | 旧实例不复用 |

`BUSY`/`IDLE` 由租约计数决定，不由节点自报：一个实例一次只处理一个租约，租约计数
是客户端侧的权威状态。`managed=False` 的外部节点不会因为 engine 的 stop 进入
DRAINING/STOPPING，它只会在探测失败时标记 FAILED 并从池中移除调用句柄。
`stop(GRACEFUL)` 在 READY/IDLE 上直接进入 STOPPING，并启动一份从此刻计时的
`grace_s` 预算；在 BUSY 上先进入 DRAINING，同样从停止操作开始计时 `grace_s`。
DRAINING 期间拒发新租约，但不撤销已在跑的租约，允许它们在预算内自然完成。

### 5.3 崩溃与探活

- `acquire` 前调 `probe()`：HTTP `GET /v1/health`；受管节点还检查进程是否已退出。
- `probe()` 失败：实例标 `FAILED`、移出池，按同一 spec 重建受管节点；外部节点需要
  重新注册或恢复后再次探活。
- 请求中途连接失败抛 `Crashed`，**不自动重试**：分离一次可能几分钟，重试会把一次
  失败变成两倍的等待；是否重试由调用方决定。
- 持有租约时 `probe()` 不做额外往返，只轻量检查连接可用；请求本身会暴露崩溃。

### 5.4 空闲回收

- 池持有一个 daemon 回收线程，启动后每 `min(ttl, 60) / 2` 秒扫一遍；回收线程用
  条件变量等待，取消、stop、close 或实例状态变化会立即唤醒它，不等待下一次定时
  扫描。
- 受管节点超时且无租约时走 GRACEFUL stop，释放模型与显存。
- 外部节点超时且无租约时只移除 engine 侧的调用句柄，不关闭远端服务；远端进程
  继续运行，之后可重新注册或重新配置。
- 默认 900 秒；`idle_ttl_s=0` 表示不回收，只给测试与显式预热用。
- 回收线程只做状态推进，不阻塞在 `stop()` 的等待上：推进受管实例 DRAINING 的
  `grace_s` 到期，以及 STOPPING 到 EXITED 的收尾；到期或未完成的由下一次扫描或
  `stop` 调用推进。

### 5.5 停止与关闭

| 模式 | 范围 | 行为 | 对在跑的请求 |
|---|---|---|---|
| `GRACEFUL` | 受管节点 | 从停止开始计时，总预算 `grace_s`：拒新租约，等已发租约归零，发 `/v1/shutdown`，等进程退出；预算到期转 force | 允许在预算内正常完成 |
| `FORCE` | 受管节点 | 立刻终止进程树；实例标 `EXITED` | 抛 `Stopped` |
| 不适用 | 外部节点 | 仅释放本地句柄，不发杀进程指令；`stop()` 抛 `NotManaged` | 由远端决定 |

- `stop()` 对忙实例立即返回 `DRAINING` 或 `STOPPING` 状态，不阻塞 HTTP 线程。
- `close(timeout_s)` 幂等：拒绝新租约并唤醒全部等待者；对全部受管实例先 GRACEFUL，
  在 `timeout_s`（默认 `grace_s`）内未退出的转 FORCE；不关闭外部节点进程，只清理
  本地句柄。不依赖任何事件循环。
- `atexit` 只保留池 `close()` 这一处兜底，注释写明是最后手段。
- 引擎在 lifespan 里显式关闭长期池；CLI 在 `finally` 里显式关闭临时池。app 不持有
  池，退出时只关闭 app 自己拉起的 engine（若有）。

### 5.6 取消

取消分两层，两层都要能打断：

1. **等待租约时取消**：`acquire(..., cancel=token)` 在等待循环里订阅 token，
   取消后立刻抛 `AcquireCancelled` 并退出等待。订阅在 `acquire` 入口就建立，
   不等到拿到租约之后。
2. **请求进行中取消**：租约在 `acquire(..., cancel=token)` 时自动订阅，取消回调里
   调 `Lease.cancel()`，经适配器向节点发取消请求。释放租约时自动退订。

约束与实现细节：

- `Cancellation.cancel()` 只置 Event 并同步调用订阅者，订阅者必须**非阻塞**；
  `Lease.cancel()` 只发信号，不等进程退出。engine 的 `JobManager.cancel()` 改为
  在释放锁之后再调用 `job.cancel.cancel()`，避免订阅者占着 manager 锁。订阅表
  用锁保护，`subscribe`/`unsubscribe` 线程安全，重复取消只触发一次。
- core 里 `_separate_vocals` 的 `getattr(separator, "close")` 路径删除：core 只认
  token，不再直接关任何东西。
- 取消优先级：错误浮现时如果 token 已置位，一律转成 `Cancelled(stage, report)`，
  不让 `Stopped` / `Crashed` 盖住真正的取消。engine 把它映射为 job `cancelled`。
- 本地受管分离节点的取消走独立于 GRACEFUL 的取消路径，不等待 `grace_s`：取消回调
  把实例送入 STOPPING 并立即唤醒池的后台回收线程，由它发取消请求并强停本地进程树；
  订阅回调本身不等进程退出。分离的模型调用是阻塞的，取消一次请求的代价就是丢掉一个热节点；
  这一点写进文档，不做进程内中断的假接口。
- 本地受管对齐节点取消只表示「不再等待」，关闭当前请求连接，不停止本地对齐服务；
  必要时由显式 stop 回收进程。
- 外部节点只能协作式取消：节点协议必须提供取消请求，节点可自行终止计算或退出进程；
  engine 无法保证远端 GPU 立即停下。若节点不能中止当前计算，engine 把该次请求
  记为 `Cancelled`，但不假装远端资源已经空闲，节点在恢复空闲或重新注册前不复用。

## 6. 进程模型

### 6.1 可执行入口与进程启动

- 节点进程的启动只做一件事：执行配置好的**可执行入口**。默认入口是已同步好的
  worker 项目 venv 里的 console script，例如
  `workers/<project>/.venv/{Scripts|bin}/<entry>`；具体入口名与路径由后端登记表给出。
  Windows 取 `.venv/Scripts/<entry>.exe`，POSIX 取 `.venv/bin/<entry>`。
- 运行时不调用 `uv sync`、`uv run` 或任何包管理器，不修改环境，也不自动补依赖。
  同步环境属于安装/开发步骤和 `doctor` 的检查项；可执行入口缺失时直接报
  `executable_missing`，附带期望路径与修复提示，不静默尝试修复。
- 显式 `command` 覆盖时按用户 argv 起；它仍是受管本地节点，进程树由池按 §5.5
  统一切断。将来 PyInstaller 打包只是把默认入口换成随包可执行文件，启动器与池的
  形态不变。
- 删除 `UV_PROJECT_ENVIRONMENT` 与 `KARAKARA_UV_SYNC_TIMEOUT_S` 这类 uv 专属运行时
  配置；需要自定义环境时走显式 `command`。
- 统一传环境变量：`KARAKARA_LOG_LEVEL`、`KARAKARA_LOG_FILE`、`KARAKARA_WORKER_TAG`、
  节点访问令牌。日志实现补上 tag 的环境变量覆盖，优先级「显式参数 > 环境变量 >
  字面量」，`docs/current/logging.md` 的两变量契约与 `tests/test_worker_layout.py`
  的固定标签断言同步更新。

### 6.2 本地节点启动

- 本地节点由 engine 或 CLI 的启动器拉起，进程绑定 `127.0.0.1:0`，把实际端口通过
  一行启动握手写到 stdout：

  ```jsonc
  {"protocol": 1, "capability": "separator", "backend": "demucs",
   "port": 54321, "pid": 1234}
  ```

- stdout 只用于这一行启动握手，之后所有命令、状态、进度与产物都走 HTTP；日志走
  stderr。节点同样校验令牌，避免同机其他进程直接调用。
- Windows：`CREATE_NO_WINDOW`；用 Job Object（`CreateJobObject` +
  `AssignProcessToJobObject`，`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`）包住整个进程树，
  由 ctypes 实现；失败时回退 `taskkill /T /F`。`CREATE_NO_WINDOW` 本身不创建进程组。
- POSIX：`start_new_session=True`，终止时 `os.killpg` 杀进程组。
- Windows 上 `Popen.terminate()` 与 `kill()` 都是 `TerminateProcess`，只杀直接子进程
  且没有分级差异；分级只存在于「HTTP graceful shutdown」与「强停」之间。

### 6.3 握手与模型预检

- 启动器（engine 或 CLI）读到启动握手后，由客户端调用 `POST /v1/info`（带模型与
  设备参数），校验协议版本、能力、后端与模型可用性。版本、能力或后端不匹配即
  `StartError(code="protocol_mismatch")`，实例不进入 `READY`。
- `info` 做**不加载模型**的可用性检查：模型文件存在性、设备是否可用、依赖是否齐。
  返回体含 `model_available` 与 `missing` 说明，实现负责把它映射成 `info` 的字段。
  `warm()` 在握手后缓存结果，这样 `model_missing` 能在 `StartError` 阶段报出来，
  而不是等到 `separate` 才发现。
- 不做兼容层；协议版本不匹配就是错的。

### 6.4 远程节点接入

- 管理员在另一台机器上手动启动节点，节点命令行提供 `--host`、`--port`、`--token`、
  `--engine-url` 参数，监听可达的 host/port；节点向 engine 注册，或由 engine 配置里
  直接列出节点 URL。
- engine 的节点面由环境变量 `KARAKARA_NODE_HOST` / `KARAKARA_NODE_PORT` 显式开启，
  未配置时关闭；`KARAKARA_NODE_TOKEN` 是 engine 与所有远程节点共享的预共享令牌，
  节点用 `--token` 或同名环境变量配置。token 不进入 spec、API 响应或日志。
- 注册接口为 `POST /v1/nodes/register`，请求体 `{capability, backend, protocol, url}`，
  请求头带 `Authorization: Bearer <token>`；成功返回 `instance_id`，同一节点重复
  注册幂等。engine 校验 token、URL 白名单并探测 `/v1/info` 与 `/v1/health` 后，
  把节点作为 `managed=False` 实例放进池。之后 engine 调用该节点所有接口时复用
  `KARAKARA_NODE_TOKEN` 作为 Bearer token；本地受管节点的 token 由启动器随机生成
  并经环境变量传给子进程。当前不支持按节点独立 token。
- 外部节点进入池只有两条路径：节点面注册，或 engine 配置里直接列出已启动节点的
  URL；app 的 `/v1/instances` 不承担接入外部 URL 的职责。
- 只覆盖 engine 能直连的地址；不做节点发现、NAT 穿透、反向隧道、心跳选举和故障
  迁移。不可达的节点在探活失败后移出池。
- engine 仍能控制本地节点进程；远程节点不提供受管起点，`DELETE /v1/instances/{id}`
  对非受管实例返回 `409 not_managed`，远程服务由它自己的管理员关闭。

### 6.5 关闭分级

1. 在剩余 `grace_s` 预算内发 `POST /v1/shutdown`，等待响应。
2. 在剩余 `grace_s` 预算内等进程退出。
3. Windows 对 Job 调 `TerminateJobObject`；POSIX `killpg(SIGTERM)`，再等 2 秒。
4. 仍未退出才 `TerminateProcess` / `SIGKILL`，再等 1 秒；仍在则抛
   `StopFailed(code="stop_failed")` 并记录 pid。

## 7. 计算节点协议

所有节点统一 HTTP，不保留 stdin/stdout 请求协议。本地节点也走 HTTP，本地只是绑定
回环地址并由启动它的宿主持有进程。所有节点接口都要求请求头
`Authorization: Bearer <token>`；本地节点的 token 由启动器生成并经环境变量传入，
远程节点由管理员配置。

公共接口：

| 方法与路径 | 用途 |
|---|---|
| `GET /v1/health` | 存活与就绪检查；不走模型加载 |
| `POST /v1/info` | 协议版本、能力、后端、模型与设备可用性检查；不加载模型 |
| `POST /v1/shutdown` | 受管本地节点的优雅退出 |

节点向 engine 注册用的节点面接口是 `POST /v1/nodes/register`（见 §6.4），它由
engine 提供，请求体与令牌要求也见 §6.4。

能力接口：

- 分离节点 `POST /v1/separate`：multipart 上传音频与参数，返回分离元数据与产物
  下载描述。节点把产物放在请求临时目录，提供按 request id 的下载端点；engine 下载
  完并释放请求后清理。协议不出现节点主机路径。
- 对齐节点 `POST /v1/align`：multipart 上传音频、文本与对齐参数，返回逐字结果
  JSON。批量由 engine 拆成多个 job，不在节点里嵌套批量。
- 每个执行请求带 engine 生成的 request id；`DELETE /v1/requests/{id}` 请求取消当前
  请求。节点必须能在执行进行时响应取消，至少做到释放请求状态并在能力允许时中止
  计算。
- 所有接口采用 JSON 错误信封，字段与 engine 的 API 错误响应一致；节点至少填
  `code`、`message`、`retryable`，engine 对外再补 `detail` 与 `remediation`：

  ```json
  {"error": {"code": "model_missing", "message": "...", "retryable": false}}
  ```

错误码（线格式与 `ComputeError` 共用一套）：

| code | 含义 | 可重试 |
|---|---|---|
| `invalid_request` | 字段缺失/类型不对 | 否 |
| `protocol_mismatch` | 握手版本、能力或后端不符 | 否 |
| `model_missing` | 模型文件不存在 | 否 |
| `decode_failed` | 音频解码失败 | 否 |
| `out_of_memory` | 显存/内存不足 | 可（换设备或降并发后） |
| `request_failed` | 后端业务失败 | 视后端 |
| `internal_error` | 未预期异常 | 可 |
| `not_implemented` | 后端不支持该命令 | 否 |
| `cancelled` | 请求被取消 | 否 |

客户端侧另有本地产生的错误码，不属于节点响应：`spawn_failed`、`executable_missing`、
`node_exited`、`crashed`、`timeout`、`stopped`、`busy_timeout`、`pool_closed`、
`not_managed`、`stop_failed`、`node_unreachable`、`registration_rejected`。

职责划分：

- `karakara_runtime.node` 只放协议版本、能力名、错误码、manifest 与启动握手的数据
  结构，不依赖 FastAPI 或 core。
- 各节点进程用 FastAPI/uvicorn 提供上述接口，把请求交给自己的后端；和现有对齐
  服务一样，worker 仍只依赖 runtime 与自身依赖。
- `compute.instance` 与 `adapters/*_http.py` 是客户端，负责握手、调用、取消、错误
  映射与租约；本地启动器只负责把进程拉起来并读出端口，不理解业务请求。
- `runtime.protocol` 与行分隔 JSON 请求协议删除。

## 8. 宿主怎么接

每个对齐动作都要拿**两个租约**：对齐节点与分离节点（仅在需要的 `vocals` 未提供时）。
获取顺序固定为「先对齐后分离」，释放顺序相反，避免两个 job 交叉等待；两个租约的
取消都订阅同一个 token。app 不负责租约，这套逻辑在 engine 与 CLI 共用的 core 服务
里。

### 8.1 CLI

- CLI 入口位于 `karakara_core.cli`，不是独立发行包；每次运行创建一个 `Pool`，
  `finally` 里 `close()`。CLI 内嵌 core，不要求 engine。
- 删除 tkinter 与 `interactive.py`，不做文件对话框或 `input()` 补全；参数缺失、
  输出路径冲突或没有匹配输入时非零退出。无参数时只打印帮助。
- 单文件默认输出 `<lyrics>.kara.lrc`，可用 `-o` 覆盖；交互式询问删除。
- `batch` 的输入是命令行给出的 glob 模式，例如 `karakara batch "songs/**/*.lrc"`。
  按匹配到的 LRC 与同目录同 stem 的音频配对，排除 `*.kara.lrc`；找不到或不唯一
  同名音频的项默认跳过并汇总，`--strict-pairs` 时失败。不再保留目录扫描器与
  `--batch-dir`。
- 登记表默认命令可拉起本地节点；`--separator-cmd` 或显式配置映射到 `spec.command`，
  其余分离参数映射到 spec 字段。删除「环境变量作为隐式覆盖」的现状（见 §2.6），
  改为 CLI 选项与配置显式传入。
- 对齐节点同样通过池取得：配置了本地命令时由临时池拉起，结束时关闭；显式配置已有
  URL 时连接已有节点。默认策略见 §14 第 3 条。
- 批处理里对同一 spec 反复 `acquire`，天然复用同一个实例。退出路径显式关池，模型
  与子进程随之释放。
- `doctor` 与 `version` 保留；`version` 只报告一个 core/CLI 版本，不再有 CLI 与
  core 两个版本号。

### 8.2 app

- app 不持有 `Pool`，不 import `karakara_core.compute` 或 `adapters`，不发进程内
  分离/对齐调用。所有计算、实例管理与产物读取都通过 engine 的 HTTP API。
- app 的本地工作不经过 engine：音频解码、波形、播放、工程与撤销、歌词编辑、LRC
  序列化、纯手动打轴都在 app 自己进程里完成。纯手动路径在 engine 停止或从未启动
  时仍然完整可用。
- 分离、分析、对齐、进度、取消、重试与实例预热/查看/停止都走 engine；app 只提交
  意图与读取结果，不接触 worker 的 pid、argv、可执行入口或端口。
- 现有 `Engine URL` 留空走进程内 core 的路径删除；engine 不可用时，需要计算的操作
  明确报不可用，不静默降级到另一种实现。
- app 可调 `/v1/instances` 进行本地受管实例的预热、停止与查看状态；`command` 与
  `url` 都不能由 app 通过 HTTP 传给 engine，外部节点只通过节点面注册或 engine 配置
  接入。

### 8.3 engine

- engine 是 app 的唯一计算入口，也是其生命周期内的资源管理者。lifespan 创建并
  关闭进程内唯一的 `Pool`。
- `_DefaultServiceFactory` 删除，替换为注入的 `Pool`。job runner：
  1. 按 options 构造对齐与分离 spec（分离可选）；
  2. 注册 job 取消订阅，再 `with pool.acquire(...) as lease:`（订阅在 acquire 之前
     建立，等待期也能取消）；
  3. 把 `lease.capability` 交给 `KaraokeService`；
  4. 退出时释放租约并退订。
- 池默认 `max_instances_per_spec=1`，与 `KARAKARA_CONCURRENCY` 解耦：并发 2 意味着
  两个 job 排队等同一个节点实例，而不是两份模型。
- 节点管理：负责本地节点的启动器调用与远程节点的注册表；app 的实例接口只接受能力、
  后端、模型、设备与目录，不接受 URL 或命令；远程节点只通过节点面注册或 engine
  配置接入。
- lifespan 关闭池（幂等）；`/v1/health` 带池摘要（实例数、忙碌数、等待者数）。

## 9. engine 接口

### 9.1 实例接口

| 方法 | 路径 | 语义 |
|---|---|---|
| GET | `/v1/instances` | 全部实例状态；支持 `?capability=separator\|aligner` 过滤 |
| POST | `/v1/instances` | 请求体 `{capability, backend, model, device, model_dir}`；预热本地受管实例，幂等 |
| GET | `/v1/instances/{id}` | 单实例状态与最近错误 |
| DELETE | `/v1/instances/{id}?mode=graceful\|force` | 停止受管实例；非受管实例返回 `409 not_managed` |
| POST | `/v1/shutdown` | 触发 engine 优雅退出 |

- `POST` 默认 `202` 加状态；同 spec 已有实例时直接返回同一 id。同步校验失败按错误码
  映射为 4xx/5xx。可选 `?wait=ready&timeout_s=<n>`：在 HTTP 线程池里等就绪，不阻塞
  事件循环；成功返回 200 加状态，超时返回 202 加当前状态，启动失败（`model_missing`
  等）返回对应错误码的 4xx/5xx 错误响应，不返回 200 加 `failed`。
- app 的请求不接受 `url`。engine 按自身配置决定用本地启动命令拉起受管实例，还是复用
  已经通过节点面注册/配置接入的外部节点；外部节点 URL 必须通过白名单。
- 实例 id 是**进程内**标识：engine 重启后旧 id 404，客户端需要重新 `POST` 或依赖
  spec 幂等键。engine 必须单 uvicorn worker 进程；多进程会各自持有一份池，这属于
  部署错误，启动时打印警告。
- 外部节点只有通过节点面注册或 engine 配置接入后才进列表，`managed=false`；`warm`
  或 job 可以命中已经接入的匹配实例。
- 池 `warm` 返回 `max_instances_per_spec > 1` 时命中的第一个实例；要指定哪个只能
  `GET /v1/instances` 后按 id 操作。`FAILED` 实例在 `POST` 时自动重建。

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

### 9.4 控制面与节点面安全

- app 控制面**只能绑定回环地址**（`127.0.0.1` 或 `::1`），端口由
  `KARAKARA_ENGINE_PORT` 选择；不接受非回环的 `KARAKARA_ENGINE_HOST`，显式配置
  非回环地址时启动直接失败。所有控制面路由只接受回环来源，否则返回
  `403 control_local_only`。
- 节点面是分开的监听：`KARAKARA_NODE_HOST` / `KARAKARA_NODE_PORT` 显式配置后才开启，
  默认关闭；`KARAKARA_NODE_TOKEN` 是预共享令牌，同时用于节点注册校验与 engine 调用
  远程节点。节点面提供注册等接口，不混进 app 控制面；非回环监听只属于节点面。
- 远程节点使用可信局域网或 VPN。跨不可信网络需要 TLS，本稿不实现 TLS，但要求
  节点面令牌与后续 TLS 配置不改变节点协议。
- HTTP 请求体不接受 `command` 与 `url`；节点 URL 只来自 engine 配置或节点面注册，
  并通过 `KARAKARA_NODE_ALLOWED_HOSTS` 白名单校验，拒绝非 http/https 与带凭据的
  URL。

### 9.5 与 app 启动 engine 的边界

app 拉起本地 engine 与连接已有 engine 两种方式都支持：

- app 拉起的 engine 是 app 的子进程，归属 `owned`：app 退出时负责优雅关闭。
- 用户或系统启动的 engine 是 `attached`：app 通过 URL 或发现结果连接，退出时保留。
- 同一机器上避免两个 engine 同时持有池，端口选择、单实例锁、节点可执行入口定位、
  日志归属、进程复用与 app 如何决定启动还是连接，属于启动器设计，另开文档。
- 本稿只承诺它需要的四样东西：spec 的可序列化描述、`/v1/shutdown` 的优雅退出语义、
  manifest 的特性位，以及节点目标与端口由 engine 统一管理。

## 10. 文档与闸门影响

- `docs/current/pipeline.md`：节点协议一节按 §7 重写；代码布局更新；池的职责。
- `docs/current/environments.md`：写明环境由安装/开发步骤同步，运行时只启动已同步
  venv 的 console script 或显式 command，不调用 uv；移除 `UV_PROJECT_ENVIRONMENT` 与
  `KARAKARA_UV_SYNC_TIMEOUT_S`。
- `docs/current/logging.md`：补 `KARAKARA_WORKER_TAG` 的优先级与两变量契约的变化；
  本地节点 stdout 只留启动握手。
- `docs/current/limits.md`：取消语义按 managed 与非受管节点分开写，并更新 `engine`
  只支持 align job 的现状。
- `packages/karakara-engine/README.md`：实例接口、shutdown、健康摘要、新的环境变量
  （`KARAKARA_WORKER_IDLE_TTL_S`、`KARAKARA_SHUTDOWN_GRACE_S`、
  `KARAKARA_NODE_HOST/PORT/TOKEN`）、远程节点注册与令牌。
- `app/README.md`：删除计算走进程内 core 的描述；写明所有计算经 engine HTTP，纯手动
  路径不需要 engine；退出时关闭自己拉起的 engine。
- `packages/karakara-core/tests/test_architecture.py`：新增规则：领域不 import
  compute/adapters；compute 不 import 宿主；app 不 import compute/adapters 且不创建
  池；worker 不 import core。
- `tests/test_worker_layout.py`：worker 只依赖 runtime 的约束不变，日志标签断言随
  `KARAKARA_WORKER_TAG` 调整。
- `docs/current/limits.md` 里「`KARAKARA_SEPARATOR_CMD` 承诺」被删除后在 CLI 帮助
  与文档里同步改掉。

## 11. 迁移阶段

每一步保持 `just check` 绿；每一步结束都能独立回滚。

### 阶段 0 的回归测试清单

必须保持不变的现有契约：

- core 产物逐字节与报告：`packages/karakara-core/tests/test_core.py`、`test_service.py`、
  `test_offset*.py`、`test_trim.py`、`test_zero_length.py`、`test_loss_report.py`、
  `test_io.py`、`test_metadata.py`、`test_lang.py`。
- 对齐客户端响应形状：`packages/karakara-core/tests/test_http_aligner.py`。
- 分离客户端协议与生命周期：`packages/karakara-core/tests/test_separator_subprocess.py`
  （显式命令来源的断言除外）。
- worker 布局与依赖方向：`tests/test_worker_layout.py`（worker 不依赖 core、标签唯一、
  独立 project 属于 worker 的断言）；engine 进入 workspace 后只改 engine 成员断言。
- engine job API 形状与生命周期：`packages/karakara-engine/tests/test_align_api.py`、
  `test_manager.py`、`test_meta.py`。
- app 纯手动路径：`app/tests/` 中不涉及计算资源的工程、时间轴、播放、LRC 序列化测试。
- 新增真实 HTTP 链路：`tests/test_fake_http_node.py`（假节点握手、延迟、崩溃、令牌与
  孙进程配置、`HttpAligner` 真实 multipart 往返）。

有意改变、应随对应阶段更新：

- CLI 收缩与去交互：`packages/karakara-cli/tests/test_cli.py`、`test_batch.py` 中
  `--batch-dir`、目录发现、交互式补全与批处理复用断言；完成后包移入
  `karakara_core.cli`。
- engine 并发每 job 独占：`packages/karakara-engine/tests/test_runner.py` 的
  `test_concurrent_factory_gives_each_job_its_own_separator` 改为池排队断言。
- app 进程内计算路径：`app/tests/test_align.py`、`app/tests/test_separate.py`、
  `app/tests/test_draft_gap_worker.py`、`app/tests/test_engine_client.py` 中进程内
  计算与 Pool 假设改为仅 engine HTTP；纯手动路径测试不变。
- 架构与布局：`packages/karakara-core/tests/test_architecture.py` 的包级规则改为
  模块级规则；`tests/test_worker_layout.py` 的 workspace 成员断言随 engine 进入
  workspace 更新。

0. **特征测试与注入缝**：加只依赖标准库的假 HTTP 计算节点（可配置慢启动、延迟、
   崩溃、派生孙进程），先在 spec 构造与本地启动器处加可注入的缝，让 CLI、engine
   都能走假节点；把「不被测试覆盖的真实 HTTP 链路」补上。明确列出「必须保持不变」
   与「有意改变」的两份测试清单；CLI 收缩、现有 `test_runner.py` 的并发每 job 独占
   与 `test_cli.py` 的批处理复用列入后者。同时把 `KARAKARA_SEPARATOR_CMD` 的坏行为
   重置成显式配置传参。
1. **统一 HTTP 节点协议**：抽象 `karakara_runtime.node` 的公共契约；两个分离 worker
   改为 HTTP 节点，core 的分离客户端改为 HTTP；对齐节点按同一错误信封与 info 接口
   对齐；本地启动器解析端口并做启动握手；删除 `runtime.protocol` 与行分隔 JSON。
   行为不变。
2. **能力层、目录拆分与 CLI 收回 core**：先把 `AlignedWord`/`LangCode`/postprocess
   迁到 `capability.py` 与 `postprocess.py`，再只把 HTTP 客户端搬到 `adapters/`，
   删除两个 ABC；宿主的类型引用切换。同时把 CLI 从独立 `karakara-cli` 包移到
   `karakara_core.cli`，console script 改由 core 提供，删除 tkinter 交互与目录扫描版
   batch，改为 input glob；架构测试改成模块级边界。计算资源与目录部分行为不变，
   CLI 的收缩是有意的行为改变。本节是 CLI 位置变更的单一执行顺序。
3. **池落地，按宿主拆三步**：
   - 3a CLI 接入池并内嵌 core，本地拉起节点，删除 core 的 `close` 取消路径与
     `atexit` 滥用。
   - 3b engine 接入池，删除 `_DefaultServiceFactory` 与并发分支，取消订阅接到
     manager 锁外；engine 补齐 separate/align job 与取消/进度。
   - 3c app 切到纯 HTTP 客户端：删除进程内 core 计算路径与 `Pool`，计算、进度与
     取消全部走 engine；纯手动路径不依赖 engine。实例操作在阶段 5 的实例接口落地后
     接入。
4. **启动修正**：直接启动已同步 venv 的 console script 或显式 command，删除运行时
   uv sync / 解释器解析与 `UV_PROJECT_ENVIRONMENT`、`KARAKARA_UV_SYNC_TIMEOUT_S`；
   Windows Job Object / POSIX 进程组、优雅关闭分级、`KARAKARA_WORKER_TAG` 日志。
   这一步前先补平台集成测试（真实 venv console script、可执行入口缺失、孙进程清理）。
5. **远程节点与实例接口**：节点面注册、令牌校验、URL 白名单、非受管实例进池；
   `/v1/instances`、`/v1/shutdown`、uvicorn Server 句柄、健康摘要、manifest 特性位；
   app 的实例操作、能力判断与启动探测接入。
6. **引擎启动方式**：支持 app 拉起的 owned engine 与外部 attached engine，归属与
   退出行为按 §9.5；启动器细节另开设计。
7. **可选阶段**：本地对齐节点由 engine/CLI 默认拉起的策略，以及其它本地节点的
   纳管。
8. **收尾**：文档、架构测试、机械重命名
   （`karakara_core/core.py` → `pipeline.py`、`service.py` 拆分）单独提交，不与
   行为改动混在一起。同时清理代码与测试注释里残留的「实测」式叙述：能指向
   `docs/records/` 的改成链接，不能复现或只有历史背景的删掉，避免注释变成过期报告。

## 12. 验收

- 行为等价：同一份 vocals 与歌词，CLI 产物逐字节一致；engine 的 job API 路径与响应
  形状不变（新增实例接口除外）；app 分离产出的文件集合一致。
- 边界：app 不存在进程内分离/对齐路径，不 import compute/adapters，不创建池；所有
  计算经 engine HTTP 完成。纯手动路径在 engine 未启动时仍可用。
- 节点：本地与远程节点使用同一 HTTP 客户端与错误码；输入音频以 HTTP 上传，产物
  以 HTTP 回传，协议中不出现远端主机路径；远程不可达节点探活失败后被移出池。
- 资源：本地受管节点退出后无残留子进程（Windows 与 POSIX 都测，含假节点派生孙
  进程）；重复 `warm` 不重复起进程；`idle_ttl_s` 到点回收；`close()` 期间新请求
  得到 `PoolClosed` 而不是挂死；close 幂等。
- 错误：`model_missing` 能在 `warm` 阶段报出；`crashed`/`timeout`/`stopped`/
  `busy_timeout`/`stop_failed` 各有确定性来源；engine 的错误映射覆盖 §7 的每个码，
  并带 `retryable` 与 remediation。
- 取消：等待租约中取消 → `AcquireCancelled` 立刻返回；本地受管分离节点取消（假节点
  延迟 30 秒）→ 2 秒内 job 变 `cancelled` 且节点进程消失，不依赖 `grace_s`；远程
  取消遵守节点协作语义，不承诺远端进程被杀；对齐请求中取消 → 请求线程退出，服务端
  不受影响；取消优先级正确（`Cancelled` 不被 `Stopped` 盖住）。
- 控制面与节点面：控制面监听非回环地址时启动失败；非回环来源访问控制路由返回
  403；远程注册必须带令牌；app 的 `/v1/instances` 请求体带 `command` 或 `url` 被
  拒绝；远程节点 URL 不在 `KARAKARA_NODE_ALLOWED_HOSTS` 白名单被拒绝；默认不开放
  非回环节点面。
- shutdown：有 running job 时 `/v1/shutdown` 在 grace 内返回 202，lifespan 完成
  取消、关池、进程退出；重复调用幂等；app 只关闭 owned engine。
- 闸门：`just check` 全绿；架构测试新增规则先用已知坏样本自检。

## 13. 非目标与风险

非目标：跨机器资源调度、节点自动发现、NAT 穿透、远程 worker 的反向隧道、共享文件
系统、分布式池、用户级鉴权体系（节点面预共享令牌除外）、多用户、跨机器 job 迁移、
GUI 资源面板（最多状态栏一行）、保留旧接口、分离取消的 UI 按钮。形态接近主从式
计算服务，但不是分布式调度器。

风险：

- **Windows 进程树**：Job Object 的 ctypes 实现需要平台测试；`taskkill` 回退在
  受限环境可能不可用。真实节点是否派生孙进程仍未核实，假节点的孙进程用例先覆盖住。
- **可执行入口定位**：venv 的 `Scripts`/`bin` 布局与 console script 名称由安装步骤
  决定，路径错误要在启动前报 `executable_missing` 并给出修复提示；打包后的入口路径
  以后由打包配置提供，启动器不做环境探测或自动安装。
- **HTTP 本地开销**：本地节点也从 stdio 改成 HTTP，增加回环上传下载与大文件内存
  占用。分离与对齐耗时以分钟计，网络开销不是主项，但要限制请求体大小与临时文件
  生命周期。
- **远程取消**：外部节点无法被 engine 强杀，取消只能是协作式的。节点若不支持中止
  计算，engine 必须明确报语义而不是误以为 GPU 已空闲。
- **节点面安全**：默认关闭，远程注册需要显式开启非回环监听、令牌与可信网络；不要
  把 app 控制面的无鉴权假设延伸到节点面。
- **线程宿主**：CLI 单线程、engine 的线程池；池用 `threading.Condition`，回调必须
  非阻塞，测试覆盖等待中被取消与被 close 打断。app 不持有池，只在 QThread 里向
  engine 发 HTTP 请求。
- **迁移期行为回归**：靠阶段 0 的假节点与端到端测试；每个阶段先跑 `just check`。
- **GPU 显存**：默认一 spec 一实例是安全值；调大要显式提示倍数。
- **启动归属**：app 拉起与外部启动并存时，必须有单实例锁或端口发现，避免同机两份池。

## 14. 未决问题

1. app 拉起 engine 的启动器：端口选择、单实例锁、节点可执行入口定位、日志归属与复用
   策略，另开设计；本文只定义 owned/attached 的归属语义与所需接口。
2. `KaraokeService` 是否改成接收 `SeparatorProvider` 而不是能力实例：当前方案是
   调用方持有租约再传实例，改动最小；若以后要对齐阶段也做更细的资源调度，再升级。
3. CLI 的对齐节点默认策略：是默认拉起本地对齐节点命令并随批处理退出关闭，还是
   要求用户提供已有对齐节点 URL，实现时按默认安装体积与启动延迟决定。
4. 节点间协议的 OpenAPI schema 与错误码映射的最终形状在阶段 1 固化；本文只约束
   语义与不得传递远端主机路径的边界。
