"""一次对齐的结构化结果：进度事件与逐行/整次运行报告。

core 不再把日志当接口：跑出了什么、哪一行为什么没对齐、产物里有多少零长度单元，
都从这些 dataclass 里拿。字段对应
``docs/design/2026-12-08-engine-app-refactor.md`` §9.1，外观固定、可被 engine 的
pydantic 模型或 app 直接映射。

类型刻意保持简单（标准库 dataclass + 内建容器），因为 core 不依赖 pydantic；
需要序列化的调用方自己映射。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

#: 一行在一次运行里的结局。
#:
#: * ``aligned``  —— 送进对齐器并拿到了可用的词级结果；
#: * ``preserved``—— 按策略/内容原样保留（空行、元数据行、语言不符、既有逐字行）；
#: * ``skipped``  —— 因音频窗口/活动度条件不送对齐器（越界、区间非法、人声太少）；
#: * ``failed``   —— 送进对齐器但没有可用的词级结果，该行原样保留。
LineStatus = Literal["aligned", "preserved", "skipped", "failed"]


@dataclass(frozen=True)
class ProgressEvent:
    """流水线的一个进度点。

    ``current``/``total`` 是**该 stage 内**的计数，调用方不要跨 stage 比较。
    逐行对齐时 ``line_index``/``line_text`` 指向刚处理完的那一行；阶段边界事件
    的这两个字段为 ``None``。
    """

    stage: str
    current: int
    total: int
    message: str = ""
    line_index: int | None = None
    line_text: str | None = None


#: 进度回调：core 在每个阶段边界与每处理完一行时调用一次。
ProgressCallback = Callable[[ProgressEvent], None]


@dataclass(frozen=True)
class LineReport:
    """一行歌词的结局与质量数据。

    Attributes:
        index: 行号（从 0 开始，与输入 LRC 的行顺序一致）。
        text: 该行的纯文本。
        status: 见 :data:`LineStatus`。
        reason: 未对齐时的原因代码；``aligned`` 行为 ``None``。取值包括
            ``empty`` / ``existing-byword`` / ``target-language`` / ``metadata`` /
            ``invalid-segment`` / ``out-of-bounds`` / ``low-vocal-activity`` /
            ``no-word-timing``。
        start_ms: 该行起点（应用偏移之后的最终时间轴）。
        end_ms: 该行终点；没有显式行尾且不是最后一行时为 ``None``。
        units: 对齐器返回的单元数（``position`` 非空的才计数）。
        zero_length: 其中 ``start == end`` 的单元数。
        trimmed: 这一行是否真的裁剪了尾部窗口。
        first_token_start: 产物里第一个带显式 ``start`` 的词级时间；没有词级时间时为
            ``None``。
        last_token_end: 产物里最后一个能确定的词级结束时间（末词元的 ``end`` 缺省时
            用行尾补齐）；没有可用时间时为 ``None``。
        coverage: 行窗口被首末词级时间覆盖的比例（0..1）；行窗口或词级时间不完整时
            为 ``None``。
        warnings: 这一行上值得调用方注意的信息（零长度占比过高、尾部裁剪等）。
    """

    index: int
    text: str
    status: LineStatus
    reason: str | None = None
    start_ms: float | None = None
    end_ms: float | None = None
    units: int = 0
    zero_length: int = 0
    trimmed: bool = False
    first_token_start: float | None = None
    last_token_end: float | None = None
    coverage: float | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class RunCounts:
    """整次运行的行/单元计数。

    ``total_lines == aligned + preserved + skipped + failed``；
    ``alignable == attempted + skipped``。
    这里的 ``alignable`` 沿用流水线口径：通过策略过滤、需要对齐的行，包含随后因
    音频窗口/活动度被跳过的那些（``skipped``）。
    """

    total_lines: int = 0
    alignable: int = 0
    attempted: int = 0
    aligned: int = 0
    preserved: int = 0
    skipped: int = 0
    failed: int = 0
    trimmed_lines: int = 0
    units: int = 0
    zero_length: int = 0


@dataclass(frozen=True)
class RunReport:
    """一次对齐运行的完整报告。

    Attributes:
        language: 实际送给对齐器的语言；无法判定且用后端默认值时为 ``None``。
        backend: 对齐后端名（如 ``"hfa"``）；调用方没提供时为 ``None``。
        model: 分离模型名（如 ``"UVR_Demucs_Model_1"``）；未指定时为 ``None``。
        offset_ms: 实际生效的全局偏移（ms）。
        separation_elapsed_s: 人声分离耗时（秒）；调用方直接提供 ``vocals`` 跳过分离
            时为 ``None``。
        counts: 整次运行的计数。
        lines: 逐行报告，顺序与输入歌词一致。
        artifacts: 运行产生的可定位产物（例如调用方传入的 ``vocals``）。
        error: 失败或取消时的错误信息；成功为 ``None``。
        warnings: 整次运行级别的警告。
    """

    language: str | None = None
    backend: str | None = None
    model: str | None = None
    offset_ms: float = 0.0
    separation_elapsed_s: float | None = None
    counts: RunCounts = field(default_factory=RunCounts)
    lines: tuple[LineReport, ...] = ()
    artifacts: dict[str, str] = field(default_factory=dict)
    error: str | None = None
    warnings: tuple[str, ...] = ()

    @property
    def succeeded(self) -> bool:
        """这次运行是否没有报错。"""
        return self.error is None
