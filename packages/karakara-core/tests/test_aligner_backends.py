"""对齐/分离后端登记表、worker 包、CLI 三者之间的一致性。

起因：这个项目踩过一次「客户端默认指向 8787、服务端默认监听 8000」的坑
（见 docs/archive/changelog.md）。对齐后端现在只有 HFA，但分离后端仍有多个，
各自有默认端口与**语言能力**，更需要一道机械检查：登记表里的脚本要真实存在、
脚本里的默认端口/地址要与登记表一致、登记表声称支持的语言要与服务端真正接受的一致。

这些检查都是**离线**的（读源码、不比网络），所以可以在 CI 里跑。
"""

from __future__ import annotations

import argparse
import ast
from pathlib import Path
from typing import Any

import pytest
from karakara_core import backends
from karakara_core.backends import (
    ALIGNER_BACKENDS,
    SEPARATOR_BACKENDS,
    UnsupportedAlignerLanguage,
    ensure_aligner_language,
    resolve_aligner_url,
    resolve_timeout,
    validate_separator_model,
)
from karakara_core.cli import cli as main_module
from karakara_core.errors import InvalidOptions
from karakara_runtime.paths import REPO_ROOT as _ROOT
from karakara_runtime.paths import venv_script_path


def _module_file(entry: Any, name: str) -> Path:
    """worker 包里某个模块的路径（登记表给的是 project 目录与模块名）。"""
    return _ROOT / entry.project / "src" / entry.module / name


def _module_constant(entry: Any, name: str, *, module: str = "server.py") -> Any:
    """把 worker 模块里的一个**字面量**常量取出来（不 import，避免拉起重依赖）。"""
    path = _module_file(entry, module)
    source = path.read_text(encoding="utf-8")
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
            getattr(target, "id", None) == name for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{path} 里没有字面量常量 {name}")


def _language_choices(main_module: Any) -> tuple[str, ...]:
    """从 CLI 解析器里取出 `--aligner-language` 的可选值。"""
    return _choices(main_module, "aligner_language")


def _granularity_choices(main_module: Any) -> tuple[str, ...]:
    """从 CLI 解析器里取出 `--aligner-ja-granularity` 的可选值。"""
    return _choices(main_module, "aligner_ja_granularity")


def _align_parser(main_module: Any) -> argparse.ArgumentParser:
    """取 ``align`` 子命令的解析器；选项和能力都在它上面。"""
    parser = main_module.build_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices["align"]
    raise AssertionError("顶层 parser 没有子命令")


def _choices(main_module: Any, dest: str) -> tuple[str, ...]:
    action = next(
        action for action in _align_parser(main_module)._actions if action.dest == dest
    )
    return tuple(action.choices or ())


def _form_fields(entry: Any) -> set[str]:
    """服务端 ``align`` 签名里被声明成表单字段（``File`` / ``Form``）的参数名。

    服务端与客户端各写一份实现，靠这个集合机械地钉住「契约形状一致」这件事，而不是靠
    注释里互相指认。不 import 服务端模块：它们要拉起 fastapi / onnxruntime / torch。
    """
    tree = ast.parse(_module_file(entry, "server.py").read_text(encoding="utf-8"))
    func = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "align"
    )
    padding = [None] * (len(func.args.args) - len(func.args.defaults))
    fields: set[str] = set()
    for arg, default in zip(
        func.args.args, padding + list(func.args.defaults), strict=True
    ):
        if isinstance(default, ast.Call) and getattr(default.func, "id", None) in {
            "File",
            "Form",
        }:
            fields.add(arg.arg)
    return fields


# --------------------------------------------------------------------------
# 脚本与端口
# --------------------------------------------------------------------------


@pytest.mark.parametrize("backend", sorted(ALIGNER_BACKENDS))
def test_every_aligner_backend_project_exists(backend: str) -> None:
    """登记表指的是 worker 包，所以 project 目录、pyproject 与入口模块都要在。"""
    entry = ALIGNER_BACKENDS[backend]
    assert (_ROOT / entry.project / "pyproject.toml").is_file()
    assert (_ROOT / entry.project / "uv.lock").is_file(), "worker project 要自带 lock"
    assert _module_file(entry, "__main__.py").is_file()


@pytest.mark.parametrize("backend", sorted(SEPARATOR_BACKENDS))
def test_every_separator_backend_project_exists(backend: str) -> None:
    entry = SEPARATOR_BACKENDS[backend]
    assert (_ROOT / entry.project / "pyproject.toml").is_file()
    assert (_ROOT / entry.project / "uv.lock").is_file(), "worker project 要自带 lock"
    assert _module_file(entry, "__main__.py").is_file()


