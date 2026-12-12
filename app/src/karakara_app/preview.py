"""歌词预览条：跟随播放头显示当前行、前后行和当前词。"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QWidget

from karakara_app.i18n import tr
from karakara_app.model import LyricLine, LyricTrack, Project
from karakara_app.theme import ACCENT, BG, MUTED, PANEL, SELECTED, WORD_ACTIVE


class LyricsPreview(QWidget):
    def __init__(self, project: Project, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project = project
        self.position_ms = 0.0
        self.active_track = ("lyric", 0)
        self.setMinimumHeight(120)

    def set_project(self, project: Project) -> None:
        self.project = project
        self.update()

    def set_position(self, position_ms: float) -> None:
        self.position_ms = position_ms
        self.update()

    def set_active_track(self, track: tuple[str, int] | None) -> None:
        if track is not None and track[0] == "lyric":
            self.active_track = track
        self.update()

    def _track(self) -> LyricTrack | None:
        if not self.project.lyric_tracks:
            return None
        index = self.active_track[1]
        if not 0 <= index < len(self.project.lyric_tracks):
            index = 0
        return self.project.lyric_tracks[index]

    def _context(
        self,
    ) -> tuple[
        LyricLine | None,
        LyricLine | None,
        LyricLine | None,
        int,
        float | None,
    ]:
        """返回 (上一行, 当前行, 下一行, 下一行索引, 间隙毫秒)。

        当前行只在播放头真正落在行区间里时存在；落在块间间隙时当前行为
        ``None``，这样预览就不会把下一行伪装成正在唱的行。
        """
        track = self._track()
        if track is None or not track.lines:
            return None, None, None, -1, None
        lines = track.lines
        for index, line in enumerate(lines):
            if line.start_ms <= self.position_ms < line.end_ms:
                previous = lines[index - 1] if index > 0 else None
                following = lines[index + 1] if index + 1 < len(lines) else None
                return previous, line, following, index + 1, None
        candidates = [
            i for i, line in enumerate(lines) if line.start_ms >= self.position_ms
        ]
        if candidates:
            index = candidates[0]
            previous = lines[index - 1] if index > 0 else None
            gap = (
                lines[index].start_ms - previous.end_ms
                if previous is not None
                else None
            )
            return previous, None, lines[index], index, gap
        return lines[-1], None, None, len(lines), None

    def _nearest_line(self) -> tuple[LyricLine | None, int]:
        """兼容测试/调用方：返回播放头所在行；间隙时返回下一行。"""
        _, current, following, next_index, _ = self._context()
        if current is not None:
            track = self._track()
            if track is None:
                return None, -1
            return current, track.lines.index(current)
        return following, next_index

    def _paint_line(
        self,
        painter: QPainter,
        line: LyricLine,
        y: float,
        *,
        active: bool,
        width: float,
    ) -> None:
        font = QFont("Segoe UI", 20 if active else 11)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        color = QColor(SELECTED if active else MUTED)
        painter.setPen(color)
        if not line.words:
            text = metrics.elidedText(
                line.text, Qt.TextElideMode.ElideRight, int(width)
            )
            painter.drawText(QRectF(24, y, width, metrics.height() + 8), text)
            return

        x = 24.0
        for word in line.words:
            word_color = QColor(SELECTED)
            if active and word.start_ms <= self.position_ms < word.end_ms:
                word_color = QColor(WORD_ACTIVE)
            painter.setPen(word_color)
            painter.drawText(
                QRectF(x, y, width - (x - 24), metrics.height() + 8), word.text
            )
            x += metrics.horizontalAdvance(word.text)
            if x > 24 + width:
                break

    def paintEvent(self, event) -> None:  # noqa: ANN001
        del event
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(BG))
        painter.fillRect(QRectF(0, 0, self.width(), 28), QColor(PANEL))
        painter.setPen(QColor(MUTED))
        painter.setFont(QFont("Segoe UI", 9))
        painter.drawText(QRectF(12, 0, self.width() - 24, 28), tr("ui.preview"))

        track = self._track()
        if track is None or not track.lines:
            painter.setPen(QColor(MUTED))
            painter.setFont(QFont("Segoe UI", 12))
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, tr("ui.no_lyrics_loaded")
            )
            return

        previous, current, following, _next_index, gap = self._context()
        width = max(100.0, self.width() - 48)
        if previous is not None:
            self._paint_line(painter, previous, 34, active=False, width=width)
        if current is not None:
            self._paint_line(painter, current, 58, active=True, width=width)
            if current.translation:
                painter.setPen(QColor(MUTED))
                painter.setFont(QFont("Segoe UI", 10))
                painter.drawText(QRectF(24, 92, width, 20), current.translation)
            if following is not None:
                self._paint_line(painter, following, 118, active=False, width=width)
            painter.setPen(QColor(ACCENT))
            painter.setBrush(QColor(ACCENT))
            painter.drawEllipse(QRectF(10, 66, 5, 5))
            return

        if following is not None:
            self._paint_line(painter, following, 108, active=False, width=width)
        painter.setPen(QColor(MUTED))
        painter.setFont(QFont("Segoe UI", 10))
        if gap is not None:
            text = f"{tr('gap')} {gap / 1000.0:.2f}s"
        elif previous is None and following is not None:
            text = tr("ui.before_first_line")
        else:
            text = tr("ui.after_last_line")
        painter.drawText(
            QRectF(24, 70, width, 22),
            Qt.AlignmentFlag.AlignLeft,
            text,
        )
