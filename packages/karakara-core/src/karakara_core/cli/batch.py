"""批处理：展开 input glob、配对同目录同 stem 的 LRC 与音频，并跑成产物。

这个模块刻意不依赖 ``argparse``：CLI 只负责把参数解成这里的入参，于是
「展开与配对规则」和「跑一组输入」都能被直接测试与复用。
"""

from __future__ import annotations

import gc
import glob
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from karakara_core import loss_report
from karakara_core.service import AlignOptions, AlignResult, AlignService
from karakara_core.utils.lrc import load_lyrics_with_report, save_lyrics_with_report

#: 视为「音频」的后缀。刻意与 README/`--audio` 的说法一致（wav/mp3/flac/m4a）。
AUDIO_SUFFIXES = frozenset({".wav", ".mp3", ".flac", ".m4a"})


@dataclass(frozen=True)
class BatchJob:
    """一组同名歌词与音频的批处理任务。"""

    lyrics_path: Path
    audio_path: Path
    output_path: Path


@dataclass(frozen=True)
class UnpairedLyrics:
    """一个找不到唯一同名音频、因而无法处理的 LRC。"""

    lyrics_path: Path
    reason: str


@dataclass(frozen=True)
class DiscoveryResult:
    """批处理发现的结果：可处理的配对 + 被跳过的 LRC。"""

    jobs: list[BatchJob]
    skipped: list[UnpairedLyrics]


def _expand_lrc_paths(patterns: Sequence[str]) -> list[Path]:
    """展开 glob，只保留普通 LRC 文件（排除已生成的 ``*.kara.lrc``）。"""
    found: dict[Path, None] = {}
    for pattern in patterns:
        for raw in glob.glob(pattern, recursive=True):
            path = Path(raw)
            if not path.is_file():
                continue
            if path.suffix.lower() != ".lrc" or path.stem.endswith(".kara"):
                continue
            found.setdefault(path.resolve(), None)
    return sorted(found)


def _relative_base(lyrics_paths: Sequence[Path]) -> Path | None:
    """所有输入 LRC 的公共父目录；不同盘符等无法求公共路径时返回 None。"""
    if not lyrics_paths:
        return None
    parents = [str(path.parent) for path in lyrics_paths]
    try:
        return Path(os.path.commonpath(parents))
    except ValueError:
        return None


def discover_batch_jobs(
    patterns: Sequence[str],
    output_dir: Path | None = None,
    *,
    strict: bool = False,
) -> DiscoveryResult:
    """展开 input glob，并按同目录、同 stem 配对 LRC/音频。

    已生成的 ``*.kara.lrc`` 会被排除。找不到音频或同名音频不唯一的 LRC 默认
    **跳过并汇总**（``strict=True`` 时抛 ``ValueError``）。输入按解析后的绝对
    路径去重、排序，保证同一组 glob 的发现顺序稳定。

    Args:
        patterns: 命令行给出的 glob 模式（由 Python 递归展开，不依赖 shell 展开）。
        output_dir: 输出根目录；默认与每个输入 LRC 同目录。给出时保留输入相对
            公共父目录的子目录结构。
        strict: 遇到无法唯一配对的 LRC 时直接失败。
    """
    lyrics_paths = _expand_lrc_paths(patterns)
    base = _relative_base(lyrics_paths)
    audio_index: dict[Path, dict[str, list[Path]]] = {}

    def audio_by_stem(directory: Path) -> dict[str, list[Path]]:
        index = audio_index.get(directory)
        if index is None:
            index = {}
            for entry in directory.iterdir():
                if entry.is_file() and entry.suffix.lower() in AUDIO_SUFFIXES:
                    index.setdefault(entry.stem, []).append(entry)
            for paths in index.values():
                paths.sort()
            audio_index[directory] = index
        return index

    jobs: list[BatchJob] = []
    skipped: list[UnpairedLyrics] = []
    for lyrics_path in lyrics_paths:
        candidates = audio_by_stem(lyrics_path.parent).get(lyrics_path.stem, [])
        if len(candidates) != 1:
            description = (
                "none"
                if not candidates
                else ", ".join(str(path) for path in candidates)
            )
            if strict:
                raise ValueError(
                    f"Expected exactly one audio file for {lyrics_path}, "
                    f"found: {description}"
                )
            skipped.append(UnpairedLyrics(lyrics_path, description))
            continue
        if output_dir is None:
            output_path = lyrics_path.with_suffix(".kara.lrc")
        else:
            relative: Path
            try:
                relative = (
                    lyrics_path.relative_to(base)
                    if base is not None
                    else Path(lyrics_path.name)
                )
            except ValueError:
                relative = Path(lyrics_path.name)
            output_path = output_dir / relative.with_suffix(".kara.lrc")
        jobs.append(BatchJob(lyrics_path, candidates[0], output_path))
    return DiscoveryResult(jobs=jobs, skipped=skipped)


def process_job(
    job: BatchJob,
    *,
    service: AlignService,
    options: AlignOptions,
) -> AlignResult:
    """处理一组输入，返回对齐结果，并在函数返回时释放该任务的大型音频对象。"""
    # 读入与写出各自汇总一行「丢了什么」。llp 会把逐行细节记进自己的 logger，但它的
    # DEBUG 被 karakara 压掉了（见 karakara_runtime.logging.THIRD_PARTY_NOISE），
    # 汇总只能由我们这边报。
    lyrics, parse_report = load_lyrics_with_report(job.lyrics_path)
    loss_report.report_parse(job.lyrics_path, parse_report)
    result = service.align(job.audio_path, lyrics, options=options)
    dump_report = save_lyrics_with_report(result.lyrics, job.output_path)
    loss_report.report_dump(job.output_path, dump_report)
    return result


def release_item_resources() -> None:
    """回收单个任务产生的 CPU/GPU 临时对象。

    GPU 侧的资源由分离节点进程独自持有，主进程不初始化 CUDA 上下文，
    因此这里只需要回收 Python 对象。
    """
    gc.collect()
