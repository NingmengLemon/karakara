# Engine 启动器设计

- 状态：已实现（v2，阶段 1 到 5 已落地）
- 日期：2026-12-15
- 关联：[计算资源的抽象与生命周期](2026-12-14-compute-resource-abstraction.md)、
  [Engine / App 拆分设计](2026-12-08-engine-app-refactor.md)、
  [主流程与架构](../current/pipeline.md)、[环境](../current/environments.md)、
  [日志](../current/logging.md)、[VOICEVOX ENGINE 对照](../records/2026-12-14-voicevox-engine-reference.md)
- 一句话：把 app 拉起与复用本机 engine 的细节收敛成一套单实例、可发现、防孤儿、
  不阻塞 UI 线程的启动器契约。

## 1. 范围与目标

本文细化 [计算资源抽象设计](2026-12-14-compute-resource-abstraction.md) §9.5 与
§14 第 1 条留下的 engine 启动器问题：

- 单实例与端口发现：同一台机器、同一用户下避免同时运行两份 engine 与两份计算池。
- 端口选择与启动握手：默认端口被占用或落在 Windows Hyper-V/WinNAT 动态保留区间时自动切换，启动就绪通过握手感知，且动态端口全链路透传到 app 所有计算入口。
- 归属语义（owned / attached）：明确 app 自拉起与连接外部已有 engine 的边界、多窗口复用规则与退出收尾。
- 可执行入口定位：统一开发态 venv 与未来打包态的 engine 入口查找顺序，运行时不触发包管理器。
- 日志归属与排障：owned engine 日志固定单一路径落盘、无双写、可轮转，启动失败时把关键 stderr 摘要直接呈给用户。
- 进程树与孤儿防护：app 正常退出或异常崩溃时，owned engine 及其嵌套计算节点进程树都能被可靠回收。
- UI 响应性：启动器与探测运行在后台线程并支持取消，纯手动打轴路径保持零 engine 依赖。

角色边界保持不变：engine 仍是进程内计算池的唯一管理者；app 不持有池，不直接碰计算节点；CLI 内嵌 core，不经过本启动器。

## 2. 现有骨架的缺口

当前 `app/src/karakara_app/engine/launcher.py` 已经具备基础的 `owned` / `attached` 区分、`GET /v1/health` 轮询探测与 `POST /v1/shutdown` 关闭，但在以下方面尚不足以应对真实桌面使用：

1. 无单实例锁与发现机制：仅按配置的单个 URL 探测。两个 app 实例同时点击计算时，可能同时拉起两份 engine；外部 engine 监听在非默认端口时，app 也无法发现。
2. 端口写死 8790 且调用链硬编码：Windows 每次重启后 Hyper-V/WinNAT 的 TCP 保留端口区间会漂移，若恰好覆盖 8790（或该端口被占用），启动直接失败；同时 `AlignSettings.resolved_engine_url()` / `SeparateSettings.resolved_engine_url()` 在地址留空时直接返回 `http://127.0.0.1:8790`，`MainWindow`、`TapWorkspace`、`DraftGapWorker` 与 `EngineDialog` 均未消费 `EngineSession.base_url`。
3. 身份校验过弱：`health()` 只检查返回 JSON 的 `status == "ok"`，同端口跑着其他提供 `/v1/health` 的本地服务时会被误认为 karakara-engine。
4. 启动在 Qt 主线程同步等待：`MainWindow._ensure_engine()` 直接同步调用 `ensure_running()`，冷启动期间会冻结界面最长 30 秒。
5. Windows 缺少 Job Object 绑定：强停依赖 `taskkill /PID /T /F`。当 app 本身崩溃或被强杀时，owned engine 及其持有的 GPU 计算节点会变成孤儿进程，长期占用显存。
6. 日志与启动错误不透明：默认不配置 `log_file` 时子进程 stderr 容易丢失；启动失败只报 `returncode`，缺少最后几行诊断信息。

## 3. 运行时目录、单实例锁与发现文件

