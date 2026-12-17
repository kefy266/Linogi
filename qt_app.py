#!/usr/bin/env python3
"""Linogi's Qt 6 front end. The HID++, camera and shortcut worker is shared."""

import sys
from copy import deepcopy
from dataclasses import replace
from threading import Thread
from time import monotonic

from gi.repository import Gio, GLib
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QFont, QFontMetrics, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QCheckBox, QComboBox, QDialog, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

import backend
import focus
import product_art
import shortcuts
from device_client import DeviceClient
from qt_artwork import DeviceArt, Photos
from qt_tools import Tools, button, hint, scroll, title


APP_ID = "io.github.Linogi.Qt"
FONT = "Inter"
CSS = """
QMainWindow, QDialog { background: #f6f7f7; color: #191720; }
QWidget { color: #191720; }
QLabel#heading { font-size: 19px; font-weight: 700; }
QLabel#window-title { font-size: 21px; font-weight: 700; }
QLabel#hint, QLabel#status { color: #64616d; }
QLabel[role="battery"] { color: #2b7748; padding: 5px 9px; border-radius: 6px; background: #edf5ef; }
QPushButton { background: #fff; border: 1px solid #e8e5ee; border-radius: 6px; padding: 7px 11px; }
QPushButton:hover { background: #f0eaff; border-color: #ded2ff; }
QPushButton:disabled { color: #918d9c; }
QPushButton[role="flat"], QPushButton[role="card"], QPushButton[role="nav"] {
    border-color: transparent; background: transparent;
}
QPushButton[role="flat"]:hover, QPushButton[role="card"]:hover, QPushButton[role="nav"]:hover { background: #eee8fc; }
QPushButton[role="card"] { border-radius: 12px; }
QPushButton[role="nav"] { text-align: left; font-weight: 650; min-height: 19px; }
QPushButton[role="primary"], QPushButton[role="nav"]:checked { background: #7546f3; color: white; border-color: #7546f3; }
QPushButton[role="primary"]:hover, QPushButton[role="nav"]:checked:hover { background: #6637e6; }
QPushButton[role="ring"] { border-radius: 23px; background: #2b263c; color: white; }
QFrame#panel { background: #fff; border: 1px solid #e8e5ee; border-radius: 11px; }
QScrollArea, QStackedWidget { border: 0; background: transparent; }
QLineEdit, QComboBox, QSpinBox, QListWidget { background: #fff; border: 1px solid #dedbe6; border-radius: 6px; padding: 6px; }
QListWidget { outline: 0; }
QListWidget::item { padding: 8px; border-radius: 4px; }
QListWidget::item:hover { background: #f2ecff; }
QListWidget::item:selected { color: white; background: #7546f3; }
"""


def key_for(device):
    return device.path, device.slot, device.identity


def section(widget_type=QVBoxLayout, margin=0, gap=12):
    panel = QFrame()
    layout = widget_type(panel)
    layout.setContentsMargins(margin, margin, margin, margin)
    layout.setSpacing(gap)
    return panel, layout