def test_aligner_backend_ports_are_unique() -> None:
    urls = [backend.default_url for backend in ALIGNER_BACKENDS.values()]
    ports = [url.rsplit(":", 1)[-1] for url in urls]
    assert len(ports) == len(set(ports)), f"对齐服务撞了同一个端口: {ports}"


@pytest.mark.parametrize("backend", sorted(ALIGNER_BACKENDS))
def test_script_default_port_matches_the_registry(backend: str) -> None:
    """服务脚本里的 `DEFAULT_PORT` 必须等于登记表里的地址端口。"""
    entry = ALIGNER_BACKENDS[backend]
    url = entry.default_url
    port = _module_constant(entry, "DEFAULT_PORT")
    assert str(port) == url.rsplit(":", 1)[-1], (
        f"{entry.project} 的默认端口与登记表不一致：{port} vs {url}"
    )


@pytest.mark.parametrize("backend", sorted(ALIGNER_BACKENDS))
def test_script_default_host_matches_the_registry(backend: str) -> None:
    """服务脚本的 `DEFAULT_HOST` 必须出现在登记表地址里。

    用 ``127.0.0.1`` 而不是 ``localhost``：Windows 上 ``localhost`` 可能先解析到
    ``::1``，于是客户端连不上只绑了 IPv4 的服务。
    """
    entry = ALIGNER_BACKENDS[backend]
    url = entry.default_url
    host = _module_constant(entry, "DEFAULT_HOST")
    assert host in url, (
        f"{entry.project} 的默认监听地址({host})没出现在登记表地址里({url})"
    )


# --------------------------------------------------------------------------
# 分离模型名
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model",
    [
        None,
        "",
        "UVR_Demucs_Model_1",
        "htdemucs_ft",
        "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        "UVR-MDX-NET Inst HQ 3.onnx",
    ],
)
def test_separator_model_accepts_safe_filenames(model: str | None) -> None:
    validate_separator_model(model)  # 不抛就是通过


@pytest.mark.parametrize(
    "model",
    [
        "hf://attacker/evil",
        "../model",
        "dir/model",
        "C:\\models\\model.ckpt",
        "model..name",
        ".hidden",
        " model",
        "model ",
        "a" * 129,
    ],
)
def test_separator_model_rejects_paths_and_schemes(model: str) -> None:
    with pytest.raises(InvalidOptions):
        validate_separator_model(model)


# --------------------------------------------------------------------------
# 语言能力
# --------------------------------------------------------------------------


def test_hfa_registry_languages_match_the_server() -> None:
    """HubertFA 登记表里的语言 = 服务端 `_LANGUAGE_ALIASES` 的值域。

    这是最要紧的一条：主程序靠登记表在开跑前拦下不支持的语言，表若比服务端宽松
    就拦不住（服务端会 400，但人声分离已经白跑完）。
    """
    aliases = _module_constant(
        ALIGNER_BACKENDS["hfa"], "LANGUAGE_ALIASES", module="languages.py"
    )
    assert ALIGNER_BACKENDS["hfa"].languages == frozenset(aliases.values())


def test_registry_languages_are_offered_by_the_cli() -> None:
    """登记表里的语言必须都是 `--aligner-language` 的可选值，否则等于摆设。"""
    offered = set(_language_choices(main_module))
    for name, backend in ALIGNER_BACKENDS.items():
        missing = backend.languages - offered
        assert not missing, f"{name} 声称支持但 CLI 选不到: {sorted(missing)}"


def test_every_cli_language_choice_has_at_least_one_backend() -> None:
    """反向检查：CLI 给的每个语言都得有后端能处理（`auto` 除外）。"""
    for language in _language_choices(main_module):
        if language == "auto":
            continue
        assert backends.aligner_backends_for(language), (
            f"--aligner-language {language} 没有任何后端支持"
        )


def test_default_backend_is_registered() -> None:
    """CLI 的默认后端必须真的在登记表里（help 里的默认值与实现不能脱节）。"""
    parser = _align_parser(main_module)
    assert parser.get_default("aligner_backend") in ALIGNER_BACKENDS
    assert parser.get_default("separator_backend") in SEPARATOR_BACKENDS


# --------------------------------------------------------------------------
# 响应契约：服务端表单字段
# --------------------------------------------------------------------------


