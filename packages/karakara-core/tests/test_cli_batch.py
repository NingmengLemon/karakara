"""CLI 批处理的 input glob 展开与配对规则。"""

from __future__ import annotations

from pathlib import Path

import pytest
from karakara_core.cli.batch import BatchJob, discover_batch_jobs


def _write_pair(directory: Path, stem: str, suffix: str = ".flac") -> None:
    (directory / f"{stem}.lrc").write_text("[00:00.00]test", encoding="utf-8")
    (directory / f"{stem}{suffix}").write_bytes(b"audio")


def test_discover_batch_jobs_expands_glob_and_preserves_relative_output_paths(
    tmp_path: Path,
) -> None:
    nested = tmp_path / "album"
    nested.mkdir()
    _write_pair(tmp_path, "first")
    _write_pair(nested, "second")
    (tmp_path / "old.kara.lrc").write_text("ignored", encoding="utf-8")

    result = discover_batch_jobs([str(tmp_path / "**" / "*.lrc")], tmp_path / "out")

    assert result.skipped == []
    assert [(job.lyrics_path.name, job.audio_path.name) for job in result.jobs] == [
        ("second.lrc", "second.flac"),
        ("first.lrc", "first.flac"),
    ]
    assert [job.output_path.relative_to(tmp_path / "out") for job in result.jobs] == [
        Path("album/second.kara.lrc"),
        Path("first.kara.lrc"),
    ]


def test_discover_batch_jobs_deduplicates_overlapping_patterns(tmp_path: Path) -> None:
    _write_pair(tmp_path, "song")

    result = discover_batch_jobs([str(tmp_path / "*.lrc"), str(tmp_path / "song.lrc")])

    assert len(result.jobs) == 1


def test_discover_batch_jobs_outputs_next_to_input_by_default(tmp_path: Path) -> None:
    _write_pair(tmp_path, "song")

    result = discover_batch_jobs([str(tmp_path / "*.lrc")])

    assert [job.output_path for job in result.jobs] == [tmp_path / "song.kara.lrc"]


def test_discover_batch_jobs_rejects_ambiguous_audio_in_strict_mode(
    tmp_path: Path,
) -> None:
    _write_pair(tmp_path, "song", ".flac")
    (tmp_path / "song.mp3").write_bytes(b"audio")

    with pytest.raises(ValueError, match="exactly one audio"):
        discover_batch_jobs([str(tmp_path / "*.lrc")], strict=True)


def test_discover_batch_jobs_skips_bad_pairs_by_default(tmp_path: Path) -> None:
    _write_pair(tmp_path, "good")
    (tmp_path / "orphan.lrc").write_text("[00:00.00]no audio", encoding="utf-8")

    result = discover_batch_jobs([str(tmp_path / "*.lrc")])

    assert [job.lyrics_path.name for job in result.jobs] == ["good.lrc"]
    assert [(item.lyrics_path.name, item.reason) for item in result.skipped] == [
        ("orphan.lrc", "none")
    ]


def test_discover_batch_jobs_ignores_non_lrc_matches(tmp_path: Path) -> None:
    _write_pair(tmp_path, "song")
    (tmp_path / "notes.txt").write_text("not lyrics", encoding="utf-8")

    result = discover_batch_jobs([str(tmp_path / "*")])

    assert [job.lyrics_path.name for job in result.jobs] == ["song.lrc"]


def test_discover_batch_jobs_lists_each_directory_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for index in range(20):
        _write_pair(tmp_path, f"song{index}")

    calls: list[Path] = []
    real_iterdir = Path.iterdir

    def counting_iterdir(self: Path) -> object:
        calls.append(self)
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", counting_iterdir)

    result = discover_batch_jobs([str(tmp_path / "*.lrc")])

    assert len(result.jobs) == 20
    assert calls.count(tmp_path) == 1


def test_discover_batch_jobs_with_unmatched_pattern_is_empty(tmp_path: Path) -> None:
    result = discover_batch_jobs([str(tmp_path / "*.lrc")])

    assert result.jobs == []
    assert result.skipped == []


def test_batch_job_is_hashable_and_ordered(tmp_path: Path) -> None:
    job = BatchJob(tmp_path / "a.lrc", tmp_path / "a.flac", tmp_path / "a.kara.lrc")
    assert job == BatchJob(
        tmp_path / "a.lrc", tmp_path / "a.flac", tmp_path / "a.kara.lrc"
    )
    assert len({job, job}) == 1
