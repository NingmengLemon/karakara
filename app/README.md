# karakara app 骨架

PySide6 的多轨歌词打轴 app。当前是第一个可跑骨架，不是完成品。

## 跑

```bash
uv sync
uv run karakara-app --audio song.flac --lyrics song.lrc
```

也可以不带参数启动，用 File 菜单导入音频/歌词、打开工程。工程是 JSON；歌词导入支持
LRC、SRT 和 WebVTT，纯文本进入 TextDraft；LRC 导出走与 CLI 相同的 `lemony-lrc-parser` 方言。

## 现在能做什么

- 打开 wav/flac/mp3，画波形，sounddevice 播放、暂停、定位；加载大文件显示带百分比的进度，
  可取消。工具栏可选输出设备，默认跟随系统。波形在放大到峰值桶以下时直接读原始采样，
  画出每个像素内的 min/max；最细可到 100ms 视窗。
- 导入 LRC、SRT、WebVTT；纯文本 `.txt` 导入或粘贴会生成 TextDraft，不创建占位时间行。
- 行编辑：添加/删除行、在播放头拆分、与下一行合并、编辑行文本；这些操作进撤销栈。
  “粘贴歌词”进入 TextDraft，不直接改时间轴。
- 时间轴：内容区无修饰键滚轮水平平移，`Shift` + 滚轮或在轨道头上滚轮垂直滚动轨道（顶部标尺始终吸顶固定，
  轨道超出视窗高度时自动显示右侧滚动条），`Ctrl` + 滚轮以鼠标为中心缩放，`Alt` + 滚轮以播放头为中心
  缩放；选中行或词。相邻两块（行/词）接缝处按光标所在内侧（接缝压正中时按当前选中块）优先命中对应边界；
  词级 LOD 下按纵坐标分区命中（词条带优先词边界与词本体，无词处回退到行；行顶文字条与行底留白命中行边界与行本体），
  悬停边界时绘制高亮竖线区分行/词目标，且轨道压到最小高度时词条仍保持在行框内。
  中键拖动可在时间与轨道二维平面内自由平移（水平时间 + 垂直滚动），右键专注弹出轨道头、行块（含多选批量菜单）、词块或空白区的上下文菜单。
  右侧检查器按当前选中对象自动切换操作面板（词 / 单行 / 多选行 / 音频轨 / 歌词轨），常用操作无需回到顶栏菜单查找；
  单击轨道头空白区域会切换到对应轨道并在检查器展示轨道操作。
  游标交互收口在标尺（单击/拖动播放头且不清空选择）；轨道空白单击清空选择、
  拖动框选（`Shift` 追加、`Ctrl` 切换），支持 `Ctrl`/`Shift` 点击多选与跨轨批量删除/锁定/平移/拖动。
  吸附提供总开关（`S` 与工具栏吸附下拉按钮）及三个独立方向开关（块→播放头、块→相邻块边界默认开，
  播放头→块边界默认关），拖动时按住 `Alt` 可临时禁用，触发吸附时绘制参考竖线，吸附像素半径可在首选项调整。
  播放时越过右边界会把播放头放到视窗约 35% 处再继续。
  行级 LOD 下长行会自动换行，放大到词块出现后保持单行，避免压住词的时间条。
- 底部歌词预览条跟随播放头显示上一行/当前行/下一行、翻译和当前词高亮；块间间隙和首尾
  留空，不画提示文字。
- 加载歌词后再打开音频不会弹保存提示；只有会替换当前歌词的导入才检查歌词是否未保存。
- 多轨：音频轨和 group 用 `E`/`S` 切换启用/独奏，歌词轨用 `H`/`S` 切换隐藏/独奏；
  拖轨道头底边调高度；`Track` 菜单可添加/删除轨道，也可以用
  `Import Reference Audio...` 增加参考音频轨。双击轨道头或
  `Track -> Track Properties...` 可改名称、颜色，歌词轨可改歌手/语言，音频轨可调 gain。
  多条音频轨会在回调里按有效启用状态混成一个输出流；歌词轨的静音/独奏控制显示。
  音频分组可通过 `Track -> Separate Audio...` 创建，子音轨缩进显示在 group 下。