### 3.1 目录布局

按当前登录用户隔离，不写入仓库目录：

- Windows：`%LOCALAPPDATA%\karakara\`
  - 运行时状态：`%LOCALAPPDATA%\karakara\runtime\`
  - 诊断日志：`%LOCALAPPDATA%\karakara\logs\`
- POSIX：`$XDG_RUNTIME_DIR/karakara/`（不可用时退回 `$HOME/.cache/karakara/runtime/`）与 `$HOME/.local/state/karakara/logs/`。
- 测试与隔离运行支持通过环境变量 `KARAKARA_RUNTIME_DIR` / `KARAKARA_LOG_DIR` 覆盖，保证集成测试互不干扰且不污染真实用户目录。

### 3.2 两个锁，职责分开

| 锁文件 | 持有者 | 作用 |
|---|---|---|
| `runtime/launcher.lock` | 启动器临界区（短持有，几秒内释放） | 串行化多个 app 实例的「发现 -> 探活 -> 拉起 -> 写发现文件」流程，防止并发双起 |
| `runtime/engine.lock` | 正在运行的本机 engine 进程（进程全生命周期持有） | 保证同用户下最多只有一个主 engine 持池；进程退出或崩溃后由操作系统自动释放 |

锁实现敲定单一方案：

- Windows：基于 Win32 `CreateFileW` + `LockFileEx`（锁定 `0..1` 字节，`LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY`），显式 `bInheritHandle=False` 防止子进程/计算节点继承锁句柄导致父进程退出后锁不释放，共享模式为 `FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE`。进程异常退出时内核自动释放锁。
- POSIX：打开文件带 `O_CLOEXEC`，使用 `fcntl.flock(LOCK_EX | LOCK_NB)`，进程退出时内核自动释放。
- `launcher.lock` 的获取采用带取消检查的短轮询（间隔 50ms），超时上限为 `startup_timeout_s + 5.0`；超时抛出 `EngineLockTimeout`（`EngineError` 子类），取消则立即抛出 `EngineLaunchCancelled`。

手动启动的 `karakara-engine` 默认也获取 `engine.lock`；若已有另一个本机 engine 存活，则以非零退出并打印已有实例的 URL 与 PID（从 `engine.json` 读取，若缺失则提示锁文件路径）。需要调试多实例时，显式传入独立的 `KARAKARA_RUNTIME_DIR` 或 `--no-single-instance`（仅供开发测试）。

### 3.3 发现文件（`runtime/engine.json`）

engine 绑定端口就绪后，以「写同目录临时文件 + `os.replace`」原子写出 `engine.json`，退出 lifespan 收尾时删除（仅当文件内容中的 `pid == os.getpid()` 时才删，避免误删新实例的文件）。在 Windows 上，`os.replace` 与 `unlink` 遇到另一进程瞬时读占用或杀毒软件扫描导致的 `PermissionError`（`WinError 5/32`）时，做 8 次、间隔 25ms 的短退避重试。

```json
{
  "schema_version": 1,
  "name": "karakara-engine",
  "version": "0.1.0",
  "pid": 12345,
  "host": "127.0.0.1",
  "port": 8790,
  "url": "http://127.0.0.1:8790",
  "owner": "app",
  "started_at": "2026-12-15T09:05:00Z",
  "log_file": "C:/Users/.../karakara/logs/engine-20261215-170500-12345.log"
}
```

字段约束：

- 只记录控制面回环地址，绝不写入 `KARAKARA_NODE_TOKEN` 或任何凭据。
- `started_at` 统一使用 UTC ISO-8601 `...Z` 格式，与 `karakara_engine/schemas.py` 一致。
- `log_file` 允许为 `null`（外部手动启动且未配置文件日志时）。
- 绑定 `::1` 时，`url` 格式化为 `http://[::1]:<port>`。
- `owner` 区分 `"app"` 与 `"external"`，仅用于诊断展示；app 是否关闭某个 engine 仍以自身持有的 `EngineSession.owned` 与进程句柄为准。