def test_hfa_server_declares_the_expected_form_fields() -> None:
    """客户端的 `data` 与 HFA 的 `/v1/align` 表单字段必须一一对应。

    FastAPI 会静默丢掉未声明的表单字段，表现为「参数给了但没生效」。断言精确集合
    而不是包含关系：加字段时客户端与服务端必须一起改。
    """
    fields = {name: _form_fields(entry) for name, entry in ALIGNER_BACKENDS.items()}

    assert fields["hfa"] == {"audio", "text", "language", "ja_granularity"}


# --------------------------------------------------------------------------
# 日文片段粒度能力
# --------------------------------------------------------------------------


def test_hfa_registry_granularities_match_the_server() -> None:
    """登记表的粒度 = 服务端 `JA_GRANULARITIES` 的值域（理由同语言那条）。"""
    granularities = _module_constant(
        ALIGNER_BACKENDS["hfa"], "JA_GRANULARITIES", module="languages.py"
    )
    assert ALIGNER_BACKENDS["hfa"].granularities == frozenset(granularities)


def test_registry_granularities_are_offered_by_the_cli() -> None:
    offered = set(_granularity_choices(main_module))
    for name, backend in ALIGNER_BACKENDS.items():
        missing = backend.granularities - offered
        assert not missing, f"{name} 声称支持但 CLI 选不到: {sorted(missing)}"


def test_every_cli_granularity_choice_has_at_least_one_backend() -> None:
    for granularity in _granularity_choices(main_module):
        assert backends.aligner_backends_for_granularity(granularity), (
            f"--aligner-ja-granularity {granularity} 没有任何后端支持"
        )


def test_granularity_default_is_per_backend() -> None:
    """命令行上「不指定」是 ``None``，实际用哪个由该后端自己的默认值决定。"""
    assert _align_parser(main_module).get_default("aligner_ja_granularity") is None
    for name, backend in ALIGNER_BACKENDS.items():
        assert backend.default_granularity in backend.granularities, name


def test_hfa_defaults_to_char() -> None:
    """hfa 的默认是逐字，依据是 25 首评估（records/2026-10-11-ja-granularity-default.md）。"""
    assert ALIGNER_BACKENDS["hfa"].default_granularity == "char"


def test_registry_default_granularity_matches_the_server() -> None:
    """登记表的默认粒度必须等于服务端自己的默认值（理由同端口那条）。"""
    default = _module_constant(
        ALIGNER_BACKENDS["hfa"], "DEFAULT_JA_GRANULARITY", module="languages.py"
    )
    assert ALIGNER_BACKENDS["hfa"].default_granularity == default


def test_resolve_granularity_prefers_the_explicit_value() -> None:
    assert backends.resolve_granularity("hfa", "word") == "word"
    assert backends.resolve_granularity("hfa", "char") == "char"


def test_resolve_granularity_falls_back_per_backend() -> None:
    """不指定时用该后端自己的默认值，且不会被自己的预检拦下。"""
    for name in ALIGNER_BACKENDS:
        resolved = backends.resolve_granularity(name, None)
        backends.ensure_aligner_granularity(name, resolved)  # 不抛就是通过
    assert backends.resolve_granularity("hfa", None) == "char"


@pytest.mark.parametrize("granularity", ["word", "char"])
def test_ensure_granularity_accepts_what_hfa_supports(granularity: str) -> None:
    backends.ensure_aligner_granularity("hfa", granularity)  # 不抛就是通过


# --------------------------------------------------------------------------
# ensure_aligner_language
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", ["zh", "ja", "en"])
def test_ensure_language_accepts_what_hfa_supports(language: str) -> None:
    ensure_aligner_language("hfa", language)  # 不抛就是通过


@pytest.mark.parametrize("language", ["yue", "ko"])
def test_ensure_language_rejects_what_no_backend_supports(language: str) -> None:
    with pytest.raises(UnsupportedAlignerLanguage) as info:
        ensure_aligner_language("hfa", language)
    message = str(info.value)
    # 报错必须**可执行**：说清支持什么，以及没有后端能处理这个语言。
    assert language in message
    assert "没有任何登记后端支持该语言" in message
    for supported in ALIGNER_BACKENDS["hfa"].languages:
        assert supported in message


def test_ensure_language_skips_auto() -> None:
    """``None`` = auto，由整首歌的文本判定（值域只有 ja/zh/en），不该被拦。"""
    ensure_aligner_language("hfa", None)


