"""计算能力的传输适配器。

这里只放 HTTP 客户端与节点拉起的实现细节；业务层只依赖
:mod:`karakara_core.capability` 中的协议。
"""

from .aligner_http import AlignerProtocolError, HttpAligner, extract_words
from .aligner_http_client import (
    AlignedWordPayload,
    AlignResponsePayload,
    HttpAlignerClient,
)
from .aligner_local import SubprocessAligner
from .registry import DefaultRegistry
from .separator_http import SubprocessStemSeparator
from .separator_http_client import HttpSeparator

__all__ = [
    "AlignResponsePayload",
    "AlignedWordPayload",
    "AlignerProtocolError",
    "DefaultRegistry",
    "HttpAligner",
    "HttpAlignerClient",
    "HttpSeparator",
    "SubprocessAligner",
    "SubprocessStemSeparator",
    "extract_words",
]