### 3.4 身份校验（防误连其他服务）

启动器对候选 `base_url` 的健康校验由两步组成（不修改 `/v1/health` 现有三字段契约）：

1. `GET /v1/health` 返回 200 且 `status == "ok"`；
2. `GET /v1/engine_manifest` 返回 200 且 `name == "karakara-engine"`。

只有两步都通过才视为合法的 karakara-engine 实例；若端口上跑着其他软件，视为端口冲突而不是可用 engine。对于启动器自己拉起的 owned 进程，启动握手 JSON 额外校验 `name == "karakara-engine"`、正整数 `pid` 与非空 `url`（Windows 上 uv venv 的可执行入口为 launcher shim，真实 engine 运行在其子进程中，故不强制 `handshake.pid == process.pid`）。

## 4. 端口选择与启动握手

### 4.1 端口策略与配置变更

同步修改 `packages/karakara-engine/src/karakara_engine/config.py` 允许 `KARAKARA_ENGINE_PORT=0` 并新增布尔环境变量 `KARAKARA_ENGINE_PORT_FALLBACK`（默认 `0`）；同时把实际绑定的 `actual_port` 写入 `app.state.actual_port`，由 `app/routers/meta.py` 在 `/v1/engine_manifest` 中返回真实 `port`。

engine 启动时按以下顺序选择控制面端口（始终绑定回环地址 `127.0.0.1` 或 `::1`）：

1. 显式固定端口（`KARAKARA_ENGINE_PORT > 0` 且 `KARAKARA_ENGINE_PORT_FALLBACK=0`）：严格绑定该端口；若被占用或落在系统保留区间，直接以非零退出并打印明确原因（含 Windows `WinError 10013` 的保留端口提示），不静默漂移。
2. 自动回退模式（`KARAKARA_ENGINE_PORT=0` 或 `KARAKARA_ENGINE_PORT_FALLBACK=1`，由启动器在自动本机模式下开启）：
   - 先尝试首选端口 `8790`（或显式给定的首选端口）；
   - 若绑定报 `EADDRINUSE` / `EACCES` / `WinError 10013`，自动回退绑定 `<bind_host>:0`，由内核分配一个不在保留区间内的空闲回环端口。

### 4.2 启动握手与 uvicorn 集成

engine 入口（`karakara_engine/__main__.py`）改为预绑定 socket 并通过 `server.run(sockets=[sock])` 启动 uvicorn，保留完整 FastAPI `lifespan`（含 `cleanup_orphans()` 与节点面启动）：

- 当启动器设置环境变量 `KARAKARA_ENGINE_HANDSHAKE=1` 时：
  1. `uvicorn.Config` 使用 `log_config=None` 与 `access_log=False`，避免默认 access log 写向 `stdout`；
  2. socket `bind/listen` 完成后，向 `stdout` 写一行握手 JSON 并 `flush`：

     ```json
     {"schema_version": 1, "name": "karakara-engine", "pid": 12345, "host": "127.0.0.1", "port": 54321, "url": "http://127.0.0.1:54321"}
     ```

  3. 立即通过 `os.dup2(sys.stderr.fileno(), sys.stdout.fileno())` 重定向底层 fd 1（同步令 `sys.stdout = sys.stderr`），防止启动器读完握手关闭管道后任何底层写入触发 `BrokenPipeError`。
- 启动器以 `stdout=PIPE` 读取这一行握手（带 `startup_timeout_s` 上限，默认 30 秒，且可被取消），校验握手字段合法后立即关闭 `process.stdout`；由于 `lifespan` 与 HTTP 监听在 `server.run()` 内完成，启动器拿到 `url` 后在剩余超时预算内以 50ms 间隔轮询 `/v1/health` + `/v1/engine_manifest` 直到就绪（或进程提前退出）。
- 手动从终端运行 `karakara-engine` 时不设 `KARAKARA_ENGINE_HANDSHAKE`，保持正常终端输出不变。

