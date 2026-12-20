#!/usr/bin/env python3
"""GTK application for Logitech keyboard and mouse settings on Linux."""

import logging
from copy import deepcopy
from dataclasses import replace
from threading import Thread
from uuid import uuid4

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

import backend
import bolt_pairing
from action_ui import ActionHub
from artwork import ASSETS, FILENAMES, Artwork, CatalogArtwork
from device_client import DeviceClient
import focus
import product_art
import ring_input
import sharing
import shortcuts
from tray import Tray


TITLE = "Linogi"
CSS = """
window { font-family: "Inter", "Noto Sans", sans-serif; }
.logi-window, .logi-window headerbar { background: #f6f7f7; color: #151518; }
.logi-window headerbar { box-shadow: none; min-height: 62px; padding: 6px 22px; }
.logi-window headerbar .title { font-size: 22px; font-weight: 700; }
.logi-window headerbar .subtitle { font-size: 11px; }
.logi-window.compact headerbar { min-height: 48px; padding: 4px 9px; }
.logi-window.compact headerbar .title { font-size: 16px; }
.device-tile {
  min-width: 88px;
  padding: 10px;
  border-radius: 10px;
  background: transparent;
  box-shadow: none;
}
.device-tile:hover { background: rgba(115, 70, 245, 0.06); }
.device-tile .battery-badge { padding: 4px 8px; }
.battery-badge { padding: 8px 11px; border: 1px solid #e9e8ef; background: #fafbfb; border-radius: 5px; }
.battery-badge image { color: #319957; }
.detail-nav button { padding: 10px; background: transparent; box-shadow: none; }
.detail-nav button:checked, .logi-window .suggested-action {
  color: white;
  background: #7546f3;
}
.detail-nav button:not(:checked):hover { background: rgba(115, 70, 245, 0.08); }
.detail-nav button label, .toolbar-command label { font-size: 11px; font-weight: 700; }
.detail-nav button { border-radius: 5px; }
.device-stage .detail-art { margin-top: 0; }
.action-pane { background: #fff; border: 1px solid #e7e5ed; border-radius: 14px; padding: 15px; }
.action-pane .action-choice { padding: 7px 10px; border-radius: 5px; }
.host-card { background: #fff; border: 1px solid #e7e5ed; border-radius: 12px; padding: 18px; }
.host-card.selected { border-color: #7546f3; }
.action-ring, .action-ring > contents, .action-ring > decoration { background: transparent; box-shadow: none; }
.action-ring button {
  background: white;
  color: #000;
  border: 1px solid #e8e3ef;
  box-shadow: 0 2px 5px rgba(0, 0, 0, 0.24);
  border-radius: 999px;
  padding: 0;
}
.action-ring button:hover, .action-ring button:focus-visible { background: #7546f3; border-color: #7546f3; }
.action-ring button:disabled { opacity: 0.45; }
.action-ring .ring-center {
  background: white;
  border: 1px solid #e8e3ef;
  border-radius: 16px;
  box-shadow: 0 2px 5px rgba(0, 0, 0, 0.24);
  padding: 6px;
  color: #171420;
}
.action-ring .ring-center button { background: transparent; border: none; box-shadow: none; }
.action-ring .ring-center button:hover, .action-ring .ring-center button:focus-visible { background: #7546f3; }
.action-ring .ring-time { font-size: 22px; font-weight: 700; }
.action-ring .ring-date { color: #5f586c; font-size: 11px; }
"""


def device_icon(device):
    if device.kind in ("keyboard", "numpad"):
        return "input-keyboard-symbolic"
    if device.kind in ("mouse", "trackball", "touchpad"):
        return "input-mouse-symbolic"
    if device.kind == "webcam":
        return "camera-web-symbolic"
    if device.kind == "headset":
        return "audio-headphones-symbolic"
    if device.kind == "usb":
        return "drive-removable-media-symbolic"
    return "input-gaming-symbolic"


