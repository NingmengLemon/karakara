"""分离 worker 的行分隔 JSON 协议：服务端（客户端在 `karakara_core.separator.subprocess`）。

```
请求  {"id": 1, "cmd": "separate", "audio": "<abs>", "dest_dir": "<abs>",
       "stems": ["vocals"], "model": "...", "device": "cuda:0", "model_dir": "<abs>"}
      {"id": 2, "cmd": "info", "model_dir": "<abs>"}
      {"id": 3, "cmd": "shutdown"}
响应  {"id": 1, "ok": true, "stems": {"vocals": "<abs>"}, "samplerate": 44100,
       "elapsed_s": 12.3, "model": "...", "device": "cuda:0"}
      {"id": 1, "ok": false, "error": "<message>"}
```

几条契约（改这里之前先读 ``docs/current/pipeline.md``）：

* **stdout 只允许出现协议 JSON。** 处理请求期间会把 stdout 临时重定向到 stderr，
  免得第三方库乱打印污染通道；客户端对非 JSON 行也会告警跳过。
* **单条请求失败不会杀掉 worker。** ``SystemExit`` 也要拦下来转成 ``ok: false``
  （demucs 缺 ``diffq`` 时会 ``sys.exit(1)``，而 ``SystemExit`` 继承自 ``BaseException``，
  ``except Exception`` 抓不到它）。批量处理时一首歌不能拖垮整批。
* **退出走 ``shutdown`` 或 stdin EOF**，不依赖杀进程。

这一段以前在两个分离 worker 里各写一份（连注释都差不多），现在抽到这里：协议是客户端与
服务端之间的契约，多一份副本就多一个漂移点。
"""

from __future__ import annotations

import contextlib
import json
import logging
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

logger = logging.getLogger("karakara.worker.protocol")

#: 处理一条请求：请求对象 → 响应体（``ok`` 之外的字段由各后端决定）。
Handler = Callable[[dict[str, Any]], dict[str, Any]]


@runtime_checkable
class SeparatorBackend(Protocol):
    """两个分离后端要实现的东西。

    只有两个方法：协议循环、计时、字段校验、错误兜底都在 :func:`separator_handler` 里，
    后端只关心「怎么分离」和「怎么自报家门」。
    """

    def info(self, model_dir: str | None) -> dict[str, Any]:
        """后端信息（名字、可用模型、设备等）。"""
        ...

    def separate(
        self,
        *,
        audio: Path,
        dest_dir: Path,
        stems: list[str] | None,
        model: str | None,
        device: str | None,
        model_dir: str | None,
    ) -> dict[str, Any]:
        """分离一条音频，返回 ``{"stems": {...}, "samplerate": int, ...}``。"""
        ...


def write_response(payload: dict[str, Any]) -> None:
    """把一条响应写到协议通道（stdout），一行一个 JSON 对象。"""
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def separator_handler(
    backend: SeparatorBackend,
    *,
    extra: Mapping[str, Callable[[dict[str, Any]], dict[str, Any]]] | None = None,
) -> Handler:
    """把后端包成协议处理器。

    Args:
        backend: 具体的分离后端。
        extra: 额外的命令（``cmd`` → 处理函数）。``audio-separator`` 用它接
            ``list_models``；不给就是「未知命令」。
    """
    extras = dict(extra or {})

    def handle(request: dict[str, Any]) -> dict[str, Any]:
        cmd = request.get("cmd")
        if cmd == "shutdown":
            return {"ok": True, "shutdown": True}
        if cmd == "info":
            return {"ok": True, **backend.info(request.get("model_dir"))}
        if cmd in extras:
            return {"ok": True, **extras[cmd](request)}
        if cmd != "separate":
            return {"ok": False, "error": f"未知命令: {cmd!r}"}

        audio = request.get("audio")
        dest_dir = request.get("dest_dir")
        if not audio or not dest_dir:
            return {"ok": False, "error": "separate 需要 audio 与 dest_dir"}

        stems = request.get("stems")
        if stems is not None and not isinstance(stems, list):
            return {"ok": False, "error": "stems 必须是字符串数组或省略"}

        started = time.perf_counter()
        result = backend.separate(
            audio=Path(str(audio)),
            dest_dir=Path(str(dest_dir)),
            stems=[str(s) for s in stems] if stems else None,
            model=request.get("model"),
            device=request.get("device"),
            model_dir=request.get("model_dir"),
        )
        result["elapsed_s"] = round(time.perf_counter() - started, 3)
        # 请求参数与耗时：`-v` 至少要能回答「这一条为什么慢、实际用的哪个模型 / 设备」。
        logger.debug(
            "separated %s -> %s (model=%s device=%s) in %.1fs",
            Path(str(audio)).name,
            dest_dir,
            result.get("model"),
            result.get("device"),
            result["elapsed_s"],
        )
        return {"ok": True, **result}

    return handle


def serve(
    handler: Handler,
    *,
    label: str,
    lines: Iterator[str] | None = None,
) -> int:
    """读 stdin 的逐行请求、逐条回应，直到 ``shutdown`` 或 EOF。

    Args:
        handler: 单条请求的处理函数（见 :func:`separator_handler`）。
        label: 启动/退出日志里的名字（``"demucs separator worker"``）。
        lines: 请求来源；``None`` 表示 ``sys.stdin``（测试会喂一个列表）。
    """
    logger.info("%s ready, waiting for requests on stdin", label)
    for raw in sys.stdin if lines is None else lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            request = json.loads(raw)
        except json.JSONDecodeError as exc:
            write_response({"id": None, "ok": False, "error": f"非法 JSON: {exc}"})
            continue
        if not isinstance(request, dict):
            write_response({"id": None, "ok": False, "error": "请求必须是 JSON 对象"})
            continue

        request_id = request.get("id")
        try:
            # 把任何往 stdout 的输出赶去 stderr，保证协议通道纯净
            with contextlib.redirect_stdout(sys.stderr):
                response = handler(request)
        except SystemExit as exc:
            # 依赖里有人用 sys.exit() 报错（例如 demucs 发现缺 diffq 时）。
            # SystemExit 继承自 BaseException，``except Exception`` 抓不到它，
            # 那样 worker 会直接死掉、父进程只能看到「提前退出」。
            logger.error("依赖以 SystemExit 终止了本次请求: %s", exc)
            write_response(
                {
                    "id": request_id,
                    "ok": False,
                    "error": f"依赖调用了 sys.exit({exc.code!r})，"
                    f"请检查 worker 环境的依赖是否完整",
                }
            )
            continue
        except Exception as exc:
            # 单条请求失败不能让 worker 退出，否则批量处理时一首歌会拖垮整批
            logger.exception("处理请求失败: %s", request.get("cmd"))
            write_response(
                {
                    "id": request_id,
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            continue

        shutdown = bool(response.pop("shutdown", False))
        write_response({"id": request_id, **response})
        if shutdown:
            logger.info("收到 shutdown，退出")
            break

    logger.info("stdin 已关闭，退出")
    return 0
