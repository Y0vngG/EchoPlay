from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from echoplay.library_naming import TitleSuggestions


class LibraryAddDialog(QDialog):
    def __init__(self, suggestions: TitleSuggestions, is_collection: bool, parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle("添加合集到曲库" if is_collection else "添加到曲库")
        self.setStyleSheet("QPushButton#libraryNameSuggestion:checked { border-color: palette(highlight); }")
        self.resize(480, 0)
        self.title_from_suggestion = False
        self.artist_input = "default"
        layout = QVBoxLayout(self)
        if is_collection:
            guidance = QLabel(
                "正在编辑第一个分 P。点选提示词可按同一规则调整其余分 P。"
                "手动填写歌手会应用到整个合集。"
            )
            guidance.setWordWrap(True)
            layout.addWidget(guidance)

        phrases = sorted(suggestions.phrases, key=len)
        self.title_input = self._add_field(layout, "歌曲名称", suggestions.title, phrases)
        self.artist_field = self._add_field(layout, "歌手", suggestions.artist, phrases)
        self.title_input.textEdited.connect(self._title_edited)
        self.artist_field.textEdited.connect(self._artist_edited)

        buttons = QDialogButtonBox()
        self.join_button = buttons.addButton("加入", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        self.join_button.setDefault(True)
        self.join_button.setEnabled(bool(self.title_input.text().strip()))
        self.title_input.textChanged.connect(lambda value: self.join_button.setEnabled(bool(value.strip())))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.title_input.setFocus()

    def _add_field(self, layout: QVBoxLayout, label: str, value: str, phrases: list[str]) -> QLineEdit:
        field = QLineEdit(value)
        field.setAccessibleName(label)
        caption = QLabel(label)
        caption.setBuddy(field)
        layout.addWidget(caption)
        layout.addWidget(field)
        if not phrases:
            return field

        scroll = QScrollArea(self)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        row = QWidget()
        scroll.setWidget(row)
        buttons = QHBoxLayout(row)
        buttons.setContentsMargins(0, 0, 0, 0)
        for phrase in phrases:
            button = QPushButton(row)
            button.setObjectName("libraryNameSuggestion")
            button.setText(button.fontMetrics().elidedText(phrase, Qt.TextElideMode.ElideRight, 180))
            button.setAccessibleName(phrase)
            button.setToolTip(phrase)
            button.setAutoDefault(False)
            button.setCheckable(True)
            button.setChecked(value == phrase)
            button.clicked.connect(
                lambda checked=False, text=phrase, chip=button: self._pick_phrase(field, text, chip)
            )
            field.textChanged.connect(
                lambda current, choice=phrase, chip=button: chip.setChecked(current == choice)
            )
            buttons.addWidget(button)
        buttons.addStretch()
        row.ensurePolished()
        scroll.setFixedHeight(row.sizeHint().height() + scroll.horizontalScrollBar().sizeHint().height())
        layout.addWidget(scroll)
        return field

    def _pick_phrase(self, field: QLineEdit, phrase: str, button: QPushButton):
        field.setText(phrase)
        button.setChecked(True)
        if field is self.title_input:
            self.title_from_suggestion = True
        else:
            self.artist_input = "suggestion"

    def _title_edited(self):
        self.title_from_suggestion = False

    def _artist_edited(self):
        self.artist_input = "manual"
