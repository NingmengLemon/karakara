# 文档地图

这里的文档分四层，**按「你现在想知道什么」来选**，而不是按主题平铺：

| 层 | 回答的问题 | 会不会过期 |
|---|---|---|
| [current/](current/) | **现在是什么样**：契约、默认值、限制 | 跟着代码走，改行为就改它 |
| [design/](design/) | **准备怎么改**：重构目标、接口草案、迁移步骤 | 实现前有效；实现后归档 |
| [records/](records/) | **凭什么这么说**：某次评估的原始数字与判据 | 永不修改（写下来就是历史） |
| [archive/](archive/) | **以前是什么样、试过什么**：被取代的调研与变更记录 | 永远不更新 |

一条纪律：**现状文档里不写实验过程，设计文档里不冒充现状，记录文档里不写「当前应当如何」**。
想引用某个数字时，现状文档给出结论并链接到记录；记录给出数字与复现命令，不规定行为；设计稿
只写准备怎么改，实现后行为进 `current/`，迁移历史进 `archive/changelog.md`。

## 我该看哪一篇

- 想跑起来、想知道开关有哪些 → [../README.md](../README.md)
- 想知道 app 骨架怎么跑、现在能做什么、还差什么 → [../app/README.md](../app/README.md)
- 想知道 engine 怎么启动、API 和当前边界 → [../packages/karakara-engine/README.md](../packages/karakara-engine/README.md)
- 想知道这个项目要做成什么、三条人工打轴路径与 CLI 范围、界面方向
  → [design/2026-12-12-product-goal.md](design/2026-12-12-product-goal.md)
- 想知道 core/engine/app 怎么拆、CLI 作为 core 附加能力、API 草案
  → [design/2026-12-08-engine-app-refactor.md](design/2026-12-08-engine-app-refactor.md)
- 想改计算节点与资源池、engine 与 app/CLI 的资源边界、给 engine 加实例启停
  → [design/2026-12-14-compute-resource-abstraction.md](design/2026-12-14-compute-resource-abstraction.md)
- 想知道一次运行里数据怎么流动、worker 协议、代码在哪 → [current/pipeline.md](current/pipeline.md)
- 想知道输出分成了哪几条通道、日志怎么调详略、worker 的日志去哪了 → [current/logging.md](current/logging.md)
- 对齐精度为什么是这样、零长度单元怎么处理 → [current/aligner.md](current/aligner.md)
- 时间轴整体偏了怎么办 → [current/offset.md](current/offset.md)
- 某一行字幕被当成署名吃掉了 / 想改过滤规则 → [current/metadata-filter.md](current/metadata-filter.md)
- 环境装不上、GPU 没生效、uv 缓存作怪 → [current/environments.md](current/environments.md)
- 想知道哪些坑还在 → [current/limits.md](current/limits.md)
- 想换一个对齐后端，先看别人怎么评估的 → [records/2026-09-18-aligner-choice-and-stability.md](records/2026-09-18-aligner-choice-and-stability.md) 与 [archive/aligner-backends-research.md](archive/aligner-backends-research.md)
- 想对照 VOICEVOX 的 engine 设计，判断哪些能借鉴 → [records/2026-12-14-voicevox-engine-reference.md](records/2026-12-14-voicevox-engine-reference.md)

## design/

| 文档 | 内容 |
|---|---|
| [2026-12-12-product-goal.md](design/2026-12-12-product-goal.md) | 产品目标、三条人工打轴路径与 CLI、多轨时间轴界面、工程模型、交付顺序 |
| [2026-12-13-audio-tree-text-draft.md](design/2026-12-13-audio-tree-text-draft.md) | 音频树、显式分离、歌词轨绑定、TextDraft、草稿对齐与 Fill |
| [2026-12-14-timeline-selection.md](design/2026-12-14-timeline-selection.md) | 播放头拖动区域、空白框选、行块多选与批量命令 |
| [2026-12-14-compute-resource-abstraction.md](design/2026-12-14-compute-resource-abstraction.md) | 计算资源的抽象与生命周期：能力/spec/实例/池、统一 HTTP 计算节点、engine 代管资源、CLI 临时池、取消与进程启停 |
| [2026-12-15-engine-launcher.md](design/2026-12-15-engine-launcher.md) | Engine 启动器：单实例锁、端口发现与动态回退、启动握手、owned/attached 归属、Job Object 孤儿防护、单一路径日志与 UI 后台启动 |
| [2026-12-16-audio-marks-and-word-mapping.md](design/2026-12-16-audio-marks-and-word-mapping.md) | 音频 Mark 选区切分与词块映射草案：非破坏性音频 mark、`V/C` 工具模式与手动/规则化自动映射 |
| [2026-12-18-alt-drag-duplicate.md](design/2026-12-18-alt-drag-duplicate.md) | 时间轴 Alt 拖动复制虚影：单行/多选行/词块与跨歌词轨副本、`Shift` 绕过吸附 |
| [2026-12-18-metadata-editor.md](design/2026-12-18-metadata-editor.md) | 元数据编辑器：项目公共标签 + 歌词轨覆写、复用 `lemony-lrc-parser` 常用键、`tinytag` 从音频预填 |
| [2026-12-18-playback-follow-and-tap-ux.md](design/2026-12-18-playback-follow-and-tap-ux.md) | 播放跟随三模式（关闭/自动翻页/实时跟随）与 Text Draft 焦点、`Align Draft...` 置灰、Fill 末行 1ms 问题定位 |
| [2026-12-18-lrc-export-options.md](design/2026-12-18-lrc-export-options.md) | LRC 导出选项：纯行级降级导出、逐字标签 `<>` / `[]` 括号样式 |
| [2026-12-18-playback-with-all-audio-disabled.md](design/2026-12-18-playback-with-all-audio-disabled.md) | 全部音频轨禁用时的播放：传输与可听轨解耦、根因与验收 |
| [2026-12-18-track-stack-and-binding.md](design/2026-12-18-track-stack-and-binding.md) | 轨道栈布局与绑定展示：统一显示顺序、编组容器、拖动排序、音轨/歌词轨混排、绑定可视化 |
| [2026-12-18-timeline-overview.md](design/2026-12-18-timeline-overview.md) | 时间轴总览与视图范围指示：顶部概览条、视窗矩形与把手、拖动平移/缩放、波形缓存与共享视窗状态 |
| [2026-12-08-engine-app-refactor.md](design/2026-12-08-engine-app-refactor.md) | core/engine/app 拆分、CLI 作为 core 的 cli 附加能力、HTTP API、资源池与迁移阶段 |

