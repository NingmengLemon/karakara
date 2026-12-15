"""仓库内文件的定位。

存在的理由：worker 要靠绝对路径拉起，而**相对路径是按当前工作目录解析的**。实测从仓库外
运行主程序时，uv 去找 ``E:\\workers\\separator-demucs\\…`` 之类会失败，而主程序拿到的只是
「分离 worker 提前退出（returncode=2）」，看不出是路径问题。``metadata_filter.toml`` 也曾经
按 CWD 找同名文件。

统一走 :func:`repo_path` / :func:`repo_file`，这类问题就只会有一个出口。

**为什么是「往上找标记」而不是「`__file__` 往上数几层」**：这个包同时被
``packages/karakara-core/src/karakara_core/…`` 与 ``workers/*/src/*/…`` 里的代码用，两边的深度不一样，
数层数就得各写一个常数，布局一动还会静默指错目录。改成找标记之后，深度与调用者无关，
``packages/karakara-runtime/tests/test_paths.py`` 钉住标记本身。
"""

from __future__ import annotations

import os
from pathlib import Path

#: 仓库根的判据：工作区根 pyproject（含 `[tool.uv.workspace]`）+ 这两个目录。
#: 三个一起要求，是为了不会误认到上层某个碰巧有 pyproject.toml 的目录。
_WORKSPACE_MARKER = "[tool.uv.workspace]"
_SIBLING_MARKERS = ("packages", "docs")


def repo_root(start: str | Path | None = None) -> Path:
    """从 ``start``（默认本文件）往上找到仓库根。

    Raises:
        RuntimeError: 一路到盘符都没找到。这通常意味着本项目不是以 editable 方式安装的
            （源码不在仓库里），或者仓库布局换过了。
    """
    current = Path(start).resolve() if start is not None else Path(__file__).resolve()
    for candidate in (current, *current.parents):
        pyproject = candidate / "pyproject.toml"
        if not pyproject.is_file():
            continue
        if _WORKSPACE_MARKER not in pyproject.read_text(encoding="utf-8"):
            continue
        if all((candidate / name).is_dir() for name in _SIBLING_MARKERS):
            return candidate
    raise RuntimeError(
        f"从 {current} 往上找不到仓库根（判据: pyproject.toml 里有 "
        f"{_WORKSPACE_MARKER!r} 且存在 {_SIBLING_MARKERS}）。"
        f"若非 editable 安装，仓库里的脚本与模型目录不会随包分发"
    )


#: 仓库根目录。导入时算一次。
REPO_ROOT = repo_root()


def repo_path(relative: str | Path) -> Path:
    """把仓库内的相对路径解析成绝对路径，并校验它确实存在（文件或目录都行）。

    Args:
        relative: 相对仓库根的路径（如 ``workers/separator-demucs``）。
            绝对路径按原样校验。

    Returns:
        绝对路径。

    Raises:
        FileNotFoundError: 目标不存在。
    """
    path = Path(relative)
    resolved = path if path.is_absolute() else REPO_ROOT / path
    if not resolved.exists():
        raise FileNotFoundError(
            f"仓库内路径不存在: {resolved}（相对仓库根 {REPO_ROOT}）。"
            f"若本项目不是以 editable 方式安装的，仓库里的脚本与模型不会随包分发，"
            f"请用 --separator-cmd 或显式 command 指定 worker"
        )
    return resolved


def repo_file(relative: str | Path) -> Path:
    """:func:`repo_path` 的严格版：要求目标是**文件**。

    worker 的启动路径是目录（走 :func:`repo_path`），配置文件与脚本是文件。分开两个名字，
    是为了让「以为给了个文件，其实是目录」这类错误在解析处就报出来。
    """
    resolved = repo_path(relative)
    if not resolved.is_file():
        raise FileNotFoundError(f"仓库内的路径不是文件: {resolved}")
    return resolved


def venv_script_path(project: str | Path, script: str) -> Path:
    """worker project 已同步 venv 里的 console script 路径。

    默认节点启动直接执行这个路径，不在运行时调用 uv 或任何包管理器。Windows 的
    console script 带 ``.exe``，POSIX 没有后缀；脚本名由后端登记表给出。路径按
    :func:`repo_path` 解析，所以与当前工作目录无关。
    """
    project_dir = repo_path(project)
    if os.name == "nt":
        return project_dir / ".venv" / "Scripts" / f"{script}.exe"
    return project_dir / ".venv" / "bin" / script
