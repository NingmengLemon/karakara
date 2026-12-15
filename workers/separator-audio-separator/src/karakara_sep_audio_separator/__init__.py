"""karakara 的 audio-separator 人声分离 worker。

它是一个**独立的 uv project**（不是 workspace 成员）：numpy 的诉求与 demucs 那个 worker
相反，而 workspace 只有一份 lockfile 与一个 `.venv`。父进程用
``uv --project <本目录> run python -m karakara_sep_audio_separator`` 拉起它，
协议见 `karakara_runtime.node` 与 `karakara_sep_audio_separator.server`（与 demucs 版相同）。
"""

from __future__ import annotations

__all__ = ["backend"]