- `Timing -> Text Draft...` 打开独立粗打窗口：粘贴纯文本、逐行打点、跳转、撤销/重做，
  没有任何 anchor 时可以整首草稿对齐，全部行有 anchor 后手动填入当前歌词轨或新建歌词轨。
  纯文本 `.txt` 导入和“粘贴歌词”现在进入 TextDraft，不再生成一秒占位行。
- `Engine -> Engine Instances...` 探测 engine 的 manifest/health，查看受管与外部实例（含后端/模型/设备/状态），
  从 `/v1/models` 自动填充所选后端的可用模型下拉列表（支持手工输入覆盖），按所选后端/模型/设备启动或预热本机分离/对齐 worker，
  优雅或强制停止所选实例，以及请求 engine 优雅退出；
  manifest 缺少 `instances` / `shutdown` 特性位时对应操作保持禁用。纯手动编辑路径不依赖 engine。
- `Edit -> Preferences...`（`Ctrl+,`）分两个标签页：编辑与快捷键（自动翻页锚点、检查器微调步长、右侧编辑余量、
  最大缩放视窗、词块显示阈值、吸附半径、对齐非已知人声轨前的确认和粗打快捷键）以及引擎与模型（自定义 engine、Demucs、
  audio-separator、HubertFA 对齐节点可执行路径与各自模型搜索目录，拉起 owned 本地引擎时经环境变量透传）；
  参数存进 `QSettings`，路径变更时可按需停止当前受管引擎使新配置在下次启动生效。
- `--lang en|zh`、`KARAKARA_APP_LANG` 或菜单里的 `Language` 选择界面语言；切换立即
  重译菜单、工具栏和检查器，字符串资源在 `app/src/karakara_app/locales/*.json`，缺翻译时回退英文。
- 手动行级打轴：拖行边界，`T` 设起点、`Shift+T` 设终点，检查器里 ±10ms 微调；无歌词
  时间时可以先在 TextDraft 里粘贴纯文本再填入，或用 `Add Line...` 建行。
- 行级 LRC 生成第一批词：选中没有词级的行，`Split Line into Words` 按空白/CJK 字符切分，
  时间按字符数均分。
- 逐词编辑：选词后 `Split Word`、`Merge Word`、`Delete Word`、`F2` 改词文本；词边界可拖，
  `T`/`Shift+T` 把词起点/终点设到播放头，`±10ms` 平移。
- 锁定行/词。
- `Track -> Separate Audio...` 通过 engine 的 `/v1/separate` job 显式分离根音频轨（模型输入框按所选后端自动下拉列出本地可用模型，
  并支持手动输入），生成 group 和多条 stem 参考轨；分离产物写到工程目录的 `stems/<源轨 id>/`。子音轨不能
  再次分离，`Ungroup Audio` 会把 group 拆掉、子轨提升为根轨。Align 使用歌词轨绑定的叶子
  音频轨作为 vocals，不再隐式分离。
- `Timing -> Align All...` 和 `Align Selected...`：对当前活动歌词轨使用它绑定的叶子音频轨，
  未绑定时先选择并记住绑定；`Align Selected` 只重对齐当前未锁定行，其余行原样保留。结果进撤销栈，
  锁定行保留，状态栏显示逐行计数摘要。真实 HFA + Demucs 已在
  `samples/whisper_a_secret_to_me` 上跑通 28 行，见
  [端到端记录](../docs/records/2026-12-12-app-e2e-align.md)。
- 撤销/重做（`Ctrl+Z` / `Ctrl+Shift+Z`）。
- 保存/载入工程 JSON；导出逐字/行级 LRC，可按目录一次导出所有歌词轨。
- 自动保存还没有；关闭有未保存改动会提示。

