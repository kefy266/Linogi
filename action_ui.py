"""An editable eight-slot action ring and a local preset gallery."""

from gi.repository import Adw, GLib, Gtk

import shortcuts


GALLERY = {
    **shortcuts.PRESETS,
    "Tümünü seç ve kopyala": "Ctrl+A; Ctrl+C",
    "Kopyala, pencere değiştir ve yapıştır": "Ctrl+C; Alt+Tab; wait:200; Ctrl+V",
    "Yeni tarayıcı sekmesi": "Ctrl+T",
    "Önceki sekme": "Ctrl+Shift+Tab",
    "Sonraki sekme": "Ctrl+Tab",
}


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
        window = Adw.ApplicationWindow(application=self.app, title="Eylem halkası",
                                       decorated=False, resizable=False)
        self.ring = window
        window.connect("close-request", self.close_ring)
        grid = Gtk.Grid(row_spacing=8, column_spacing=8, row_homogeneous=True, column_homogeneous=True,
                        margin_start=14, margin_end=14, margin_top=14, margin_bottom=14)
        grid.add_css_class("action-ring")
        points = ((1, 0), (2, 0), (2, 1), (2, 2), (1, 2), (0, 2), (0, 1), (0, 0))
        for index, (x, y) in enumerate(points):
            action = self.slots[index]
            label = Gtk.Label(label=self.app.display_action(action) if action else "Boş",
                              wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=14)
            button = Gtk.Button(child=label, sensitive=bool(action))
            button.connect("clicked", lambda _button, value=action: self.run(value))
            grid.attach(button, x, y, 1, 1)
        close = Gtk.Button(icon_name="window-close-symbolic", tooltip_text="Halkayı kapat")
        close.connect("clicked", lambda _button: window.close())
        grid.attach(close, 1, 1, 1, 1)
        window.set_content(grid)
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
            title="Halka konumları", description="Bir konum seç ve kısayolu yaz veya galeriden bir eylem seç.",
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
