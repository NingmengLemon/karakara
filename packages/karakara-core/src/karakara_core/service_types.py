"""对齐服务的公共数据类型与阶段名。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from lemony_lrc_parser import Lyrics

from karakara_core.cancel import CancelToken
from karakara_core.capability import LangCode
from karakara_core.pipeline import ExistingBywordPolicy
from karakara_core.preprocess import AudioPreprocessConfig
from karakara_core.reports import ProgressCallback, RunReport
from karakara_core.trim import TailTrimConfig
from karakara_core.utils.metadata import MetadataFilter

#: 进度事件里的阶段名。与设计稿 job 状态的 stage 取值一致。
STAGE_SEPARATING = "separating"
STAGE_PREPROCESSING = "preprocessing"
STAGE_OFFSET = "offset"
STAGE_ALIGNING = "aligning"
STAGE_DONE = "done"

#: 流水线阶段的固定顺序，方便调用方校验/渲染。
PIPELINE_STAGES = (
    STAGE_SEPARATING,
    STAGE_PREPROCESSING,
    STAGE_OFFSET,
    STAGE_ALIGNING,
    STAGE_DONE,
)


@dataclass(frozen=True)
class AlignOptions:
    """一次对齐的全部输入选项。

    默认值与现有 CLI 一致：不偏移、不自动估计、活动度阈值 0.01、
    既有逐字行重新对齐、不细分零长度、不裁剪行尾、预处理开启归一化与颤音抑制。

    Attributes:
        aligner_language: 送给对齐器的语言；``"auto"`` 按整首歌判定。
        target_lang: 只对齐该语言的行，其余行原样保留。
        only_lines: 只对齐这些 0-based 行号；其余行原样保留。``None`` 表示全部。
        ja_granularity: 日文片段粒度；``None`` 表示调用方未指定（CLI 会先解析成后端
            默认值，服务层原样透传）。
        offset_ms: **手动**全局偏移（ms）；``None`` 表示不偏移。
        estimate_offset: 是否自动估计偏移；与 ``offset_ms`` 互斥。
        min_vocal_activity: 低于该归一化活动度的行不对齐；``0`` 表示关闭。
        existing_byword_policy: 已有逐字标签的行的处理方式。
        refine_collapsed_words: 是否把零长度单元摊进其后的空隙。
        trim_line_tail: 行尾裁剪配置；``None`` 表示关闭。
        preprocess: 预处理配置。
        metadata_filter: 元数据行过滤器；``None`` 表示不过滤。
        dump_dir: 调试音频导出目录。
        separate_work_dir: 分离中间产物目录；``None`` 用系统临时目录。
        aligner_backend: 对齐后端名，仅写入报告（服务层不负责构造客户端）。
        separator_backend: 分离后端名，仅写入报告。
        separator_model: 分离模型名，写入报告的 ``model`` 字段。
    """

    aligner_language: Literal["auto"] | LangCode = "auto"
    target_lang: LangCode | None = None
    only_lines: tuple[int, ...] | None = None
    ja_granularity: str | None = None
    offset_ms: float | None = None
    estimate_offset: bool = False
    min_vocal_activity: float = 0.01
    existing_byword_policy: ExistingBywordPolicy = "realign"
    refine_collapsed_words: bool = False
    trim_line_tail: TailTrimConfig | None = None
    preprocess: AudioPreprocessConfig = field(default_factory=AudioPreprocessConfig)
    metadata_filter: MetadataFilter | None = None
    dump_dir: str | Path | None = None
    separate_work_dir: str | Path | None = None
    aligner_backend: str | None = None
    separator_backend: str | None = None
    separator_model: str | None = None


@dataclass(frozen=True)
class AlignResult:
    """一次对齐的返回值。

    Attributes:
        lyrics: 对齐后的歌词。core 不负责写盘；调用方自己决定输出路径与格式。
        report: 整次运行的结构化报告。
        vocals_path: 调用方传入的 ``vocals`` 路径；本次分离出来的临时人声轨在读入后
            即删除，因此不会出现在这里。
        duration_ms: 人声轨时长（毫秒）。
    """

    lyrics: Lyrics
    report: RunReport
    vocals_path: Path | None = None
    duration_ms: float = 0.0


class AlignService(Protocol):
    """批处理只依赖这一个方法：测试替身与 engine 适配器都能满足它。"""

    def align(
        self,
        audio: str | Path,
        lyrics: Lyrics,
        *,
        options: AlignOptions | None = None,
        progress: ProgressCallback | None = None,
        cancel: CancelToken | None = None,
        vocals: str | Path | None = None,
    ) -> AlignResult: ...
