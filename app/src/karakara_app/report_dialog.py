"""逐行对齐报告。"""

from __future__ import annotations

from karakara_core.reports import RunReport
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from karakara_app.i18n import tr


def _format_ms(value: float | None) -> str:
    if value is None:
        return ""
    return f"{value / 1000:.3f}s"


class ReportDialog(QDialog):
    line_selected = Signal(int)

    def __init__(self, report: RunReport, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.report = report
        self.setWindowTitle(tr("report.title"))
        self.resize(1_000, 560)
        layout = QVBoxLayout(self)
        counts = report.counts
        summary = QLabel(
            tr(
                "status.alignment_summary",
                aligned=counts.aligned,
                total=counts.total_lines,
                preserved=counts.preserved,
                skipped=counts.skipped,
                failed=counts.failed,
                units=counts.units,
                zero=counts.zero_length,
            )
        )
        layout.addWidget(summary)
        if report.warnings:
            warnings = QLabel("\n".join(report.warnings))
            warnings.setWordWrap(True)
            warnings.setStyleSheet("color: #f0b46c;")
            layout.addWidget(warnings)

        table = QTableWidget(len(report.lines), 11, self)
        table.setHorizontalHeaderLabels(
            [
                tr("report.col.index"),
                tr("report.col.status"),
                tr("report.col.units"),
                tr("report.col.zero"),
                tr("report.col.coverage"),
                tr("report.col.start"),
                tr("report.col.end"),
                tr("report.col.trimmed"),
                tr("report.col.reason"),
                tr("report.col.warnings"),
                tr("report.col.text"),
            ]
        )
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        table.verticalHeader().setVisible(False)
        for row, line in enumerate(report.lines):
            values = [
                str(line.index + 1),
                tr(f"report.status.{line.status}"),
                str(line.units),
                str(line.zero_length),
                f"{line.coverage * 100:.1f}%" if line.coverage is not None else "",
                _format_ms(line.start_ms),
                _format_ms(line.end_ms),
                tr("report.yes") if line.trimmed else "",
                line.reason or "",
                "; ".join(line.warnings),
                line.text,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column in (0, 2, 3, 4, 5, 6):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight)
                table.setItem(row, column, item)
        table.resizeColumnsToContents()
        table.horizontalHeader().setStretchLastSection(True)
        self.table = table
        table.cellDoubleClicked.connect(
            lambda row, _column: self.line_selected.emit(row)
        )
        layout.addWidget(table, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
