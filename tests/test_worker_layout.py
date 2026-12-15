"""worker project 的结构闸门。

worker 与对齐服务是**独立的 uv project**（各自一个 lock 与 `.venv`），不是 workspace
成员；这条边界靠约定维持，所以做成机械检查而不是写在文档里：

* 登记表（`karakara_core.backends`）里写的 project / 模块必须真实存在，且入口模块接上了
  日志配置（否则那个进程的诊断信息没有时间戳、级别也调不动，等到需要它时才发现）；
* project 必须声明对 `karakara-runtime` 的**路径依赖**（协议与日志配置只有一份）；
* 它们**不能**混进 workspace（混进去就要共享根 `.venv`，而它们的 numpy 诉求相反）。

跑在仓库根的测试里（而不是各 project 里），是因为它跨包：登记表在核心、代码在 `workers/`。
"""

from __future__ import annotations

import re

import pytest
from karakara_core.backends import ALIGNER_BACKENDS, SEPARATOR_BACKENDS
from karakara_runtime.paths import REPO_ROOT

#: 进程标签（日志行里的 `[demucs]`）必须互不相同，否则同一个终端里分不清谁写的。
#: 入口把字面量作为 `default` 传入，允许父进程用 KARAKARA_WORKER_TAG 覆盖。
_CALL = re.compile(r'setup_worker_logging\(\s*default="([\w-]+)"')


def _entries() -> list[tuple[str, str, str]]:
    """(名字, project 目录, 模块名)。分离与对齐一起查。"""
    return [
        (name, entry.project, entry.module)
        for name, entry in {**SEPARATOR_BACKENDS, **ALIGNER_BACKENDS}.items()
    ]


@pytest.mark.parametrize(("name", "project", "module"), _entries(), ids=lambda v: v)
def test_entry_module_wires_up_the_shared_logging(
    name: str, project: str, module: str
) -> None:
    text = (REPO_ROOT / project / "src" / module / "__main__.py").read_text(
        encoding="utf-8"
    )

    assert "setup_worker_logging(" in text
    tags = _CALL.findall(text)
    assert len(tags) == 1, f"{name} 的入口应当正好调用一次 setup_worker_logging"


def test_worker_tags_are_unique() -> None:
    found: list[str] = []
    for _, project, module in _entries():
        text = (REPO_ROOT / project / "src" / module / "__main__.py").read_text(
            encoding="utf-8"
        )
        found.extend(_CALL.findall(text))

    assert len(found) == len(set(found)), f"进程标签撞车: {found}"


@pytest.mark.parametrize(("name", "project", "module"), _entries(), ids=lambda v: v)
def test_projects_depend_on_the_shared_runtime_by_path(
    name: str, project: str, module: str
) -> None:
    text = (REPO_ROOT / project / "pyproject.toml").read_text(encoding="utf-8")

    assert '"karakara-runtime"' in text, f"{name} 没有声明对 karakara-runtime 的依赖"
    assert 'karakara-runtime = { path = "../../packages/karakara-runtime"' in text, (
        f"{name} 必须用路径依赖（它不会从索引里装到）"
    )
    assert "package = true" in text, f"{name} 不是可分发的包，uv 会跳过它自己的模块"


@pytest.mark.parametrize(("name", "project", "module"), _entries(), ids=lambda v: v)
def test_backend_script_matches_the_worker_console_script(
    name: str, project: str, module: str
) -> None:
    """登记表里的 console script 名必须就是 worker 项目声明的那一个。"""
    entries = {**SEPARATOR_BACKENDS, **ALIGNER_BACKENDS}
    entry = entries[name]
    text = (REPO_ROOT / project / "pyproject.toml").read_text(encoding="utf-8")
    expected = f'{entry.script} = "{module}.__main__:main"'
    assert expected in text, f"{name} 的 console script 声明应为: {expected}"


def test_independent_projects_stay_out_of_the_workspace() -> None:
    """workspace 收 app、core、engine、runtime；只有重依赖 worker 留在外面。

    worker 混进 workspace 会让根 `.venv` 里出现 torch（且 numpy 诉求互相冲突）；
    engine 的 Web 服务栈不重，与其它成员共享根环境。
    """
    root = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")

    match = re.search(r"^members = \[([^\]]+)\]$", root, re.MULTILINE)
    assert match is not None, "根 pyproject 里没有 members 列表"
    assert re.findall(r'"([^"]+)"', match.group(1)) == [
        "app",
        "packages/karakara-core",
        "packages/karakara-engine",
        "packages/karakara-runtime",
    ]
    assert "workers" not in match.group(1), (
        "workers/ 不该出现在 workspace 的 members 里"
    )
    assert "packages/karakara-engine" in match.group(1), (
        "engine 应与 app/core/runtime 共享根环境"
    )


