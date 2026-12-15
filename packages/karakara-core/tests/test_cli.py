"""``karakara`` CLI 的装配、子命令与输出行为。"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from karakara_core.backends import ALIGNER_BACKENDS, SEPARATOR_BACKENDS
from karakara_core.cli import cli as main_module
from karakara_core.cli.batch import BatchJob
from karakara_core.reports import RunReport
from karakara_core.service import AlignResult
from lemony_lrc_parser import Lyrics


def _align_args(
    *extra: str, lyrics: str = "a.lrc", audio: str = "a.flac"
) -> argparse.Namespace:
    parser = main_module.build_parser()
    return parser.parse_args(["align", "-l", lyrics, "-a", audio, *extra])


def _batch_args(*patterns: str, extra: list[str] | None = None) -> argparse.Namespace:
    parser = main_module.build_parser()
    return parser.parse_args(["batch", *patterns, *(extra or [])])


def _write_pair(directory: Path, stem: str, suffix: str = ".flac") -> None:
    (directory / f"{stem}.lrc").write_text("[00:00.00]test", encoding="utf-8")
    (directory / f"{stem}{suffix}").write_bytes(b"audio")


class _FakeLease:
    def __init__(self, capability: str) -> None:
        self.capability = capability


class _FakePool:
    def __init__(self) -> None:
        self.acquired: list[str] = []
        self.closed = False

    @contextmanager
    def acquire(self, spec: Any) -> Iterator[_FakeLease]:
        self.acquired.append(spec.capability)
        yield _FakeLease(f"fake-{spec.capability}")

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_pool(monkeypatch: pytest.MonkeyPatch) -> _FakePool:
    pool = _FakePool()
    monkeypatch.setattr(main_module, "Pool", lambda *_args, **_kwargs: pool)
    return pool


# --------------------------------------------------------------------------
# 顶层命令与旧调用别名
# --------------------------------------------------------------------------


def test_no_arguments_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        main_module.main([])

    assert info.value.code == 0
    assert "usage: karakara" in capsys.readouterr().out


def test_legacy_bare_flags_dispatch_to_align_with_warning(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[argparse.Namespace] = []

    def fake_run_single(args: argparse.Namespace) -> int:
        seen.append(args)
        return 0

    monkeypatch.setattr(main_module, "run_single", fake_run_single)

    with pytest.raises(SystemExit) as info:
        main_module.main(["-l", "a.lrc", "-a", "a.flac"])

    assert info.value.code == 0
    assert len(seen) == 1
    assert "deprecated" in capsys.readouterr().err


def test_align_subcommand_dispatches_to_run_single(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[argparse.Namespace] = []
    monkeypatch.setattr(main_module, "run_single", lambda args: seen.append(args) or 0)

    with pytest.raises(SystemExit) as info:
        main_module.main(["align", "-l", "a.lrc", "-a", "a.flac"])

    assert info.value.code == 0
    assert len(seen) == 1


def test_batch_subcommand_dispatches_to_run_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[argparse.Namespace] = []
    monkeypatch.setattr(main_module, "run_batch", lambda args: seen.append(args) or 0)

    with pytest.raises(SystemExit) as info:
        main_module.main(["batch", "songs/**/*.lrc"])

    assert info.value.code == 0
    assert len(seen) == 1
    assert seen[0].patterns == ["songs/**/*.lrc"]


def test_doctor_and_version_commands(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        main_module, "_doctor_checks", lambda: [("check-a", True, "hint")]
    )
    with pytest.raises(SystemExit) as info:
        main_module.main(["doctor"])
    assert info.value.code == 0
    assert "[ok] check-a" in capsys.readouterr().out

    with pytest.raises(SystemExit) as info:
        main_module.main(["version"])
    assert info.value.code == 0
    assert capsys.readouterr().out.startswith("karakara ")


def test_doctor_returns_nonzero_when_something_is_missing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        main_module,
        "_doctor_checks",
        lambda: [("missing-model", False, "download it")],
    )
    with pytest.raises(SystemExit) as info:
        main_module.main(["doctor"])

    assert info.value.code == 1
    output = capsys.readouterr().out
    assert "[missing] missing-model" in output
    assert "download it" in output


# --------------------------------------------------------------------------
# run_single：租约与输出
# --------------------------------------------------------------------------


def test_run_single_defaults_output_without_prompting_and_uses_pool(
    monkeypatch: pytest.MonkeyPatch,
    fake_pool: _FakePool,
) -> None:
    jobs: list[BatchJob] = []
    services: list[object] = []

    def fake_process_job(job: BatchJob, **kwargs: object) -> None:
        jobs.append(job)
        services.append(kwargs["service"])

    def fail_input(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("run_single must not prompt")

    monkeypatch.setattr(main_module, "process_job", fake_process_job)
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())
    monkeypatch.setattr("builtins.input", fail_input)

    assert main_module.run_single(_align_args()) == 0

    assert len(jobs) == 1
    assert jobs[0].output_path == Path("a.kara.lrc")
    # 先对齐后分离，退出时归还租约并关闭池。
    assert fake_pool.acquired == ["aligner", "separator"]
    assert fake_pool.closed is True
    service = services[0]
    assert service is not None


def test_run_single_closes_pool_when_job_fails(
    monkeypatch: pytest.MonkeyPatch, fake_pool: _FakePool
) -> None:
    monkeypatch.setattr(
        main_module,
        "process_job",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())

    with pytest.raises(RuntimeError, match="boom"):
        main_module.run_single(_align_args())

    assert fake_pool.closed is True


def test_run_single_rejects_overwriting_the_input_lrc(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main_module.run_single(_align_args("-o", "a.lrc"))

    assert code == 1
    assert "must differ" in capsys.readouterr().err


def test_run_single_writes_json_report(
    monkeypatch: pytest.MonkeyPatch,
    fake_pool: _FakePool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    result = AlignResult(lyrics=Lyrics.loads(""), report=RunReport(), duration_ms=0.0)
    monkeypatch.setattr(main_module, "process_job", lambda *_a, **_k: result)
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())

    assert main_module.run_single(_align_args("--json")) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"]["total_lines"] == 0
    assert payload["error"] is None


def test_run_single_forwards_granularity_and_resolves_default(
    monkeypatch: pytest.MonkeyPatch, fake_pool: _FakePool
) -> None:
    seen: list[dict[str, object]] = []

    def fake_process_job(_job: object, **kwargs: object) -> None:
        seen.append(kwargs)

    monkeypatch.setattr(main_module, "process_job", fake_process_job)
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())

    main_module.run_single(_align_args("--aligner-ja-granularity", "char"))
    main_module.run_single(_align_args())

    first_options = seen[0]["options"]
    second_options = seen[1]["options"]
    assert isinstance(first_options, main_module.AlignOptions)
    assert isinstance(second_options, main_module.AlignOptions)
    assert first_options.ja_granularity == "char"
    assert second_options.ja_granularity == "char"


# --------------------------------------------------------------------------
# run_batch
# --------------------------------------------------------------------------


def test_run_batch_acquires_per_job_and_closes_pool(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_pool: _FakePool
) -> None:
    _write_pair(tmp_path, "one")
    _write_pair(tmp_path, "two")
    processed: list[object] = []
    released: list[str] = []

    monkeypatch.setattr(
        main_module, "process_job", lambda job, **_kwargs: processed.append(job)
    )
    monkeypatch.setattr(
        main_module, "release_item_resources", lambda: released.append("released")
    )
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())

    assert main_module.run_batch(_batch_args(str(tmp_path / "*.lrc"))) == 0

    assert len(processed) == 2
    assert len(released) == 2
    # 每首一对租约，顺序对齐 -> 分离。
    assert fake_pool.acquired == ["aligner", "separator", "aligner", "separator"]
    assert fake_pool.closed is True


def test_run_batch_reports_failures_but_continues(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_pool: _FakePool
) -> None:
    _write_pair(tmp_path, "one")
    _write_pair(tmp_path, "two")
    attempted: list[str] = []

    def fake_process(job: object, **_kwargs: object) -> None:
        attempted.append(str(job))
        if len(attempted) == 1:
            raise RuntimeError("boom")

    monkeypatch.setattr(main_module, "process_job", fake_process)
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())

    assert main_module.run_batch(_batch_args(str(tmp_path / "*.lrc"))) == 1
    assert len(attempted) == 2
    assert fake_pool.closed is True


def test_run_batch_fail_fast_closes_pool(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_pool: _FakePool
) -> None:
    for name in ("one", "two", "three"):
        _write_pair(tmp_path, name)
    attempted: list[str] = []

    def fake_process(job: object, **_kwargs: object) -> None:
        attempted.append(str(job))
        raise RuntimeError("boom")

    monkeypatch.setattr(main_module, "process_job", fake_process)
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())

    with pytest.raises(RuntimeError, match="boom"):
        main_module.run_batch(
            _batch_args(str(tmp_path / "*.lrc"), extra=["--fail-fast"])
        )

    assert len(attempted) == 1
    assert fake_pool.closed is True


def test_run_batch_returns_nonzero_when_no_pairs_are_found(tmp_path: Path) -> None:
    assert main_module.run_batch(_batch_args(str(tmp_path / "*.lrc"))) == 1


def test_run_batch_strict_pairs_returns_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "orphan.lrc").write_text("[00:00.00]x", encoding="utf-8")

    code = main_module.run_batch(
        _batch_args(str(tmp_path / "*.lrc"), extra=["--strict-pairs"])
    )

    assert code == 1
    assert "Expected exactly one audio" in capsys.readouterr().err


def test_run_batch_json_prints_one_json_line_per_job(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_pool: _FakePool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_pair(tmp_path, "one")
    result = AlignResult(lyrics=Lyrics.loads(""), report=RunReport(), duration_ms=0.0)
    monkeypatch.setattr(main_module, "process_job", lambda *_a, **_k: result)
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())

    assert (
        main_module.run_batch(_batch_args(str(tmp_path / "*.lrc"), extra=["--json"]))
        == 0
    )
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["lyrics"].endswith("one.lrc")
    assert payload["output"].endswith("one.kara.lrc")
    assert payload["report"]["counts"]["total_lines"] == 0


# --------------------------------------------------------------------------
# spec 构造与预检
# --------------------------------------------------------------------------


def test_build_separator_spec_maps_cli_options() -> None:
    spec = main_module.build_separator_spec(
        _align_args(
            "--separator-backend",
            "audio-separator",
            "--separator-model",
            "UVR_MDXNET_KARA_2.onnx",
            "--separator-device",
            "cpu",
            "--separator-model-dir",
            "models/x",
            "--separator-timeout",
            "30",
        )
    )

    assert spec.capability == "separator"
    assert spec.backend == "audio-separator"
    assert spec.model == "UVR_MDXNET_KARA_2.onnx"
    assert spec.device == "cpu"
    assert spec.model_dir == Path("models/x")
    assert spec.command is None
    assert spec.request_timeout_s == 30.0


def test_build_separator_spec_uses_explicit_command() -> None:
    spec = main_module.build_separator_spec(
        _align_args("--separator-cmd", "C:/some/python.exe", "my_worker.py")
    )
    assert spec.command == ("C:/some/python.exe", "my_worker.py")


def test_build_aligner_spec_uses_backend_url_and_timeout() -> None:
    spec = main_module.build_aligner_spec(_align_args())
    assert spec.capability == "aligner"
    assert spec.backend == "hfa"
    assert spec.url == ALIGNER_BACKENDS["hfa"].default_url
    assert spec.request_timeout_s == 120.0

    other = main_module.build_aligner_spec(
        _align_args("--aligner-url", "http://other:9000", "--aligner-timeout", "0")
    )
    assert other.url == "http://other:9000"
    assert other.request_timeout_s is None


def test_default_separator_backend_exists() -> None:
    spec = main_module.build_separator_spec(_align_args())
    assert spec.backend in SEPARATOR_BACKENDS


def test_main_accepts_char_granularity_on_hfa(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[argparse.Namespace] = []
    monkeypatch.setattr(main_module, "run_single", lambda args: seen.append(args) or 0)

    with pytest.raises(SystemExit):
        main_module.main(
            [
                "align",
                "--lyrics",
                "a.lrc",
                "--audio",
                "a.flac",
                "--aligner-ja-granularity",
                "char",
            ]
        )

    assert len(seen) == 1
    assert seen[0].aligner_ja_granularity == "char"


def test_default_granularity_is_hfa_char(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[argparse.Namespace] = []
    monkeypatch.setattr(main_module, "run_single", lambda args: seen.append(args) or 0)

    with pytest.raises(SystemExit):
        main_module.main(["align", "--lyrics", "a.lrc", "--audio", "a.flac"])

    assert len(seen) == 1
    assert seen[0].aligner_ja_granularity is None
    assert main_module.resolve_ja_granularity(seen[0]) == "char"


def test_main_rejects_unsafe_separator_model(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as info:
        main_module.main(
            [
                "align",
                "--lyrics",
                "a.lrc",
                "--audio",
                "a.flac",
                "--separator-model",
                "hf://attacker/evil",
            ]
        )

    assert info.value.code == 2
    assert "非法分离模型名" in capsys.readouterr().err


def test_build_align_options_maps_the_cli_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())

    options = main_module.build_align_options(_align_args())

    assert options.aligner_language == "auto"
    assert options.target_lang is None
    assert options.ja_granularity == "char"
    assert options.offset_ms is None
    assert options.estimate_offset is False
    assert options.min_vocal_activity == 0.01
    assert options.existing_byword_policy == "realign"
    assert options.refine_collapsed_words is False
    assert options.trim_line_tail is None
    assert options.preprocess.normalize is True
    assert options.preprocess.suppress_vibrato is True
    assert options.preprocess.compress is False
    assert options.aligner_backend == "hfa"
    assert options.separator_backend == "demucs"
    assert options.separator_model is None
    assert options.dump_dir is None
    assert options.separate_work_dir is None


def test_build_align_options_keeps_the_explicit_switch_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())

    args = _align_args(
        "--no-normalize",
        "--compress",
        "--offset",
        "250",
        "--min-vocal-activity",
        "0",
        "--existing-byword-policy",
        "preserve",
        "--refine-collapsed-words",
        "--trim-line-tail",
        "--target-lang",
        "ja",
        "--aligner-language",
        "ja",
        "--dump-dir",
        "dumps",
        "--sep-work-dir",
        "work",
    )

    options = main_module.build_align_options(args)

    assert options.preprocess.normalize is False
    assert options.preprocess.compress is True
    assert options.offset_ms == 250.0
    assert options.min_vocal_activity == 0.0
    assert options.existing_byword_policy == "preserve"
    assert options.refine_collapsed_words is True
    assert options.trim_line_tail is not None
    assert options.target_lang == "ja"
    assert options.aligner_language == "ja"
    assert options.dump_dir == Path("dumps")
    assert options.separate_work_dir == Path("work")
