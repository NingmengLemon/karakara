"""对齐/分离后端登记表、worker 包、CLI 三者之间的一致性。

起因：这个项目踩过一次「客户端默认指向 8787、服务端默认监听 8000」的坑
（见 docs/archive/changelog.md）。现在后端有多个、各自有默认端口与**语言能力**，
更需要一道机械检查：登记表里的脚本要真实存在、脚本里的默认端口/地址要与登记表
一致、两个后端不能撞端口、登记表声称支持的语言要与服务端真正接受的一致。

这些检查都是**离线**的（读源码、不比网络），所以可以在 CI 里跑。
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
from karakara_cli import cli as main_module
from karakara_core import backends
from karakara_core.backends import (
    ALIGNER_BACKENDS,
    SEPARATOR_BACKENDS,
    UnsupportedAlignerLanguage,
    ensure_aligner_language,
    resolve_aligner_url,
    resolve_timeout,
)
from karakara_runtime.paths import REPO_ROOT as _ROOT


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


def _choices(main_module: Any, dest: str) -> tuple[str, ...]:
    action = next(
        action for action in main_module.build_parser()._actions if action.dest == dest
    )
    return tuple(action.choices or ())


def _form_fields(entry: Any) -> set[str]:
    """服务端 ``align`` 签名里被声明成表单字段（``File`` / ``Form``）的参数名。

    两个后端各写一份实现，靠这个集合机械地钉住「契约形状一致」这件事，而不是靠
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
    assert len(ports) == len(set(ports)), f"两个后端撞了同一个端口: {ports}"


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


def test_qwen3_registry_languages_are_all_mappable_by_the_client() -> None:
    """Qwen3 登记表里的语言都必须能被客户端映射成服务端语言名。

    客户端 ``_LANGUAGE_NAMES`` 是「ISO 代码 → 服务名」的唯一映射表；登记表声称支持
    但映射表里没有的代码，会被原样透传给服务端（服务端只认名字）→ 400。
    """
    from karakara_core.aligner.q3fa.impl import _LANGUAGE_NAMES

    unmappable = ALIGNER_BACKENDS["qwen3"].languages - set(_LANGUAGE_NAMES)
    assert not unmappable, f"登记表里有客户端映射不了的语言: {sorted(unmappable)}"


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
    parser = main_module.build_parser()
    assert parser.get_default("aligner_backend") in ALIGNER_BACKENDS
    assert parser.get_default("separator_backend") in SEPARATOR_BACKENDS


# --------------------------------------------------------------------------
# 响应契约：两个服务的表单字段必须一致
# --------------------------------------------------------------------------


def test_both_servers_declare_the_same_form_fields() -> None:
    """两个后端的 `/align` 必须收同一套表单字段。

    客户端**只认地址、不认后端**，所以它对两个服务发的是同一份 `data`。任何一边少
    声明一个字段，客户端就会在那一侧被静默忽略（FastAPI 丢掉未声明的表单字段），
    表现为「参数给了但没生效」。断言精确集合而不是包含关系：加字段必须两边一起加。
    """
    fields = {name: _form_fields(entry) for name, entry in ALIGNER_BACKENDS.items()}

    assert fields["hfa"] == fields["qwen3"], fields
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


def test_qwen3_offers_only_the_default_granularity() -> None:
    """qwen3 没有 G2P 层，粒度由模型决定，所以只该声称支持默认值。"""
    assert ALIGNER_BACKENDS["qwen3"].granularities == frozenset({"word"})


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
    """命令行上「不指定」是 ``None``，实际用哪个由该后端自己的默认值决定。

    不能是一个全局常量：逐字只有带 G2P 层的 hfa 给得起，而 qwen3 拿不到 ``char``，
    全局默认会让不传参数的 qwen3 用户被开跑前的预检直接拦下。
    """
    assert main_module.build_parser().get_default("aligner_ja_granularity") is None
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
    """不指定时两边各自的默认都不会被自己的预检拦下。"""
    for name in ALIGNER_BACKENDS:
        resolved = backends.resolve_granularity(name, None)
        backends.ensure_aligner_granularity(name, resolved)  # 不抛就是通过
    assert backends.resolve_granularity("hfa", None) == "char"
    assert backends.resolve_granularity("qwen3", None) == "word"


