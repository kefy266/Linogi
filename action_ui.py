"""An editable eight-slot action ring and a local preset gallery."""

from math import cos, pi, sin

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

import ring_input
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
    name = "system-run" if action.startswith("app:") else RING_ICONS.get(action, "input-keyboard")
    return Gtk.Image(icon_name=f"{name}-symbolic", pixel_size=28)


class ActionHub:
    def __init__(self, application):
        self.app = application
        self.ring = None
        self.pending_action = None
        self.focus_timeout = 0
        self.error = None
        self.apps_error = None
        try:
            self.slots = shortcuts.load_ring()
        except (OSError, ValueError) as error:
            self.error = str(error)
            self.slots = shortcuts.DEFAULT_RING
        try:
            self.quick_apps = shortcuts.load_ring_apps()
        except (OSError, ValueError) as error:
            self.apps_error = str(error)
            self.quick_apps = ()

    def show_ring(self):
        if self.ring is not None:
            self.ring.close()
        window = Gtk.ApplicationWindow(application=self.app, title=RING_TITLE,
                                       decorated=False, resizable=False)
        self.ring = window
        window.add_css_class("action-ring")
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
            if action.casefold() == "mute":
                button.set_tooltip_text(f"{name} · Tekerlekle sesi ayarla")
                scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL |
                                                       Gtk.EventControllerScrollFlags.DISCRETE)
                scroll.connect("scroll", self.scroll_volume)
                button.add_controller(scroll)
            stage.put(button, center + radius * cos(angle) - size / 2, center + radius * sin(angle) - size / 2)

        panel_width, panel_height = 140, 94
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=panel_width,
                        height_request=panel_height)
        panel.add_css_class("ring-center")
        clock = Gtk.Label(css_classes=["ring-time"])
        date = Gtk.Label(css_classes=["ring-date"])
        panel.append(clock)
        panel.append(date)
        controls = Gtk.Box(spacing=7, halign=Gtk.Align.CENTER, valign=Gtk.Align.END, vexpand=True)
        controls.append(self.applications_button(window))
        settings = Gio.Menu()
        settings.append("Eylem halkasını düzenle", "app.edit-ring")
        settings.append("Cihaz tuşuna ata", "app.assign-ring")
        menu = Gtk.MenuButton(child=Gtk.Image(icon_name="open-menu-symbolic", pixel_size=17),
                              tooltip_text="Action Ring ayar menüsü", menu_model=settings,
                              width_request=28, height_request=30)
        menu.update_property([Gtk.AccessibleProperty.LABEL], ["Action Ring ayar menüsü"])
        controls.append(menu)
        close = Gtk.Button(child=Gtk.Image(icon_name="window-close-symbolic", pixel_size=17),
                           tooltip_text="Halkayı kapat (Esc)", width_request=28, height_request=30)
        close.update_property([Gtk.AccessibleProperty.LABEL], ["Halkayı kapat"])
        close.connect("clicked", lambda _button: window.close())
        controls.append(close)
        panel.append(controls)
        stage.put(panel, center - panel_width / 2, center - panel_height / 2)

        def update_clock():
            now = GLib.DateTime.new_now_local()
            clock.set_text(now.format("%H:%M"))
            date.set_text(now.format("%d.%m.%Y"))
            return GLib.SOURCE_CONTINUE

        update_clock()
        timer = GLib.timeout_add_seconds(1, update_clock)
        window.connect("close-request", self.close_ring, timer)
        window.set_child(stage)
        window.present()
        return GLib.SOURCE_REMOVE

    def close_ring(self, _window, timer):
        GLib.source_remove(timer)
        self.ring = None
        return False

    def assigned_applications(self):
        actions = [*self.slots, *(action for keys in self.app.bindings.values()
                                 for profiles in keys.values() for action in profiles.values())]
        identifiers = dict.fromkeys(self.quick_apps)
        identifiers.update(dict.fromkeys(step[4:] for action in actions for part in action.split(";")
                                         if (step := part.strip()).startswith("app:")))
        apps = (shortcuts.desktop_app(app_id) for app_id in identifiers)
        return sorted((app for app in apps if app is not None), key=lambda app: app.get_display_name().casefold())

    def applications_button(self, window):
        button = Gtk.MenuButton(child=Gtk.Image(icon_name="view-app-grid-symbolic", pixel_size=17),
                                tooltip_text="Atanan uygulamalar")
        button.update_property([Gtk.AccessibleProperty.LABEL], ["Atanan uygulamalar"])
        button.set_size_request(28, 30)
        popover = Gtk.Popover(position=Gtk.PositionType.RIGHT)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, width_request=228)
        body.append(Gtk.Label(label="Atanan uygulamalar", xalign=0, css_classes=["heading"]))
        apps = self.assigned_applications()
        if apps:
            listing = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            for app in apps:
                row = Gtk.ListBoxRow()
                contents = Gtk.Box(spacing=8, margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
                icon = app.get_icon()
                contents.append(Gtk.Image(gicon=icon, pixel_size=22) if icon
                                else Gtk.Image(icon_name="system-run-symbolic", pixel_size=22))
                contents.append(Gtk.Label(label=app.get_display_name(), xalign=0, wrap=True))
                row.set_child(contents)
                listing.append(row)

            def launch(_list, row):
                app = apps[row.get_index()]
                try:
                    app.launch([], window.get_display().get_app_launch_context())
                except GLib.Error as error:
                    self.app.notify_error(str(error))
                    return
                window.close()

            listing.connect("row-activated", launch)
            body.append(Gtk.ScrolledWindow(child=listing, max_content_height=245, propagate_natural_height=True,
                                           hscrollbar_policy=Gtk.PolicyType.NEVER))
        else:
            body.append(Gtk.Label(label="Henüz bir uygulama atanmadı.", xalign=0, css_classes=["dim-label"]))

        add = Gtk.Button(label="Uygulama ekle")
        add.add_css_class("flat")

        def assign(_button):
            self.ring_settings(section="apps")

        add.connect("clicked", assign)
        body.append(add)
        popover.set_child(body)
        button.set_popover(popover)
        return button

    def input_settings(self):
        if self.ring is not None:
            self.ring.close()
        self.app.window.present()
        inputs = self.app.ring_inputs
        dialog = Adw.Dialog(title="Action Ring’i tuşa ata", content_width=500, content_height=365)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_top=12, margin_bottom=18,
                       margin_start=18, margin_end=18)
        group = Adw.PreferencesGroup(title="Action Ring tuşu",
                                     description="Tuşu algıla’ya bas, ardından kullanacağın klavye veya fare tuşuna bas ve bırak. "
                                                 "Tuş normal işlevini de sürdürür.")
        body.append(group)
        status = Gtk.Label(wrap=True, xalign=0)
        body.append(status)
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        native = Gtk.Button(label="Logitech tuş listesinden seç")
        native.add_css_class("flat")
        listen = Gtk.Button(label="Tuşu algıla", sensitive=not inputs.error)
        save = Gtk.Button(label="Ata", sensitive=False)
        save.add_css_class("suggested-action")
        buttons.append(native)
        buttons.append(listen)
        buttons.append(save)
        body.append(buttons)
        saved = Adw.PreferencesGroup(title="Atanmış tuşlar")
        body.append(saved)
        watches = []
        deadline = 0
        pending = None

        def stop():
            nonlocal deadline
            for watch in watches:
                watch.close()
            watches.clear()
            if deadline:
                GLib.source_remove(deadline)
                deadline = 0
            inputs.paused = False
            listen.set_sensitive(not inputs.error)
            native.set_sensitive(True)

        def list_saved():
            for row in saved_rows:
                saved.remove(row)
            saved_rows.clear()
            for item in inputs.entries:
                row = Adw.ActionRow(title=GLib.markup_escape_text(item.name),
                                    subtitle=ring_input.button_name(item.code))
                remove = Gtk.Button(icon_name="edit-delete-symbolic", tooltip_text="Atamayı kaldır",
                                    valign=Gtk.Align.CENTER)
                remove.connect("clicked", lambda _button, target=item: update(
                    [entry for entry in inputs.entries if entry != target], "Atama kaldırıldı."))
                row.add_suffix(remove)
                saved.add(row)
                saved_rows.append(row)
            saved.set_visible(bool(saved_rows))

        def update(entries, message):
            try:
                inputs.save(entries)
            except (OSError, ValueError) as error:
                status.set_text(str(error))
                return False
            status.set_text(message)
            list_saved()
            return True

        def capture(_button):
            nonlocal deadline, pending
            pending = None
            save.set_sensitive(False)
            sources = ring_input.devices()
            if not sources:
                status.set_text("Desteklenen giriş cihazı bulunamadı.")
                return
            pressed = set()

            def received(source, code, value):
                nonlocal pending
                key = source.path, code
                if value == 1:
                    pressed.add(key)
                elif value == 0 and key in pressed:
                    stop()
                    pending = ring_input.Trigger(source.identity, source.name, code)
                    exists = pending in inputs.entries
                    save.set_sensitive(not exists)
                    name = f"{source.name} · {ring_input.button_name(code)}"
                    status.set_text(f"{name} zaten atanmış." if exists else f"Algılanan tuş: {name}")

            def expired():
                nonlocal deadline
                deadline = 0
                stop()
                status.set_text("Süre doldu. Tuşu algıla’ya yeniden bas.")
                return GLib.SOURCE_REMOVE

            for source in sources:
                try:
                    watches.append(ring_input.Watch(source.path,
                        lambda code, value, device=source: received(device, code, value), lambda: None))
                except OSError:
                    continue
            if not watches:
                status.set_text("Giriş cihazları okunamadı. Linogi giriş izinlerini kontrol et.")
                return
            inputs.paused = True
            status.set_text("Kullanacağın tuşa bas ve bırak…")
            native.set_sensitive(False)
            listen.set_sensitive(False)
            deadline = GLib.timeout_add_seconds(12, expired)

        def assign(_button):
            if pending is not None and pending not in inputs.entries:
                if update([*inputs.entries, pending], f"{ring_input.button_name(pending.code)} Action Ring’e atandı."):
                    save.set_sensitive(False)

        def select_native(_button):
            dialog.close()
            self.app.assign_ring_dialog()

        saved_rows = []
        list_saved()
        status.set_text(inputs.error or "")
        native.connect("clicked", select_native)
        listen.connect("clicked", capture)
        save.connect("clicked", assign)
        dialog.connect("closed", lambda _dialog: stop())
        keyboard = Gtk.EventControllerKey()
        keyboard.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keyboard.connect("key-pressed", lambda *_args: bool(watches))
        dialog.add_controller(keyboard)
        toolbar.set_content(Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER))
        dialog.set_child(toolbar)
        dialog.present(self.app.window)

    def send_action(self, action):
        try:
            self.app.service.send("action", text=action)
        except RuntimeError as error:
            self.app.notify_error(str(error))

    def scroll_volume(self, _controller, _dx, dy):
        if not dy:
            return False
        action = "VolumeUp" if dy < 0 else "VolumeDown"
        for _ in range(max(1, abs(round(dy)))):
            self.send_action(action)
        return True

    def dispatch_pending(self):
        action, self.pending_action = self.pending_action, None
        self.focus_timeout = 0
        if action is not None:
            self.send_action(action)
        return GLib.SOURCE_REMOVE

    def focus_restored(self):
        if self.focus_timeout:
            GLib.source_remove(self.focus_timeout)
            self.dispatch_pending()

    def run(self, action):
        display = self.ring.get_display()
        self.focus_restored()
        if self.app.profiles_available and action.casefold() not in (
            "mute", "volumeup", "volumedown", "playpause", "prevtrack", "nexttrack",
        ):
            # KWin reports the newly focused application after the overlay is dismissed.
            self.pending_action = action
            self.focus_timeout = GLib.timeout_add(120, self.dispatch_pending)
            self.ring.close()
            return
        self.ring.close()

        def dispatch():
            display.sync()
            self.send_action(action)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(dispatch)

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

    def ring_settings(self, preset=None, *, section="shortcuts"):
        if self.ring is not None:
            self.ring.close()
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=20, margin_bottom=20,
                       margin_start=16, margin_end=16)
        stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, vhomogeneous=False)
        switcher = Gtk.StackSwitcher(stack=stack, halign=Gtk.Align.CENTER)
        body.append(switcher)

        location = Adw.PreferencesGroup(title="Halka konumu",
                                        description="Konumlar üstten başlayarak saat yönünde sıralanır.")
        choices = Gtk.StringList.new(self.slot_labels())
        position = Adw.ComboRow(title="Konum", model=choices, use_subtitle=True)
        location.add(position)
        body.append(location)

        key_group = Adw.PreferencesGroup(title="Kısayollar ve makrolar",
                                         description="Hazır bir eylem seç veya Ctrl+Shift+S gibi bir kısayol gir.")
        entry = Adw.EntryRow(title="Kısayol")
        presets = [(name, action) for name, action in GALLERY.items() if action != "ring"]
        preset_picker = Adw.ComboRow(title="Hazır eylem", enable_search=True, model=Gtk.StringList.new(
            ["Eylem seç…", *(name for name, _action in presets)]))
        key_group.add(preset_picker)
        key_group.add(entry)
        stack.add_titled(key_group, "shortcuts", "Kısayollar")

        app_group = Adw.PreferencesGroup(title="Halka konumuna uygulama ata",
                                         description="Bu konumdan açılacak uygulamayı seç.")
        apps = self.app.installed_apps()
        app_values = ["", *(f"app:{app.get_id()}" for app in apps)]
        app_picker = Adw.ComboRow(title="Uygulama aç", enable_search=True, model=Gtk.StringList.new(
            ["Uygulama seç…", *(app.get_display_name() for app in apps)]))
        app_group.add(app_picker)
        app_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        app_page.append(self.quick_apps_group(apps))
        app_page.append(app_group)
        stack.add_titled(app_page, "apps", "Uygulamalar")
        stack.set_visible_child_name(section)
        body.append(stack)

        error_label = Gtk.Label(wrap=True, xalign=0, visible=False)
        error_label.add_css_class("error")
        body.append(error_label)
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        remove = Gtk.Button(label="Atamayı kaldır")
        save = Gtk.Button(label="Kaydet")
        save.add_css_class("suggested-action")
        buttons.append(remove)
        buttons.append(save)
        body.append(buttons)

        def selected_value():
            if stack.get_visible_child_name() == "apps":
                index = app_picker.get_selected()
                return app_values[index] if index < len(app_values) else ""
            return entry.get_text().strip()

        def update_buttons(*_args):
            index = position.get_selected()
            if index >= len(self.slots):
                save.set_sensitive(False)
                remove.set_sensitive(False)
                return
            current = self.slots[index]
            value = selected_value()
            save.set_sensitive(bool(value and value != current))
            remove.set_sensitive(bool(current))

        def load_slot(*_args):
            index = position.get_selected()
            if index >= len(self.slots):
                update_buttons()
                return
            current = self.slots[index]
            direct_app = current.startswith("app:") and ";" not in current
            app_picker.set_selected(app_values.index(current) if current in app_values else 0)
            current_shortcut = "" if direct_app else current
            entry.set_text(preset if preset is not None else current_shortcut)
            preset_picker.set_selected(0)
            error_label.set_visible(False)
            update_buttons()

        def choose_preset(row, _property):
            index = row.get_selected()
            if 0 < index <= len(presets):
                entry.set_text(presets[index - 1][1])

        def update(_button, clear=False):
            nonlocal preset
            index = position.get_selected()
            if index >= len(self.slots):
                return
            text = "" if clear else selected_value()
            try:
                if self.error:
                    raise ValueError(self.error)
                if text:
                    shortcuts.parse_action(text)
                if any(step.strip() == "ring" for step in text.split(";")):
                    raise ValueError("Halka eylemi kendisini tekrar açamaz.")
                slots = list(self.slots)
                slots[index] = text
                shortcuts.save_json(shortcuts.RING_CONFIG, slots)
            except (OSError, ValueError) as error:
                error_label.set_label(str(error))
                error_label.set_visible(True)
                return
            self.slots = tuple(slots)
            preset = None
            choices.splice(index, 1, [self.slot_labels()[index]])
            position.set_selected(index)
            load_slot()
            self.app.toast.add_toast(Adw.Toast.new("Halka güncellendi."))

        position.connect("notify::selected", load_slot)
        preset_picker.connect("notify::selected", choose_preset)
        entry.connect("changed", update_buttons)
        app_picker.connect("notify::selected", update_buttons)
        stack.connect("notify::visible-child-name", update_buttons)
        remove.connect("clicked", update, True)
        save.connect("clicked", update)
        load_slot()
        self.app.show_ring_editor(Adw.Clamp(maximum_size=730, tightening_threshold=620, child=body))

    def quick_apps_group(self, apps):
        group = Adw.PreferencesGroup(title="Hızlı erişim uygulamaları",
                                     description="Buraya birden fazla uygulama ekleyebilirsin. "
                                                 "Bunlar ortadaki uygulama menüsünde görünür ve halka konumu kullanmaz.")
        available = [(app.get_id(), app.get_display_name()) for app in apps]
        picker = Adw.ComboRow(title="Uygulama ekle", enable_search=True,
                              model=Gtk.StringList.new(["Uygulama seç…", *(name for _id, name in available)]))
        group.add(picker)
        add = Gtk.Button(label="Ekle", sensitive=False, valign=Gtk.Align.CENTER)
        add.add_css_class("suggested-action")
        picker.add_suffix(add)
        rows = []

        def selected_app():
            index = picker.get_selected()
            return available[index - 1][0] if 0 < index <= len(available) else None

        def update_button(*_args):
            selected = selected_app()
            add.set_sensitive(not self.apps_error and bool(selected and selected not in self.quick_apps))

        def save(entries):
            try:
                if self.apps_error:
                    raise ValueError(self.apps_error)
                shortcuts.save_json(shortcuts.RING_APPS_CONFIG, entries)
            except (OSError, ValueError) as error:
                self.app.notify_error(str(error))
                return
            self.quick_apps = tuple(entries)
            picker.set_selected(0)
            update_button()
            show_apps()

        def show_apps():
            for row in rows:
                group.remove(row)
            rows.clear()
            names = dict(available)
            for app_id in self.quick_apps:
                row = Adw.ActionRow(title=GLib.markup_escape_text(names.get(app_id, app_id)))
                remove = Gtk.Button(icon_name="edit-delete-symbolic", valign=Gtk.Align.CENTER,
                                    tooltip_text="Hızlı erişimden kaldır")
                remove.connect("clicked", lambda _button, target=app_id: save(
                    [app for app in self.quick_apps if app != target]))
                row.add_suffix(remove)
                group.add(row)
                rows.append(row)

        def pin(_button):
            app_id = selected_app()
            if app_id and app_id not in self.quick_apps:
                save([*self.quick_apps, app_id])

        if self.apps_error:
            group.set_description(self.apps_error)
            picker.set_sensitive(False)
        picker.connect("notify::selected", update_button)
        add.connect("clicked", pin)
        show_apps()
        return group

    def slot_labels(self):
        return [f"{index}. {self.app.display_action(text) if text else 'Boş'}"
                for index, text in enumerate(self.slots, start=1)]
