from dataclasses import dataclass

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
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from echoplay.library_naming import TitleSuggestions
from echoplay.ui.widgets import OutlinedPushButton, PlaylistDestinationCombo


@dataclass(frozen=True)
class LibraryNameSelection:
    title: str
    artist: str
    title_from_suggestion: bool
    artist_overridden: bool
    join_collection: bool
    playlist_id: int | None = None


def choose_playlist_destination(parent: QWidget, playlists: list[tuple[int, str]]) -> tuple[int | None, bool]:
    dialog = QDialog(parent)
    dialog.setWindowTitle("加入歌单")
    dialog.resize(360, 0)
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel("这条音频已在曲库中。请选择歌单。"))
    destination = PlaylistDestinationCombo(playlists, dialog)
    destination.setAccessibleName("加入歌单")
    layout.addWidget(destination)
    buttons = QDialogButtonBox()
    buttons.addButton(OutlinedPushButton("加入"), QDialogButtonBox.ButtonRole.AcceptRole)
    buttons.addButton(OutlinedPushButton("取消"), QDialogButtonBox.ButtonRole.RejectRole)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    try:
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        return destination.currentData(), accepted
    finally:
        dialog.deleteLater()


class LibraryAddDialog(QDialog):
    JOIN_COLLECTION = 2

    def __init__(self, suggestions: TitleSuggestions, is_collection: bool, parent: QWidget, *,
                 allow_collection: bool = False, renaming: bool = False,
                 playlists: list[tuple[int, str]] | None = None):
        super().__init__(parent)
        self.setWindowTitle("重命名曲目" if renaming else "添加合集到曲库" if is_collection else "添加到曲库")
        self.resize(480, 0)
        self.title_from_suggestion = False
        self.artist_overridden = False
        layout = QVBoxLayout(self)
        if is_collection:
            guidance = QLabel(
                "正在编辑第一个分 P。点选歌曲名称的提示词可按同一规则调整其余分 P。"
                "选择或输入的歌手会应用到整个合集。"
            )
            guidance.setWordWrap(True)
            layout.addWidget(guidance)

        phrases = sorted(suggestions.phrases, key=len)
        self.title_input = self._add_field(layout, "歌曲名称", suggestions.title, phrases)
        self.artist_field = self._add_field(layout, "歌手", suggestions.artist, phrases)
        self.title_input.textEdited.connect(self._title_edited)
        self.artist_field.textEdited.connect(self._artist_edited)

        self.playlist_field = None
        if playlists:
            self.playlist_field = PlaylistDestinationCombo(playlists)
            caption = QLabel("加入歌单")
            caption.setBuddy(self.playlist_field)
            self.playlist_field.setAccessibleName(caption.text())
            layout.addWidget(caption)
            layout.addWidget(self.playlist_field)

        buttons = QDialogButtonBox()
        self.join_button = OutlinedPushButton("保存" if renaming else "加入")
        buttons.addButton(self.join_button, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(OutlinedPushButton("取消"), QDialogButtonBox.ButtonRole.RejectRole)
        self.join_button.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.join_collection_button = None
        if allow_collection:
            self.join_collection_button = OutlinedPushButton("加入合集")
            self.join_collection_button.setAutoDefault(False)
            self.join_collection_button.clicked.connect(lambda: self.done(self.JOIN_COLLECTION))
            actions = QHBoxLayout()
            actions.setSpacing(buttons.layout().spacing())
            actions.addStretch()
            actions.addWidget(self.join_collection_button)
            buttons.setSizePolicy(QSizePolicy.Policy.Fixed, buttons.sizePolicy().verticalPolicy())
            actions.addWidget(buttons)
            layout.addLayout(actions)
        else:
            layout.addWidget(buttons)
        self.title_input.textChanged.connect(self._update_join_buttons)
        self._update_join_buttons(self.title_input.text())
        self.title_input.setFocus()
        if renaming:
            self.title_input.selectAll()

    def _update_join_buttons(self, value):
        enabled = bool(value.strip())
        self.join_button.setEnabled(enabled)
        if self.join_collection_button is not None:
            self.join_collection_button.setEnabled(enabled)

    def selection(self) -> LibraryNameSelection | None:
        result = self.exec()
        if result not in (QDialog.DialogCode.Accepted, self.JOIN_COLLECTION):
            return None
        title = self.title_input.text().strip()
        if not title:
            return None
        return LibraryNameSelection(title, self.artist_field.text().strip(),
                                    self.title_from_suggestion, self.artist_overridden,
                                    result == self.JOIN_COLLECTION,
                                    self.playlist_field.currentData() if self.playlist_field is not None else None)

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
            button = OutlinedPushButton(row)
            button.setObjectName("libraryNameSuggestion")
            label = button.fontMetrics().elidedText(phrase, Qt.TextElideMode.ElideRight, 180)
            button.setText(label.replace("&", "&&"))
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
            self.artist_overridden = True

    def _title_edited(self):
        self.title_from_suggestion = False

    def _artist_edited(self):
        self.artist_overridden = True
