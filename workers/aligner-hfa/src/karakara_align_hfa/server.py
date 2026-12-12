"""`/align` 的 HTTP 服务：HubertFA 后端。

契约：单文件返回对象、多文件返回数组、`language` 同时接受名字与短代码。客户端与
服务端的表单字段漂移由
``packages/karakara-core/tests/test_aligner_backends.py`` 机械检查。

服务不持有模型状态：推理在 :mod:`karakara_align_hfa.inference` 里，模型常驻在那里。
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from karakara_align_hfa.inference import align_one
from karakara_align_hfa.languages import (
    DEFAULT_JA_GRANULARITY,
    JA_GRANULARITIES,
    LANGUAGE_ALIASES,
    LanguageError,
)

logger = logging.getLogger("karakara.align_hfa.server")

DEFAULT_HOST = "127.0.0.1"
#: 固定 8788，避开引擎的 8790 与旧服务端口。
DEFAULT_PORT = 8788

app = FastAPI(title="HubertFA Aligner Service", version="1.0.0")


class AlignedWord(BaseModel):
    text: str
    start_time: float
    end_time: float


class AlignResponse(BaseModel):
    words: list[AlignedWord]


def _normalise_list(value: list[str] | str, count: int, field: str) -> list[str]:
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
        "Chinese", description="语言 (Chinese/Japanese/English 或 zh/ja/en)"
    ),
    ja_granularity: str = Form(
        DEFAULT_JA_GRANULARITY,
        description=(
            f"日文的片段粒度（{'/'.join(JA_GRANULARITIES)}；其他语言忽略此字段）"
        ),
    ),
) -> list[AlignResponse] | AlignResponse:
    """对音频和文本做强制对齐，返回逐单元的 `(text, start, end)`。

     单文件返回对象，多文件返回数组。`language` 既接受 ``Chinese`` 这类名字，
    也接受 ``zh`` 这类短代码。

     `ja_granularity="char"` 把日文片段从 pykakasi 的分词细到**字符**：模型给的是
    モーラ级区间，这里只改「把モーラ归回哪一段」。``.lab`` 不变，所以对齐结果与耗时
     与 `word` 完全相同，只是产物里的单元更多、更细。
    """
    audios = audio if isinstance(audio, list) else [audio]
    is_batch = len(audios) > 1
    texts = _normalise_list(text, len(audios), "text")
    raw_languages = _normalise_list(language, len(audios), "language")
    if ja_granularity not in JA_GRANULARITIES:
        raise HTTPException(
            status_code=400,
            detail=(
                f"未知的日文粒度 {ja_granularity!r}；可用: {list(JA_GRANULARITIES)}"
            ),
        )

    languages = []
    for item in raw_languages:
        key = LANGUAGE_ALIASES.get(item.strip().lower())
        if key is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"HubertFA 不支持的语言 {item!r}；"
                    f"可用: {sorted(set(LANGUAGE_ALIASES.values()))}"
                ),
            )
        languages.append(key)

    responses: list[AlignResponse] = []
    for item, line_text, lang in zip(audios, texts, languages, strict=True):
        try:
            units = align_one(
                item.file.read(), line_text, lang, ja_granularity=ja_granularity
            )
        except HTTPException:
            raise
        except LanguageError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("对齐失败")
            raise HTTPException(
                status_code=500, detail=f"{type(exc).__name__}: {exc}"
            ) from exc
        responses.append(
            AlignResponse(
                words=[
                    AlignedWord(
                        text=chunk_text,
                        start_time=round(start / 1000.0, 4),
                        end_time=round(end / 1000.0, 4),
                    )
                    for chunk_text, start, end in units
                ]
            )
        )
    if not responses:
        raise HTTPException(status_code=500, detail="对齐器没有返回任何结果")
    return responses if is_batch else responses[0]


def _supported_languages() -> list[str]:
    return sorted(set(LANGUAGE_ALIASES.values()))


@app.get("/supported_languages")
async def supported_languages() -> list[str]:
    """本服务能处理的语言（短代码）。

    返回的是**短代码**，即 ``LANGUAGE_ALIASES`` 的值域。主程序侧的语言能力登记表
    与此处的漂移由 ``packages/karakara-core/tests/test_aligner_backends.py`` 机械检查。
    这个端点不碰推理，保持 ``async``，不会和 ``/align`` 抢线程池。
    """
    return _supported_languages()


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