## 5. 连接模式、归属与多窗口策略

### 5.1 两种连接模式与 URL 透传

明确区分「用户配置地址（空串代表自动本机模式）」与「运行时实际连接地址（`EngineSession.base_url`）」：

| 模式 | 用户配置 | 行为 |
|---|---|---|
| 自动本机（默认） | 配置中的 `engine_url` 为空串 `""` | 读 `runtime/engine.json` 探活复用；无可用实例时在 `launcher.lock` 保护下拉起 owned engine（`KARAKARA_ENGINE_PORT_FALLBACK=1`，优先 8790，冲突回退动态端口） |
| 指定地址 | 用户显式填写 `http://127.0.0.1:<port>` | 先探测该地址；若已健康且身份匹配则 `attached` 复用；若不健康且为回环地址，则先检查本机是否已有其他端口 engine 持有 `engine.lock`：若有则直接报冲突错误（提示已有实例 URL 与 PID，遵守单实例防双池原则），若无则按该精确端口拉起 owned engine（不回退其他端口）；若非回环地址则直接报错不拉起 |

全链路 URL 透传要求：

- `AlignSettings` / `SeparateSettings` 保留原始 `engine_url: str = ""`（空串代表自动本机模式），不再在调用启动器前把空串悄悄填成 `http://127.0.0.1:8790`；
- `MainWindow`、`TapWorkspace`、`AlignWorker`、`SeparateWorker`、`DraftGapWorker` 与 `EngineDialog` 全部接收启动器返回的实际 `session.base_url`，保证动态端口下所有计算与实例管理都能命中正确端口。

### 5.2 归属与多窗口

- 单窗口自拉起：app 拿到 `launcher.lock` -> 发现无存活 engine -> 拉起子进程（`owned=True`）-> 等待就绪 -> 释放 `launcher.lock`。app 正常退出时先调 `POST /v1/shutdown` 并等待退出。
- 外部先启动：用户先手动跑了 `karakara-engine` -> 它已持有 `engine.lock` 并写出 `engine.json` -> app 发现并校验通过 -> 以 `owned=False` 连接，退出时不关闭它。
- 双 app 窗口：窗口 A 先拉起 owned engine；窗口 B 随后在 `launcher.lock` 内读到 `engine.json` 并探活成功 -> 窗口 B 以 `owned=False` 复用同一份 engine（避免双倍显存）。如果窗口 A 先关、窗口 B 仍在用，窗口 A 退出时会关闭自己 owned 的 engine，窗口 B 下一次发计算请求时在需要时由启动器重新拉起新的 owned engine（纯手动编辑不受影响）。本阶段不做跨 app 引用计数守护进程。
- 手动关闭引擎同步：用户在 `EngineDialog` 中点击「关闭引擎」成功后，通过信号通知 `EngineController` 清理已缓存的 `session` 并刷新状态栏指示，避免界面残留「已连接」状态。
- 会话失效自愈：若已有 `EngineSession` 的进程已退出或探活失败，启动器先清理旧会话（若 `owned`），再走完整的发现/拉起流程。

## 6. 进程生命周期与孤儿防护

### 6.1 平台进程树绑定

