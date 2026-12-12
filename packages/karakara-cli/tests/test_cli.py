"""CLI 入口的装配与编排。

逻辑本身住在包里（见 ``test_batch.py`` / ``test_aligner_backends.py``），这里只测
``karakara_cli.cli`` 自己的职责：把参数解成包的入参、复用 worker、逐项回收资源。
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest
from karakara_cli import cli as main_module
from karakara_core import backends
from karakara_core.backends import ALIGNER_BACKENDS, SEPARATOR_BACKENDS
from karakara_runtime.paths import REPO_ROOT as _ROOT


def _write_pair(directory: Path, stem: str, suffix: str = ".flac") -> None:
    (directory / f"{stem}.lrc").write_text("[00:00.00]test", encoding="utf-8")
    (directory / f"{stem}{suffix}").write_bytes(b"audio")


def _batch_args(batch_dir: Path, **overrides: object) -> argparse.Namespace:
    """构造 ``run_batch`` 需要的 CLI 命名空间（字段与 build_parser() 对齐）。"""
    base: dict[str, object] = {
        "batch_dir": batch_dir,
        "output_dir": None,
        "dump_dir": None,
        "sep_work_dir": None,
        "no_normalize": False,
        "no_vibrato_suppress": False,
        "compress": False,
        "aligner_url": "http://test",
        "aligner_backend": "hfa",
        "aligner_timeout": 120.0,
        "aligner_language": "auto",
        "aligner_ja_granularity": None,
        "target_lang": None,
        "metadata_filter": Path("metadata_filter.toml"),
        "strict_pairs": False,
        "separator_cmd": None,
        "separator_backend": "demucs",
        "separator_model": None,
        "separator_device": None,
        "separator_model_dir": None,
        "separator_timeout": 900.0,
        "fail_fast": False,
        "estimate_offset": False,
        "offset": None,
        "min_vocal_activity": 0.01,
        "existing_byword_policy": "realign",
        "refine_collapsed_words": False,
        "trim_line_tail": False,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


def _separator_args(**overrides: object) -> argparse.Namespace:
    base: dict[str, object] = {
        "separator_cmd": None,
        "separator_backend": "demucs",
        "separator_model": None,
        "separator_device": None,
        "separator_model_dir": None,
        "separator_timeout": None,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


def _aligner_args(**overrides: object) -> argparse.Namespace:
    base: dict[str, object] = {
        "aligner_backend": "hfa",
        "aligner_url": None,
        "aligner_timeout": 120.0,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


# --------------------------------------------------------------------------
# run_batch：共享 worker、逐项回收
# --------------------------------------------------------------------------


def test_run_batch_reuses_workers_and_releases_after_each_job(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_pair(tmp_path, "one")
    _write_pair(tmp_path, "two")
    processed: list[object] = []
    released: list[None] = []
    created_aligners: list[object] = []
    created_separators: list[object] = []

    class FakeAligner:
        def __init__(self, **_kwargs: object) -> None:
            created_aligners.append(self)

        def close(self) -> None:
            pass

    class FakeSeparator:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def close(self) -> None:
            pass

    def create_separator(**_kwargs: object) -> FakeSeparator:
        separator = FakeSeparator()
        created_separators.append(separator)
        return separator

    monkeypatch.setattr(main_module, "HttpAligner", FakeAligner)
    # 分离器的构造在 core 里（`karakara_core.backends.build_separator`），所以要打在它身上。
    monkeypatch.setattr(backends, "SubprocessStemSeparator", create_separator)
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())
    monkeypatch.setattr(
        main_module, "process_job", lambda job, **_kwargs: processed.append(job)
    )
    monkeypatch.setattr(
        main_module, "release_item_resources", lambda: released.append(None)
    )

    assert main_module.run_batch(_batch_args(tmp_path)) == 0
    assert len(processed) == 2
    assert len(released) == 2
    assert len(created_aligners) == 1
    assert len(created_separators) == 1


def test_run_batch_passes_one_service_and_per_job_options(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """批处理只构造一个服务实例；每首只换 ``dump_dir``，不重新拼全部参数。"""
    _write_pair(tmp_path, "one")
    _write_pair(tmp_path, "two")
    seen: list[dict[str, object]] = []

    class FakeAligner:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def close(self) -> None:
            pass

    class FakeSeparator:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def close(self) -> None:
            pass

    def fake_process(_job: object, **kwargs: object) -> None:
        seen.append(kwargs)

    monkeypatch.setattr(main_module, "HttpAligner", FakeAligner)
    monkeypatch.setattr(backends, "SubprocessStemSeparator", FakeSeparator)
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())
    monkeypatch.setattr(main_module, "process_job", fake_process)

    dump_dir = tmp_path / "dumps"
    assert main_module.run_batch(_batch_args(tmp_path, dump_dir=dump_dir)) == 0

    first, second = seen
    service = first["service"]
    assert isinstance(service, main_module.KaraokeService)
    assert second["service"] is service, "共享 worker 时服务实例也应当复用"

    options = first["options"]
    assert isinstance(options, main_module.AlignOptions)
    assert options.aligner_backend == "hfa"
    assert options.separator_backend == "demucs"
    assert options.dump_dir == dump_dir / "one"
    second_options = second["options"]
    assert isinstance(second_options, main_module.AlignOptions)
    assert second_options.dump_dir == dump_dir / "two"
    assert second_options.offset_ms == options.offset_ms
    assert second_options.metadata_filter is options.metadata_filter


def test_run_batch_reports_failures_without_stopping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """一个任务失败不该终止整批：退出码非 0、但其余任务照跑。"""
    _write_pair(tmp_path, "one")
    _write_pair(tmp_path, "two")
    attempted: list[str] = []

    class FakeAligner:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def close(self) -> None:
            pass

    class FakeSeparator:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def close(self) -> None:
            pass

    def fake_process(job: object, **_kwargs: object) -> None:
        attempted.append(str(job))
        if len(attempted) == 1:
            raise RuntimeError("boom")

    monkeypatch.setattr(main_module, "HttpAligner", FakeAligner)
    monkeypatch.setattr(backends, "SubprocessStemSeparator", FakeSeparator)
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())
    monkeypatch.setattr(main_module, "process_job", fake_process)

    assert main_module.run_batch(_batch_args(tmp_path)) == 1
    assert len(attempted) == 2


def test_run_batch_closes_workers_even_when_every_job_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """回归：`finally` 里的 close 必须执行。

    两个 worker 都是常驻资源（Demucs 模型常驻在分离 worker 进程里，HTTP 连接池在
    对齐客户端里），整批失败时若漏掉 close，进程退出前会一直占着显存与连接。
    """
    _write_pair(tmp_path, "one")
    _write_pair(tmp_path, "two")
    closed: list[str] = []

    class FakeAligner:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def close(self) -> None:
            closed.append("aligner")

    class FakeSeparator:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def close(self) -> None:
            closed.append("separator")

    def fake_process(_job: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(main_module, "HttpAligner", FakeAligner)
    monkeypatch.setattr(backends, "SubprocessStemSeparator", FakeSeparator)
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())
    monkeypatch.setattr(main_module, "process_job", fake_process)

    assert main_module.run_batch(_batch_args(tmp_path)) == 1
    assert closed == ["aligner", "separator"]


def test_run_batch_fail_fast_stops_but_still_closes_workers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`--fail-fast`：第一个失败就停，后续任务不再尝试。

    异常照常抛出去（调用方拿到的仍是非 0 退出），但 `finally` 里的 close 不能省。
    """
    for name in ("one", "two", "three"):
        _write_pair(tmp_path, name)
    attempted: list[str] = []
    closed: list[str] = []

    class FakeAligner:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def close(self) -> None:
            closed.append("aligner")

    class FakeSeparator:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def close(self) -> None:
            closed.append("separator")

    def fake_process(job: object, **_kwargs: object) -> None:
        attempted.append(str(job))
        raise RuntimeError("boom")

    monkeypatch.setattr(main_module, "HttpAligner", FakeAligner)
    monkeypatch.setattr(backends, "SubprocessStemSeparator", FakeSeparator)
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())
    monkeypatch.setattr(main_module, "process_job", fake_process)

    with pytest.raises(RuntimeError, match="boom"):
        main_module.run_batch(_batch_args(tmp_path, fail_fast=True))

    assert len(attempted) == 1, "fail-fast 之后不应再尝试第二个任务"
    assert closed == ["aligner", "separator"]


