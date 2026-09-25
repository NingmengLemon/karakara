# /// script
# requires-python = "==3.12.*"
# dependencies = [
#     "fastapi>=0.135.3",
#     "pydantic>=2.12.4",
#     "python-multipart>=0.0.20",
#     "qwen-asr>=0.0.6",
#     "torch>=2.9.0",
#     "uvicorn>=0.35.0",
# ]
#
# # PyTorch 的 CUDA 索引。**torch 必须显式列在上面**：它在 qwen-asr 里只是间接
# # 依赖，而 [tool.uv.sources] 只对直接依赖生效；不给它建索引的话 torch 会从 PyPI
# # 解析到 CPU 版，于是 GPU 机器上也在 CPU 上跑，不看日志根本发现不了
# # （worker 侧 scripts/separator_worker.py 是同样的写法）。
# # 换 CUDA 版本只需改 url；只用 CPU 则把这两段一起删掉、并去掉上面的 torch。
# [[tool.uv.index]]
# name = "pytorch_cu130"
# url = "https://download.pytorch.org/whl/cu130"
# explicit = true
#
# [tool.uv.sources]
# torch = { index = "pytorch_cu130" }
# ///
"""Qwen3-ForcedAligner HTTP 服务（由主程序按 ``--aligner-url`` 调用）。

启动::

    uv run --script scripts/qwen3aligner_server.py                  # 127.0.0.1:8787
    uv run --script scripts/qwen3aligner_server.py --port 9000
    uv run --script scripts/qwen3aligner_server.py --host 0.0.0.0   # 跨机（服务无鉴权！）

默认监听地址与 ``main.py --aligner-url`` 的默认值一致（8787），因此从仓库根目录
按上面第一条命令启动后，主程序不需要任何额外参数。

**响应形状是这份契约的一部分**：``Q3FAClient`` 读的是 ``response["words"]``，所以

* 单个文件 → 返回**对象** ``{"words": [...]}``
* 多个文件 → 返回**数组** ``[{"words": [...]}, ...]``

``is_batch`` 必须按**实际收到的文件数**判断，而不能按形参的运行时类型判断：
FastAPI 对 ``list[UploadFile] | UploadFile`` 这种联合类型，对单个上传也会走 list
分支（实测），于是单文件请求拿到数组响应，客户端随即抛
``TypeError: list indices must be integers or slices, not str``；主程序那边则表现为
「每一行都对齐失败、退出码却为 0」的静默失效。
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import threading
import time
from pathlib import Path

import torch
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from karakara_runtime.paths import repo_root
from pydantic import BaseModel
from qwen_asr import Qwen3ForcedAligner

logger = logging.getLogger("karakara.align_qwen3")

#: 模型位置按**仓库根**定位（`models/` 不进仓库）：从别的目录启动也能找到，
#: 而不是去找 model 目录旁边那个不存在的同级目录。
MODEL_PATH = repo_root() / "models" / "aligner" / "Qwen3-ForcedAligner-0.6B"

#: 与 karakara CLI 的 --aligner-url 默认值保持一致。
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787

# ── FastAPI 应用 ────────────────────────────────────────────
app = FastAPI(title="Qwen3-ForcedAligner Service", version="1.1.0")


class AlignedWord(BaseModel):
    text: str
    start_time: float
    end_time: float


class AlignResponse(BaseModel):
    words: list[AlignedWord]


#: 由 ``main()`` 填充；模块级持有以便整个进程复用同一个模型实例。
_aligner: Qwen3ForcedAligner | None = None

#: 推理锁。见 ``align()`` 的 docstring：端点跑在线程池里，但推理本身要串行。
_INFERENCE_LOCK = threading.Lock()


def current_aligner() -> Qwen3ForcedAligner:
    """取出已加载的模型；尚未就绪时返回 503 而不是 AttributeError。"""
    if _aligner is None:
        raise HTTPException(status_code=503, detail="模型尚未加载完成")
    return _aligner


def _normalise_list(value: list[str] | str, count: int, field: str) -> list[str]:
    """把表单字段规范成长度等于 ``count`` 的列表。

    单个值会被广播；长度既不是 1 也不是 ``count`` 时直接报 400，而不是让两个
    长度错位的列表在模型里静默对上错的行。
    """
    values = value if isinstance(value, list) else [value]
    if len(values) == 1:
        return values * count
    if len(values) != count:
        raise HTTPException(
            status_code=400,
            detail=f"{field} 的数量({len(values)})与音频数量({count})不匹配",
        )
    return values


@app.post("/align", response_model=list[AlignResponse] | AlignResponse)
def align(
    audio: list[UploadFile] | UploadFile = File(
        ..., description="音频文件 (wav/mp3/flac/m4a)"
    ),
    text: list[str] | str = Form(..., description="与音频对应的参考文本"),
    language: list[str] | str = Form(
        "Chinese", description="语言 (Chinese/English/French/German/...)"
    ),
    ja_granularity: str = Form(
        "word",
        description=(
            "只为与 hfa 服务保持同一套表单字段而存在；本后端的粒度由模型自己决定，"
            "只接受默认值 word"
        ),
    ),
) -> list[AlignResponse] | AlignResponse:
    """对音频和文本进行强制对齐，返回逐词时间戳。支持单样本和批量对齐。

    刻意写成**同步** ``def``：推理是阻塞的，写成 ``async def`` 会在事件循环里直接
    跑完整个生成过程，于是（实测）一个卡住或异常耗时的请求会把 ``/health`` 和所有
    后续请求一起堵死，客户端超时断开后服务端还在算，最后连监听套接字都一起废掉。
    同步端点由 FastAPI 丢进线程池执行，事件循环保持可用。

    ``ja_granularity`` 在本后端**没有对应概念**：Qwen3-ForcedAligner 直接吃文本、
    自己决定切成什么单元，没有 G2P 这一层可以调。它之所以出现在签名里，是为了让
    客户端对两个后端发**同一套**表单字段。非默认值会明确报 400 而不是被静默忽略，
    否则用户会以为拿到了逐字产物、实际拿到的还是模型自己的粒度。
    """
    if ja_granularity != "word":
        raise HTTPException(
            status_code=400,
            detail=(
                f"qwen3 后端不支持 ja_granularity={ja_granularity!r}："
                f"它的片段粒度由模型决定，没有 G2P 层可调。"
                f"需要逐字日文请用 hfa 后端（--aligner-backend hfa）"
            ),
        )
    audios = audio if isinstance(audio, list) else [audio]
    # 契约：只有真的收到多个文件才算批量（详见模块 docstring）。
    is_batch = len(audios) > 1
    texts = _normalise_list(text, len(audios), "text")
    languages = _normalise_list(language, len(audios), "language")
    started = time.perf_counter()

    tmp_paths: list[str] = []
    try:
        for item in audios:
            suffix = Path(item.filename or "audio.wav").suffix
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                shutil.copyfileobj(item.file, tmp)
                tmp_paths.append(tmp.name)

        try:
            # 模型推理串行化：GPU 上并发推理只会互相抢显存，而主程序本来就是
            # 逐行调用。锁住它，同时保留事件循环/线程池对其他请求（如 /health）的响应。
            with _INFERENCE_LOCK:
                results = current_aligner().align(
                    # 上游的签名是 `Union[AudioLike, List[AudioLike]]`，而 list 是不变的：
                    # 传 `list[str]` 严格来说不满足 `list[AudioLike]`（虽然运行时没问题）。
                    # 上游本该写成 Sequence，这里只抑制这一处。
                    audio=tmp_paths,  # ty: ignore[invalid-argument-type]
                    text=texts,
                    language=languages,
                )
        except HTTPException:
            raise
        except Exception as exc:
            # 统一转成可读的 500（BLE001 不报这里，因为异常被重新抛出）
            logger.exception("对齐失败")
            raise HTTPException(
                status_code=500, detail=f"{type(exc).__name__}: {exc}"
            ) from exc

        responses = [
            AlignResponse(
                words=[
                    AlignedWord(
                        text=word.text,
                        start_time=round(word.start_time, 4),
                        end_time=round(word.end_time, 4),
                    )
                    for word in result
                ]
            )
            for result in results
        ]
        if not responses:
            raise HTTPException(status_code=500, detail="对齐器没有返回任何结果")

        # 每次请求的耗时与规模。这一行是「服务是不是越跑越慢」的直接证据，
        # 出问题时不至于只能靠猜（实测过一例，见 docs/records/）。
        logger.debug(
            "aligned %d clip(s), %d char(s) -> %d word(s) in %.0fms (language=%s)",
            len(audios),
            sum(len(t) for t in texts),
            sum(len(r.words) for r in responses),
            (time.perf_counter() - started) * 1000,
            ",".join(languages),
        )

        # 契约要点：单文件返回对象，多文件返回数组。
        return responses if is_batch else responses[0]
    finally:
        for path in tmp_paths:
            Path(path).unlink(missing_ok=True)


@app.get("/supported_languages")
async def supported_languages() -> list[str] | None:
    """获取模型支持的语言列表。"""
    model = current_aligner()
    if hasattr(model, "get_supported_languages"):
        return model.get_supported_languages()
    return None


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


def _pick_device(requested: str | None) -> str:
    """决定推理设备，并且**不静默降级**到 CPU。"""
    available = bool(torch.cuda.is_available())
    if requested is not None:
        if requested.startswith("cuda") and not available:
            raise SystemExit(
                f"指定了 {requested}，但当前 torch 看不到 CUDA："
                f"torch={torch.__version__}, cuda_build={torch.version.cuda}"
            )
        return requested
    if available:
        return "cuda:0"
    # 与 separator_worker 同样的坑：worker/服务各自跑在独立环境里，torch 从 PyPI
    # 解析时会拿到 CPU 版，GPU 机器上也会悄悄跑在 CPU 上。
    logger.warning(
        "CUDA 不可用，对齐将在 CPU 上运行（会慢很多）。当前 torch=%s。"
        "若要用 GPU，请在 workers/aligner-qwen3/pyproject.toml 里加入 "
        '\'[[tool.uv.index]] name="pytorch_cu130" '
        'url="https://download.pytorch.org/whl/cu130" explicit=true\' 与 '
        "'[tool.uv.sources] torch = { index = \"pytorch_cu130\" }'，"
        "然后 uv lock 重建环境。",
        torch.__version__,
    )
    return "cpu"
