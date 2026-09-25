"""karakara 的 Qwen3-ForcedAligner 对齐服务。

它是一个**独立的 uv project**（不是 workspace 成员）：qwen-asr + torch 这一套不该进根
环境，而且它比 hfa 那个后端慢一个数量级、零长度单元也多（80ms 帧移），所以默认不用它。
契约与 hfa 服务逐字一致，见 `docs/current/aligner.md`。
"""

from __future__ import annotations

__all__ = ["server"]