# --------------------------------------------------------------------------
# build_separator / build_aligner
# --------------------------------------------------------------------------


def test_build_separator_uses_the_backend_project() -> None:
    """默认后端走它自己的 uv project，主环境的依赖里因此不需要 torch。"""
    separator = main_module.build_separator(_separator_args())

    assert separator.command[:2] == ["uv", "--project"]
    # 用 Path 比较而不是字符串后缀：解析出来的是 Windows 绝对路径（反斜杠），
    # 「以后缀判断」会被路径分隔符坑掉。
    assert (
        Path(separator.command[2]).resolve()
        == (_ROOT / SEPARATOR_BACKENDS["demucs"].project).resolve()
    )
    assert separator.command[3:] == [
        "run",
        "python",
        "-m",
        SEPARATOR_BACKENDS["demucs"].module,
    ]


def test_build_separator_selects_audio_separator_backend() -> None:
    separator = main_module.build_separator(
        _separator_args(
            separator_backend="audio-separator",
            separator_model="UVR_MDXNET_KARA_2.onnx",
        )
    )
    entry = SEPARATOR_BACKENDS["audio-separator"]

    assert Path(separator.command[2]).resolve() == (_ROOT / entry.project).resolve()
    assert separator.command[3:] == ["run", "python", "-m", entry.module]


