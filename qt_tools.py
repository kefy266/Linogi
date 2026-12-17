"""Qt dialogs for the action ring, gallery, device catalog and sharing."""

import shutil

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

import product_art
import sharing
import shortcuts
from qt_artwork import DeviceArt


def title(text):
    widget = QLabel(text)
    widget.setObjectName("heading")
    widget.setWordWrap(True)
    return widget


def hint(text):
    widget = QLabel(text)
    widget.setObjectName("hint")
    widget.setWordWrap(True)
    return widget


def button(text, callback, role=None):
    widget = QPushButton(text)
    if role:
        widget.setProperty("role", role)
    widget.clicked.connect(callback)
    return widget


def scroll(widget, horizontal=False):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(
        Qt.ScrollBarPolicy.ScrollBarAsNeeded if horizontal else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    )
    if horizontal:
        area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(widget)
    return area


class Tools:
    def __init__(self, window):
        self.window = window
        self.ring = None
        self.ring_error = None
        try:
            self.slots = shortcuts.load_ring()
        except (OSError, ValueError) as error:
            self.ring_error = str(error)
            self.slots = shortcuts.DEFAULT_RING

    def dialog(self, name, width, height=0):
        dialog = QDialog(self.window)
        dialog.setWindowTitle(name)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        layout.addWidget(title(name))
        dialog.resize(width, height or dialog.sizeHint().height())
        return dialog, layout

    @staticmethod
    def searchable(box):
        box.setEditable(True)
        box.lineEdit().setReadOnly(False)
        box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        box.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        box.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

    def show_ring(self):
        if self.ring is not None:
            self.ring.raise_()
            self.ring.activateWindow()
            return
        dialog = QDialog(self.window, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        dialog.setWindowTitle("Eylem halkası")
        dialog.setProperty("role", "ring")
        self.ring = dialog
        dialog.finished.connect(lambda _result: self.clear_ring())
        grid = QGridLayout(dialog)
        grid.setContentsMargins(12, 12, 12, 12)
        grid.setSpacing(8)
        locations = ((0, 1), (0, 2), (1, 2), (2, 2), (2, 1), (2, 0), (1, 0), (0, 0))
        for value, (row, col) in zip(self.slots, locations, strict=True):
            action = button(shortcuts.display_action(value) if value else "Boş",
                            lambda _checked=False, action=value: self.run_ring_action(action), "ring")
            action.setEnabled(bool(value))
            action.setMinimumSize(106, 61)
            grid.addWidget(action, row, col)
        grid.addWidget(button("×", dialog.close, "ring"), 1, 1)
        dialog.adjustSize()
        screen = QGuiApplication.screenAt(QCursor.pos())
        if screen:
            dialog.move(screen.availableGeometry().center() - dialog.rect().center())
        dialog.show()
        dialog.activateWindow()

    def clear_ring(self):
        dialog, self.ring = self.ring, None
        if dialog is not None:
            dialog.deleteLater()

    def run_ring_action(self, value):
        self.ring.close()
        QTimer.singleShot(160, lambda: self.window.send_action(value))

    def gallery(self, select=None):
        dialog, layout = self.dialog("Eylem galerisi", 460, 520)
        search = QLineEdit(placeholderText="Eylem ara")
        layout.addWidget(search)
        results = QListWidget()
        layout.addWidget(results)
        for name, action in shortcuts.GALLERY.items():
            if action in ("ring", "disabled"):
                continue
            item = QListWidgetItem(name)
            item.setToolTip(action)
            item.setData(Qt.ItemDataRole.UserRole, action)
            results.addItem(item)

        def filter_rows(query):
            query = query.strip().casefold()
            for row in range(results.count()):
                item = results.item(row)
                item.setHidden(query not in (item.text() + " " + item.toolTip()).casefold())

        def choose(item=None):
            item = item or results.currentItem()
            if not item:
                return
            value = item.data(Qt.ItemDataRole.UserRole)
            dialog.accept()
            if select:
                select(value)
            else:
                QTimer.singleShot(0, lambda: self.ring_settings(value))

        search.textChanged.connect(filter_rows)
        results.itemActivated.connect(choose)
        layout.addWidget(button("Seç" if select else "Halkaya ekle", lambda: choose(), "primary"))
        dialog.exec()

    def ring_settings(self, preset=None):
        dialog, layout = self.dialog("Eylem halkasını düzenle", 470)
        layout.addWidget(hint("Sekiz konumdan birini seç, sonra hazır bir eylem veya özel bir kısayol gir."))
        form = QFormLayout()
        positions = QComboBox()
        positions.addItems([f"{i}. {shortcuts.display_action(value) if value else 'Boş'}"
                            for i, value in enumerate(self.slots, 1)])
        action = QLineEdit(preset if preset is not None else self.slots[0])
        positions.currentIndexChanged.connect(
            lambda index: action.setText(self.slots[index] if preset is None else preset)
        )
        form.addRow("Konum", positions)
        form.addRow("Eylem", action)
        layout.addLayout(form)
        layout.addWidget(button("Galeriden seç", lambda: self.gallery(action.setText)))
        error = hint("")
        layout.addWidget(error)

        def save():
            text = action.text().strip()
            try:
                if self.ring_error:
                    raise ValueError(self.ring_error)
                if text:
                    shortcuts.parse_action(text)
                if any(part.strip() == "ring" for part in text.split(";")):
                    raise ValueError("Halka eylemi kendisini açamaz.")
                slots = list(self.slots)
                slots[positions.currentIndex()] = text
                shortcuts.save_json(shortcuts.RING_CONFIG, slots)
            except (OSError, ValueError) as problem:
                error.setText(str(problem))
                return
            self.slots = tuple(slots)
            dialog.accept()

        layout.addWidget(button("Kaydet", save, "primary"))
        dialog.exec()

    def catalog(self):
        dialog, layout = self.dialog("Logitech model kataloğu", 470, 345)
        items = product_art.catalog()
        layout.addWidget(hint(f"{len(items)} üretici görseli. Görselin bulunması cihazın ayarlanabildiği anlamına gelmez."))
        picker = QComboBox()
        picker.addItems([item.name for item in items])
        self.searchable(picker)
        preview = QVBoxLayout()
        layout.addWidget(picker)
        layout.addLayout(preview)

        def pick(index):
            while preview.count():
                preview.takeAt(0).widget().deleteLater()
            if 0 <= index < len(items):
                preview.addWidget(DeviceArt(self.window.photos, product=items[index], height=176))
                name = QLabel(items[index].name, alignment=Qt.AlignmentFlag.AlignCenter)
                preview.addWidget(name)

        picker.currentIndexChanged.connect(pick)
        pick(0)
        dialog.exec()

    def add_device(self):
        dialog, layout = self.dialog("Cihaz ekle", 465)
        for name, note, desktop_id in (
            ("Logi Bolt / Unifying", "Alıcını tak ve eşleştirme yöneticisini aç.", "solaar.desktop"),
            ("Bluetooth", "Cihazı eşleştirme moduna al ve Bluetooth ayarlarını aç.", "kcm_bluetooth.desktop"),
        ):
            layout.addWidget(title(name))
            layout.addWidget(hint(note))
            desktop = shortcuts.desktop_app(desktop_id)
            launch = button("Aç", lambda _checked=False, app=desktop: app.launch([], None))
            launch.setEnabled(desktop is not None)
            layout.addWidget(launch, alignment=Qt.AlignmentFlag.AlignLeft)
        dialog.exec()
        self.window.go_home(force=True)

    def share(self):
        dialog, layout = self.dialog("Bilgisayarlar arası paylaşım", 520)
        layout.addWidget(title("Fare, klavye ve pano"))
        layout.addWidget(hint("Deskflow’u iki bilgisayarda da açıp sunucu ve istemci olarak eşleştir."))
        desktop = shortcuts.desktop_app("org.deskflow.deskflow.desktop")
        launch = button("Deskflow’u aç", lambda: desktop.launch([], None))
        launch.setEnabled(desktop is not None)
        layout.addWidget(launch, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(title("KDE Connect"))
        availability = hint("Erişilebilir cihazlar denetleniyor…")
        layout.addWidget(availability)
        cli = shutil.which("kdeconnect-cli")

        def send(identifier, option, path=None):
            args = [cli, "--device", identifier, option]
            if path is not None:
                args.append(path)
            sharing.command(args, lambda output, error: self.window.show_status(
                "Gönderim KDE Connect’e iletildi." if output is not None else error or "Gönderim başarısız."
            ))

        def file(identifier):
            name, _filter = QFileDialog.getOpenFileName(dialog, "Gönderilecek dosyayı seç")
            if name:
                send(identifier, "--share", name)

        def show_devices(output, error):
            if not dialog.isVisible():
                return
            if output is None:
                availability.setText(error or "KDE Connect çalışmıyor.")
                return
            devices = sharing.connected_devices(output)
            availability.setText("Erişilebilir eşleşmiş cihaz yok." if not devices else "Eşleşmiş cihazlar")
            for identifier, name in devices:
                row = QHBoxLayout()
                row.addWidget(QLabel(name), stretch=1)
                row.addWidget(button("Dosya gönder", lambda _checked=False, item=identifier: file(item)))
                row.addWidget(button("Panoyu gönder", lambda _checked=False, item=identifier: send(item, "--send-clipboard")))
                layout.addLayout(row)

        if cli:
            QTimer.singleShot(0, lambda: sharing.command([cli, "--list-available", "--id-name-only"], show_devices))
        else:
            availability.setText("KDE Connect kurulu değil.")
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        dialog.exec()
