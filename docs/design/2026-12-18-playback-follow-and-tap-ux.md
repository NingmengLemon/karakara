# 播放跟随模式与 Text Draft 交互改进（Draft）

状态：Draft（记录实测问题与已确认方向，待后续实现）。

## 1. 播放跟随模式（三档可选）

替代当前单一且不可关闭的自动翻页逻辑，提供三种可切换模式（工具栏/视图菜单快捷切换 + 首选项持久化）：

1. **关闭（Off）**：完全禁用播放时的自动翻页与自动滚动，视窗完全由用户控制。
2. **自动翻页（Page）**：
   - 游标自然播放越过右边界时翻页到 `auto_page_anchor`。
   - 修复当前“拖动轨道视图时偶发未到尽头就翻页/抖动”的问题：中键平移/滚轮滚动期间暂停自动翻页，避免 33ms `_tick()` 在拖动瞬间把视窗强行拽回。
3. **实时跟随（Follow / Continuous）**：
   - 点击播放时记录当前游标在视窗内的相对位置（**不强制置中**，保持起播前用户摆好的游标位置）。
   - 播放推进时保持游标在屏幕上的位置不动，让轨道相对游标平滑滚动；到达时间轴最右端（`_view_duration()`）后停止滚轨、改为游标正常向前走到尽头。
   - 播放中进行**中键拖动**时，实时更新游标在视窗内的目标相对位置，松开后从新的相对位置继续平滑跟随。

## 2. Text Draft 窗口快捷键与焦点冲突

- **现象**：Text Draft 窗口打开并获得焦点时，按 `Space` 无法稳定控制主窗口播放/暂停（按钮获得焦点后会吃掉 `Space` 触发点击，且子窗口未统一转发播放控制）；与打点键容易冲突。
- **改进方向**：
  - 明确隔离“播放/暂停”与“打点前进”两类快捷键（例如 `Space` 在主窗口与 Text Draft 窗口统一只做播放/暂停；打点键默认 `Return` 或由用户重设，且禁止与播放键冲突）。
  - Text Draft 内的普通按钮设 `NoFocus`（或仅列表/输入控件接焦点），避免点完按钮后 `Space`/`Return` 被按钮截胡。

## 3. Text Draft 的 `Align Draft...` 按钮不可点击问题

- **已定位根因**（`app/src/karakara_app/ui/tap_workspace.py:196-209`）：
  - `btn_align` 的启用条件要求当前歌词轨已绑定叶子音频轨（`self._audio_track() is not None`）。新导入音频或新建歌词轨时，若未提前在 `Track Properties` 或 `Align All...` 中完成绑定，`align_audio_track_id` 为 `None`，导致按钮直接置灰（原因仅藏在 tooltip 中，且不像 `Align All...` 那样在点击时弹窗引导绑定）。
  - 另一触发条件是草稿已有部分锚点但未构成有效未打点缺口（`all_unanchored or bool(self._gap_specs())` 为假）。
- **改进方向**：
  - 只要工程存在可用的叶子音频轨且草稿有可对齐内容，就允许点击 `Align Draft...`；未绑定时复用主窗口的音频绑定选择逻辑，直接引导绑定并继续对齐。
  - 若仍不可对齐，在界面提示文字中直接说明具体原因，而不仅藏在灰按钮 tooltip 中。

## 4. Fill 时最后一个 anchor 的行变成 1ms（视觉零宽）

- **已定位根因**（与第 3 项同源）：
  - `TapWorkspace._audio_end_ms()`（`app/src/karakara_app/ui/tap_workspace.py:323-329`）只查 `self.track.align_audio_track_id`；歌词轨未绑定音频轨时直接返回 `0.0`（不像 `_update_preview()` 那样回退到 `project.duration_ms()`）。
  - `draft_to_lyric_lines()`（`app/src/karakara_app/model.py:1396`）据此把最后一行终点算成 `max(start + 1.0, 0.0)`，导致 Fill 出来的最后一行只有 `1ms` 宽（时间轴上缩成一条 `1px` 细线，看起来像零宽）。
- **改进方向**：
  - `_audio_end_ms()` 在未绑定 `align_audio_track_id` 时回退到主音频轨/工程音频总时长（若完全无音频也给合理默认时长，而非 `1ms`）。