def test_explicit_separator_cmd_wins_over_backend() -> None:
    """显式命令优先级最高：便于接自有环境或远程 worker。"""
    separator = main_module.build_separator(
        _separator_args(
            separator_cmd=["C:/some/python.exe", "my_worker.py"],
            separator_backend="audio-separator",
        )
    )

    assert separator.command == ["C:/some/python.exe", "my_worker.py"]


def test_build_aligner_uses_the_backend_default_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: dict[str, object] = {}

    class FakeAligner:
        def __init__(self, **kwargs: object) -> None:
            recorded.update(kwargs)

    monkeypatch.setattr(main_module, "HttpAligner", FakeAligner)

    main_module.build_aligner(_aligner_args(aligner_backend="qwen3"))
    assert recorded["base_url"] == ALIGNER_BACKENDS["qwen3"].default_url
    assert recorded["timeout"] == 120.0

    main_module.build_aligner(
        _aligner_args(aligner_backend="qwen3", aligner_url="http://other:9000")
    )
    assert recorded["base_url"] == "http://other:9000"


def test_build_aligner_turns_non_positive_timeout_into_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: dict[str, object] = {}

    class FakeAligner:
        def __init__(self, **kwargs: object) -> None:
            recorded.update(kwargs)

    monkeypatch.setattr(main_module, "HttpAligner", FakeAligner)

    main_module.build_aligner(_aligner_args(aligner_timeout=0.0))
    assert recorded["timeout"] is None


# --------------------------------------------------------------------------
# main()：语言能力在开跑前拦截
# --------------------------------------------------------------------------


