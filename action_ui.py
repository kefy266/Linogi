"""An editable eight-slot action ring and a local preset gallery."""

from math import cos, pi, sin

from gi.repository import Adw, Gdk, GLib, Gtk

import shortcuts
from focus import RING_TITLE


GALLERY = {
    **shortcuts.PRESETS,
    "Tümünü seç ve kopyala": "Ctrl+A; Ctrl+C",
    "Kopyala, pencere değiştir ve yapıştır": "Ctrl+C; Alt+Tab; wait:200; Ctrl+V",
    "Yeni tarayıcı sekmesi": "Ctrl+T",
    "Önceki sekme": "Ctrl+Shift+Tab",
    "Sonraki sekme": "Ctrl+Tab",
}
RING_ICONS = {
    "Ctrl+C": "edit-copy", "Ctrl+X": "edit-cut", "Ctrl+V": "edit-paste",
    "Ctrl+Z": "edit-undo", "Ctrl+Shift+Z": "edit-redo", "Ctrl+A": "edit-select-all",
    "Ctrl+F": "system-search", "Alt+Tab": "view-restore", "Alt+F4": "window-close",
    "PrintScreen": "camera-photo", "Meta+L": "system-lock-screen",
    "PlayPause": "media-playback-start", "PrevTrack": "media-skip-backward", "NextTrack": "media-skip-forward",
    "Mute": "audio-volume-muted", "VolumeDown": "audio-volume-low", "VolumeUp": "audio-volume-high",
    "BrightnessUp": "display-brightness", "BrightnessDown": "display-brightness",
    "mouse:middle": "input-mouse", "mouse:right": "input-mouse", "mouse:back": "go-previous",
    "mouse:forward": "go-next", "scroll:up": "go-up", "scroll:down": "go-down",
    "disabled": "action-unavailable", "": "list-add",
}


def ring_icon(action):
    if action.startswith("app:"):
        desktop = shortcuts.desktop_app(action[4:])
        if desktop is not None and desktop.get_icon() is not None:
            return Gtk.Image(gicon=desktop.get_icon(), pixel_size=28)
    name = RING_ICONS.get(action, "input-keyboard")
    return Gtk.Image(icon_name=f"{name}-symbolic", pixel_size=28)


