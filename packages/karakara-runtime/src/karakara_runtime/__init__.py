"""``karakara_runtime``：核心与 worker 共用的底座。

三块内容，都是「两边都要用、又都不想各写一份」的东西：

* :mod:`karakara_runtime.paths` —— 仓库内文件定位（worker 目录、模型目录、配置文件）
* :mod:`karakara_runtime.logging` —— 诊断日志配置（主进程与 worker 共用同一套格式）
* :mod:`karakara_runtime.protocol` —— 分离 worker 的行分隔 JSON 协议服务端

为什么单独一个包：worker 跑在自己的环境里（torch / onnxruntime / qwen-asr），装不下整个
核心栈（`karakara-core` + `karakara-cli`；它的 numpy 版本诉求与分离侧相反），但它们确实
要跟主程序共用这套约定。
这个包**只有标准库**，装进任何一个环境都不增加负担。
"""

from __future__ import annotations

__all__ = ["logging", "paths", "protocol"]
