# karakara

以多轨时间轴为核心的歌词打轴工作站。

目标是把音频与歌词做成可编辑、可导出的逐字 LRC（之后扩展更多格式）：可以让 aligner
先出逐字初稿再人工微调，也可以自己先粗打行级时间再让 aligner 逐字化，或者完全手动打轴。
CLI 保留为「行级 LRC -> 逐字 LRC」的单文件/批量转换工具。

> **Kara**oke & [**KARA**KARA](https://moegirl.icu/KARAKARA)。

当前有一个 PySide6 app 骨架：工程、时间轴、波形、播放、手动行级打轴、LRC 导入导出、
经 engine HTTP 做分离/对齐、逐行报告表格、逐词编辑和多轨（歌词轨/参考音频轨、音频启用/独奏、
轨道高度、每轨 gain 混音）已经可用；多歌手专门工作流和打包还在做。CLI 仍是完整的自动逐字化入口。产品目标、
三条人工打轴路径与 CLI 范围见 [产品目标](docs/design/2026-12-12-product-goal.md)，结构拆分见
[engine/app 拆分](docs/design/2026-12-08-engine-app-refactor.md)。

当前 CLI 的流水线：

```
源音频 ──> 人声分离 ──> 预处理（归一化 / 颤音抑制 / 可选压缩）
                        ├──> 全局偏移估计
                        └──> 逐行切段 ──> 强制对齐 ──> 词级 LRC
```

顺手写了一个简陋的 LRC 歌词解析器：[lemony-lrc-parser](https://github.com/NingmengLemon/lemony-lrc-parser)，
参考 [SPL 歌词格式](https://moriafly.com/standards/spl.html) 的逐字标签写法；本项目把 SPL
视为增强型 LRC，不当作独立格式。

## 跑起来

下面是 CLI 的用法；app 骨架的用法见下文。

需要 `uv`、一块能跑 Demucs 的机器（CPU 也行，慢），以及对齐服务要用的模型。
仓库是 uv workspace 管理的 monorepo：命令从仓库根跑，`uv sync` 一次装好四个成员
（app / core / engine / runtime；三个重依赖 worker 各有自己的环境，由 uv 按需准备）。

```bash
# ① 起对齐服务（默认后端 hfa → 127.0.0.1:8788）
uv --project workers/aligner-hfa run python -m karakara_align_hfa --preload
# 首次使用 HubertFA 还要准备模型与上游代码：
#   git submodule update --init third_party/HubertFA   （模型来源见 models/aligner/HubertFA/SOURCE.md）

# ② 单文件（旧写法 `karakara -l ... -a ...` 仍作为迁移期别名保留）
uv run karakara align -l song.lrc -a song.flac -o song.kara.lrc

# ③ 批量：展开 input glob，按同目录同 stem 配对；配不上对的 LRC 跳过并汇总
uv run karakara batch "/path/to/album/**/*.lrc" --output-dir /path/to/out
```

worker 与服务都在自己的 uv project 里，都可以单独自检，不需要主程序：

```bash
uv --project workers/separator-demucs run python -m karakara_sep_demucs --info
uv --project workers/separator-audio-separator run python -m karakara_sep_audio_separator --list-models
```

时间轴整体偏了（自动估计不可靠、需要人工判断），用 `--offset` 手动给全局偏移；app 里
也可以先对照波形逐行微调。`uv run karakara --help` 是 CLI 完整的开关清单。

app 是 workspace 成员，和 core/engine/runtime 共用根 `.venv`：

```bash
uv run karakara-app --audio song.flac --lyrics song.lrc
```

它已经有工程/轨道模型、时间轴、波形、播放、手动行级打轴、撤销/重做、歌词导入
（LRC/SRT/WebVTT）、LRC 导出、工程 JSON、显式 `Separate Audio...` 分离参考轨、
`Timing -> Align All...` 对齐、逐行报告表格、逐词编辑和多轨控制（多条歌词轨、参考音频、
混音、音频启用/独奏、轨道高度），以及 `Engine -> Engine Instances...` 的实例探测/预热/停止。
所有计算都经 karakara-engine 的 HTTP job；纯手动路径不依赖 engine；本机 engine 未启动时
app 可自动拉起并拥有它（退出时关闭），也可连接外部已启动的 engine。多歌手专门工作流还在后面。

## CLI 常用开关

| 开关 | 说明 |
|---|---|
| `align -l/--lyrics`、`-a/--audio`、`-o/--output` | 单文件模式的输入输出（默认输出 `<lyrics>.kara.lrc`） |
| `batch <glob>...`、`--output-dir` | 批处理的 input glob 与输出根目录 |
| `doctor`、`version`、`--json` | 检查模型/worker/配置、打印版本、输出 JSON 报告 |
| `--separator-backend {demucs,audio-separator}`、`--separator-model` | 用哪个分离 worker、哪个模型（默认 `demucs` + `UVR_Demucs_Model_1`） |
| `--separator-device`、`--separator-model-dir`、`--separator-timeout` | 分离设备、模型仓库目录、单次请求超时（默认 900s） |
| `--aligner-backend {hfa}`、`--aligner-url`、`--aligner-cmd`、`--aligner-timeout` | 对齐后端（默认 `hfa`）、地址、显式本地启动命令（与地址互斥）、超时（默认 120s） |
| `--aligner-language {auto,zh,ja,en}`、`--target-lang` | 送给对齐器的语言 / 只对齐该语言的行 |
| `--aligner-ja-granularity {word,char}` | 日文片段粒度：`char`=逐字（`hfa` 的默认）、`word`=按分词 |
| `--offset`、`--estimate-offset` | 手动全局偏移（ms）/ 显式要求自动估计；**默认两者都不做**（即不偏移） |
| `--min-vocal-activity` | 低于该归一化人声活动度的行不对齐（默认 0.01） |
| `--refine-collapsed-words` | 把零长度的词摊进其后的空隙（**推断值**，默认关闭） |
| `--trim-line-tail` | 把每行的音频窗口裁到「人声结束 + 300ms」，免得行尾拖进间奏（默认关闭） |
| `--metadata-filter`、`--strict-pairs` | 元数据行配置 / 要求所有 LRC 都有配对音频 |
| `--log-level {debug,info,warning,error}`、`-v`、`--log-file` | 诊断日志的级别（默认 `info`）/ 等价于 `--log-level debug` / 再落一份到文件 |
| `--dump-dir`、`--sep-work-dir` | 调试音频导出目录 / 分离中间产物目录 |
| `--existing-byword-policy {realign,preserve}`、`--fail-fast` | 已有逐字标签的行怎么办 / 批处理遇错即停 |

## 现在到哪了

- **当前有 CLI 和 PySide6 app 骨架。** app 已能手动打行级轴、逐词编辑、导入导出 LRC、经 engine HTTP 做分离/对齐并查看逐行报告；纯手动路径不需要 engine。
- **默认对齐后端是 HubertFA**（为歌声训练，10ms 帧）。日文实测零长度单元 1.9%、行区间覆盖率
  88.8%；代价是日文路径会丢促音、汉字读音靠猜。
- **全局偏移默认不动。** 自动估计实测误判偏多（两条能量判据各自都会错、且错在不同的歌上），
  所以要偏移请用 `--offset` 手动给；`--estimate-offset` 是显式承担误判风险的选择。
- **歌词错一个字会「从错处往后全毁」**，而且产物上看不出异常。
- **LRC 与音频版本不匹配的输入无解**，需要人工发现。

完整的限制清单在 [docs/current/limits.md](docs/current/limits.md)。

## 文档怎么读

文档分四层：**现状**（现在是什么样）、**设计**（准备怎么改）、**记录**（凭什么这么说，
带日期的实测）、**归档**（以前是什么样）。入口是 [docs/README.md](docs/README.md)。

| 我想知道 | 去哪 |
|---|---|
| 这个项目要做成什么、三条人工打轴路径与 CLI 范围 | [docs/design/2026-12-12-product-goal.md](docs/design/2026-12-12-product-goal.md) |
| 准备怎么拆 engine/app、CLI 去哪、API 草案 | [docs/design/2026-12-08-engine-app-refactor.md](docs/design/2026-12-08-engine-app-refactor.md) |
| 数据怎么流动、worker 协议、代码布局 | [docs/current/pipeline.md](docs/current/pipeline.md) |
| 输出分成哪几条通道、日志怎么调详略 | [docs/current/logging.md](docs/current/logging.md) |
| 对齐契约、HFA 后端、零长度单元怎么处理 | [docs/current/aligner.md](docs/current/aligner.md) |
| 时间轴偏了怎么办 | [docs/current/offset.md](docs/current/offset.md) |
| 某行字幕被当署名吃掉了 | [docs/current/metadata-filter.md](docs/current/metadata-filter.md) |
| 环境装不上、GPU 没生效 | [docs/current/environments.md](docs/current/environments.md) |
| 哪些坑还在 | [docs/current/limits.md](docs/current/limits.md) |
| 某个数字是怎么测出来的 | [docs/records/](docs/records/) |
| 修过什么、试过什么 | [docs/archive/](docs/archive/) |

## 开发

常用命令记在仓库根的 [justfile](justfile) 里（`just` 列出全部）：

```bash
just sync                      # 把四个工作区成员（app/core/engine/runtime）装进根 .venv
just check                     # 全部环境：ruff 全仓库 + 根环境 + 三个 worker 的 ty 与 pytest
just lint                      # 或者分开跑
just typecheck
just test -q tests/test_docs.py
```

不想装 `just` 就直接照抄它里面的命令，两边是一回事。

仓库没有 CI，这几件事都是手动跑。workspace 成员是 app、core、engine、runtime，
三个重依赖 worker 各自独立；测试跟着包/工程走：

| 位置 | 内容 |
|---|---|
| `packages/karakara-core/` | 纯后端（导入名 `karakara_core`）：流水线、服务、报告、后端适配器、CLI 子包 |
| `packages/karakara-runtime/` | 核心与 worker 共用的底座：仓库定位、日志配置、节点协议数据 |
| `app/` | PySide6 打轴 app 骨架（`uv run karakara-app`） |
| `packages/karakara-engine/` | 无状态 align job HTTP 后端（`uv run karakara-engine`） |
| `workers/*/` | 三个重依赖的 worker / 服务，**各自一个 uv project**（自己的 lock 与 `.venv`） |
| `packages/karakara-core/tests/`、`packages/karakara-engine/tests/` | 各包自己的测试 |
| `tests/` | 仓库级检查：文档链接、入口一致性、worker project 的结构闸门 |
| `scripts/`、`third_party/`、`models/`、`samples/`、`docs/` | 开发脚本、上游代码、模型、样本、文档 |

CLI 入口是 `karakara` 或 `python -m karakara_core.cli`；旧调用 `uv run karakara -l ... -a ...`
保留为 `align` 的迁移期别名。目标结构与剩余阶段见
[docs/design/2026-12-08-engine-app-refactor.md](docs/design/2026-12-08-engine-app-refactor.md)。

为什么这么分、每个环境从哪来，见 [docs/current/environments.md](docs/current/environments.md)。

## 参考资料

- [SPL Format](https://moriafly.com/standards/spl.html)
- [UVR Models](https://github.com/TRvlvr/model_repo/releases/)
- [Demucs](https://github.com/adefossez/demucs)
- [python-audio-separator](https://github.com/nomadkaraoke/python-audio-separator)
- [HubertFA](https://github.com/wolfgitpr/HubertFA)

`samples/` 下的样本文件版权归各自的原始创作者所有。