def label(text, *classes):
    widget = Gtk.Label(label=text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
    for name in classes:
        widget.add_css_class(name)
    return widget


def artwork(device, height, keys=None, activate=None):
    pop = (device.kind == "mouse" and "pop mouse" in device.name.casefold()
           or device.kind == "keyboard" and "pop icon keys" in device.name.casefold())
    if pop and (ASSETS / FILENAMES[device.kind]).is_file():
        return Artwork(device.kind, height, keys, activate)
    photo = CatalogArtwork(product_art.find(device.name, device.model_ids), device_icon(device), height)
    if pop and keys:
        photo.add_hotspots(device.kind, keys, activate)
    return photo


def battery_badge(text, icon="battery-good-symbolic"):
    badge = Gtk.Box(spacing=5, halign=Gtk.Align.CENTER)
    badge.add_css_class("battery-badge")
    badge.append(Gtk.Image.new_from_icon_name(icon))
    badge.append(label(text, "caption-heading"))
    return badge


def fit_picker(picker, width=20):
    for setter, chars in ((picker.set_factory, width), (picker.set_list_factory, width + 12)):
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", lambda _factory, item, limit=chars: item.set_child(
            Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=limit)
        ))
        factory.connect("bind", lambda _factory, item: item.get_child().set_label(item.get_item().get_string()))
        setter(factory)


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=focus.BUS_NAME, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.add_main_option("background", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             "Start without opening the settings window", None)
        self.window = None
        self.device = None
        self.service = None
        self.focus = None
        self.tray = None
        self.profiles_available = False
        self.active_app = ""
        self.binding_error = None
        self.pairing_update = None
        self.shortcut_status = "Atanan kısayollar uygulama açıkken çalışır."
        self.shortcut_group = None
        self.shortcut_expander = None
        self.shortcut_rows = {}
        self.detail_stack = None
        self.detail_layout = None
        self.detail_scenes = []
        self.editor_rail = None
        self.diagram = None
        self.default_tasks = {}
        self.devices = None
        self.details_cache = {}
        self.view_revision = 0
        self.home_gallery = None
        self.previews = []
        self.compact = False
        self.short_window = False
        self.section = "buttons"
        self.in_ring_editor = False
        self.actions = ActionHub(self)
        self.ring_inputs = ring_input.RingInputs(self.actions.show_ring)
        try:
            self.bindings = shortcuts.load()
        except (OSError, ValueError) as error:
            self.bindings = {}
            self.binding_error = str(error)

    def do_activate(self):
        self.start()

    def do_command_line(self, command_line):
        if command_line.get_options_dict().contains("background"):
            self.start(background=True)
        else:
            self.activate()
        return 0

    def start(self, *, background=False):
        if self.window is not None:
            if not background:
                self.window.present()
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        self.window = Adw.ApplicationWindow(application=self, title=TITLE, default_width=1020, default_height=580)
        self.window.set_size_request(420, 390)
        self.window.add_css_class("logi-window")
        # Libadwaita applies one breakpoint at a time, including when both axes are small.
        for condition, compact, short in (
            ("max-width: 720sp", True, False),
            ("max-height: 525sp", False, True),
            ("max-width: 720sp and max-height: 525sp", True, True),
        ):
            breakpoint = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(condition))
            breakpoint.connect("apply", lambda _breakpoint, narrow=compact, low=short: self.adapt_layout(narrow, low))
            breakpoint.connect("unapply", lambda _breakpoint: self.adapt_layout(False, False))
            self.window.add_breakpoint(breakpoint)
        self.window.connect("close-request", self.close_window)
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_args: self.quit())
        self.add_action(quit_action)
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("app.fullscreen", ["F11"])
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(title_widget=Gtk.Box())
        self.title = Adw.WindowTitle(title=TITLE, subtitle="Logitech cihaz ayarları")
        self.back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Cihazlara dön")
        self.back.connect("clicked", lambda _button: self.refresh_devices())
        header.pack_start(self.back)
        header.pack_start(self.title)
        self.add_device = self.toolbar_button("CİHAZ EKLE", "list-add-symbolic", self.add_device_dialog)
        header.pack_end(self.add_device)
        self.add_profile = self.toolbar_button("UYGULAMA EKLE", "list-add-symbolic", self.select_profile)
        self.add_profile.set_visible(False)
        header.pack_end(self.add_profile)
        self.refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Yenile")
        self.refresh.connect("clicked", self.reload)
        header.pack_end(self.refresh)
        ring_button = self.toolbar_button("Action Ring", "view-grid-symbolic", self.actions.show_ring)
        ring_button.set_tooltip_text("Action Ring — Eylem halkası")
        header.pack_end(ring_button)
        menu = Gio.Menu()
        for title, name, handler in (
            ("Action Ring’i aç", "ring", self.actions.show_ring),
            ("Action Ring’i düzenle", "edit-ring", self.actions.ring_settings),
            ("Action Ring’i tuşa ata", "assign-ring", self.actions.input_settings),
            ("Eylem galerisi", "gallery", self.actions.gallery),
            ("Model kataloğu", "models", self.model_catalog),
            ("Bilgisayarlar arası paylaşım", "sharing", lambda: sharing.show(self)),
            ("Tam ekran", "fullscreen", self.toggle_fullscreen),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _action, _param, callback=handler: callback())
            self.add_action(action)
            menu.append(title, f"app.{name}")
        menu.append("Tamamen çık", "app.quit")
        header.pack_end(Gtk.MenuButton(icon_name="emblem-system-symbolic", menu_model=menu, tooltip_text="Uygulama ayarları"))
        toolbar.add_top_bar(header)

        self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.toast = Adw.ToastOverlay(child=self.scroll)
        toolbar.set_content(self.toast)
        self.window.set_content(toolbar)
        if not background:
            self.window.present()
        self.service = DeviceClient(self.worker_event)
        self.focus = focus.KWinFocus(self.get_dbus_connection(), self.focus_changed)
        self.profiles_available = self.focus.start()
        self.tray = Tray(self.get_dbus_connection(), self.activate, self.actions.show_ring, self.quit)
        self.tray.start()
        self.hold()
        self.focus_changed("")
        self.ring_inputs.start()
        if self.binding_error:
            self.toast.add_toast(Adw.Toast.new(self.binding_error))
        self.refresh_devices()

    def do_shutdown(self):
        self.ring_inputs.close()
        if self.tray is not None:
            self.tray.close()
            self.release()
        if self.focus is not None:
            self.focus.close()
        if self.service is not None:
            self.service.close()
        Adw.Application.do_shutdown(self)

    def close_window(self, _window):
        if (self.tray and self.tray.available) or self.bindings or self.ring_inputs.entries:
            self.window.set_visible(False)
            return True
        self.quit()
        return True

    def toggle_fullscreen(self):
        if self.window.is_fullscreen():
            self.window.unfullscreen()
        else:
            self.window.fullscreen()

    def update_shortcut_status(self, message):
        self.shortcut_status = message
        if self.shortcut_group is not None:
            self.shortcut_group.set_description(message)
        return GLib.SOURCE_REMOVE

    def worker_event(self, event, value):
        if event == "status":
            GLib.idle_add(self.update_shortcut_status, value)
        elif event == "ring":
            GLib.idle_add(self.actions.show_ring)
        elif event == "error":
            GLib.idle_add(self.notify_error, value)
        elif event == "devices":
            GLib.idle_add(self.devices_detected, value)
        elif event == "bolt":
            GLib.idle_add(self.pairing_event, value)

    def pairing_event(self, value):
        if value["state"] == "paired":
            self.refresh_devices(force=True)
        if self.pairing_update is not None:
            self.pairing_update(value)
        return GLib.SOURCE_REMOVE

    def devices_detected(self, values):
        devices = [backend.Device(**value) for value in values]
        previous = {self.device_key(device): device for device in self.devices or ()}
        self.receive_devices([replace(device, battery=previous[self.device_key(device)].battery)
                              if self.device_key(device) in previous else device for device in devices])
        return GLib.SOURCE_REMOVE

    def notify_error(self, message):
        if self.window.get_visible():
            self.toast.add_toast(Adw.Toast.new(message))
        else:
            notification = Gio.Notification.new(TITLE)
            notification.set_body(message)
            self.send_notification(None, notification)
        return GLib.SOURCE_REMOVE

    def focus_changed(self, app_id):
        self.active_app = app_id
        self.service.replace(shortcuts.for_application(self.bindings, app_id))
        if app_id:
            self.actions.focus_restored()

    def page(self, widget):
        self.shortcut_group = None
        self.shortcut_expander = None
        self.shortcut_rows.clear()
        self.detail_stack = None
        self.detail_layout = None
        self.detail_scenes = []
        self.editor_rail = None
        self.diagram = None
        self.default_tasks = {}
        self.home_gallery = None
        self.previews = []
        self.scroll.set_child(widget)
        adjustment = self.scroll.get_vadjustment()
        adjustment.set_value(adjustment.get_lower())

    def notice(self, title, description, icon):
        self.page(Adw.StatusPage(title=title, description=description, icon_name=icon))

    def run_job(self, work, done, failed, *, block_navigation=False):
        revision = self.view_revision
        self.back.set_sensitive(not block_navigation)
        self.refresh.set_sensitive(False)

        def complete(callback, value):
            if revision != self.view_revision:
                return GLib.SOURCE_REMOVE
            self.back.set_sensitive(True)
            self.refresh.set_sensitive(True)
            callback(value)
            return GLib.SOURCE_REMOVE

        def worker():
            try:
                result = work()
            except Exception as error:
                logging.getLogger(__name__).debug("Cihaz işlemi başarısız", exc_info=True)
                GLib.idle_add(complete, failed, str(error) or type(error).__name__)
            else:
                GLib.idle_add(complete, done, result)

        Thread(target=worker, daemon=True).start()

    def reload(self, _button):
        if self.device is None:
            self.refresh_devices(force=True)
        else:
            self.open_device(self.device, force=True)

    @staticmethod
    def device_key(device):
        return device.path, device.slot, device.identity

    def refresh_devices(self, *, force=False):
        self.view_revision += 1
        self.in_ring_editor = False
        self.device = None
        self.back.set_sensitive(True)
        self.refresh.set_sensitive(True)
        self.refresh.set_visible(True)
        self.back.set_visible(False)
        self.add_device.set_visible(True)
        self.add_profile.set_visible(False)
        self.title.set_title(TITLE)
        self.title.set_subtitle("")
        if self.devices is not None:
            self.render_devices(self.devices)
            if not force:
                return
        else:
            self.notice("Cihazlar aranıyor…", "Logitech alıcıları ve doğrudan bağlantılar denetleniyor.", "system-search-symbolic")
        self.run_job(self.service.scan, self.receive_devices, self.show_error)

    def receive_devices(self, devices):
        self.devices = devices
        if self.device is not None or self.in_ring_editor:
            return
        current = {} if self.home_gallery is None else {
            key: badge for _button, _photo, key, badge in self.home_gallery[2]
        }
        if set(current) != {self.device_key(device) for device in devices} or not current:
            self.render_devices(devices)
            return
        for device in devices:
            self.update_card_status(current[self.device_key(device)], device)

    def show_error(self, message):
        self.notice("Cihazlara erişilemedi", message, "dialog-warning-symbolic")

    def body(self, maximum_size=930):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20,
                      margin_start=24, margin_end=24, margin_top=24, margin_bottom=24)
        clamp = Adw.Clamp(maximum_size=maximum_size, tightening_threshold=min(1000, maximum_size - 100), child=box)
        self.page(clamp)
        return box

    def render_devices(self, devices):
        if not devices:
            self.notice("Cihaz bulunamadı",
                        "Logi Bolt veya Unifying alıcını tak, ya da cihazını Bluetooth ile bağla ve Yenile’ye bas.",
                        "input-mouse-symbolic")
            return

        box = self.body(maximum_size=1320)
        row = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        cards = []
        for device in sorted(devices, key=lambda item: ("POP" not in item.name, item.kind != "mouse")):
            button, photo, badge = self.create_tile(device)
            row.append(button)
            cards.append((button, photo, self.device_key(device), badge))
        carousel = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                      vscrollbar_policy=Gtk.PolicyType.NEVER, hexpand=True,
                                      propagate_natural_height=True, child=row)
        adjustment = carousel.get_hadjustment()
        gallery = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER, vexpand=True)
        for direction, icon, tip in (
            (-1, "go-previous-symbolic", "Önceki cihazlar"),
            (1, "go-next-symbolic", "Sonraki cihazlar"),
        ):
            button = Gtk.Button(icon_name=icon, tooltip_text=tip, valign=Gtk.Align.CENTER, sensitive=False)
            button.add_css_class("flat")
            button.connect("clicked", lambda _button, step=direction: adjustment.set_value(
                adjustment.get_value() + step * max(110, adjustment.get_page_size() * 0.66)
            ))

            def update_arrow(adj, control=button, step=direction):
                value = adj.get_value()
                limit = adj.get_upper() - adj.get_page_size()
                control.set_sensitive(value > 1 if step < 0 else value < limit - 1)

            adjustment.connect("changed", update_arrow)
            adjustment.connect("value-changed", update_arrow)
            if direction > 0:
                gallery.append(carousel)
            gallery.append(button)
        box.append(gallery)
        self.home_gallery = box, row, cards, adjustment
        adjustment.connect("notify::page-size", lambda *_args: GLib.idle_add(self.resize_gallery))
        self.resize_art()

    def create_tile(self, device):
        tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        photo = artwork(device, 120)
        tile.append(photo)
        name = Gtk.Label(label=device.name, single_line_mode=True, max_width_chars=16,
                         ellipsize=Pango.EllipsizeMode.END)
        name.add_css_class("heading")
        tile.append(name)
        badge = battery_badge("")
        self.update_card_status(badge, device)
        tile.append(badge)
        button = Gtk.Button(child=tile, tooltip_text=f"{device.name} · {device.transport}")
        button.add_css_class("device-tile")
        button.connect("clicked", lambda _button: self.open_device(device))
        return button, photo, badge

    @staticmethod
    def update_card_status(badge, device):
        state = device.battery if device.online else "Çevrimdışı"
        has_battery = bool(state and state.startswith("%"))
        badge.get_first_child().set_from_icon_name(
            "battery-good-symbolic" if has_battery else "emblem-default-symbolic"
        )
        badge.get_last_child().set_label(state if has_battery or not device.online else "Bağlı")

    def open_device(self, device, *, force=False):
        self.view_revision += 1
        self.in_ring_editor = False
        key = self.device_key(device)
        if self.device is None or self.device_key(self.device) != key:
            self.section = "buttons"
        self.device = device
        self.back.set_visible(True)
        self.add_device.set_visible(False)
        self.add_profile.set_visible(False)
        self.title.set_title(device.name)
        self.title.set_subtitle(device.transport)
        self.back.set_sensitive(True)
        self.refresh.set_sensitive(True)
        self.refresh.set_visible(True)
        cached = self.details_cache.get(key)
        if cached is not None:
            self.render_details(cached)
            if not force:
                return
        else:
            self.render_details(backend.Details(device.battery or "Bağlı", (), 0), loading=device.managed)

        def loaded(details):
            self.details_cache[key] = details
            if self.devices is not None:
                self.devices = [replace(item, battery=details.battery) if self.device_key(item) == key else item
                                for item in self.devices]
            self.render_details(details)

        selected = replace(device, battery=None) if force else device
        self.run_job(lambda: self.service.details(selected), loaded, self.show_error)

    def show_ring_editor(self, content):
        self.view_revision += 1
        self.in_ring_editor = True
        self.device = None
        self.back.set_visible(True)
        self.back.set_sensitive(True)
        self.add_device.set_visible(False)
        self.add_profile.set_visible(False)
        self.refresh.set_visible(False)
        self.title.set_title("Action Ring")
        self.title.set_subtitle("Eylem halkasını düzenle")
        self.page(content)
        self.window.present()

    def render_details(self, details, *, loading=False):
        if not self.device.managed and self.device.kind != "webcam":
            box = self.body()
            box.append(self.preview(self.device, 225))
            box.append(label(self.device.name, "title-2"))
            box.append(label("USB ile bağlı · Bu modelin ayarları Linogi’den değiştirilemiyor.", "dim-label"))
            self.resize_art()
            return

        shell = Gtk.Box(spacing=26, margin_top=18, margin_bottom=22, margin_start=18, margin_end=18, vexpand=True)
        shell.add_css_class("device-stage")
        self.page(Adw.Clamp(maximum_size=1120, tightening_threshold=1010, child=shell))
        self.default_tasks = dict(details.shortcut_defaults)
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=23, width_request=151,
                          valign=Gtk.Align.CENTER)
        nav = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        nav.add_css_class("detail-nav")
        nav_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                        vscrollbar_policy=Gtk.PolicyType.NEVER, child=nav)
        sidebar.append(nav_scroll)
        battery = battery_badge(details.battery)
        sidebar.append(battery)
        shell.append(sidebar)
        self.detail_stack = Gtk.Stack(hexpand=True, vexpand=True, vhomogeneous=False)
        shell.append(self.detail_stack)
        self.detail_layout = shell, sidebar, nav, nav_scroll, battery, details.battery
        navbar = {}

        def add_section(key, name, icon):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, valign=Gtk.Align.CENTER,
                          margin_start=8, margin_end=8, margin_top=10, margin_bottom=10)
            self.detail_stack.add_named(box, key)
            content = Gtk.Box(spacing=7, halign=Gtk.Align.START)
            title = Gtk.Label(label=name, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                              lines=2, ellipsize=Pango.EllipsizeMode.END, max_width_chars=17)
            content.append(Gtk.Image.new_from_icon_name(icon))
            content.append(title)
            button = Gtk.ToggleButton(child=content, hexpand=True)
            if navbar:
                button.set_group(next(iter(navbar.values())))
            button.connect("clicked", lambda _button: self.detail_stack.set_visible_child_name(key))
            navbar[key] = button
            nav.append(button)
            return box

        mouse = self.device.kind == "mouse"
        camera = self.device.kind == "webcam"
        buttons = add_section("buttons", "KAMERA" if camera else "DÜĞMELER" if mouse else "TUŞLAR",
                              device_icon(self.device))
        pointer = add_section("pointer", "İŞARETÇİ VE KAYDIRMA", "input-mouse-symbolic") if mouse else None
        hosts_page = add_section("hosts", "EASY-SWITCH", "network-wired-symbolic") if details.host_slots else None
        if mouse:
            flow = add_section("sharing", "PAYLAŞIM", "network-transmit-receive-symbolic")
            flow.append(Adw.StatusPage(title="Bilgisayarlar arası paylaşım",
                                       description="Deskflow ve KDE Connect bağlantılarını yönet.",
                                       icon_name="network-transmit-receive-symbolic",
                                       child=Gtk.Button(label="Paylaşımı aç", halign=Gtk.Align.CENTER,
                                                        action_name="app.sharing")))
        settings = add_section("settings", "AYARLAR", "emblem-system-symbolic")

        scene = Gtk.Box(spacing=18, valign=Gtk.Align.CENTER)
        self.detail_scenes.append(scene)
        photo = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, hexpand=True, valign=Gtk.Align.CENTER)
        scene.append(photo)
        self.editor_rail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, width_request=290,
                                   valign=Gtk.Align.CENTER, visible=False)
        self.editor_rail.add_css_class("action-pane")
        scene.append(self.editor_rail)
        buttons.append(scene)
        diagram = self.preview(self.device, 265, dict(details.shortcut_keys), self.activate_shortcut)
        self.diagram = diagram
        diagram.add_css_class("detail-art")
        photo.append(diagram)
        if loading:
            activity = Gtk.Box(spacing=7, halign=Gtk.Align.CENTER)
            activity.append(Gtk.Spinner(spinning=True))
            activity.append(label("Cihaz ayarları okunuyor", "dim-label"))
            photo.append(activity)
        groups = {}
        for control in details.controls:
            group = groups.setdefault(control.group, [])
            group.append(control)
        if details.shortcut_keys and self.device.identity:
            if mouse and len(details.shortcut_keys) <= 3:
                direct_keys = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
                for code, name in details.shortcut_keys:
                    key_button = Gtk.Button(label=name)
                    key_button.add_css_class("flat")
                    key_button.connect("clicked", lambda _button, key=code: self.activate_shortcut(key))
                    direct_keys.append(key_button)
                photo.append(direct_keys)
            self.shortcut_group = Adw.PreferencesGroup(title="Kısayollar ve eylemler",
                                                        description=self.shortcut_status)
            self.render_shortcuts(details.shortcut_keys)
            self.shortcut_expander = Gtk.ToggleButton(label="Tuş atamalarını göster", halign=Gtk.Align.CENTER)
            self.shortcut_expander.add_css_class("flat")
            listings = Gtk.Revealer(
                child=Adw.Clamp(maximum_size=640, tightening_threshold=550, child=self.shortcut_group),
                transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
            )
            self.shortcut_expander.bind_property("active", listings, "reveal-child", 0)
            photo.append(self.shortcut_expander)
            photo.append(listings)
            self.add_profile.set_visible(self.profiles_available)
        pointer_controls = None
        if pointer is not None:
            pointer_scene = Gtk.Box(spacing=24, valign=Gtk.Align.CENTER)
            self.detail_scenes.append(pointer_scene)
            pointer_scene.append(self.preview(self.device, 225))
            pointer_controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, hexpand=True)
            pointer_scene.append(pointer_controls)
            pointer.append(pointer_scene)
        for group_name, controls in groups.items():
            if group_name == "İşaretçi ve kaydırma" and pointer_controls is not None:
                parent = pointer_controls
            else:
                parent = buttons if camera and group_name == "Görüntü" else settings
            group = Adw.PreferencesGroup(title=group_name)
            for control in controls:
                group.add(self.control_row(control, shell))
            parent.append(group)
        if hosts_page is not None:
            hosts = Adw.PreferencesGroup(title="Easy-Switch",
                                          description="Kanalı değiştirmek için cihazdaki Easy-Switch düğmesini kullan.")
            for slot, selected, paired in details.host_slots:
                status = "Bağlı" if selected else {True: "Eşleştirildi", False: "Boş", None: "Durum bilinmiyor"}[paired]
                hosts.add(Adw.ActionRow(title=f"Kanal {slot}", subtitle=status))
            hosts_page.append(hosts)
        if not loading and not groups and self.shortcut_group is None:
            settings.append(label("Bu cihaz için düzenlenebilir bir HID++ ayarı bulunamadı.", "dim-label"))
        if details.unreadable:
            settings.append(label(f"{details.unreadable} ayar okunamadı. Cihaz uyku modundaysa uyandırıp yenile.", "dim-label"))

        def navigate(stack, _param=None):
            self.section = stack.get_visible_child_name()
            navbar[self.section].set_active(True)

        self.detail_stack.set_visible_child_name(self.section if self.section in navbar else "buttons")
        self.detail_stack.connect("notify::visible-child-name", navigate)
        navigate(self.detail_stack)
        self.adapt_layout(self.compact)

    def adapt_layout(self, compact, short=None):
        self.compact = compact
        if short is not None:
            self.short_window = short
        if compact:
            self.window.add_css_class("compact")
        else:
            self.window.remove_css_class("compact")
        self.resize_art()
        if self.detail_layout is not None:
            shell, sidebar, nav, nav_scroll, badge, battery = self.detail_layout
            shell.set_orientation(Gtk.Orientation.VERTICAL if compact else Gtk.Orientation.HORIZONTAL)
            shell.set_margin_start(8 if compact else 26)
            shell.set_margin_end(8 if compact else 26)
            shell.set_spacing(6 if compact else 20)
            sidebar.set_size_request(-1 if compact else 151, -1)
            sidebar.set_valign(Gtk.Align.START if compact else Gtk.Align.CENTER)
            nav.set_orientation(Gtk.Orientation.HORIZONTAL if compact else Gtk.Orientation.VERTICAL)
            nav_scroll.set_policy(Gtk.PolicyType.AUTOMATIC if compact else Gtk.PolicyType.NEVER, Gtk.PolicyType.NEVER)
            badge.set_visible(not compact)
            self.title.set_subtitle(f"Pil: {battery}" if compact else self.device.transport)
            for scene in self.detail_scenes:
                scene.set_orientation(Gtk.Orientation.VERTICAL if compact else Gtk.Orientation.HORIZONTAL)

    def preview(self, device, height, keys=None, activate=None):
        widget = artwork(device, height, keys, activate)
        self.previews.append((widget, height))
        return widget

    def resize_art(self):
        self.resize_gallery()
        for widget, height in self.previews:
            limit = 125 if self.short_window else 175 if self.compact else height
            widget.set_content_height(min(height, limit))

    def resize_gallery(self):
        if self.home_gallery is None:
            return GLib.SOURCE_REMOVE
        box, row, cards, adjustment = self.home_gallery
        gap = 5 if self.compact else 16
        row.set_spacing(gap)
        box.set_margin_top(10 if self.short_window else 24)
        box.set_margin_bottom(10 if self.short_window else 24)
        available = adjustment.get_page_size()
        if not available:
            available = max(300, self.window.get_width() - 125)
        share = int((available - gap * (len(cards) - 1)) / len(cards))
        width = max(105, min(300, share))
        ceiling = 115 if self.short_window else 150 if self.compact else 220
        height = max(78, min(ceiling, round(width * 0.78)))
        for button, photo, _key, _badge in cards:
            button.set_size_request(width, -1)
            photo.set_content_height(height)
        return GLib.SOURCE_REMOVE

    def model_catalog(self):
        dialog = Adw.Dialog(title="Logitech model kataloğu", content_width=490)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=16, margin_end=16,
                          margin_top=14, margin_bottom=14)
        products = product_art.catalog()
        choices = Gtk.StringList.new(["Model seç…", *(item.name for item in products)])
        chooser = Adw.ComboRow(title="Model", model=choices, enable_search=True)
        fit_picker(chooser, 23)
        group = Adw.PreferencesGroup(title=f"{len(products)} ürün görseli",
                                     description="Görsel kataloğu, cihazın ayarlanabilir olduğunu göstermez.")
        group.add(chooser)
        content.append(group)
        preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        content.append(preview)

        def selected(combo, _property):
            previous = preview.get_first_child()
            while previous is not None:
                preview.remove(previous)
                previous = preview.get_first_child()
            index = combo.get_selected()
            if 0 < index <= len(products):
                product = products[index - 1]
                preview.append(CatalogArtwork(product, "drive-removable-media-symbolic", 165))
                preview.append(label(product.name, "heading"))

        chooser.connect("notify::selected", selected)
        toolbar.set_content(content)
        dialog.set_child(toolbar)
        dialog.present(self.window)

    @staticmethod
    def toolbar_button(text, icon, callback):
        button = Gtk.Button(child=Adw.ButtonContent(icon_name=icon, label=text, can_shrink=True), tooltip_text=text)
        button.add_css_class("flat")
        button.add_css_class("toolbar-command")
        button.connect("clicked", lambda _button: callback())
        return button

    def activate_shortcut(self, code):
        target = self.shortcut_rows.get(code)
        if target is not None:
            row, name, app_id = target
            self.edit_shortcut(self.device, code, name, row, app_id)

    def select_profile(self):
        if self.shortcut_expander is not None:
            self.detail_stack.set_visible_child_name("buttons")
            self.shortcut_expander.set_active(True)
            self.shortcut_group.grab_focus()

    def add_device_dialog(self):
        dialog = Adw.Dialog(title="Cihaz ekle", content_width=470)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        content = Adw.PreferencesGroup(
            title="Bağlantı yöntemi", margin_top=16, margin_bottom=22, margin_start=18, margin_end=18,
        )
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(content)
        bolt = Adw.ActionRow(title="Logi Bolt", subtitle="Cihazını doğrudan Linogi ile eşleştir.")
        pair = Gtk.Button(label="Eşleştir", valign=Gtk.Align.CENTER)
        pair.add_css_class("suggested-action")
        bolt.add_suffix(pair)
        content.add(bolt)
        for title, description, desktop_id in (
            ("Unifying", "Unifying alıcısı için Solaar eşleştirme ekranını aç.",
             "solaar.desktop"),
            ("Bluetooth", "Cihazı eşleştirme moduna al ve masaüstü Bluetooth ayarlarını aç.",
             "kcm_bluetooth.desktop"),
        ):
            row = Adw.ActionRow(title=title, subtitle=description)
            desktop = shortcuts.desktop_app(desktop_id)
            if desktop is not None:
                button = Gtk.Button(label="Aç", valign=Gtk.Align.CENTER)
                button.connect("clicked", lambda _button, app=desktop: app.launch([], None))
                row.add_suffix(button)
            content.add(row)

        paths = bolt_pairing.receivers()
        picker = None
        panel = Adw.PreferencesGroup(
            title="Logi Bolt", margin_bottom=22, margin_start=18, margin_end=18,
        )
        body.append(panel)
        if len(paths) > 1:
            picker = Adw.ComboRow(title="Alıcı", model=Gtk.StringList.new(
                [f"Bolt {index} · {path}" for index, path in enumerate(paths, 1)]
            ))
            panel.add(picker)
        panel.set_visible(picker is not None)
        status = Adw.ActionRow()
        status.set_visible(False)
        panel.add(status)
        results = Adw.PreferencesGroup(margin_top=8, margin_bottom=16, margin_start=18, margin_end=18)
        body.append(results)
        found = []
        session = None

        def clear_results():
            for row in found:
                results.remove(row)
            found.clear()

        def message(title, subtitle=""):
            panel.set_visible(True)
            status.set_visible(True)
            status.set_title(GLib.markup_escape_text(title))
            status.set_subtitle(GLib.markup_escape_text(subtitle))

        def send(job, **arguments):
            try:
                self.service.send(job, session=session, **arguments)
                return True
            except RuntimeError as error:
                message("Bolt alıcısına bağlanılamadı", str(error))
                return False

        def select(candidate):
            clear_results()
            message("Eşleştirme başlatılıyor…")
            if not send("bolt-select", candidate=candidate):
                reset()

        def reset():
            nonlocal session
            session = None
            pair.set_label("Eşleştir")
            pair.set_sensitive(True)
            if picker is not None:
                picker.set_sensitive(True)

        def update(event):
            if event["session"] != session:
                return
            state = event["state"]
            name = event.get("name", "")
            if state == "searching":
                message("Bolt cihazları aranıyor…",
                        "Cihazındaki Easy-Switch veya eşleştirme düğmesini ışık hızlı yanıp sönene kadar basılı tut.")
            elif state == "found":
                if not pair.get_sensitive():
                    return
                message("Cihazını seç", "Eşleştirmek istediğin cihazın yanındaki düğmeye bas.")
                row = Adw.ActionRow(title=GLib.markup_escape_text(name))
                choose = Gtk.Button(label="Eşleştir", valign=Gtk.Align.CENTER)
                choose.connect("clicked", lambda _button: select(event["candidate"]))
                row.add_suffix(choose)
                found.append(row)
                results.add(row)
            elif state == "pairing":
                clear_results()
                message(f"{name} eşleştiriliyor…")
            elif state == "code" and pair.get_sensitive():
                message(event["code"], f"Bu kodu {name} üzerinde yaz, ardından Enter’a bas.")
            elif state == "buttons" and pair.get_sensitive():
                buttons = " → ".join("Sağ" if right else "Sol" for right in event["buttons"])
                message(f"{name} üzerinde bu sırayla tıkla",
                        f"{buttons}\nSonra sol ve sağ düğmeye birlikte bas.")
            elif state in ("paired", "failed", "cancelled"):
                clear_results()
                if state == "paired":
                    message("Eşleştirme tamamlandı", name)
                elif state == "failed":
                    message("Eşleştirme başarısız", event["message"])
                else:
                    message("Eşleştirme iptal edildi")
                reset()

        def start_or_cancel(_button):
            nonlocal session
            if session is not None:
                clear_results()
                message("Eşleştirme iptal ediliyor…")
                pair.set_sensitive(False)
                if not send("bolt-cancel"):
                    reset()
                return
            session = uuid4().hex
            path = None if picker is None else paths[picker.get_selected()]
            if picker is not None:
                picker.set_sensitive(False)
            pair.set_label("İptal")
            message("Bolt alıcısı açılıyor…")
            if not send("bolt-start", path=path):
                reset()

        def closed(_dialog):
            if session is not None:
                send("bolt-cancel")
            self.pairing_update = None

        pair.connect("clicked", start_or_cancel)
        dialog.connect("closed", closed)
        self.pairing_update = update
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=body,
                                      propagate_natural_height=True, max_content_height=500)
        toolbar.set_content(scroller)
        dialog.set_child(toolbar)
        dialog.present(self.window)

    def control_row(self, control, panel):
        row = Adw.ActionRow(title=GLib.markup_escape_text(control.title),
                            subtitle=GLib.markup_escape_text(control.description), subtitle_lines=2)
        if control.options:
            choices = [choice for choice, _text in control.options]
            texts = [text for _choice, text in control.options]
            editor = Gtk.DropDown.new_from_strings(texts)
            fit_picker(editor, 17)
            if control.value in choices:
                editor.set_selected(choices.index(control.value))
            else:
                editor.set_selected(Gtk.INVALID_LIST_POSITION)
            read_value = lambda: choices[editor.get_selected()] if editor.get_selected() < len(choices) else None
            signal = "notify::selected"
        elif control.limits is not None:
            editor = Gtk.SpinButton.new_with_range(*control.limits, control.step)
            editor.set_value(control.value)
            read_value = editor.get_value_as_int
            signal = "value-changed"
        else:
            editor = Gtk.Switch(active=control.value)
            read_value = editor.get_active
            signal = "notify::active"
        editor.set_valign(Gtk.Align.CENTER)
        row.add_suffix(editor)
        apply = Gtk.Button(label="Uygula", valign=Gtk.Align.CENTER, sensitive=False)
        apply.add_css_class("suggested-action")
        editor.connect(signal, lambda *_args: apply.set_sensitive(read_value() not in (None, control.value)))
        apply.connect("clicked", lambda _button: self.apply_setting(control, read_value(), panel))
        row.add_suffix(apply)
        return row

    def apply_setting(self, control, value, panel):
        selected = self.device
        panel.set_sensitive(False)

        def saved(_result):
            self.toast.add_toast(Adw.Toast.new("Ayar cihaza gönderildi"))
            if selected.kind == "webcam":
                self.open_device(selected, force=True)
                return
            key = self.device_key(selected)
            cached = self.details_cache.get(key)
            if cached is None:
                self.open_device(selected, force=True)
                return
            updated = replace(cached, controls=tuple(
                replace(item, value=value) if (item.name, item.key) == (control.name, control.key) else item
                for item in cached.controls
            ))
            self.details_cache[key] = updated
            self.render_details(updated)

        def failed(message):
            panel.set_sensitive(True)
            self.toast.add_toast(Adw.Toast.new(message))

        self.run_job(lambda: self.service.write(selected, control, value), saved, failed, block_navigation=True)

    @staticmethod
    def installed_apps():
        apps = {app.get_id(): app for app in Gio.AppInfo.get_all()
                if app.should_show() and (app.get_id() or "").endswith(".desktop")}
        return sorted(apps.values(), key=lambda app: app.get_display_name().casefold())

    def render_shortcuts(self, keys):
        group = self.shortcut_group
        rows = []

        def show_rows(app_id):
            for row in rows:
                group.remove(row)
            rows.clear()
            self.shortcut_rows.clear()
            for code, name in keys:
                row = self.shortcut_row(code, name, app_id)
                self.shortcut_rows[code] = (row, name, app_id)
                rows.append(row)
                group.add(row)

        if self.profiles_available:
            apps = self.installed_apps()
            contexts = ["", *(app.get_id() for app in apps)]
            chooser = Adw.ComboRow(title="Profil", model=Gtk.StringList.new(
                ["Tüm uygulamalar", *(app.get_display_name() for app in apps)]
            ), enable_search=True)
            fit_picker(chooser, 23)
            chooser.connect("notify::selected", lambda combo, _prop: show_rows(contexts[combo.get_selected()]))
            group.add(chooser)
        show_rows("")

    def shortcut_row(self, code, name, app_id=""):
        device = self.device
        row = Adw.ActionRow(title=GLib.markup_escape_text(name),
                            subtitle=GLib.markup_escape_text(self.describe_shortcut(device, code, app_id)))
        edit = Gtk.Button(icon_name="document-edit-symbolic", tooltip_text="Kısayolu düzenle", valign=Gtk.Align.CENTER)
        edit.connect("clicked", lambda _button: self.edit_shortcut(device, code, name, row, app_id))
        row.add_suffix(edit)
        return row

    def describe_shortcut(self, device, code, app_id):
        profiles = self.bindings.get(device.identity, {}).get(str(code), {})
        default = self.default_tasks.get(code)
        native = f"Cihaz varsayılanı · {default}" if default and not default.startswith("unknown:") else "Cihaz varsayılanı"
        if app_id and app_id not in profiles:
            general = profiles.get("")
            return f"Genel profilden: {self.display_action(general)}" if general else native
        return self.display_action(profiles[app_id]) if app_id in profiles else native

    @staticmethod
    def display_action(text):
        if not text:
            return "Cihaz varsayılanı"
        if text.startswith("app:"):
            app = shortcuts.desktop_app(text[4:])
            if app is not None:
                return app.get_display_name()
        return shortcuts.ACTION_LABELS.get(text, text)

    def save_shortcut(self, device, code, app_id, value):
        if self.binding_error:
            raise ValueError(self.binding_error)
        if value:
            shortcuts.parse_action(value)
        updated = deepcopy(self.bindings)
        device_bindings = updated.setdefault(device.identity, {})
        profiles = device_bindings.setdefault(str(code), {})
        if value:
            profiles[app_id] = value
        else:
            profiles.pop(app_id, None)
            if not profiles:
                device_bindings.pop(str(code))
            if not device_bindings:
                updated.pop(device.identity)
        shortcuts.save(updated)
        self.bindings = updated
        try:
            self.focus_changed(self.active_app)
        except RuntimeError as error:
            self.notify_error(str(error))

    def assign_ring_dialog(self):
        devices = [device for device in self.devices or ()
                   if device.identity and device.online and device.kind in ("mouse", "keyboard", "trackball", "numpad")]
        dialog = Adw.Dialog(title="Action Ring’i tuşa ata", content_width=490)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                          margin_start=18, margin_end=18, margin_top=12, margin_bottom=18)
        group = Adw.PreferencesGroup(description="Desteklenen bir fare veya klavye tuşu seç. Bu atama genel profile kaydedilir.")
        picker = Adw.ComboRow(title="Cihaz", model=Gtk.StringList.new(
            ["Cihaz seç…", *(f"{device.name} · {device.transport}" for device in devices)]))
        keys = Adw.ComboRow(title="Tuş", sensitive=False)
        for chooser in (picker, keys):
            fit_picker(chooser, 23)
            group.add(chooser)
        status = label("", "dim-label")
        status.set_xalign(0)
        assign = Gtk.Button(label="Ata", halign=Gtk.Align.END, sensitive=False)
        assign.add_css_class("suggested-action")
        other = Gtk.Button(label="Tuş algılayarak ata")
        other.add_css_class("flat")

        def detect_key(_button):
            dialog.close()
            self.actions.input_settings()

        other.connect("clicked", detect_key)
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        buttons.append(other)
        buttons.append(assign)
        for widget in (group, status, buttons):
            content.append(widget)
        toolbar.set_content(content)
        dialog.set_child(toolbar)
        choices = ()
        selected_device = None
        request = 0

        def update_target(*_args):
            index = keys.get_selected()
            if index == 0 or index > len(choices):
                assign.set_sensitive(False)
                return
            code, _name = choices[index - 1]
            profiles = self.bindings.get(selected_device.identity, {}).get(str(code), {})
            value = profiles.get("", "")
            assign.set_sensitive(value != "ring")
            assign.set_label("Mevcut atamayı değiştir" if value and value != "ring" else "Ata")
            message = f"Mevcut atama: {self.display_action(value)}."
            if any(profiles):
                message += " Uygulamaya özel atamalar korunur."
            status.set_text(message)

        def load_keys(*_args):
            nonlocal choices, selected_device, request
            request += 1
            revision = request
            choices = ()
            keys.set_model(Gtk.StringList.new(["Tuş seç…"]))
            keys.set_sensitive(False)
            assign.set_sensitive(False)
            index = picker.get_selected()
            selected_device = devices[index - 1] if 0 < index <= len(devices) else None
            if selected_device is None:
                status.set_text("Önce bir cihaz seç." if devices else
                                "Bağlı fare veya klavye bulunamadı. Cihazı uyandırıp ana ekranda yenile.")
                return
            device = selected_device
            status.set_text("Atanabilir tuşlar okunuyor…")

            def show(result, error):
                nonlocal choices
                if revision != request:
                    return GLib.SOURCE_REMOVE
                if error:
                    status.set_text(error)
                    return GLib.SOURCE_REMOVE
                choices = result.shortcut_keys
                keys.set_model(Gtk.StringList.new(["Tuş seç…", *(name for _code, name in choices)]))
                keys.set_sensitive(bool(choices))
                status.set_text("Action Ring’i açacak tuşu seç." if choices else
                                "Bu cihaz Linogi üzerinden tuş ataması sunmuyor.")
                return GLib.SOURCE_REMOVE

            def read():
                try:
                    detail = self.service.details(device)
                except RuntimeError as error:
                    GLib.idle_add(show, None, str(error))
                else:
                    GLib.idle_add(show, detail, None)

            Thread(target=read, daemon=True).start()

        def apply(_button):
            index = keys.get_selected()
            if not 0 < index <= len(choices):
                return
            code, name = choices[index - 1]
            try:
                self.save_shortcut(selected_device, code, "", "ring")
            except (OSError, ValueError) as error:
                status.set_text(str(error))
                return
            if self.device and self.device_key(self.device) == self.device_key(selected_device):
                cached = self.details_cache.get(self.device_key(self.device))
                if cached is not None:
                    self.render_details(cached)
            dialog.close()
            self.notify_error(f"Action Ring, {selected_device.name} · {name} tuşuna atandı.")

        def closed(_dialog):
            nonlocal request
            request += 1

        picker.connect("notify::selected", load_keys)
        keys.connect("notify::selected", update_target)
        assign.connect("clicked", apply)
        dialog.connect("closed", closed)
        load_keys()
        dialog.present(self.window)

    def edit_shortcut(self, device, code, name, row, app_id=""):
        rail = self.editor_rail if not self.compact and self.section == "buttons" else None
        dialog = None if rail is not None else Adw.Dialog(title=name, content_width=500)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        if rail is not None:
            previous = rail.get_first_child()
            if previous is not None:
                rail.remove(previous)
            heading = Gtk.Box(spacing=8)
            title = label("Eylemler", "title-3")
            title.set_hexpand(True)
            title.set_xalign(0)
            heading.append(title)
            close_button = Gtk.Button(icon_name="window-close-symbolic", tooltip_text="Düzenleyiciyi kapat")
            close_button.add_css_class("flat")
            heading.append(close_button)
            content.append(heading)
            key_name = label(name, "dim-label")
            key_name.set_xalign(0)
            content.append(key_name)
        else:
            for margin in (content.set_margin_start, content.set_margin_end, content.set_margin_top, content.set_margin_bottom):
                margin(14)

        def close():
            if rail is not None:
                rail.remove(content)
                rail.set_visible(False)
                if self.detail_layout is not None:
                    self.detail_layout[3].set_visible(True)
            else:
                dialog.close()

        if rail is not None:
            close_button.connect("clicked", lambda _button: close())
        group = Adw.PreferencesGroup(
            title="Atanan eylem",
            description=f"Varsayılan: {self.default_tasks[code]}" if code in self.default_tasks else "Örnek: Ctrl+Shift+S",
        )
        current = self.bindings.get(device.identity, {}).get(str(code), {}).get(app_id, "")
        entry = Adw.EntryRow(title="Kısayol", text=current)
        group.add(entry)

        presets = tuple(shortcuts.PRESETS.items())
        preset_row = Adw.ComboRow(title="Hazır eylem", model=Gtk.StringList.new(
            ["Seç…", *(title for title, _value in presets)]
        ))
        fit_picker(preset_row, 22)
        preset_row.connect("notify::selected", lambda chooser, _prop: (
            entry.set_text(presets[chooser.get_selected() - 1][1]) if chooser.get_selected() > 0 else None
        ))
        group.add(preset_row)

        apps = self.installed_apps()
        app_row = Adw.ComboRow(title="Uygulama aç", model=Gtk.StringList.new(
            ["Seç…", *(app.get_display_name() for app in apps)]
        ), enable_search=True)
        fit_picker(app_row, 22)
        app_row.connect("notify::selected", lambda chooser, _prop: (
            entry.set_text(f"app:{apps[chooser.get_selected() - 1].get_id()}") if chooser.get_selected() > 0 else None
        ))
        group.add(app_row)
        browse = Gtk.Button(icon_name="view-list-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Galeriyi aç")
        browse.connect("clicked", lambda _button: self.actions.gallery(entry.set_text))
        gallery = Adw.ActionRow(title="Eylem galerisinden seç")
        gallery.add_suffix(browse)
        group.add(gallery)
        if rail is None:
            content.append(group)

        error = label("", "error")
        error.set_visible(False)
        content.append(error)
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        remove = Gtk.Button(label="Varsayılana dön", sensitive=bool(current))
        apply = Gtk.Button(label="Kaydet")
        apply.add_css_class("suggested-action")
        buttons.append(remove)
        buttons.append(apply)
        actions = []

        def save(text):
            value = text.strip()
            try:
                self.save_shortcut(device, code, app_id, value)
            except (OSError, ValueError) as problem:
                error.set_label(str(problem))
                error.set_visible(True)
                return
            row.set_subtitle(GLib.markup_escape_text(self.describe_shortcut(device, code, app_id)))
            if rail is None:
                close()
            else:
                entry.set_text(value)
                remove.set_sensitive(bool(value))
                error.set_visible(False)
                for action, button, _title in actions:
                    if action == value:
                        button.add_css_class("suggested-action")
                    else:
                        button.remove_css_class("suggested-action")

        apply.connect("clicked", lambda _button: save(entry.get_text()))
        remove.connect("clicked", lambda _button: save(""))
        if rail is not None:
            search = Gtk.SearchEntry(placeholder_text="Eylem ara")
            content.append(search)
            listing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            default_label = self.default_tasks.get(code, "Cihaz varsayılanı")
            names = [(default_label, ""), ("Eylem halkasını aç", "ring"), *presets]
            seen = set()
            for title, action in names:
                if action in seen:
                    continue
                seen.add(action)
                option = Gtk.Button(label=title, halign=Gtk.Align.FILL)
                option.add_css_class("action-choice")
                option.add_css_class("flat")
                if action == current:
                    option.add_css_class("suggested-action")
                option.connect("clicked", lambda _button, value=action: save(value))
                listing.append(option)
                actions.append((action, option, title.casefold()))

            def filter_actions(field):
                query = field.get_text().strip().casefold()
                for _action, option, title in actions:
                    option.set_visible(query in title)

            search.connect("search-changed", filter_actions)
            content.append(Gtk.ScrolledWindow(child=listing, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                               max_content_height=222, propagate_natural_height=True))
            custom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            custom.append(group)
            custom.append(buttons)
            content.append(Gtk.Expander(label="Özel kısayol ve uygulama", child=custom))
            rail.append(content)
            rail.set_visible(True)
            if self.detail_layout is not None:
                self.detail_layout[3].set_visible(False)
        else:
            content.append(buttons)
            toolbar = Adw.ToolbarView()
            toolbar.add_top_bar(Adw.HeaderBar())
            toolbar.set_content(content)
            dialog.set_child(toolbar)
            dialog.present(self.window)


if __name__ == "__main__":
    GLib.set_application_name(TITLE)
    logging.basicConfig(level=logging.WARNING)
    raise SystemExit(Application().run())
