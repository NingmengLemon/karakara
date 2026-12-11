# PySide6 时间轴/工程/音频 spike

这是记录，不是规范。记录的是 2026-12-12 在 `feat/app-rebuild` 分支上做的一次可行性 spike，
不规定产品行为；产品目标与拆分设计见
[../design/2026-12-12-product-goal.md](../design/2026-12-12-product-goal.md) 与
[../design/2026-12-08-engine-app-refactor.md](../design/2026-12-08-engine-app-refactor.md)。

## 目的

在锁 app 技术栈之前，用最小原型回答三个问题：

1. 2560x1440 下，10 分钟音频、4 条音频轨、3 条歌词轨、约 4000 个词片段，自绘时间轴
   能不能稳住 60fps；
2. 2 万行、8 万词的工程 JSON 能否在可接受时间内保存/恢复，400 步撤销是否一致；
3. PySide6 + sounddevice 在这台机器上能否走 WASAPI，报告延迟是多少。

## 环境

- Windows 10 IoT Enterprise LTSC 2021（19044）。
- Python 3.12，PySide6 6.12.1，numpy 1.26.4，sounddevice 0.5.6。
- 时间轴渲染走 `QT_QPA_PLATFORM=offscreen`，软件光栅，不是屏幕上的真实合成。
- 音频输出选中 `Windows WASAPI` 的 `扬声器 (High Definition Audio Device)`，48kHz。
- 默认 host API 是 MME，不是 WASAPI；下面所有数字都是显式选 WASAPI 后的结果。

## 时间轴渲染

数据是合成的，不读真实音频：

- 10 分钟，3 条歌词轨，每轨 1333 个词片段，共 3999 个；
- 每 6 个词构成一个行块，共 666 行；
- 4 条音频轨，每轨 60000 个峰值桶；
- 画布 2560x1440，直接 `QPainter` 画到 `QImage`，不创建窗口。

第一版逐像素循环 + 每像素构造 `QLineF`，全览 p50 48ms、p95 68ms，完全不达标。
改成 numpy 先算索引、再批量 `drawLines`，并加两层 LOD 后：

| 视图 | p50 | p95 | 超过 16.7ms | 说明 |
|---|---:|---:|---:|---|
| 全览 10 分钟 | 9.5ms | 12.4ms | 0 / 120 帧 | 波形每 2px 一根线，歌词退化为行块 |
| 12 秒缩放 | 8.5ms | 14.2ms | 1 / 120 帧 | 波形每 2px 一根线，词块带文字 |

命中测试 10 万次随机查询平均 2.2 微秒，远低于 1ms。

这次 spike 的结论是：**自绘 QPainter 时间轴在合理的 LOD 下可行，但 LOD 不是可选项**。
全览时 4000 个词块是亚像素宽度，逐个画既慢又没有信息量；应该退化成行块。波形在
4ms/px 以上时每 2px 采一根线，视觉上仍然够用。

没有测 QGraphicsView 路线。隔壁工作区用 QGraphicsView，这套自绘路线只证明 QPainter
可行，不代表 QGraphicsView 不行。

## 工程与撤销

合成 20000 行、每行 4 个词，共 80000 词，JSON 5.26MB。

| 操作 | 结果 |
|---|---:|
| 第一次保存（临时文件 + fsync + replace） | 70.4ms |
| 第二次保存（含 `.bak` 复制） | 62.1ms |
| 其中 JSON encode | 50.0ms |
| 其中 fsync 写入 | 5.7ms |
| 其中 `.bak` 复制 | 3.6ms |
| 其中 replace | 1.0ms |
| 载入 | 65.1ms |
| 400 步随机时间编辑 + 全部 undo | 0.2ms，状态一致 |
| 全部 redo | 0.2ms，状态一致 |

保存比原来设想的 50ms 门槛略高，瓶颈是 JSON encode，不是磁盘。真实工程如果更小会更快；
如果工程真的到 2 万行，应该考虑 `orjson`/`msgspec`、后台保存线程，或者只写增量。

崩溃测试：子进程写完临时文件、fsync、留下 marker 后被杀，旧文件仍可解析，`.bak` 也可解析。
这验证了「临时文件 + 原子替换」在保存中途被杀时不会留下半截工程；没有验证磁盘满、
权限变化、断电等情况。

## 音频

WASAPI 输出设备报告 low 2.67ms / high 10ms。实际打开的流：

| 模式 | blocksize | 报告 latency | callback 间隔 p95 | underrun |
|---|---:|---:|---:|---:|
| shared | 128 | 22ms | 11.1ms | 0 |
| shared | 256 | 22ms | 10.9ms | 0 |
| shared | 512 | 22ms | 21.0ms | 0 |
| exclusive | 256 | 8ms | 8.0ms | 0 |

shared 128 的 callback 间隔 p50 出现 0.043ms 的异常值，和 308 次 callback / 0.8s 的
平均 2.6ms 对不上；这可能是 WASAPI shared 的 callback 突发/计时方式，先按异常记录，
不拿它下结论。exclusive 256 的间隔很稳，报告 8ms。

关键结论：**默认 host API 是 MME，不显式选 WASAPI 会直接损失低延迟**；WASAPI shared
报告 22ms，exclusive 报告 8ms。这里都是 PortAudio 报告值，不是端到端延迟，也没有做
敲击对齐或循环接缝测试。

## 限制

- 时间轴是 offscreen 软件光栅，没有真实窗口、合成器、GPU、DPI 缩放；1440p/150% 也没测。
- 数据是合成的，没有真实波形、真实文本长度、真实歌词行数。
- 没有交互滚动/拖拽；基准只测重绘，不测事件处理、选择、吸附、撤销。
- 没有测 QGraphicsView。
- 工程保存没有测磁盘满、权限、断电；崩溃测试只覆盖「写完临时文件后被杀」。
- 音频没有端到端敲击测试、循环接缝测试、USB DAC/蓝牙复测；shared 128 的 p50 异常未解释。
- 没有打包、IME、主题、菜单/对话框测试。

## 复现

脚本在 `tmp/spike/pyside6_timeline/`，是临时文件，没有入库：

```bash
uv run --with pyside6 --with numpy python tmp/spike/pyside6_timeline/timeline_spike.py
uv run python tmp/spike/pyside6_timeline/project_spike.py
uv run --with sounddevice --with numpy python tmp/spike/pyside6_timeline/audio_spike.py
```

## 下一步

锁 PySide6 之前还应补：

1. 真实窗口下 1440p/150% DPI 的交互滚动、缩放、拖拽、选择，而不只是重绘；
2. QGraphicsView 对照，确认自绘还是场景图更适合命中/选择；
3. 真实音频的 WASAPI shared/exclusive、循环接缝、seek、变速、USB DAC/蓝牙；
4. 2 万行工程的真实保存策略（orjson/后台线程/增量）与自动保存恢复演练；
5. 打包、IME、深色主题、Windows 安装器与签名。