def test_main_rejects_a_language_the_backend_lacks(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`hfa` 不支持 yue/ko：必须在开跑前以退出码 2 拦下，并指出能用的后端。

    回归：此前这条路径要跑到服务端才拿到 400，而那时人声分离已经白跑完了。
    """
    with pytest.raises(SystemExit) as info:
        main_module.main(
            ["--lyrics", "a.lrc", "--audio", "a.flac", "--aligner-language", "ko"]
        )

    assert info.value.code == 2
    stderr = capsys.readouterr().err
    assert "不支持语言" in stderr
    assert "qwen3" in stderr


def test_main_accepts_the_same_language_on_qwen3(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一个语言在 qwen3 上不该被拦（拦的是能力，不是语言本身）。"""
    seen: list[argparse.Namespace] = []

    def fake_run_single(args: argparse.Namespace) -> int:
        seen.append(args)
        return 0

    monkeypatch.setattr(main_module, "run_single", fake_run_single)

    with pytest.raises(SystemExit):
        main_module.main(
            [
                "--lyrics",
                "a.lrc",
                "--audio",
                "a.flac",
                "--aligner-backend",
                "qwen3",
                "--aligner-language",
                "ko",
            ]
        )

    assert len(seen) == 1
    assert seen[0].aligner_language == "ko"


# --------------------------------------------------------------------------
# --aligner-ja-granularity：能力同样在开跑前拦
# --------------------------------------------------------------------------


def test_main_rejects_char_granularity_on_qwen3(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`qwen3` 没有 G2P 层，拿不到逐字粒度：开跑前退出码 2，并指出该换哪个后端。

    与语言那条同样的理由：留到服务端才报 400 的话，人声分离已经白跑完了。
    """
    with pytest.raises(SystemExit) as info:
        main_module.main(
            [
                "--lyrics",
                "a.lrc",
                "--audio",
                "a.flac",
                "--aligner-backend",
                "qwen3",
                "--aligner-ja-granularity",
                "char",
            ]
        )

    assert info.value.code == 2
    stderr = capsys.readouterr().err
    assert "日文粒度" in stderr
    assert "hfa" in stderr


def test_main_accepts_char_granularity_on_hfa(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[argparse.Namespace] = []

    def fake_run_single(args: argparse.Namespace) -> int:
        seen.append(args)
        return 0

    monkeypatch.setattr(main_module, "run_single", fake_run_single)

    with pytest.raises(SystemExit):
        main_module.main(
            [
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


@pytest.mark.parametrize(
    ("backend", "expected"),
    [("hfa", "char"), ("qwen3", "word")],
)
def test_default_granularity_is_per_backend(
    monkeypatch: pytest.MonkeyPatch, backend: str, expected: str
) -> None:
    """不传粒度时各用各的默认值，而且都不会被开跑前的预检拦下。

    这正是「默认值不能是全局常量」的原因：``char`` 只有 hfa 给得起，若命令行默认就是
    ``char``，不带参数的 qwen3 会在 ``parser.error`` 上退出。
    """
    seen: list[argparse.Namespace] = []

    def fake_run_single(args: argparse.Namespace) -> int:
        seen.append(args)
        return 0

    monkeypatch.setattr(main_module, "run_single", fake_run_single)

    with pytest.raises(SystemExit):
        main_module.main(
            ["--lyrics", "a.lrc", "--audio", "a.flac", "--aligner-backend", backend]
        )

    assert len(seen) == 1
    assert seen[0].aligner_ja_granularity is None, "命令行上应当是「未指定」"
    assert main_module.resolve_ja_granularity(seen[0]) == expected


def test_run_single_forwards_the_granularity_to_the_pipeline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """开关必须一路走到服务层，不能只在参数表里存在。"""
    seen: list[dict[str, object]] = []

    def fake_process_job(_job: object, **kwargs: object) -> None:
        seen.append(kwargs)

    monkeypatch.setattr(main_module, "process_job", fake_process_job)
    monkeypatch.setattr(main_module, "build_aligner", lambda _args: _Closable())
    monkeypatch.setattr(main_module, "build_separator", lambda _args: _Closable())

    args = _batch_args(
        Path("."),
        lyrics="a.lrc",
        audio="a.flac",
        output="a.kara.lrc",
        aligner_ja_granularity="char",
    )
    main_module.run_single(args)

    options = _options_from(seen[0])
    assert options.ja_granularity == "char"


def test_run_single_resolves_the_default_before_forwarding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不指定时往下传的是**解析后的**值，不是 ``None``。

    与 ``--aligner-language auto`` 同一个取向：产物不该取决于服务端的默认值，否则换个
    服务版本就会改变同一条命令的结果。
    """
    seen: list[dict[str, object]] = []

    def fake_process_job(_job: object, **kwargs: object) -> None:
        seen.append(kwargs)

    monkeypatch.setattr(main_module, "process_job", fake_process_job)
    monkeypatch.setattr(main_module, "build_aligner", lambda _args: _Closable())
    monkeypatch.setattr(main_module, "build_separator", lambda _args: _Closable())

    args = _batch_args(
        Path("."),
        lyrics="a.lrc",
        audio="a.flac",
        output="a.kara.lrc",
        aligner_ja_granularity=None,
    )
    main_module.run_single(args)

    options = _options_from(seen[0])
    assert options.ja_granularity == "char", "hfa 的默认是逐字"


def _options_from(kwargs: dict[str, object]) -> main_module.AlignOptions:
    """从 ``process_job`` 的实参里取出服务层选项（类型窄化方便断言）。"""
    options = kwargs["options"]
    assert isinstance(options, main_module.AlignOptions)
    return options


def test_build_align_options_maps_the_cli_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI 默认值必须与改造前逐项一致，否则服务化会顺带改变产物。"""
    monkeypatch.setattr(main_module.MetadataFilter, "from_file", lambda _path: object())

    options = main_module.build_align_options(_batch_args(Path(".")))

    assert options.aligner_language == "auto"
    assert options.target_lang is None
    assert options.ja_granularity == "char"  # hfa 的默认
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

    args = _batch_args(
        Path("."),
        no_normalize=True,
        compress=True,
        offset=250.0,
        min_vocal_activity=0.0,
        existing_byword_policy="preserve",
        refine_collapsed_words=True,
        trim_line_tail=True,
        target_lang="ja",
        aligner_language="ja",
        dump_dir=Path("dumps"),
        sep_work_dir=Path("work"),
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


class _Closable:
    """``run_single`` 在 finally 里会关掉对齐器与分离器，给个够用的替身。"""

    def close(self) -> None:
        pass
