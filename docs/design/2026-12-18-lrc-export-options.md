# LRC 导出选项（Draft）

状态：Draft（已确认方向，待后续实现）。

## 目标

扩展 `Export LRC...` 与 `Export All Lyric Tracks...` 的导出配置，覆盖行级降级导出与逐字标签格式切换，同时保持原工程中的逐字数据不被破坏。

## 已确认的需求

1. **允许把带逐字的工程导出为纯行级 LRC**
   - 适用场景：行级时间轴已经调好、但词级对齐还在打磨或暂不需要逐字标签。
   - 导出时仅输出行级时间标签（不修改内存与工程文件中的 `line.words`）。
2. **允许设置逐字标签的括号样式：`<>` 或 `[]`**
   - `lemony_lrc_parser.SerializationOptions` 已原生支持 `use_bracket_for_byword_tag: bool`（`False` 输出 `<mm:ss.xxx>`，`True` 输出 `[mm:ss.xxx]`），可直接透传，无需自行拼装格式。

## 待实现时细化的细节

- 选项入口形态：导出前弹出轻量选项对话框（或记住上次导出选项进 `Preferences` / `QSettings`），同时作用于单轨导出与批量导出所有歌词轨。
- 是否顺带暴露 `SerializationOptions` 中已有的常用项（如是否导出元数据 `with_metadata`、时间戳小数位数 `2` 或 `3` 位），保持界面简洁、默认与现状一致。
