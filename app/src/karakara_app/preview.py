"""歌词预览条：跟随播放头显示当前行、前后行和当前词。"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QWidget

from karakara_app.model import LyricLine, LyricTrack, Project

BG = "#111318"
PANEL = "#181c22"
ACTIVE = "#ffffff"
MUTED = "#8b93a1"
ACCENT = "#ffd166"
WORD_ACTIVE = "#4aa3ff"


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

    def _nearest_line(self) -> tuple[LyricLine | None, int]:
        track = self._track()
        if track is None or not track.lines:
            return None, -1
        lines = track.lines
        for index, line in enumerate(lines):
            if line.start_ms <= self.position_ms < line.end_ms:
                return line, index
        candidates = [
            i for i, line in enumerate(lines) if line.start_ms >= self.position_ms
        ]
        if candidates:
            index = candidates[0]
            return lines[index], index
        return lines[-1], len(lines) - 1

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
        color = QColor(ACTIVE if active else MUTED)
        painter.setPen(color)
        if not line.words:
            text = metrics.elidedText(
                line.text, Qt.TextElideMode.ElideRight, int(width)
            )
            painter.drawText(QRectF(24, y, width, metrics.height() + 8), text)
            return

        x = 24.0
        for word in line.words:
            word_color = QColor(ACTIVE)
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
        painter.drawText(QRectF(12, 0, self.width() - 24, 28), "PREVIEW")

        track = self._track()
        if track is None or not track.lines:
            painter.setPen(QColor(MUTED))
            painter.setFont(QFont("Segoe UI", 12))
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, "No lyrics loaded"
            )
            return

        line, index = self._nearest_line()
        if line is None:
            return
        width = max(100.0, self.width() - 48)
        lines = track.lines
        if index > 0:
            self._paint_line(painter, lines[index - 1], 34, active=False, width=width)
        self._paint_line(painter, line, 58, active=True, width=width)
        if line.translation:
            painter.setPen(QColor(MUTED))
            painter.setFont(QFont("Segoe UI", 10))
            painter.drawText(
                QRectF(24, 92, width, 20),
                line.translation,
            )
        if index + 1 < len(lines):
            self._paint_line(painter, lines[index + 1], 118, active=False, width=width)
        painter.setPen(QColor(ACCENT))
        painter.setBrush(QColor(ACCENT))
        painter.drawEllipse(QRectF(10, 66, 5, 5))
