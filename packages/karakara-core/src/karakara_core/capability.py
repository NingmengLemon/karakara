"""计算能力层的业务契约。

这里只声明「主流程需要什么能力」以及跨能力的值类型，不涉及本地拉起、HTTP、
线程池或资源生命周期；那些属于 :mod:`karakara_core.compute` 与
:mod:`karakara_core.adapters`。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Protocol

from karakara_core.typ import NpAudioData, NpAudioSamples
from karakara_core.utils.io import DEFAULT_SAMPLE_RATE


@dataclass
class AlignedWord:
    """一个对齐后的文本单元，时间是相对片段起点的毫秒。"""

    word: str
    position: tuple[int, int] | None = None


#: 本项目内部使用的语言代码（ISO 639-1）。实现负责映射成各自服务的形式。
LangCode = str


class StemSeparator(Protocol):
    """音轨分离能力。

    接口刻意设计为**基于文件**而不是基于内存数组：

    * 分离通常跑在别的进程里（可能是另一个 Python 环境、甚至另一台机器），
      跨进程传整首歌的 float32 数组（一首 4 分钟立体声约 40MB）不划算；
    * 让节点自己解码源文件，可以省掉主进程里那份「解码完立刻交出去」的整首歌副本；
    * 分离结果本来就要落盘，主进程只读回自己需要的那条音轨。
    """

    #: 主进程需要的人声轨名称。实现负责把自家命名映射到这个键。
    VOCAL_STEM_NAME: ClassVar[str] = "vocals"

    def separate(
        self,
        audio_path: str | Path,
        dest_dir: str | Path,
        *,
        stems: Sequence[str] | None = None,
    ) -> dict[str, Path]:
        """分离 ``audio_path`` 并把结果写入 ``dest_dir``。

        Args:
            audio_path: 源音频文件（wav/mp3/flac/m4a 等，由实现负责解码）。
            dest_dir: 输出目录，调用方负责创建与清理。
            stems: 只保留这些音轨名；``None`` 表示实现自行决定。

        Returns:
            音轨名 → 已落盘的音频文件路径。至少包含 :attr:`VOCAL_STEM_NAME`。

        Raises:
            StemSeparationError: 分离失败（节点崩溃、模型缺失、音轨缺失等）。
        """
        ...


class Aligner(Protocol):
    """强制对齐能力：音频片段 + 文本 → 逐单元时间。"""

    def align(
        self,
        audio: NpAudioData | NpAudioSamples,
        text: str,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        *,
        language: LangCode | None = None,
        ja_granularity: str | None = None,
    ) -> list[AlignedWord]:
        """对一段音频与对应文本做强制对齐。

        Args:
            audio: 音频，shape (channels, samples) 或 (samples,)
            text: 与音频对应的参考文本
            sample_rate: 采样率 (Hz)
            language: ISO 639-1 语言代码（如 ``"ja"`` / ``"zh"`` / ``"en"``）。
                ``None`` 表示使用实现自身的默认语言。
            ja_granularity: 日文片段的粒度（``"word"`` / ``"char"``）。``None`` 表示
                不指定，由服务端取自己的默认值。只有带 G2P 层的后端认这个参数，
                其余实现忽略它（``char`` 会拿到服务端的 400）。

        Returns:
            对齐后的词列表；无法确定位置的词其 ``position`` 为 ``None``。
        """
        ...
