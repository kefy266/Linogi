"""Desktop sharing through Deskflow and already-paired KDE Connect devices."""

import re
import shutil
from pathlib import Path

from gi.repository import Gio, GLib

import shortcuts


def command(arguments, done):
    try:
        process = Gio.Subprocess.new(arguments, Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE)
    except GLib.Error as error:
        done(None, str(error))
        return

    def complete(source, result):
        try:
            _success, output, failure = source.communicate_utf8_finish(result)
        except GLib.Error as error:
            done(None, str(error))
        else:
            done(output if source.get_successful() else None, failure.strip())

    process.communicate_utf8_async(None, None, complete)


def connected_devices(output):
    devices = []
    for line in output.splitlines():
        identifier, sep, name = line.partition(" ")
        if sep and re.fullmatch(r"[a-zA-Z0-9_-]{16,}", identifier):
            devices.append((identifier, name))
    return devices


def show(app):
    from gi.repository import Adw, Gtk

    dialog = Adw.Dialog(title="Bilgisayarlar arası paylaşım", content_width=560)
    toolbar = Adw.ToolbarView()
    toolbar.add_top_bar(Adw.HeaderBar())
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                   margin_start=18, margin_end=18, margin_top=10, margin_bottom=18)
    deskflow = Adw.PreferencesGroup(title="Fare, klavye ve pano",
                                   description="Deskflow’u iki bilgisayarda da aç. Birini sunucu, diğerini istemci olarak eşleştir.")
    driver = shortcuts.desktop_app("org.deskflow.deskflow.desktop")
    row = Adw.ActionRow(title="Deskflow", subtitle="Kurulu" if driver else "CachyOS: sudo pacman -S --needed deskflow")
    launch = Gtk.Button(label="Deskflow’u aç", valign=Gtk.Align.CENTER, sensitive=driver is not None)

    def open_deskflow(_button):
        try:
            driver.launch([], None)
        except GLib.Error as error:
            app.notify_error(str(error))

    launch.connect("clicked", open_deskflow)
    row.add_suffix(launch)
    deskflow.add(row)
    body.append(deskflow)

    group = Adw.PreferencesGroup(title="KDE Connect ile dosya ve pano",
                                 description="Yalnızca eşleşmiş ve erişilebilir cihazlara gönderilir.")
    body.append(group)
    toolbar.set_content(body)
    dialog.set_child(toolbar)
    dialog.present(app.window)
    kdeconnect = shutil.which("kdeconnect-cli")
    status = Adw.ActionRow(title="Cihazlar denetleniyor…")
    group.add(status)

    def send(arguments):
        def sent(output, failure):
            if output is None:
                app.notify_error(failure or "KDE Connect gönderimi başlatamadı.")
            else:
                app.toast.add_toast(Adw.Toast.new("Gönderim KDE Connect’e iletildi."))

        command([kdeconnect, *arguments], sent)

    def select_file(identifier):
        chooser = Gtk.FileDialog(title="Gönderilecek dosyayı seç")

        def selected(source, result):
            try:
                path = source.open_finish(result).get_path()
            except GLib.Error:
                return
            if path is None or not Path(path).is_file():
                app.notify_error("Yerel bir dosya seç.")
                return
            send(["--device", identifier, "--share", path])

        chooser.open(app.window, None, selected)

    def listed(output, failure):
        if output is None:
            status.set_title("KDE Connect’e erişilemedi")
            status.set_subtitle(GLib.markup_escape_text(failure))
            return
        devices = connected_devices(output)
        if not devices:
            status.set_title("Erişilebilir eşleşmiş cihaz yok")
            return
        group.remove(status)
        for identifier, name in devices:
            peer = Adw.ActionRow(title=GLib.markup_escape_text(name))
            file_button = Gtk.Button(label="Dosya gönder", valign=Gtk.Align.CENTER)
            file_button.connect("clicked", lambda _button, item=identifier: select_file(item))
            clipboard = Gtk.Button(label="Panoyu gönder", valign=Gtk.Align.CENTER)
            clipboard.connect("clicked", lambda _button, item=identifier: send(["--device", item, "--send-clipboard"]))
            peer.add_suffix(file_button)
            peer.add_suffix(clipboard)
            group.add(peer)

    if kdeconnect:
        command([kdeconnect, "--list-available", "--id-name-only"], listed)
    else:
        status.set_title("KDE Connect kurulu değil")
