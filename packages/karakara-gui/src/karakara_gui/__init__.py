"""``karakara_gui``：与 CLI 并列的图形工具（人工对照波形与歌词调偏移）。

它是**独立的发行版**（`packages/karakara-gui`），依赖 `karakara-core` / `karakara-cli` /
`karakara-runtime`，导入名单独用 ``karakara_gui``，不占核心包的子目录（多个发行版各往
同一个导入名里塞东西会让 editable 安装互相打架）。

子模块分工：

* :mod:`karakara_gui.peaks` —— 波形包络与「时间 ↔ 像素」聚合（纯 numpy，可测）
* :mod:`karakara_gui.lrctext` —— 文本级时间戳平移（原地写回的地基，可测）
* :mod:`karakara_gui.session` —— 会话状态、音频载入、安全写回（不 import GUI 库）
* :mod:`karakara_gui.player` —— 可选的声音播放（``sounddevice``，缺了也能用）
* :mod:`karakara_gui.app` —— tkinter 界面
* :mod:`karakara_gui.cli` —— 命令行入口（``karakara-gui``）

依赖边界：``tkinter`` 是标准库，``sounddevice`` 是可选的 ``playback`` extra
（开发时用仓库根的 ``uv run --group gui karakara-gui ...``），核心的依赖闭包不受影响。
"""

from __future__ import annotations

from karakara_gui.session import AudioTrack, LineView, OffsetSession, SaveReport

__all__ = ["AudioTrack", "LineView", "OffsetSession", "SaveReport"]
