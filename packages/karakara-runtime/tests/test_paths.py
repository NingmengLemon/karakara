"""`karakara_runtime.paths` 的仓库定位测试。

这一层把「仓库内文件」的定位收成一个出口，所以自己也要被钉住：往上找标记必须找到**真的**
仓库根（而不是上层某个碰巧有 pyproject.toml 的目录），解析结果必须是绝对路径、必须真的
存在、且**与 CWD 无关**。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from karakara_runtime.paths import REPO_ROOT, repo_file, repo_path, repo_root

#: 一个真实存在的仓库内文件（worker 现在是独立 project，用它的 pyproject 当样例）。
WORKER_ENTRY = "workers/separator-demucs/pyproject.toml"


def test_repo_root_points_at_the_repository() -> None:
    """标记式定位替代了「`__file__` 往上数几层」的常数，所以在这里钉住标记本身。"""
    assert (REPO_ROOT / "pyproject.toml").is_file()
    assert "[tool.uv.workspace]" in (REPO_ROOT / "pyproject.toml").read_text(
        encoding="utf-8"
    )
    assert (REPO_ROOT / "packages" / "karakara-runtime" / "pyproject.toml").is_file()
    assert (REPO_ROOT / "docs" / "README.md").is_file()


def test_repo_root_is_independent_of_where_it_starts() -> None:
    """从核心包里调用与从 worker 包里调用，必须得到同一个根。"""
    assert repo_root(Path(__file__).resolve()) == REPO_ROOT
    assert repo_root(REPO_ROOT / "packages" / "karakara" / "src") == REPO_ROOT


def test_repo_root_reports_what_it_was_looking_for(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="找不到仓库根"):
        repo_root(tmp_path)


def test_repo_path_returns_an_existing_absolute_path() -> None:
    path = repo_path(WORKER_ENTRY)
    assert path.is_absolute()
    assert path.is_file()
    assert path == REPO_ROOT / WORKER_ENTRY


def test_repo_path_accepts_directories() -> None:
    """worker 的启动目标是**目录**（各自一个 uv project），所以这一层不能只认文件。"""
    assert repo_path("workers").is_dir()


def test_repo_file_rejects_a_directory() -> None:
    with pytest.raises(FileNotFoundError, match="不是文件"):
        repo_file("workers")


def test_repo_path_is_independent_of_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归：换到别的目录后解析结果不能变。"""
    monkeypatch.chdir(tmp_path)
    assert repo_path(WORKER_ENTRY) == REPO_ROOT / WORKER_ENTRY
    assert repo_path(WORKER_ENTRY).is_file()


def test_repo_path_accepts_an_absolute_path() -> None:
    absolute = REPO_ROOT / WORKER_ENTRY
    assert repo_path(absolute) == absolute


def test_repo_path_rejects_a_missing_target() -> None:
    """缺文件时要给出可执行的补救信息，而不是让 uv 抛一句难懂的错。"""
    with pytest.raises(FileNotFoundError) as excinfo:
        repo_path("workers/definitely-not-here/pyproject.toml")

    message = str(excinfo.value)
    assert "definitely-not-here" in message
    assert "KARAKARA_SEPARATOR_CMD" in message
