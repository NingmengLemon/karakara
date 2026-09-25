# 环境

仓库是 uv workspace：**能一起开发的包**共享根 `.venv`，**需要重依赖的进程**各有自己的环境。
这一页讲它们各自怎么来、CUDA 索引怎么配，以及一个会让你「改了配置却没生效」的 uv 缓存坑。

| 谁 | 环境从哪来 | 需要 torch 吗 |
|---|---|---|
| 核心 `karakara` + 图形工具 `karakara-gui` | 根 `.venv`（`uv sync`，两个成员都是 editable） | **不需要** |
| 分离 worker | 脚本头部的 PEP 723 内联依赖 | 需要（CUDA 版更好） |
| 对齐服务（`hfa`） | 同上 | **不需要 torch**：HubertFA 走 onnxruntime，且现在是 **CPU** 版 |
| 对齐服务（`qwen3`） | 同上 | 需要（CUDA 版更好） |

为什么重依赖的那些**不能**也当工作区成员：workspace 是单一 lockfile + 一个 `.venv`，而四个
worker 环境里 numpy 就各不相同（实测 `separator-worker` 是 1.26.4、`separator-worker-audio-separator`
是 2.5.3），再加上根环境刻意不要 torch。uv 官方对这种情况的指引就是「用带路径依赖的独立
project」，也正是后面 worker 转成包时的方向。

根 `pyproject.toml` 是**虚拟根**（`[tool.uv] package = false`）：它靠
`dependencies = ["karakara", "karakara-gui"]` 把两个成员拉进根 `.venv`，自己不产出分发包。
工作区根上的 `[tool.uv.sources]` 与 `[[tool.uv.index]]` 对成员生效，所以成员里不用各写一份
（`lemony_lrc_parser` 只发在 PyPI 这件事只声明了一次）。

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

`scripts/separator_worker.py`、`scripts/separator_worker_audio_separator.py` 与
`scripts/qwen3aligner_server.py` 的头部都带了 PyTorch 的 CUDA 索引：

```toml
# [[tool.uv.index]]
# name = "pytorch_cu130"
# url = "https://download.pytorch.org/whl/cu130"
# explicit = true
#
# [tool.uv.sources]
# torch = { index = "pytorch_cu130" }
```

两个要点：

- **索引是 `explicit` 的**，必须由 `[tool.uv.sources]` 显式引用才生效。不加这一段，torch 会
  从 PyPI 解析到 CPU 版，于是在 GPU 机器上也跑在 CPU 上，慢一个数量级，而且**不看日志根本
  发现不了**（实测同一首歌：GPU 4.2s / CPU 22.3s）。
- **`[tool.uv.sources]` 只对直接依赖生效**，所以 `torch` 必须被显式列进 `dependencies`。
  qwen3 服务里 torch 只是 `qwen-asr` 的间接依赖，漏了它就索引不到。
- 两个 worker 在 CUDA 不可用时都会**打印显式告警**，不会静默降级。

自检：

```bash
uv run --script scripts/separator_worker.py --info    # 看 device 与 torch 字段
```

## 改了索引之后必须删掉该脚本的缓存环境

这是实测出来的，比「缓存键」的一般说法更细一层。uv 给 PEP 723 脚本准备的环境目录名形如
`environments-v2/<脚本名>-<哈希>`，而那个哈希：

- **不包含** `[tool.uv]` 里的索引配置；
- **也不随依赖清单变化**：往清单里加一个包，uv 只是把那个包装进**同一个**环境里。

于是有两种「改了没用」：只改索引时 uv 认为什么都没变；把 `torch` 加进依赖清单也没用，
因为 CPU 版 torch 已经满足 `torch>=2.9.0`，uv 判定无需改动，索引根本不会被查询。

```powershell
uv cache dir
Remove-Item "<cache>\environments-v2\qwen3aligner-server-*" -Recurse -Force
# 或者粗暴一点：uv cache clean
```

删掉后重建约 10 秒（wheel 还在缓存里，直接硬链，不需要重新下载）。

## 不想动仓库？用 `--separator-cmd`

指向任何已经装好依赖（含 CUDA 版 torch）的解释器即可：

```bash
uv run karakara --batch-dir ... \
  --separator-cmd /path/to/cuda-env/python.exe scripts/separator_worker.py
# 或环境变量
KARAKARA_SEPARATOR_CMD='"C:\sep-env\Scripts\python.exe" "scripts\separator_worker.py"'
```

对齐服务没有等价的开关，但它可以起在任何地址上，用 `--aligner-url` 指过去。

## 根环境里有什么

核心的运行时依赖闭包 11 个包，不含 torch：

```
av / eval-type-backport / lemony-lrc-parser / numpy / pydantic /
pypinyin / regex / requests / soundfile / typing-extensions / zhconv
```

图形的包另外要 `numpy`、`lemony-lrc-parser`（都已在上面的闭包里）与可选的 `sounddevice`。
开发工具（`ruff` / `ty` / `pytest`）在虚拟根的 dev 依赖组里；`uv sync` 会一并装上。
