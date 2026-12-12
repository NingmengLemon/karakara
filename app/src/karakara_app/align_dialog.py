"""对齐选项对话框和 app 侧设置。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, cast

from karakara_core.backends import (
    ALIGNER_BACKENDS,
    DEFAULT_ALIGNER_BACKEND,
    DEFAULT_SEPARATOR_BACKEND,
    SEPARATOR_BACKENDS,
    resolve_aligner_url,
    resolve_granularity,
)
from karakara_core.service import AlignOptions
from karakara_core.trim import TailTrimConfig
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from karakara_app.i18n import tr

LANGUAGES = ("auto", "zh", "ja", "en")
POLICIES = ("realign", "preserve")


@dataclass(frozen=True)
class AlignSettings:
    engine_url: str = ""
    only_lines: tuple[int, ...] | None = None
    aligner_backend: str = DEFAULT_ALIGNER_BACKEND
    aligner_url: str = ""
    aligner_language: str = "auto"
    separator_backend: str = DEFAULT_SEPARATOR_BACKEND
    separator_model: str = ""
    offset_ms: float = 0.0
    min_vocal_activity: float = 0.01
    existing_byword_policy: str = "realign"
    trim_line_tail: bool = False

    def resolved_aligner_url(self) -> str:
        return self.aligner_url.strip() or resolve_aligner_url(self.aligner_backend)

    def to_request_options(self) -> dict[str, object]:
        return {
            "aligner_backend": self.aligner_backend,
            "only_lines": list(self.only_lines)
            if self.only_lines is not None
            else None,
            # 留空 / None 表示用 engine 自己的配置，不把本机默认值硬编码进 job。
            "aligner_url": self.aligner_url.strip() or None,
            "aligner_timeout": None,
            "separator_backend": self.separator_backend,
            "separator_model": self.separator_model or None,
            "separator_device": None,
            "language": self.aligner_language,
            "target_lang": None,
            "ja_granularity": resolve_granularity(self.aligner_backend, None),
            "offset_ms": self.offset_ms,
            "estimate_offset": False,
            "min_vocal_activity": self.min_vocal_activity,
            "existing_byword_policy": self.existing_byword_policy,
            "refine_collapsed_words": False,
            "trim_line_tail": self.trim_line_tail,
        }

    def to_options(self) -> AlignOptions:
        return AlignOptions(
            aligner_language=cast(Any, self.aligner_language),
            only_lines=self.only_lines,
            ja_granularity=resolve_granularity(self.aligner_backend, None),
            offset_ms=self.offset_ms,
            min_vocal_activity=self.min_vocal_activity,
            existing_byword_policy=cast(
                Literal["realign", "preserve"], self.existing_byword_policy
            ),
            trim_line_tail=TailTrimConfig() if self.trim_line_tail else None,
            aligner_backend=self.aligner_backend,
            separator_backend=self.separator_backend,
            separator_model=self.separator_model or None,
        )


class AlignDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        settings: AlignSettings | None = None,
    ) -> None:
        super().__init__(parent)
        initial = settings or AlignSettings()
        self.setWindowTitle(tr("align.title"))
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.engine_url = QLineEdit(initial.engine_url)
        self.engine_url.setPlaceholderText(tr("align.engine_url_hint"))
        form.addRow(tr("align.engine_url"), self.engine_url)

        self.aligner_backend = QComboBox()
        for name, backend in ALIGNER_BACKENDS.items():
            self.aligner_backend.addItem(name)
            self.aligner_backend.setItemData(
                self.aligner_backend.count() - 1, backend.description, 3
            )
        self.aligner_backend.setCurrentText(initial.aligner_backend)
        form.addRow(tr("align.aligner_backend"), self.aligner_backend)

        self.aligner_url = QLineEdit(initial.aligner_url)
        self._update_url_placeholder()
        self.aligner_backend.currentTextChanged.connect(
            lambda _text: self._update_url_placeholder()
        )
        form.addRow(tr("align.aligner_url"), self.aligner_url)

        self.language = QComboBox()
        self.language.addItems(LANGUAGES)
        self.language.setCurrentText(initial.aligner_language)
        form.addRow(tr("align.language"), self.language)

        self.separator_backend = QComboBox()
        for name, backend in SEPARATOR_BACKENDS.items():
            self.separator_backend.addItem(name)
            self.separator_backend.setItemData(
                self.separator_backend.count() - 1, backend.description, 3
            )
        self.separator_backend.setCurrentText(initial.separator_backend)
        form.addRow(tr("align.separator_backend"), self.separator_backend)

        self.separator_model = QLineEdit(initial.separator_model)
        self.separator_model.setPlaceholderText("UVR_Demucs_Model_1")
        form.addRow(tr("align.separator_model"), self.separator_model)

        self.offset = QDoubleSpinBox()
        self.offset.setRange(-30_000, 30_000)
        self.offset.setDecimals(0)
        self.offset.setSuffix(" ms")
        self.offset.setValue(initial.offset_ms)
        form.addRow(tr("align.manual_offset"), self.offset)

        self.min_activity = QDoubleSpinBox()
        self.min_activity.setRange(0.0, 1.0)
        self.min_activity.setDecimals(3)
        self.min_activity.setSingleStep(0.01)
        self.min_activity.setValue(initial.min_vocal_activity)
        form.addRow(tr("align.min_activity"), self.min_activity)

        self.policy = QComboBox()
        self.policy.addItems(POLICIES)
        self.policy.setCurrentText(initial.existing_byword_policy)
        form.addRow(tr("align.existing_byword"), self.policy)

        self.trim = QCheckBox(tr("align.trim_tail"))
        self.trim.setChecked(initial.trim_line_tail)
        form.addRow("", self.trim)

        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _update_url_placeholder(self) -> None:
        self.aligner_url.setPlaceholderText(
            resolve_aligner_url(self.aligner_backend.currentText())
        )

    def settings(self) -> AlignSettings:
        return AlignSettings(
            engine_url=self.engine_url.text().strip(),
            aligner_backend=self.aligner_backend.currentText(),
            aligner_url=self.aligner_url.text(),
            aligner_language=self.language.currentText(),
            separator_backend=self.separator_backend.currentText(),
            separator_model=self.separator_model.text(),
            offset_ms=self.offset.value(),
            min_vocal_activity=self.min_activity.value(),
            existing_byword_policy=self.policy.currentText(),
            trim_line_tail=self.trim.isChecked(),
        )
