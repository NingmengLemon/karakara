"""karakara 的 Demucs 人声分离 worker。

它是一个**独立的 uv project**（不是 workspace 成员）：torch 不该进根环境，而它与
audio-separator 那个 worker 的 numpy 诉求还相反。父进程用
``uv --project <本目录> run python -m karakara_sep_demucs`` 把它作为 HTTP 计算节点
拉起，协议见 `karakara_runtime.node` 与 `karakara_sep_demucs.server`。
"""

from __future__ import annotations

__all__ = ["backend"]