def test_every_worker_project_has_a_lock() -> None:
    """独立 project 的依赖要被 lock 住，否则每个环境解析出来的东西会随时间漂。"""
    missing = [
        project
        for _, project, _ in _entries()
        if not (REPO_ROOT / project / "uv.lock").is_file()
    ]

    assert not missing, f"这些 worker project 没有 uv.lock: {missing}"


def test_every_worker_project_limits_the_platform() -> None:
    """`uv lock` 默认按所有平台解一遍，而本项目只在 Windows 上跑。

    实测代价：demucs 的 git 版本在 darwin 上把 torch 钉在 <2.3，不加这行就 lock 不出来，
    报错还指向一个根本不会运行的平台。
    """
    missing = [
        project
        for _, project, _ in _entries()
        if 'environments = ["sys_platform == \\"win32\\""]'
        not in (REPO_ROOT / project / "pyproject.toml").read_text(encoding="utf-8")
    ]

    assert not missing, f"这些 worker project 没有限定平台: {missing}"


def test_worker_sources_are_all_standard_library() -> None:
    """`karakara-runtime` 要装进三个重环境，所以它自己不能有第三方依赖。"""
    text = (REPO_ROOT / "packages" / "karakara-runtime" / "pyproject.toml").read_text(
        encoding="utf-8"
    )

    assert re.search(r"^dependencies = \[\]$", text, re.MULTILINE), (
        "karakara-runtime 的运行时依赖必须为空"
    )


def test_scripts_directory_only_has_development_tools() -> None:
    """worker 搬进 `workers/` 之后，`scripts/` 只剩开发与评估脚本。"""
    names = {path.name for path in (REPO_ROOT / "scripts").glob("*.py")}

    assert names == {
        "check_aligner_stability.py",
        "compare_separators.py",
        "check_all.py",
    } or names == {
        "check_aligner_stability.py",
        "compare_separators.py",
    }, f"scripts/ 里出现了不该在这的东西: {sorted(names)}"


def test_no_leftover_pep723_worker_scripts() -> None:
    """旧的单文件 worker 不能复活：它们的环境由各自的 project 提供。"""
    for stale in (
        "scripts/separator_worker.py",
        "scripts/separator_worker_audio_separator.py",
        "scripts/hubertfa_aligner_server.py",
        "scripts/worker_logging.py",
    ):
        assert not (REPO_ROOT / stale).exists(), f"{stale} 应该已经搬进 workers/"


def test_backend_modules_do_not_reach_into_site_packages() -> None:
    """`third_party/` 只允许 hfa 的推理层按运行时路径塞进 sys.path。

    这是唯一一处「静态解析看不到的 import」，所以限定在一个文件里：
    别的地方再冒出来，说明有人把上游代码的用法抄散了。
    """
    offenders: list[str] = []
    for child in (REPO_ROOT / "workers").glob("*/src/*/*.py"):
        text = child.read_text(encoding="utf-8")
        if "sys.path.insert" in text:
            # as_posix：Windows 上是反斜杠，直接比字符串会挂，而这不是被测的东西。
            offenders.append(child.relative_to(REPO_ROOT).as_posix())

    assert offenders == ["workers/aligner-hfa/src/karakara_align_hfa/inference.py"], (
        f"sys.path.insert 只该出现在 hfa 的推理层: {offenders}"
    )


def test_repo_root_is_the_only_place_that_knows_the_layout() -> None:
    """各 worker 不许自己数目录层数找仓库根（那是 `karakara_runtime.paths` 的活）。"""
    offenders: list[str] = []
    for child in (REPO_ROOT / "workers").glob("*/src/*/*.py"):
        text = child.read_text(encoding="utf-8")
        if "parents[" in text or "PROJECT_ROOT" in text:
            offenders.append(child.relative_to(REPO_ROOT).as_posix())

    assert not offenders, f"这些模块在自己算仓库根: {offenders}"


def test_justfile_only_points_at_projects_that_exist() -> None:
    """justfile 里的 project 与模块名会随重构腐烂，而且只有真跑起来才会发现。

    这是「顺手记下常用命令」的代价：多了一处要知道布局的地方，所以也钉一下。
    """
    text = (REPO_ROOT / "justfile").read_text(encoding="utf-8")

    referenced = set(re.findall(r"workers/[\w-]+", text))
    assert referenced, "justfile 里至少该引用一个 worker project"
    missing = [
        path
        for path in sorted(referenced)
        if not (REPO_ROOT / path / "pyproject.toml").is_file()
    ]
    assert not missing, f"justfile 指向了不存在的 project: {missing}"

    modules = re.findall(r"workers/([\w-]+) run python -m (\w+)", text)
    assert modules, "justfile 里至少该有一条 `uv --project workers/… run python -m …`"
    wrong = [
        f"workers/{project} -> {module}"
        for project, module in modules
        if not (REPO_ROOT / "workers" / project / "src" / module).is_dir()
    ]
    assert not wrong, f"justfile 里的模块名对不上: {wrong}"