# --------------------------------------------------------------------------
# 地址与超时
# --------------------------------------------------------------------------


def test_resolve_aligner_url_prefers_the_explicit_url() -> None:
    assert resolve_aligner_url("hfa", "http://example:9999") == "http://example:9999"
    assert resolve_aligner_url("hfa", None) == ALIGNER_BACKENDS["hfa"].default_url
    assert resolve_aligner_url("hfa", "") == ALIGNER_BACKENDS["hfa"].default_url


@pytest.mark.parametrize(
    ("value", "expected"),
    [(120.0, 120.0), (0.0, None), (-1.0, None), (None, None)],
)
def test_resolve_timeout(value: float | None, expected: float | None) -> None:
    """``<=0`` 统一表示「不超时」，因为 requests/Popen 就是这么理解 None 的。"""
    assert resolve_timeout(value) == expected


def test_default_registry_command_uses_the_worker_console_script() -> None:
    """默认命令是已同步 venv 里的 console script，不再经过 uv。"""
    from karakara_core.adapters import DefaultRegistry
    from karakara_core.compute import EndpointSpec

    entry = SEPARATOR_BACKENDS["audio-separator"]
    spec = DefaultRegistry().resolve(
        EndpointSpec(capability="separator", backend="audio-separator")
    )
    assert spec.command is not None

    expected = venv_script_path(entry.project, entry.script)
    assert list(spec.command) == [str(expected)]
    assert Path(spec.command[0]).is_absolute()


def test_default_registry_command_survives_another_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """从仓库外运行时，默认 worker 入口路径仍然指向已同步的 venv。"""
    from karakara_core.adapters import DefaultRegistry
    from karakara_core.compute import EndpointSpec

    monkeypatch.chdir(tmp_path)
    spec = DefaultRegistry().resolve(
        EndpointSpec(capability="separator", backend="demucs")
    )
    assert spec.command is not None

    expected = venv_script_path(
        SEPARATOR_BACKENDS["demucs"].project,
        SEPARATOR_BACKENDS["demucs"].script,
    )
    assert list(spec.command) == [str(expected)]
    assert Path(spec.command[0]).is_absolute()
    assert (_ROOT / SEPARATOR_BACKENDS["demucs"].project / "pyproject.toml").is_file()


def test_build_aligner_spec_prefers_explicit_local_command() -> None:
    parser = main_module.build_parser()
    args = parser.parse_args(
        [
            "align",
            "-l",
            "song.lrc",
            "-a",
            "song.wav",
            "--aligner-cmd",
            "python",
            "fake_aligner.py",
        ]
    )
    spec = main_module.build_aligner_spec(args)
    assert spec.url is None
    assert spec.command == ("python", "fake_aligner.py")


def test_default_registry_explicit_command_wins() -> None:
    from karakara_core.adapters import DefaultRegistry
    from karakara_core.compute import EndpointSpec

    spec = DefaultRegistry().resolve(
        EndpointSpec(
            capability="separator",
            backend="demucs",
            command=("C:/some/python.exe", "my_worker.py"),
        )
    )
    assert spec.command == ("C:/some/python.exe", "my_worker.py")


def test_default_registry_resolves_aligner_to_managed_worker_command() -> None:
    """未指定 aligner_url / aligner_cmd 时，默认解析为受管本地 worker 命令（带 --port 0）。"""
    from karakara_core.adapters import DefaultRegistry
    from karakara_core.compute import EndpointSpec

    entry = ALIGNER_BACKENDS["hfa"]
    spec = DefaultRegistry().resolve(EndpointSpec(capability="aligner", backend="hfa"))
    assert spec.url is None
    assert spec.command == (
        str(venv_script_path(entry.project, entry.script)),
        "--port",
        "0",
    )

    explicit_url = DefaultRegistry().resolve(
        EndpointSpec(
            capability="aligner",
            backend="hfa",
            url="http://127.0.0.1:8788",
        )
    )
    assert explicit_url.url == "http://127.0.0.1:8788"
    assert explicit_url.command is None


