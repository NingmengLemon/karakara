"""`karakara-app` 入口。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from karakara_app.main_window import MainWindow, apply_dark_theme
from karakara_app.model import Project


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="karakara-app")
    parser.add_argument("--project", type=Path, help="打开 karakara 工程 JSON")
    parser.add_argument("--audio", type=Path, help="打开音频文件")
    parser.add_argument("--lyrics", type=Path, help="导入 LRC")
    args = parser.parse_args(argv)

    app = QApplication(sys.argv if argv is None else [sys.argv[0], *argv])
    apply_dark_theme(app)

    project = Project.load(args.project) if args.project else Project.empty()
    window = MainWindow(project, project_path=args.project)
    window.show()
    if args.audio is not None:
        window.load_audio_path(args.audio)
    elif project.audio_tracks and project.audio_tracks[0].path:
        window.load_audio_path(project.audio_tracks[0].path, mark_dirty=False)
    if args.lyrics is not None:
        window.load_lyrics_path(args.lyrics)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