app 自身的对齐、草稿缺口对齐与显式分离全部经 karakara-engine 的 HTTP job；Engine URL
留空时进入自动本机模式：首次需要计算时 app 在后台线程中先读取用户运行时发现文件
`runtime/engine.json` 并通过 `/v1/health` 与 `/v1/engine_manifest` 校验身份，已有健康
engine 则作为 attached 复用（退出时保留），没有则在 `launcher.lock` 保护下拉起 **owned**
子进程（优先 8790，冲突时自动回退动态回环端口，日志落盘 `logs/engine-*.log`；Windows 绑
Job Object 防孤儿，退出时先 `/v1/shutdown` 再按需终止进程树）；非回环地址不会自动启动。
状态栏右侧显示当前引擎连接与归属状态。对齐与分离节点均由 engine 的计算池按后端自动拉起并受管
（未配置 `KARAKARA_ALIGNER_URL` 时自动拉起本地受管 `karakara-align-hfa --port 0`），也可在
`Engine -> Engine Instances...` 中手动预热或停止。如需连接外部自托管服务：

```bash
# 可选：手动启动外部对齐服务并经环境变量指向它
uv --project workers/aligner-hfa run python -m karakara_align_hfa --preload
# 可选：用户自己启动 attached engine
KARAKARA_ALIGNER_URL=http://127.0.0.1:8788 uv run karakara-engine
```

## 还没有

- app 用 job 轮询而不是 SSE；显式分离目前没有取消入口；`/v1/analyze` 尚未实现。
- 对齐报告有逐行表格，双击可定位到时间轴；失败时只有错误弹窗，没有把失败报告保存下来。
- 还没有词级多选；不做自动循环播放（人工对轴以标尺实时微调起播点为准）；拆行暂不支持已有词级时间的行。
- 多歌手还没有专门工作流；现在能增删/排序多条歌词轨、绑定歌手/语言/对齐音频、混音多条音频轨和
  加参考音频，但还没有按歌手分离 stem。
- Demucs 分离已能通过 `Separate Audio...` 生成参考轨；歌词轨绑定和分离后的重新绑定已经可用，
  TextDraft 粗打、整首/缺口对齐、ghost 预览和手动 Fill 已基础可用；草稿对齐（整首/缺口）与
  对齐都经 engine 的 `/v1/align`，直接选 stem 的透传已经接通。
- 打包、安装器、IME/DPI 回归、崩溃恢复。

## 结构

| 模块 | 职责 |
|---|---|
| `karakara_app/model.py` | 工程/轨道/行/词、原子保存、撤销栈 |
| `karakara_app/lrc.py` | 歌词导入（LRC/SRT/WebVTT）与 LRC 导出 |
| `karakara_app/audio.py` | 音频解码、峰值、sounddevice 播放与输出设备 |
| `karakara_app/preferences.py` | 用户偏好（`QSettings` 持久化） |
| `karakara_app/theme.py` | 应用配色与轨道默认色 |
| `karakara_app/i18n.py` | 字符串资源加载与中英文切换（`locales/*.json`） |
| `karakara_app/engine/` | engine HTTP 客户端（`client.py`）、自动发现/拉起与生命周期管理（`launcher.py`）、对齐/分离纯数据配置（`settings.py`）；无 UI 依赖 |
| `karakara_app/workers/` | 后台 `QThread` 任务（`align.py`、`separate.py`、`draft_gap.py`） |
| `karakara_app/dialogs/` | 各类对话框（`align.py`、`separate.py`、`engine.py`、`preferences.py`、`report.py`、`track_properties.py`） |
| `karakara_app/ui/` | 主窗口壳层与协作者（`main_window.py`、`inspector.py`、`engine_controller.py`、`lyric_editor.py`、`project_controller.py`）、吸附计算（`snapping.py`）以及自定义视图（`timeline.py`、`tap_workspace.py`、`preview.py`） |

测试：

```bash
uv run pytest -q app/tests
uv run ty check app/src
```