- Windows：启动器为 owned engine 创建匿名 Job Object（`CreateJobObjectW` + `SetInformationJobObject` 设置 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`，**不设置**禁止嵌套标志），在 `Popen` 创建子进程（带 `CREATE_NO_WINDOW`）后立即调用 `AssignProcessToJobObject`。
  - Windows 8/10+ 默认支持嵌套 Job Object，形成「app Job -> engine -> node Job -> 计算节点孙进程」两层结构；当 app 正常退出、崩溃或被强杀导致外层 Job 句柄关闭时，内核自动穿透内层 Job 终止整棵进程树。
  - 若受限环境无法分配 Job Object，记 warning 并回退到 `taskkill /PID <pid> /T /F`。
  - 该纯标准库 ctypes 封装从 `karakara_core.compute.local_launch` 下沉到 `karakara_runtime.process` 供 core 与 app 共用（app 允许依赖 `karakara_runtime`，不碰 `karakara_core.compute`）。
- POSIX：`start_new_session=True`，强停时 `os.killpg(pid, SIGTERM)` 等待 2 秒后 `SIGKILL`。

### 6.2 关闭分级

关闭 `owned` engine 的固定顺序：

1. 优先取连接时从 `GET /v1/engine_manifest` 读到的 `defaults.shutdown_grace_s`（缺失时取默认值 15 秒），计算等待上限 `grace_s + 5.0`；
2. 发送 `POST /v1/shutdown`（超时 5 秒），触发 engine lifespan 拒绝新 job、取消 queued job、在 `shutdown_grace_s` 内等 running job、调用 `pool.close()` 关闭全部受管计算节点并删除 `engine.json`；
3. 在等待上限内等待子进程退出；
4. 超时仍未退出时，Windows 终止/关闭 Job Object（或回退 `taskkill /T /F`），POSIX 对进程组发 `SIGTERM` -> `SIGKILL`；
5. 释放 Job 句柄与进程对象。关闭操作幂等。

`attached` 会话调用 `close()` 时不做任何网络或进程操作。

## 7. 可执行入口定位

启动器按确定顺序定位 engine 可执行命令，**绝不调用 `uv run` / `uv sync`**：

1. 显式覆盖：构造函数传入的 `command` 参数，或环境变量 `KARAKARA_ENGINE_CMD`（按平台 `shlex.split` 解析）；
2. 随包二进制（打包态预留）：当 `getattr(sys, "frozen", False)` 为真时，检查与当前 frozen app 同目录或固定相对子目录下的 `karakara-engine[.exe]`；
3. 当前 venv console script：先检查 `Path(sys.executable).with_name("karakara-engine[.exe]")`（**不调用 `.resolve()`**，避免 venv symlink 跳出 `.venv`），再回退 `Path(sys.prefix) / ("Scripts" if os.name == "nt" else "bin") / executable`；
4. 系统 PATH：`shutil.which("karakara-engine")`；
5. 当前解释器模块回退（仅非 frozen 开发态）：`[sys.executable, "-m", "karakara_engine"]`。

若最终命令的可执行文件不存在，启动前直接抛出 `EngineExecutableMissing`（`EngineError` 子类），附带期望路径与修复提示（开发态提示 `uv sync`，打包态提示重装安装包）。

## 8. 日志归属与排障体验

- owned engine（单一写路径，杜绝双写）：
  - 启动器在 `logs/` 下生成独立日志文件：`engine-<YYYYMMDD-HHMMSS>-<seq>.log`；
  - 启动前做轻量轮转：只保留最近 10 份 `engine-*.log`，超出按修改时间删除最旧的（遇 Windows 文件占用则跳过该文件，不影响启动）；
  - 启动器**只把子进程 `stderr` 重定向到该日志文件（`mode="ab"`），不设置 `KARAKARA_LOG_FILE`**（除非调用方在外部环境已显式配置）。因为 `karakara_runtime.logging` 始终挂有 `StreamHandler(sys.stderr)` 且派生计算节点默认继承 engine 的 `stderr`，单一 `stderr` 重定向既能完整收录 engine 结构化日志、uvicorn 输出、启动期未捕获 traceback 与所有受管本地计算节点日志，又避免同一条日志被 `StreamHandler` 和 `FileHandler` 写两遍及 Windows 多句柄写竞争；
  - 为了在 `engine.json` 里记录日志路径供诊断展示，启动器通过只读元信息环境变量 `KARAKARA_ENGINE_LOG_PATH` 传给 engine（不触发 `FileHandler`）；
  - 若启动失败（进程非零退出或握手超时），启动器读取该日志文件尾部最多 20 行（上限 4 KiB）拼入错误详情，并在对话框中展示日志路径。
- attached engine：
  - 日志归外部启动方，app 不读取也不轮转；若 `engine.json` 中记录了非空 `log_file`，可在「引擎状态」对话框中只读展示路径。

## 9. app 集成与 UI 交互

- 懒启动，不阻断打开 app：主窗口启动时不拉起 engine，保证纯手动打开工程、播放、波形与打轴零延迟且完全离线可用。
- 后台线程启动与取消/重入契约：
  - `EngineLauncher.ensure_running(url, *, existing=None, cancel=None)` 接受可选取消令牌，在等待 `launcher.lock`、读取握手与轮询就绪期间响应取消；一旦取消，立即终止已 `Popen` 但未完成握手的半成品子进程并释放 `launcher.lock`；
  - `EngineController.ensure_running_async()`（由 `MainWindow` 与 `TapWorkspace` 共用）通过后台 `QThread` 异步执行（参照 `EngineDialog` 的非 `parent=self` + `_ACTIVE_LAUNCH_THREADS` 模式，防止关闭窗口时触发 Qt 崩溃），启动期间合并/禁用重复计算触发入口，状态栏显示「正在启动本地引擎...」并允许取消；启动成功后自动继续原定的对齐、分离或打开引擎对话框动作，并把 `session.base_url` 透传给对应 worker/dialog。
- 状态栏轻量指示：在主窗口状态栏右侧增加一项轻量状态指示（未启动 / 已连接(owned) / 已连接(attached) / 启动中 / 不可用），点击打开引擎管理对话框；对话框内手动关闭引擎后同步更新该指示。
- 退出收尾：`MainWindow.closeEvent()` 先按现有逻辑检查本窗口运行中的任务；若持有 `owned` engine，用短超时（1 秒）调一次 `GET /v1/health` 检查 `pool.busy + pool.waiting > 0`（用于发现同机其他窗口正在占用池），若为真则提示用户确认。确认关闭后在后台线程（配合简短的非阻塞关闭进度提示，最多等待关闭分级上限）关闭 owned engine，避免主线程硬卡死。

## 10. 架构与模块落点

| 模块 | 职责 |
|---|---|
| `karakara_runtime/process.py`（新增，纯标准库） | 从 `karakara_core.compute.local_launch` 下沉跨平台进程树封装（Windows Job Object + taskkill 回退、POSIX 进程组）与跨进程 `FileLock`（Windows `LockFileEx` 非继承句柄 / POSIX `flock`），供 core、engine、app 共用 |
| `karakara_runtime/runtime_dir.py`（新增，纯标准库） | 统一解析 `runtime/` 与 `logs/` 目录、带 Windows 重试的 `engine.json` 原子读写与删除、日志轮转 |
| `karakara_engine/config.py` & `app/routers/meta.py` | 允许 `KARAKARA_ENGINE_PORT=0` 与 `KARAKARA_ENGINE_PORT_FALLBACK`；`/v1/engine_manifest` 返回实际绑定端口 `actual_port` |
| `karakara_engine/__main__.py` | 接入 `engine.lock` 单实例锁、预绑定 socket + 动态端口回退、握手输出与 `os.dup2` 重定向 fd 1、`engine.json` 写出与退出清理 |
| `karakara_app/engine/launcher.py` | 接入 `launcher.lock`、发现文件优先复用、双步身份校验、握手读取、取消清理、Job Object 绑定、错误日志尾部提取 |
| `karakara_app/engine/settings.py` & `workers/draft_gap.py` | 区分用户配置 URL（允许空串自动模式）与运行时 `session.base_url` |
| `karakara_app/ui/engine_controller.py` & `ui/tap_workspace.py` & `dialogs/engine.py` | `ensure_running_async` 后台线程化与取消、全链路透传 `session.base_url`、状态栏归属指示与手动关闭引擎同步 |

边界检查：`karakara_runtime.process` 与 `karakara_runtime.runtime_dir` 仅依赖标准库，纳入 `packages/karakara-runtime/tests/test_node.py` 的纯标准库 AST 检查；`app` 只新增对 `karakara_runtime` 的依赖，不触碰 `karakara_core.compute` 或 `karakara_core.adapters`，`test_architecture.py` 全部规则保持不变。

## 11. 实施阶段

每一步保持 `just check` 全绿，独立提交：

1. 下沉进程树、文件锁与运行时目录到 `karakara-runtime`：实现 `karakara_runtime.process` 与 `karakara_runtime.runtime_dir`，迁移 `local_launch.py` 复用之，扩展纯标准库 AST 闸门，补齐平台单元测试（含 `FileLock` 互斥/非继承、Windows `os.replace` 重试、日志轮转）。
2. engine 侧单实例锁、端口回退与握手：更新 `config.py`、`meta.py`、`__main__.py` 与 lifespan，支持 `engine.lock`、`KARAKARA_ENGINE_PORT=0`、`KARAKARA_ENGINE_PORT_FALLBACK=1`、`KARAKARA_ENGINE_HANDSHAKE=1`、`actual_port` 与 `engine.json` 生命周期。
3. 启动器接入发现、握手、取消、Job Object 与单一路径日志：升级 `app/src/karakara_app/engine/launcher.py`，覆盖自动模式、指定地址模式、单实例冲突报错、并发双启动防双池、僵尸发现文件自愈、取消回收与失败日志摘要。
4. app 后台线程启动、动态端口全链路透传与状态栏指示：改造 `ui/engine_controller.py`、`ui/main_window.py`、`ui/tap_workspace.py`、`engine/settings.py`、`workers/draft_gap.py`、`dialogs/engine.py`。
5. 文档与收尾：更新 `app/README.md`、`packages/karakara-engine/README.md` 与 `docs/current/environments.md`。

## 12. 验收清单

- 单实例防双池：同一 `KARAKARA_RUNTIME_DIR` 下并发调用两次 `EngineLauncher.ensure_running("")`，只启动 1 个 engine 进程，其中一个返回 `owned=True`，另一个返回 `owned=False` 且指向同一 URL；指定回环地址不健康但本机已有其他端口 engine 持锁时明确报错，不双起。
- 端口冲突自愈与全链路透传：预先占用 8790 端口后以自动模式启动，engine 自动绑定其他回环端口、`/v1/engine_manifest` 返回真实 `port`，且 app 的对齐、分离与引擎管理对话框全部成功连到该动态端口；显式指定被占用端口时直接报明确错误，不静默换端口。
- 身份防误连：在目标端口启动一个返回 `{"status": "ok"}` 但无 karakara manifest 的假 HTTP 服务，启动器不将其误判为可用 engine。
- 僵尸发现文件自愈：写入指向不存在 PID 与失效端口的 `engine.json`，启动器自动覆盖并成功拉起新 engine。
- 嵌套孤儿进程防护：Windows 上模拟 app 侧关闭外层 Job 句柄，owned engine 及其拉起的内层 Job 假分离节点与孙进程在 3 秒内全部消失。
- 单一路径日志与排障：owned engine 与其派生本地计算节点的每条日志只在 `logs/engine-*.log` 中出现一次（无双写）；超过 10 份自动清理最旧文件；启动失败时异常信息包含日志路径与 stderr 尾部内容。
- UI 不阻塞与可取消：假 engine 延迟启动期间，Qt 主线程可正常响应定时事件且允许取消启动，取消后无残留子进程；纯手动路径在不启动 engine 时全部测试通过。
- 闸门：`just check` 全绿，架构测试与 `karakara-runtime` 纯标准库 AST 检查通过。

## 13. 非目标

- 不做开机自启、Windows Service / systemd / launchd 系统服务注册。
- 不做跨机器 SSH 拉起远程 engine（远程计算由 engine 节点面 + 远程计算节点承担）。
- 不做多版本/多 engine 并发编排与插件市场（如 VOICEVOX 的 `.vvpp` 多引擎体系）。
- 不做跨 app 窗口的引用计数守护进程。
- 不在运行时调用 `uv` 或自动安装/修复 Python 环境。
