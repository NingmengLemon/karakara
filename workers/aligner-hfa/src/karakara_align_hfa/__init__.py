"""karakara 的 HubertFA 对齐服务。

它是一个**独立的 uv project**（不是 workspace 成员）：onnxruntime / librosa<0.10 /
numpy<2 这一套不该进根环境。父进程（或人）用
``uv --project <本目录> run python -m karakara_align_hfa --preload`` 起它，
契约见 `docs/current/aligner.md`。

模块分工：

* :mod:`karakara_align_hfa.languages` —— G2P（纯函数，最该测的那部分）
* :mod:`karakara_align_hfa.units` —— TextGrid → 行文本的单元
* :mod:`karakara_align_hfa.inference` —— 模型加载与单片段推理
* :mod:`karakara_align_hfa.server` —— `/v1/align` 的 HTTP 服务
* :mod:`karakara_align_hfa.paths` —— 模型与上游代码在仓库里的位置
"""

from __future__ import annotations

__all__ = ["inference", "languages", "paths", "server", "units"]
