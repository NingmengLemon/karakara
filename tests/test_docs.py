"""文档的机械检查。

三件事：

* 相对链接必须指向真实存在的文件。起因：2026-09-21 把 `docs/` 拆成
  `current/` / `records/` / `archive/` 三层，一次性移动了七八个文件。这类重构靠人眼核对
  链接必然漏（`grep` 只能找到写死的路径，找不到指向已删除文件的链接），所以做成闸门。
* 三层结构本身不能退回平铺。
* 现状文档里不能出现**已经搬走的入口路径**。起因：2026-09-25 把 CLI 与图形工具搬进
  `packages/`，命令从 `uv run main.py` 变成 `uv run karakara`。这类「文档还在教旧命令」
  的问题不会让任何测试变红，只会让人照着做然后失败。

只查**相对链接**：外部 URL、纯锚点、以及 `mailto:` 之类不查。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
_SKIP_PREFIXES = ("http://", "https://", "mailto:", "#")
#: 已经搬走的入口：现状文档与 README 里出现就说明有人照着旧结构写。
#: 归档与记录是历史，不扫（它们本来就该保留当时的路径与命令）。
_MOVED_ENTRIES = {
    r"(?<![A-Za-z0-9_])main\.py": "uv run karakara",
    "scripts/offset_gui.py": "uv run --group gui karakara-gui",
    # worker 从 PEP 723 单文件脚本变成独立 uv project，启动方式跟着换了。
    "uv run --script": "uv --project workers/<名字> run python -m <模块>",
    "scripts/separator_worker": "workers/separator-demucs 或 workers/separator-audio-separator",
}


def _markdown_files() -> list[Path]:
    files = [ROOT / "README.md"]
    files.extend(sorted((ROOT / "docs").rglob("*.md")))
    return [path for path in files if path.is_file()]


def _current_reader_facing_files() -> list[Path]:
    """README 与现状文档：这些是「照着做就能跑」的那一层。"""
    return [ROOT / "README.md", *sorted((ROOT / "docs" / "current").rglob("*.md"))]


def _relative_links(path: Path) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        for target in _LINK.findall(line):
            if target.startswith(_SKIP_PREFIXES):
                continue
            found.append((number, target.split("#", 1)[0]))
    return [(number, target) for number, target in found if target]


def test_every_relative_doc_link_resolves() -> None:
    broken: list[str] = []
    for path in _markdown_files():
        for number, target in _relative_links(path):
            resolved = (path.parent / target).resolve()
            if not resolved.exists():
                broken.append(f"{path.relative_to(ROOT)}:{number} -> {target}")

    assert not broken, "文档里有死链：\n" + "\n".join(broken)


def test_docs_root_has_the_three_layers() -> None:
    """三层结构是这次重构的约定，别在后续改动里悄悄退回平铺。"""
    for name in ("current", "records", "archive"):
        directory = ROOT / "docs" / name
        assert directory.is_dir(), f"缺少文档层: docs/{name}"
        assert list(directory.glob("*.md")), f"docs/{name}/ 里没有任何文档"


@pytest.mark.parametrize(
    "stale", ["aligner-backends.md", "known-issues.md", "benchmarks.md"]
)
def test_old_flat_doc_paths_are_gone(stale: str) -> None:
    """旧路径不能复活：内容已经拆到 current/records/archive 里了。"""
    assert not (ROOT / "docs" / stale).exists()


@pytest.mark.parametrize("stale", sorted(_MOVED_ENTRIES))
def test_current_docs_do_not_teach_the_old_entry_points(stale: str) -> None:
    offenders: list[str] = []
    for path in _current_reader_facing_files():
        if re.search(stale, path.read_text(encoding="utf-8")):
            offenders.append(
                f"{path.relative_to(ROOT)} 还在提 {stale!r}，"
                f"应改成 {_MOVED_ENTRIES[stale]!r}"
            )

    assert not offenders, "\n".join(offenders)


@pytest.mark.parametrize("stale", ["main.py", "scripts/offset_gui.py"])
def test_moved_entry_point_files_are_gone(stale: str) -> None:
    """文件本身也没了：CLI 在 `karakara/cli.py`，图形工具在 `karakara_gui/cli.py`。"""
    assert not (ROOT / stale).exists()

    assert not (ROOT / "src").exists(), "旧布局的 src/ 不该还在"