def test_scan_local_models_demucs_prefers_bags_and_default(tmp_path: Path) -> None:
    (tmp_path / "htdemucs.yaml").write_text("models: ['955717e8']\n", encoding="utf-8")
    (tmp_path / "UVR_Demucs_Model_1.yaml").write_text(
        "models: ['ebf34a2db']\n", encoding="utf-8"
    )
    (tmp_path / "955717e8-8726e21a.th").write_bytes(b"")
    (tmp_path / "ebf34a2db.th").write_bytes(b"")
    (tmp_path / "single_a-deadbeef.th").write_bytes(b"")
    (tmp_path / "htdemucs-12345678.th").write_bytes(b"")
    (tmp_path / "ignore.txt").write_text("x", encoding="utf-8")

    resolved, models, default_model = backends.scan_local_models(
        "separator", "demucs", model_dir=tmp_path
    )

    assert resolved == tmp_path
    assert models == ["UVR_Demucs_Model_1", "htdemucs", "single_a"]
    assert default_model == "UVR_Demucs_Model_1"


def test_scan_local_models_handles_multiline_yaml_invalid_names_and_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    demucs_dir = tmp_path / "demucs"
    demucs_dir.mkdir()
    (demucs_dir / "multi.yaml").write_text(
        "models: [\n  'AA11BB22',\n  'cc33dd44',\n]\n",
        encoding="utf-8",
    )
    (demucs_dir / "block.yaml").write_text(
        "models:\n  - ee55ff66 # shard\nweights:\n  - 1.0\n",
        encoding="utf-8",
    )
    (demucs_dir / "aa11bb22-11111111.th").write_bytes(b"")
    (demucs_dir / "CC33DD44-22222222.th").write_bytes(b"")
    (demucs_dir / "ee55ff66.th").write_bytes(b"")
    (demucs_dir / "good_single-deadbeef.th").write_bytes(b"")
    (demucs_dir / "bad(name).yaml").write_text("", encoding="utf-8")

    _, demucs_models, _ = backends.scan_local_models(
        "separator", "demucs", model_dir=demucs_dir
    )
    assert demucs_models == ["block", "multi", "good_single"]

    sep_dir = tmp_path / "sep"
    sep_dir.mkdir()
    (sep_dir / "valid.th").write_bytes(b"")
    (sep_dir / "bad(parens).onnx").write_bytes(b"")
    (sep_dir / ".hidden.onnx").write_bytes(b"")
    _, sep_models, _ = backends.scan_local_models(
        "separator", "audio-separator", model_dir=sep_dir
    )
    assert sep_models == ["valid.th"]

    def _fail_iterdir(self: Path) -> Any:
        raise PermissionError("access denied")

    monkeypatch.setattr(Path, "iterdir", _fail_iterdir)
    _, unreadable_models, unreadable_default = backends.scan_local_models(
        "separator", "audio-separator", model_dir=sep_dir
    )
    assert unreadable_models == []
    assert unreadable_default is None


def test_scan_local_models_audio_separator_and_hfa(tmp_path: Path) -> None:
    sep_dir = tmp_path / "sep"
    sep_dir.mkdir()
    (sep_dir / "b.ckpt").write_bytes(b"")
    (sep_dir / "a.onnx").write_bytes(b"")
    (sep_dir / "c.pth").write_bytes(b"")
    (sep_dir / "ignore.json").write_text("{}", encoding="utf-8")

    resolved, models, default_model = backends.scan_local_models(
        "separator", "audio-separator", model_dir=sep_dir
    )
    assert resolved == sep_dir
    assert models == ["a.onnx", "b.ckpt", "c.pth"]
    assert default_model == "a.onnx"

    hfa_dir = tmp_path / "hfa"
    hfa_dir.mkdir()
    _, empty_models, empty_default = backends.scan_local_models(
        "aligner", "hfa", model_dir=hfa_dir
    )
    assert empty_models == []
    assert empty_default is None

    (hfa_dir / "model.onnx").write_bytes(b"")
    _, hfa_models, hfa_default = backends.scan_local_models(
        "aligner", "hfa", model_dir=hfa_dir
    )
    assert hfa_models == ["model.onnx"]
    assert hfa_default == "model.onnx"


def test_default_registry_forwards_aligner_model_dir_env(tmp_path: Path) -> None:
    from karakara_core.adapters import DefaultRegistry
    from karakara_core.adapters.aligner_local import SubprocessAligner
    from karakara_core.compute import EndpointSpec

    spec = EndpointSpec(
        capability="aligner",
        backend="hfa",
        command=("python", "fake_aligner.py", "--port", "0"),
        model_dir=tmp_path,
    )
    built, managed = DefaultRegistry().build(spec)
    assert managed is True
    assert isinstance(built, SubprocessAligner)
    assert built._extra_env == {"KARAKARA_ALIGNER_MODEL_DIR": str(tmp_path)}
