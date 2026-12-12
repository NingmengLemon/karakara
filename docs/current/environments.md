# 环境

仓库里同时存在**两类**环境，界线是「能不能一起开发」：

| 谁 | 环境从哪来 | 需要 torch 吗 |
|---|---|---|
| 纯后端 `karakara-core` | 根 `.venv`（`uv sync`，editable） | **不需要** |
| CLI `karakara-cli` | 同上 | **不需要** |
| 兼容 shim `karakara` | 同上（只有 `karakara.batch` / `karakara.utils.io` 两个转发模块） | **不需要** |
| 图形工具 `karakara-gui` | 同上 | **不需要** |
| 共用底座 `karakara-runtime` | 同上（只有标准库） | **不需要** |
| 引擎 `karakara-engine` | `packages/karakara-engine` 自己的 `.venv`（`uv sync --project packages/karakara-engine`） | **不需要** |
| 打轴 app `karakara-app` | `app/` 自己的 `.venv`（`uv sync --project app`） | **不需要** |
| 分离 worker（`demucs`） | `workers/separator-demucs` 自己的 `.venv` | 需要（CUDA 版） |
| 分离 worker（`audio-separator`） | `workers/separator-audio-separator` 自己的 `.venv` | 需要（**CPU** 版） |
| 对齐服务（`hfa`） | `workers/aligner-hfa` 自己的 `.venv` | **不需要**：走 onnxruntime，且是 **CPU** 版 |
| 对齐服务（`qwen3`） | `workers/aligner-qwen3` 自己的 `.venv` | 需要（CUDA 版） |

- **workspace 的成员在根 `pyproject.toml` 里明确列成五个**：`packages/karakara-core`、
  `packages/karakara-cli`、`packages/karakara`（shim）、`packages/karakara-gui`、
  `packages/karakara-runtime`，共享一个 lockfile 与一个根 `.venv`。
- **`packages/karakara-engine` 不是成员**，是独立的 FastAPI project：自己的
  `pyproject.toml`、`uv.lock`、`.venv`。它只依赖 core/runtime 与 FastAPI，测试要启动
  TestClient，不应该把 FastAPI/uvicorn 塞进根环境。
- **`app/` 不是成员**，是独立的 PySide6 project：自己的 `pyproject.toml`、`uv.lock`、
  `.venv`。PySide6 不进根环境。
- **`workers/*` 不是成员**，各自一个独立 project：自己的 `pyproject.toml`、自己的
  `uv.lock`、自己的 `.venv`。原因很硬：workspace 是单一 lockfile + 一个 `.venv`，而四个
  worker 环境的 numpy 就不一样（实测 `separator-demucs` 是 1.26.4、`separator-audio-separator`
  是 2.5.3），再加上根环境刻意不要 torch（CUDA 版单独占约 2.7GB）。uv 官方对这种情况的指引
  就是「用带路径依赖的独立 project」。

根 `pyproject.toml` 是**虚拟根**（`[tool.uv] package = false`）：它靠
`dependencies = ["karakara", "karakara-cli", "karakara-core", "karakara-gui", "karakara-runtime"]`
把五个成员拉进根 `.venv`，自己不产出分发包。工作区根上的 `[tool.uv.sources]` 与
`[[tool.uv.index]]` 对成员生效，所以成员里不用各写一份（`lemony_lrc_parser` 只发在 PyPI
这件事只声明了一次）。

## 怎么跑起来

这一节的命令也记在仓库根的 `justfile` 里（`just` 列出全部；`just aligner`、`just sep-info`
之类）。下面写的是它们的原始形态，不装 `just` 时照抄即可。

主程序、图形工具与引擎：

```bash
uv sync                          # 装五个成员
uv run karakara -l song.lrc -a song.flac -o song.kara.lrc

# app 骨架：独立 project，第一次要 sync
uv sync --project app
uv run --project app karakara-app --audio song.flac --lyrics song.lrc

# engine：独立 project，第一次要 sync；默认 127.0.0.1:8790
uv sync --project packages/karakara-engine
uv run --project packages/karakara-engine karakara-engine
```

worker 与服务：它们不在根 `.venv` 里，所以命令要带 `--project`：

```bash
# 起动一个对齐服务
uv --project workers/aligner-hfa run python -m karakara_align_hfa --preload

# 自检（不需要父进程）
uv --project workers/separator-demucs run python -m karakara_sep_demucs --info
uv --project workers/separator-audio-separator run python -m karakara_sep_audio_separator --list-models
```

主程序自己拉起分离 worker 时用的也是这条命令（登记表在 `karakara_core/backends.py`，实现是
`karakara_runtime.paths.uv_project_command`），所以手动与自动两条路径的行为一致。用
`--project` 而不是 `--directory`：后者会**改掉子进程的工作目录**，日志与相对路径的解析
跟着变，与手动运行不一致。

## 依赖改动之后要 `uv lock`

每个 project 的依赖被自己的 `uv.lock` 钉住。改了 `pyproject.toml`（加包、换索引、改版本）
之后：