class ActionHub:
    def __init__(self, application):
        self.app = application
        self.ring = None
        self.error = None
        try:
            self.slots = shortcuts.load_ring()
        except (OSError, ValueError) as error:
            self.error = str(error)
            self.slots = shortcuts.DEFAULT_RING

    def show_ring(self):
        if self.ring is not None:
            self.ring.present()
            return GLib.SOURCE_REMOVE
        window = Gtk.ApplicationWindow(application=self.app, title=RING_TITLE,
                                       decorated=False, resizable=False)
        self.ring = window
        window.connect("close-request", self.close_ring)
        window.add_css_class("action-ring")
        was_active = False

        def activation_changed(ring, _property):
            nonlocal was_active
            if ring.is_active():
                was_active = True
            elif was_active and self.ring is ring:
                ring.close()

        window.connect("notify::is-active", activation_changed)
        controller = Gtk.ShortcutController()
        controller.set_scope(Gtk.ShortcutScope.MANAGED)
        controller.add_shortcut(Gtk.Shortcut.new(
            Gtk.KeyvalTrigger.new(Gdk.KEY_Escape, 0), Gtk.CallbackAction.new(lambda *_args: window.close() or True)
        ))
        window.add_controller(controller)

        stage = Gtk.Fixed()
        stage.set_size_request(290, 290)
        center, radius, size = 145, 108, 54
        for index, action in enumerate(self.slots):
            angle = index * pi / 4 - pi / 2
            name = self.app.display_action(action) if action else "Boş"
            button = Gtk.Button(child=ring_icon(action), sensitive=bool(action), tooltip_text=name)
            button.update_property([Gtk.AccessibleProperty.LABEL], [name])
            button.set_size_request(size, size)
            button.add_css_class("ring-action")
            button.connect("clicked", lambda _button, value=action: self.run(value))
            stage.put(button, center + radius * cos(angle) - size / 2, center + radius * sin(angle) - size / 2)

        for icon, name, dx, dy, callback in (
            ("window-close", "Halkayı kapat (Esc)", 0, -8, None),
            ("emblem-system", "Halkayı düzenle", -25, 34, self.ring_settings),
            ("input-mouse", "Cihaz tuşuna ata", 25, 34, self.app.assign_ring_dialog),
        ):
            button = Gtk.Button(child=Gtk.Image(icon_name=f"{icon}-symbolic", pixel_size=20), tooltip_text=name)
            button.update_property([Gtk.AccessibleProperty.LABEL], [name])
            button.set_size_request(38, 38)

            def press(_button, show=callback):
                window.close()
                if show:
                    self.app.window.present()
                    show()

            button.connect("clicked", press)
            stage.put(button, center + dx - 19, center + dy - 19)
        window.set_child(stage)
        window.present()
        return GLib.SOURCE_REMOVE

    def close_ring(self, _window):
        self.ring = None
        return False

    def run(self, action):
        self.ring.close()

        def dispatch():
            try:
                self.app.service.send("action", text=action)
            except RuntimeError as error:
                self.app.notify_error(str(error))
            return GLib.SOURCE_REMOVE

        # Closing the ring gives keyboard focus back to the previous app first.
        GLib.timeout_add(160, dispatch)

    def gallery(self, select=None):
        dialog = Adw.Dialog(title="Eylem galerisi", content_width=540, content_height=590)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        search = Gtk.SearchEntry(placeholder_text="Eylem ara", margin_start=18, margin_end=18,
                                 margin_top=8, margin_bottom=8)
        toolbar.add_top_bar(search)
        group = Adw.PreferencesGroup(title="Yerel hazır eylemler",
                                     description="Eylemleri bir tuşa veya eylem halkasına atayabilirsin.",
                                     margin_start=18, margin_end=18, margin_bottom=18)
        rows = []
        for name, action in GALLERY.items():
            if action in ("ring", "disabled"):
                continue
            row = Adw.ActionRow(title=GLib.markup_escape_text(name), subtitle=GLib.markup_escape_text(action))
            button = Gtk.Button(label="Seç" if select else "Halkaya ekle", valign=Gtk.Align.CENTER)

            def choose(_button, value=action):
                dialog.close()
                if select is None:
                    self.ring_settings(value)
                else:
                    select(value)

            button.connect("clicked", choose)
            row.add_suffix(button)
            group.add(row)
            rows.append((row, f"{name} {action}".casefold()))

        def filter_rows(entry):
            text = entry.get_text().casefold().strip()
            for row, searchable in rows:
                row.set_visible(text in searchable)

        search.connect("search-changed", filter_rows)
        toolbar.set_content(Gtk.ScrolledWindow(child=group, hscrollbar_policy=Gtk.PolicyType.NEVER))
        dialog.set_child(toolbar)
        dialog.present(self.app.window)

    def ring_settings(self, preset=None):
        dialog = Adw.Dialog(title="Eylem halkasını düzenle", content_width=500)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        group = Adw.PreferencesGroup(
            title="Halka konumları",
            description="Konumlar üstten başlayarak saat yönünde sıralanır. Bir eylem seç veya kısayol yaz.",
            margin_start=18, margin_end=18, margin_top=12, margin_bottom=18,
        )
        choices = Gtk.StringList.new(self.slot_labels())
        position = Adw.ComboRow(title="Konum", model=choices)
        entry = Adw.EntryRow(title="Eylem", text=self.slots[0] if preset is None else preset)
        position.connect("notify::selected", lambda combo, _prop: entry.set_text(
            self.slots[combo.get_selected()] if preset is None else entry.get_text()
        ))
        gallery = Adw.ActionRow(title="Eylem galerisinden seç")
        browse = Gtk.Button(icon_name="view-list-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Galeriyi aç")
        browse.connect("clicked", lambda _button: self.gallery(entry.set_text))
        gallery.add_suffix(browse)
        for row in (position, entry, gallery):
            group.add(row)
        error_label = Gtk.Label(wrap=True, visible=False)
        error_label.add_css_class("error")
        save = Gtk.Button(label="Kaydet", halign=Gtk.Align.END)
        save.add_css_class("suggested-action")
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.append(group)
        body.append(error_label)
        save.set_margin_end(18)
        save.set_margin_bottom(18)
        body.append(save)

        def update(_button):
            text = entry.get_text().strip()
            try:
                if self.error:
                    raise ValueError(self.error)
                if text:
                    shortcuts.parse_action(text)
                if any(step.strip() == "ring" for step in text.split(";")):
                    raise ValueError("Halka eylemi kendisini tekrar açamaz.")
                slots = list(self.slots)
                slots[position.get_selected()] = text
                shortcuts.save_json(shortcuts.RING_CONFIG, slots)
            except (OSError, ValueError) as error:
                error_label.set_label(str(error))
                error_label.set_visible(True)
                return
            self.slots = tuple(slots)
            dialog.close()

        save.connect("clicked", update)
        toolbar.set_content(body)
        dialog.set_child(toolbar)
        dialog.present(self.app.window)

    def slot_labels(self):
        return [f"{index}. {self.app.display_action(text) if text else 'Boş'}"
                for index, text in enumerate(self.slots, start=1)]
