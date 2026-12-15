"""`karakara-app` 入口。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from karakara_app.i18n import LANGUAGES, language_from_environment, set_language, tr
from karakara_app.model import Project
from karakara_app.ui.main_window import MainWindow, apply_dark_theme


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="karakara-app")
    parser.add_argument("--project", type=Path, help="打开 karakara 工程 JSON")
    parser.add_argument("--audio", type=Path, help="导入音频文件")
    parser.add_argument("--lyrics", type=Path, help="导入歌词（LRC/SRT/WebVTT）")
    parser.add_argument(
        "--lang",
        choices=LANGUAGES,
        default=language_from_environment(),
        help="界面语言（默认读 KARAKARA_APP_LANG，否则 en）",
    )
    args = parser.parse_args(argv)
    set_language(args.lang)

    app = QApplication(sys.argv if argv is None else [sys.argv[0], *argv])
    apply_dark_theme(app)

    window = MainWindow(Project.empty())
    if args.project is not None:
        try:
            window.load_project_path(args.project)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(None, tr("dialog.open_project"), str(exc))
            return 1
    window.show()
    if args.audio is not None:
        try:
            window.load_audio_path(args.audio)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(None, tr("dialog.import_audio"), str(exc))
            return 1
    if args.lyrics is not None:
        try:
            window.load_lyrics_path(args.lyrics)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(None, tr("dialog.import_lyrics"), str(exc))
            return 1
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