```bash
uv lock --project workers/aligner-qwen3     # 或该目录下 uv lock
```

主程序会在下次 `uv --project … run` 时按 lock 同步环境（几毫秒；wheel 已在缓存里，
同盘是硬链，不重复占空间）。**没有锁住的部分**只有开发工具那点东西。

**为什么要限定平台**：四个 worker 的 `[tool.uv]` 都写了
`environments = ["sys_platform == \"win32\""]`，与仓库根同一个理由，而且这里更硬：
`uv lock` 默认要**按所有平台**解一遍，而 demucs 的 git 版本在 darwin 上把 torch 钉在
`<2.3`（本项目要 `>=2.9`），不加这行就 lock 不出来，报错还指向一个根本不会运行的平台。

## HubertFA 对齐器跑在 CPU 上

装的是 onnxruntime 的 **CPU 构建**（`onnxruntime>=1.19`，实测 1.30.0，可用 providers 只有
`AzureExecutionProvider` / `CPUExecutionProvider`），而上游 `onnx_infer.py` 的
`create_session()` 请求 `['CUDAExecutionProvider', 'DmlExecutionProvider',
'CPUExecutionProvider']`。启动时那两条

```
UserWarning: Specified provider 'CUDAExecutionProvider' is not in available provider names
UserWarning: Specified provider 'DmlExecutionProvider' is not in available provider names
```

就是这个回退，**不是错误**（`nvidia-smi --query-compute-apps` 里也确实没有对齐服务进程）。

CPU 上的实测速度：**8 秒片段约 0.5 秒**（≈16× 实时），487 行的长歌约 4 分钟。所以按「逐行
片段」的调用方式 CPU 够用；真正的瓶颈是分离（它才用 GPU）。要上 GPU 的话需要
`onnxruntime-gpu` + CUDA 12 运行库 + cuDNN 9（本机有 CUDA Toolkit 12.6/12.9，cuDNN 9 的
DLL 在分离 worker 的 torch 环境里），属于「有收益但要多一层 DLL 版本耦合」的改动，尚未做。

## CUDA 索引

torch 的 CUDA 索引写在需要它的 worker project 里（`workers/separator-demucs` 与
`workers/aligner-qwen3`），形状是：

```toml
[tool.uv.sources]
torch = { index = "pytorch_cu130" }

[[tool.uv.index]]
name = "pytorch_cu130"
url = "https://download.pytorch.org/whl/cu130"
explicit = true
```

要点：

- **索引是 `explicit` 的**，必须由 `[tool.uv.sources]` 显式引用才生效。少了这一段，torch 会
  从 PyPI 解析到 CPU 版，于是在 GPU 机器上也跑在 CPU 上，慢一个数量级，而且**不看日志根本
  发现不了**（实测同一首歌：GPU 4.2s / CPU 22.3s）。
- **`[tool.uv.sources]` 只对直接依赖生效**，所以 `torch` 必须被显式列进 `dependencies`。
  qwen3 服务里 torch 只是 `qwen-asr` 的间接依赖，漏了它就索引不到。
- `separator-audio-separator` 刻意装**CPU 版** torch：它的人声质量优势来自模型本身，
  与设备无关，而再占 2.7GB 不值得。
- 改了索引之后要 `uv lock --project <目录>` 再让父进程拉起（见上一节）。
- 分离 worker 在 CUDA 不可用时会**打印显式告警**，不会静默降级。

自检：

```bash
uv --project workers/separator-demucs run python -m karakara_sep_demucs --info   # 看 device 与 torch 字段
```

## 不想动仓库？用 `--separator-cmd`

指向任何已经装好依赖（含 CUDA 版 torch）的解释器即可。那个环境里要有对应的 worker 包
（`karakara_sep_demucs` 等），所以最省事的用法是指向另一个 project 的 `.venv`：

```bash
uv run karakara --batch-dir ... \
  --separator-cmd workers/separator-demucs/.venv/Scripts/python.exe -m karakara_sep_demucs
# 或环境变量
KARAKARA_SEPARATOR_CMD='"C:\sep-env\Scripts\python.exe" "-m" "karakara_sep_demucs"'
```

对齐服务没有等价的开关，但它可以起在任何地址上，用 `--aligner-url` 指过去。

## 每个环境里有什么

核心的运行时依赖闭包 11 个包（含本地包 `karakara-runtime`），不含 torch：

```
av / karakara-runtime / lemony-lrc-parser / numpy / pydantic /
pypinyin / regex / requests / soundfile / typing-extensions / zhconv
```

图形的包另外要 `numpy`、`lemony-lrc-parser`（都已在上面的闭包里）与可选的 `sounddevice`。
开发工具（`ruff` / `ty` / `pytest`）在虚拟根的 dev 依赖组里；`ruff` 由根环境统一跑全仓库，
四个 worker project、app 与 engine 各自带 `ty` 与 `pytest`（这样每个环境能自己跑类型检查与测试）。

一次跑完所有环境的检查：

```bash
uv run python scripts/check_all.py
```