## current/

| 文档 | 内容 |
|---|---|
| [pipeline.md](current/pipeline.md) | 主流程、worker 的架构与协议、分离后端、代码布局 |
| [logging.md](current/logging.md) | stdout 与 stderr 的分工、日志开关、进程标签、跨进程传配置、已知限制 |
| [aligner.md](current/aligner.md) | `/align` 契约、HFA 对齐后端、语言判定、零长度单元的三层处理 |
| [offset.md](current/offset.md) | 全局偏移的算法、两道校验、负时间戳夹取、已知限制 |
| [metadata-filter.md](current/metadata-filter.md) | 五种过滤策略与默认值、假阳性纪律、为什么不预先 pop |
| [environments.md](current/environments.md) | 根 workspace、独立 worker 环境、CUDA 索引、uv 缓存 |
| [limits.md](current/limits.md) | 现在还成立的限制与副作用（产物质量 / 行为 / 工程） |

## records/

| 记录 | 内容 |
|---|---|
| [2026-09-12-qwen3-80ms-zero-length.md](records/2026-09-12-qwen3-80ms-zero-length.md) | 80ms 量化的根因、22.5% 零长度实测、试过但走不通的绕法 |
| [2026-09-12-offset-criteria.md](records/2026-09-12-offset-criteria.md) | 三首歌上两条偏移判据的对照、早期实现错在哪 |
| [2026-09-12-metadata-corpus-scan.md](records/2026-09-12-metadata-corpus-scan.md) | 6622 个 LRC 的扫描、各开关的判据、假阳性清单 |
| [2026-09-12-separator-ab.md](records/2026-09-12-separator-ab.md) | 分离后端的代理指标与已测结果、一次失效的度量 |
| [2026-09-18-aligner-choice-and-stability.md](records/2026-09-18-aligner-choice-and-stability.md) | 人耳裁决、V4 扰动稳定性（两个后端）、复现命令 |
| [2026-09-23-line-tail-trimming.md](records/2026-09-23-line-tail-trimming.md) | 「行尾拖进间奏」的普遍程度（1.5%）、把片段裁到人声结束的 A/B 与误切判读 |
| [2026-09-24-run-to-run-variance.md](records/2026-09-24-run-to-run-variance.md) | 同一首歌跑两次结果不同的隔离实验：对齐确定、分离不确定，差异从哪来 |
| [2026-09-24-aligner-long-run-degradation.md](records/2026-09-24-aligner-long-run-degradation.md) | 对齐服务「越跑越慢」的根因（上游 predictions 累加 + 导出循环）与修复前后数据 |
| [2026-10-10-llp-upgrade-and-feedback.md](records/2026-10-10-llp-upgrade-and-feedback.md) | 升级 lemony-lrc-parser 的实测（6639 个真实文件的三方对比）与写给上游的四条意见 |
| [2026-10-11-ja-granularity-default.md](records/2026-10-11-ja-granularity-default.md) | 日文逐字粒度的默认值评估：25 首等距取样、两种粒度在同一次对齐里比，以及早先那个 23% 为何是极端值 |
| [2026-12-12-pyside6-spike.md](records/2026-12-12-pyside6-spike.md) | PySide6 时间轴渲染、工程保存/撤销、WASAPI 音频的可行性 spike 与限制 |
| [2026-12-12-app-e2e-align.md](records/2026-12-12-app-e2e-align.md) | app 用真实 HFA + Demucs 跑通 28 行逐字对齐的端到端记录 |
| [2026-12-14-voicevox-engine-reference.md](records/2026-12-14-voicevox-engine-reference.md) | VOICEVOX ENGINE 的结构、API、manifest 与 karakara-engine 的对照（含 clone 判据与 commit） |

新记录的文件名用 `YYYY-MM-DD-主题.md`，开头写清「这是记录，不是规范」，并链接对应的现状文档。

## archive/

| 文档 | 为什么在这 |
|---|---|
| [changelog.md](archive/changelog.md) | 修过的坑与当时的现象、根因、改法 |
| [aligner-backends-research.md](archive/aligner-backends-research.md) | 2026-09-12 的后端调研（含候选清单与「怎么评估一个新后端」的方法）；结论已落地为默认后端 `hfa` |