class Window(QMainWindow):
    worker_event = Signal(str, object)
    job_result = Signal(int, object, object)

    def __init__(self, connection):
        super().__init__()
        self.setWindowTitle("Linogi")
        self.setMinimumSize(420, 390)
        self.resize(1020, 580)
        self.photos = Photos(self)
        self.tools = Tools(self)
        self.device = None
        self.devices = None
        self.cache = {}
        self.cards = []
        self.gallery_view = None
        self.revision = 0
        self.section = "buttons"
        self.stage = None
        self.action_holder = None
        self.active_app = ""
        self.binding_error = None
        self.exiting = False
        self.shortcut_status = ""
        try:
            self.bindings = shortcuts.load()
        except (OSError, ValueError) as error:
            self.bindings = {}
            self.binding_error = str(error)

        self.worker_event.connect(self.handle_event)
        self.job_result.connect(self.job_finished)
        self.worker = DeviceClient(self.worker_event.emit)
        self.focus = focus.KWinFocus(connection, self.focus_changed, APP_ID)
        self.profiles = self.focus.start()
        self.focus_changed("")

        root, layout = section(gap=0)
        self.setCentralWidget(root)
        toolbar, top = section(QHBoxLayout, margin=12, gap=7)
        self.back = button("‹", lambda: self.go_home(), "flat")
        self.back.setToolTip("Cihazlara dön")
        self.back.setFixedWidth(35)
        top.addWidget(self.back)
        self.heading = QLabel("Linogi", objectName="window-title")
        top.addWidget(self.heading, 1)
        self.add = button("＋ Cihaz ekle", self.tools.add_device, "flat")
        self.profile_button = button("＋ Uygulama ekle", self.select_profile, "flat")
        self.refresh = button("⟳", self.refresh_view, "flat")
        self.refresh.setToolTip("Yenile")
        for control in (self.add, self.profile_button, self.refresh):
            top.addWidget(control)
        menu = QMenu(toolbar)
        for name, callback in (
            ("Eylem halkasını aç", self.tools.show_ring),
            ("Eylem halkasını düzenle", self.tools.ring_settings),
            ("Eylem galerisi", self.tools.gallery),
            ("Model kataloğu", self.tools.catalog),
            ("Bilgisayarlar arası paylaşım", self.tools.share),
            ("Tam ekran (F11)", self.toggle_fullscreen),
            ("Tamamen çık", self.quit),
        ):
            action = QAction(name, menu)
            action.triggered.connect(lambda _checked=False, target=callback: target())
            menu.addAction(action)
        settings = QPushButton("⚙")
        settings.setProperty("role", "flat")
        settings.setToolTip("Uygulama menüsü")
        settings.setMenu(menu)
        top.addWidget(settings)
        layout.addWidget(toolbar)
        self.view = QScrollArea(widgetResizable=True, horizontalScrollBarPolicy=Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        layout.addWidget(self.view, 1)
        self.status = QLabel(objectName="status", alignment=Qt.AlignmentFlag.AlignCenter)
        self.status.setWordWrap(True)
        self.status.setContentsMargins(10, 0, 10, 5)
        self.status.hide()
        layout.addWidget(self.status)
        self.status_timer = QTimer(self)
        self.status_timer.setSingleShot(True)
        self.status_timer.setInterval(4200)
        self.status_timer.timeout.connect(self.status.hide)
        self.glib_timer = QTimer(self)
        self.glib_timer.setInterval(30)
        self.glib_timer.timeout.connect(self.pump_glib)
        self.glib_timer.start()
        QShortcut(QKeySequence("F11"), self).activated.connect(self.toggle_fullscreen)
        QShortcut(QKeySequence("Ctrl+Q"), self).activated.connect(self.quit)
        self.go_home()
        if self.binding_error:
            self.show_status(self.binding_error)

    @staticmethod
    def pump_glib():
        context = GLib.MainContext.default()
        for _ in range(12):
            if not context.pending():
                break
            context.iteration(False)

    def show_status(self, message):
        self.status.setText(message)
        self.status.show()
        self.status_timer.start()

    def focus_changed(self, app_id):
        self.active_app = app_id
        try:
            self.worker.replace(shortcuts.for_application(self.bindings, app_id))
        except RuntimeError as error:
            if hasattr(self, "status") and not self.exiting:
                self.show_status(str(error))

    def handle_event(self, event, data):
        if self.exiting:
            return
        if event == "devices" and self.device is None:
            previous = {key_for(item): item.battery for item in self.devices or ()}
            devices = [backend.Device(**values) for values in data]
            self.receive_devices([replace(item, battery=previous.get(key_for(item))) for item in devices])
        elif event == "status":
            self.shortcut_status = data
            if self.stage is not None and self.device is not None:
                self.binding_status.setText(data)
        elif event == "ring":
            self.tools.show_ring()
        elif event == "error":
            self.show_status(data)

    def send_action(self, value):
        try:
            self.worker.send("action", text=value)
        except RuntimeError as error:
            self.show_status(str(error))

    def run_job(self, work, done, failed=None):
        revision = self.revision
        self.refresh.setEnabled(False)

        def run():
            try:
                result = work()
            except Exception as error:
                self.job_result.emit(revision, failed or self.show_status, str(error) or type(error).__name__)
            else:
                self.job_result.emit(revision, done, result)

        Thread(target=run, daemon=True).start()

    def job_finished(self, revision, callback, value):
        if self.exiting or self.revision != revision:
            return
        self.refresh.setEnabled(True)
        callback(value)

    def refresh_view(self):
        if self.device is None:
            self.go_home(force=True)
        else:
            self.open_device(self.device, force=True)

    def replace_page(self, page):
        old = self.view.takeWidget()
        if old:
            old.deleteLater()
        self.cards = []
        self.gallery_view = None
        self.stage = None
        self.action_holder = None
        self.view.setWidget(page)

    def empty_status(self, heading, description=""):
        panel, layout = section(margin=25)
        layout.addStretch(1)
        layout.addWidget(title(heading), 0, Qt.AlignmentFlag.AlignCenter)
        if description:
            layout.addWidget(hint(description), 0, Qt.AlignmentFlag.AlignCenter)
        layout.addStretch(1)
        self.replace_page(panel)

    def go_home(self, *, force=False):
        self.revision += 1
        self.device = None
        self.heading.setText("Linogi")
        self.back.hide()
        self.profile_button.hide()
        self.add.show()
        self.refresh.setEnabled(True)
        if self.devices is not None:
            self.render_home()
            if not force:
                return
        else:
            self.empty_status("Cihazlar aranıyor…", "Logitech cihaz bağlantıları denetleniyor.")
        self.run_job(self.worker.scan, self.receive_devices,
                     lambda message: self.empty_status("Cihazlara erişilemedi", message))

    def receive_devices(self, devices):
        self.devices = devices
        if self.device is not None:
            return
        known = {key: badge for key, _card, _art, _name, badge in self.cards}
        if known and set(known) == {key_for(item) for item in devices}:
            for item in devices:
                known[key_for(item)].setText(self.battery_text(item))
        else:
            self.render_home()

    @staticmethod
    def battery_text(item):
        if not item.online:
            return "Çevrimdışı"
        return item.battery if item.battery and item.battery.startswith("%") else "Bağlı"

    def render_home(self):
        if not self.devices:
            self.empty_status("Cihaz bulunamadı", "Alıcıyı tak veya Bluetooth ile bağla, ardından Yenile’ye bas.")
            return
        root, content = section(margin=14)
        content.addStretch(1)
        centered, carousel = section(QHBoxLayout, gap=2)
        content.addWidget(centered, 0, Qt.AlignmentFlag.AlignHCenter)
        content.addStretch(1)
        strip, strip_layout = section(QHBoxLayout, gap=8)
        strip_layout.addStretch(1)
        self.replace_page(root)
        self.carousel = centered
        for item in sorted(self.devices, key=lambda item: ("POP" not in item.name, item.kind != "mouse")):
            card = button("", lambda _checked=False, device=item: self.open_device(device), "card")
            card.setToolTip(f"{item.name} · {item.transport}")
            body = QVBoxLayout(card)
            body.setContentsMargins(8, 9, 8, 9)
            body.setSpacing(7)
            photo = DeviceArt(self.photos, item, height=125)
            name = QLabel(item.name, alignment=Qt.AlignmentFlag.AlignCenter)
            name.setMinimumWidth(0)
            name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            badge = QLabel(self.battery_text(item), alignment=Qt.AlignmentFlag.AlignCenter)
            badge.setProperty("role", "battery")
            for widget in (photo, name, badge):
                widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            body.addWidget(photo)
            body.addWidget(name)
            body.addWidget(badge, 0, Qt.AlignmentFlag.AlignHCenter)
            strip_layout.addWidget(card)
            self.cards.append((key_for(item), card, photo, name, badge))
        strip_layout.addStretch(1)
        self.gallery_view = scroll(strip, horizontal=True)
        self.gallery_view.setMinimumWidth(250)
        self.gallery_view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        bar = self.gallery_view.horizontalScrollBar()
        previous = button("‹", lambda: bar.setValue(bar.value() - max(100, self.gallery_view.width() // 2)), "flat")
        following = button("›", lambda: bar.setValue(bar.value() + max(100, self.gallery_view.width() // 2)), "flat")

        def arrows():
            previous.setEnabled(bar.value() > bar.minimum())
            following.setEnabled(bar.value() < bar.maximum())

        bar.valueChanged.connect(arrows)
        bar.rangeChanged.connect(arrows)
        carousel.addWidget(previous)
        carousel.addWidget(self.gallery_view, 1)
        carousel.addWidget(following)
        QTimer.singleShot(0, self.fit_layout)

    def open_device(self, device, *, force=False):
        self.revision += 1
        key = key_for(device)
        if self.device is None or key_for(self.device) != key:
            self.section = "buttons"
        self.device = device
        self.heading.setText(device.name)
        self.back.show()
        self.add.hide()
        self.refresh.setEnabled(True)
        cached = self.cache.get(key)
        if cached:
            self.render_device(cached)
            if not force:
                return
        else:
            self.render_device(backend.Details(device.battery or "Bağlı", (), 0), loading=True)

        def ready(detail):
            self.cache[key] = detail
            if self.devices is not None:
                self.devices = [replace(item, battery=detail.battery) if key_for(item) == key else item
                                for item in self.devices]
            self.render_device(detail)

        self.run_job(lambda: self.worker.details(replace(device, battery=None) if force else device), ready)

    def render_device(self, detail, *, loading=False):
        device = self.device
        root, outer = section(margin=14)
        frame, stage = section(QHBoxLayout, margin=7, gap=18)
        frame.setMaximumWidth(1120)
        outer.addWidget(frame, 1, Qt.AlignmentFlag.AlignHCenter)
        self.replace_page(root)
        self.device_frame = frame
        self.stage = stage
        self.detail = detail
        self.sidebar, self.nav = section(gap=7)
        self.sidebar.setFixedWidth(154)
        self.nav.addStretch(1)
        stage.addWidget(self.sidebar)
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        stage.addWidget(self.stack, 1)
        self.tabs = {}
        self.previews = []
        self.action_scene = None
        self.pointer_scene = None
        self.binding_status = QLabel(self.shortcut_status, objectName="hint")
        self.binding_status.setWordWrap(True)
        self.profile_picker = None
        self.profile_button.setVisible(self.profiles and bool(detail.shortcut_keys))

        def tab(key, text):
            page, layout = section(margin=10, gap=17)
            action = button(text, lambda _checked=False: self.show_tab(key), "nav")
            action.setCheckable(True)
            self.nav.addWidget(action)
            area = scroll(page)
            self.tabs[key] = (self.stack.addWidget(area), action)
            return layout

        main = tab("buttons", "KAMERA" if device.kind == "webcam" else "DÜĞMELER" if device.kind == "mouse" else "TUŞLAR")
        pointer = tab("pointer", "İŞARETÇİ VE KAYDIRMA") if device.kind == "mouse" else None
        hosts = tab("hosts", "EASY-SWITCH") if detail.host_slots else None
        if device.kind == "mouse":
            flow = tab("sharing", "PAYLAŞIM")
            flow.addStretch()
            flow.addWidget(title("Bilgisayarlar arası paylaşım"), 0, Qt.AlignmentFlag.AlignCenter)
            flow.addWidget(button("Paylaşımı aç", self.tools.share, "primary"), 0, Qt.AlignmentFlag.AlignCenter)
            flow.addStretch()
        settings = tab("settings", "AYARLAR") if device.managed else None
        self.nav.addStretch(1)
        battery = QLabel(detail.battery, alignment=Qt.AlignmentFlag.AlignCenter)
        battery.setProperty("role", "battery")
        self.nav.addWidget(battery, 0, Qt.AlignmentFlag.AlignLeft)

        if device.kind != "webcam":
            main.addStretch(1)
        scene, self.action_scene = section(QHBoxLayout, gap=15)
        photo, display = section(gap=9)
        visual = DeviceArt(self.photos, device, 249, detail.shortcut_keys)
        self.previews.append((visual, 249))
        visual.chosen.connect(self.open_actions)
        display.addWidget(visual)
        if loading:
            display.addWidget(hint("Cihaz ayarları okunuyor…"), 0, Qt.AlignmentFlag.AlignCenter)
        if detail.shortcut_keys:
            if self.profiles:
                self.profile_picker = QComboBox()
                self.profile_picker.addItem("Tüm uygulamalar", "")
                for application in shortcuts.installed_apps():
                    self.profile_picker.addItem(application.get_display_name(), application.get_id())
                self.tools.searchable(self.profile_picker)
                display.addWidget(self.profile_picker, 0, Qt.AlignmentFlag.AlignHCenter)
            display.addWidget(button("Tuş atamalarını göster", self.shortcut_list, "flat"), 0, Qt.AlignmentFlag.AlignHCenter)
            display.addWidget(self.binding_status, 0, Qt.AlignmentFlag.AlignCenter)
        self.action_scene.addWidget(photo, 1)
        self.action_holder, self.action_layout = section(margin=15, gap=9)
        self.action_holder.setObjectName("panel")
        self.action_holder.setMinimumWidth(250)
        self.action_holder.setMaximumWidth(355)
        self.action_holder.hide()
        self.action_scene.addWidget(self.action_holder, 1)
        main.addWidget(scene)
        if device.kind != "webcam":
            main.addStretch(1)
        if pointer is not None:
            pointer.addStretch(1)
            body, self.pointer_scene = section(QHBoxLayout, gap=14)
            pointer.addWidget(body)
            preview = DeviceArt(self.photos, device, 200)
            self.previews.append((preview, 200))
            self.pointer_scene.addWidget(preview, 1)
            options, pointer_controls = section(gap=12)
            self.pointer_scene.addWidget(options, 2)
            pointer.addStretch(1)
        else:
            pointer_controls = None
        groups = {}
        for control in detail.controls:
            groups.setdefault(control.group, []).append(control)
        for name, controls in groups.items():
            if name == "Görüntü" or settings is None:
                layout = main
            elif name == "İşaretçi ve kaydırma" and pointer_controls is not None:
                layout = pointer_controls
            else:
                layout = settings
            box, form = section(margin=14, gap=10)
            box.setObjectName("panel")
            form.addWidget(title(name))
            for control in controls:
                form.addLayout(self.control_row(control))
            layout.addWidget(box)
        if settings is not None:
            if not groups and not loading:
                settings.addWidget(hint("Bu model için yönetilebilen ayar bulunamadı."))
            if detail.unreadable:
                settings.addWidget(hint(f"{detail.unreadable} ayar okunamadı. Cihazı uyandırıp yenile."))
            settings.addStretch()
        if hosts is not None:
            hosts.addStretch()
            hosts.addWidget(title("Easy-Switch"), 0, Qt.AlignmentFlag.AlignCenter)
            hosts.addWidget(hint("Kanalı değiştirmek için cihazdaki Easy-Switch düğmesini kullan."),
                            0, Qt.AlignmentFlag.AlignCenter)
            cards = QHBoxLayout()
            for number, active, paired in detail.host_slots:
                card, content = section(margin=12, gap=8)
                card.setObjectName("panel")
                status = "Bağlı" if active else {True: "Eşleştirildi", False: "Boş", None: "Durum bilinmiyor"}[paired]
                content.addWidget(title(f"Kanal {number}"))
                content.addWidget(hint(status))
                cards.addWidget(card)
            hosts.addLayout(cards)
            hosts.addStretch()
        self.show_tab(self.section if self.section in self.tabs else "buttons")
        QTimer.singleShot(0, self.fit_layout)

    def show_tab(self, key):
        self.section = key
        self.stack.setCurrentIndex(self.tabs[key][0])
        for name, (_index, control) in self.tabs.items():
            control.setChecked(name == key)
        if key != "buttons":
            self.hide_actions()

    def select_profile(self):
        self.show_tab("buttons")
        if self.profile_picker:
            self.profile_picker.showPopup()

    def profile(self):
        return (self.profile_picker.currentData() if self.profile_picker else "") or ""

    def assignment(self, code):
        return self.bindings.get(self.device.identity, {}).get(str(code), {}).get(self.profile(), "")

    def shortcut_list(self):
        dialog, layout = self.tools.dialog("Tuş atamaları", 420, 495)
        entries = QListWidget()
        defaults = dict(self.detail.shortcut_defaults)
        for code, name in self.detail.shortcut_keys:
            current = self.assignment(code)
            item = QListWidgetItem(f"{name}  ·  {shortcuts.display_action(current) if current else defaults.get(code, 'Varsayılan')}")
            item.setData(Qt.ItemDataRole.UserRole, code)
            entries.addItem(item)
        layout.addWidget(entries)

        def choose(item=None):
            item = item or entries.currentItem()
            if item is not None:
                code = item.data(Qt.ItemDataRole.UserRole)
                dialog.accept()
                self.open_actions(code)

        entries.itemActivated.connect(choose)
        layout.addWidget(button("Düzenle", lambda: choose(), "primary"))
        dialog.exec()

    def hide_actions(self):
        if self.action_holder:
            self.action_holder.hide()
            self.sidebar.show()

    def open_actions(self, code):
        device = self.device
        profile = self.profile()
        current = self.assignment(code)
        name = dict(self.detail.shortcut_keys)[code]
        default = dict(self.detail.shortcut_defaults).get(code, "Cihaz varsayılanı")
        compact = self.width() <= 720
        if compact:
            dialog, layout = self.tools.dialog(f"Eylemler · {name}", 360, 530)
        else:
            dialog = None
            layout = self.action_layout
            while layout.count():
                widget = layout.takeAt(0).widget()
                if widget:
                    widget.deleteLater()
            top = QFrame()
            head = QHBoxLayout(top)
            head.setContentsMargins(0, 0, 0, 0)
            head.addWidget(title("Eylemler"), 1)
            head.addWidget(button("×", self.hide_actions, "flat"))
            layout.addWidget(top)
            layout.addWidget(hint(name))
        search = QLineEdit(placeholderText="Eylem ara")
        layout.addWidget(search)
        choices = QListWidget()
        choices.setMinimumHeight(142)
        choices.setMaximumHeight(225)
        layout.addWidget(choices, 1)
        available = {"": default, "ring": "Eylem halkasını aç"} | {
            action: label for label, action in shortcuts.GALLERY.items() if action != "ring"
        }
        for action, title_text in available.items():
            item = QListWidgetItem(title_text)
            item.setData(Qt.ItemDataRole.UserRole, action)
            choices.addItem(item)
            if action == current:
                choices.setCurrentItem(item)

        def filter_choices(text):
            for index in range(choices.count()):
                item = choices.item(index)
                item.setHidden(text.casefold() not in item.text().casefold())

        search.textChanged.connect(filter_choices)
        custom = QLineEdit(current, placeholderText="Örn. Ctrl+Shift+S")
        layout.addWidget(custom)
        apps = QComboBox()
        apps.addItem("Uygulama aç…", "")
        for application in shortcuts.installed_apps():
            apps.addItem(application.get_display_name(), application.get_id())
        self.tools.searchable(apps)
        apps.activated.connect(lambda index: custom.setText(f"app:{apps.itemData(index)}") if apps.itemData(index) else None)
        layout.addWidget(apps)
        error = hint("")
        layout.addWidget(error)

        def save(text):
            value = text.strip()
            try:
                if self.binding_error:
                    raise ValueError(self.binding_error)
                if value:
                    shortcuts.parse_action(value)
                updated = deepcopy(self.bindings)
                device_keys = updated.setdefault(device.identity, {})
                profiles = device_keys.setdefault(str(code), {})
                if value:
                    profiles[profile] = value
                else:
                    profiles.pop(profile, None)
                    if not profiles:
                        del device_keys[str(code)]
                    if not device_keys:
                        del updated[device.identity]
                shortcuts.save(updated)
            except (ValueError, OSError) as problem:
                error.setText(str(problem))
                return
            self.bindings = updated
            self.focus_changed(self.active_app)
            custom.setText(value)
            error.setText("")
            self.show_status("Tuş ataması kaydedildi.")
            if dialog:
                dialog.accept()

        choices.itemActivated.connect(lambda item: save(item.data(Qt.ItemDataRole.UserRole)))
        custom.returnPressed.connect(lambda: save(custom.text()))
        actions = QHBoxLayout()
        actions.addWidget(button("Varsayılana dön", lambda: save("")))
        actions.addWidget(button("Kaydet", lambda: save(custom.text()), "primary"))
        layout.addLayout(actions)
        if dialog:
            dialog.exec()
        else:
            self.sidebar.hide()
            self.action_holder.show()

    def control_row(self, control):
        row = QHBoxLayout()
        info = QVBoxLayout()
        name = QLabel(control.title)
        name.setWordWrap(True)
        info.addWidget(name)
        if control.description:
            info.addWidget(hint(control.description))
        row.addLayout(info, 1)
        if control.options:
            editor = QComboBox()
            editor.setMaximumWidth(166)
            for value, text in control.options:
                editor.addItem(text, value)
            editor.setCurrentIndex(editor.findData(control.value))
            changed, value = editor.currentIndexChanged, editor.currentData
        elif control.limits is not None:
            editor = QSpinBox()
            editor.setRange(*control.limits)
            editor.setSingleStep(control.step)
            editor.setValue(control.value)
            changed, value = editor.valueChanged, editor.value
        else:
            editor = QCheckBox()
            editor.setChecked(bool(control.value))
            changed, value = editor.toggled, editor.isChecked
        row.addWidget(editor)
        apply = button("Uygula", lambda: self.write_control(control, value()), "primary")
        apply.setEnabled(False)
        changed.connect(lambda _value: apply.setEnabled(value() is not None and value() != control.value))
        row.addWidget(apply)
        return row

    def write_control(self, control, value):
        device = self.device
        self.stack.setEnabled(False)

        def saved(_result):
            self.stack.setEnabled(True)
            self.show_status("Ayar cihaza gönderildi.")
            if device.kind == "webcam":
                self.open_device(device, force=True)
                return
            changed = replace(self.detail, controls=tuple(
                replace(item, value=value) if (item.name, item.key) == (control.name, control.key) else item
                for item in self.detail.controls
            ))
            self.cache[key_for(device)] = changed
            self.render_device(changed)

        def failed(message):
            self.stack.setEnabled(True)
            self.show_status(message)

        self.run_job(lambda: self.worker.write(device, control, value), saved, failed)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "view"):
            self.fit_layout()

    def fit_layout(self):
        compact = self.width() <= 720
        short = self.height() <= 525
        if self.gallery_view and self.cards:
            self.carousel.setFixedWidth(min(1320, max(300, self.view.viewport().width() - 32)))
            width = min(288, max(105, (self.width() - 118) // len(self.cards)))
            height = min(112 if short else 140 if compact else 207, max(78, int(width * .76)))
            for key, card, art, name, _badge in self.cards:
                card.setFixedWidth(width)
                art.setFixedHeight(height)
                original = next(item.name for item in self.devices if key_for(item) == key)
                name.setText(QFontMetrics(name.font()).elidedText(original, Qt.TextElideMode.ElideRight, width - 20))
            self.gallery_view.setMinimumHeight(height + 77)
        if self.stage is None:
            return
        self.device_frame.setFixedWidth(min(1120, max(300, self.view.viewport().width() - 30)))
        orientation = QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight
        self.stage.setDirection(orientation)
        self.action_scene.setDirection(orientation)
        if self.pointer_scene:
            self.pointer_scene.setDirection(orientation)
        self.sidebar.setMinimumWidth(0 if compact else 154)
        self.sidebar.setMaximumWidth(16777215 if compact else 154)
        self.nav.setDirection(QBoxLayout.Direction.LeftToRight if compact else QBoxLayout.Direction.TopToBottom)
        for visual, height in self.previews:
            visual.setFixedHeight(min(height, 124 if short else 157 if compact else height))

    def toggle_fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def closeEvent(self, event):
        if not self.exiting and self.bindings:
            self.hide()
            event.ignore()
        else:
            event.accept()
            self.quit()

    def quit(self):
        if self.exiting:
            return
        self.exiting = True
        self.focus.close()
        self.photos.close()
        try:
            self.worker.close()
        finally:
            QApplication.quit()


def dbus_call(connection, method, parameters):
    return connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                method, parameters, None, Gio.DBusCallFlags.NONE, 1800, None).unpack()[0]


def main():
    application = QApplication(sys.argv)
    application.setApplicationName("Linogi (Qt)")
    application.setQuitOnLastWindowClosed(False)
    application.setDesktopFileName(APP_ID)
    application.setWindowIcon(QIcon(str(product_art.ASSETS / "io.github.Linogi.svg")))
    application.setStyle("Fusion")
    application.setStyleSheet(CSS)
    application.setFont(QFont(FONT, 10))
    try:
        connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        if dbus_call(connection, "RequestName", GLib.Variant("(su)", (APP_ID, 4))) not in (1, 4):
            QMessageBox.information(None, "Linogi", "Qt sürümü zaten açık.")
            return 0
        gtk_name = GLib.Variant("(s)", (focus.BUS_NAME,))
        gtk_running = dbus_call(connection, "NameHasOwner", gtk_name)
        if gtk_running:
            answer = QMessageBox.question(None, "Linogi", "GTK sürümü açık. Qt sürümünü kullanmak için GTK sürümü kapatılsın mı?")
            if answer != QMessageBox.StandardButton.Yes:
                return 0
            connection.call_sync(focus.BUS_NAME, "/io/github/Linogi", "org.gtk.Actions", "Activate",
                                 GLib.Variant("(sava{sv})", ("quit", [], {})), None,
                                 Gio.DBusCallFlags.NONE, 7000, None)
    except GLib.Error as error:
        QMessageBox.warning(None, "Linogi", str(error))
        return 1
    window = None
    deadline = monotonic() + 8

    def open_window():
        nonlocal window
        if gtk_running and dbus_call(connection, "NameHasOwner", gtk_name):
            if monotonic() < deadline:
                QTimer.singleShot(120, open_window)
            else:
                QMessageBox.warning(None, "Linogi", "GTK sürümü kapanmadı. Önce Tamamen çık’ı seç.")
                application.exit(1)
            return
        window = Window(connection)
        window.show()

    QTimer.singleShot(0, open_window)
    return application.exec()


if __name__ == "__main__":
    sys.exit(main())