@pytest.mark.parametrize("granularity", ["word", "char"])
def test_ensure_granularity_accepts_what_hfa_supports(granularity: str) -> None:
    backends.ensure_aligner_granularity("hfa", granularity)  # 不抛就是通过


def test_ensure_granularity_rejects_char_on_qwen3() -> None:
    with pytest.raises(backends.UnsupportedAlignerGranularity) as info:
        backends.ensure_aligner_granularity("qwen3", "char")
    message = str(info.value)
    # 报错必须**可执行**：说清支持什么、以及换哪个后端能拿到。
    assert "char" in message
    assert "hfa" in message
    assert "word" in message


def test_ensure_granularity_accepts_the_default_on_qwen3() -> None:
    backends.ensure_aligner_granularity("qwen3", "word")


# --------------------------------------------------------------------------
# ensure_aligner_language
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", ["zh", "ja", "en"])
def test_ensure_language_accepts_what_hfa_supports(language: str) -> None:
    ensure_aligner_language("hfa", language)  # 不抛就是通过


@pytest.mark.parametrize("language", ["yue", "ko"])
def test_ensure_language_rejects_what_hfa_lacks(language: str) -> None:
    with pytest.raises(UnsupportedAlignerLanguage) as info:
        ensure_aligner_language("hfa", language)
    message = str(info.value)
    # 报错必须**可执行**：说清支持什么、以及换哪个后端能跑。
    assert language in message
    assert "qwen3" in message
    for supported in ALIGNER_BACKENDS["hfa"].languages:
        assert supported in message


@pytest.mark.parametrize("language", ["zh", "ja", "en", "yue", "ko"])
def test_ensure_language_accepts_everything_qwen3_supports(language: str) -> None:
    ensure_aligner_language("qwen3", language)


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


def test_build_separator_registry_command_uses_the_backend_project() -> None:
    """命令形状：`uv --project <绝对目录> run python -m <模块>`。

    worker 是独立 project（自带 lock 与 .venv），所以不能用 `uv run --script`；
    用 `--project` 而不是 `--directory`，是因为后者会改掉子进程的工作目录。
    """
    entry = SEPARATOR_BACKENDS["audio-separator"]
    separator = backends.build_separator("audio-separator")
    command = separator.command

    assert command[0] == "uv"
    assert command[1] == "--project"
    project = Path(command[2])
    assert project.is_absolute(), "project 目录必须是绝对路径（见下一个用例）"
    assert project == (_ROOT / entry.project).resolve()
    assert command[3:] == ["run", "python", "-m", entry.module]


def test_build_separator_command_survives_another_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归：从仓库外运行时，默认 worker 命令里的脚本路径仍然有效。

    现象：相对路径 ``scripts/separator_worker.py`` 由 uv 按**当前工作目录**解析，
    在别处运行时它去找 ``E:\\scripts\\separator_worker.py``，以 returncode=2 退出，
    主程序只报「分离 worker 提前退出」。实测复现在 `backends.py` 的修复前版本上。
    """
    monkeypatch.chdir(tmp_path)
    separator = backends.build_separator("demucs")

    project = Path(separator.command[2])
    assert project.is_absolute()
    assert (project / "pyproject.toml").is_file(), (
        f"工作目录换到 {tmp_path} 后 project 路径就失效了: {project}"
    )


def test_build_separator_explicit_command_wins() -> None:
    separator = backends.build_separator(
        "demucs", command=["C:/some/python.exe", "my_worker.py"]
    )
    assert separator.command == ["C:/some/python.exe", "my_worker.py"]
