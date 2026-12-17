"""Obtain the active desktop application on Plasma through its scripting API."""

import tempfile
from pathlib import Path

from gi.repository import Gio, GLib


BUS_NAME = "io.github.Linogi"


class KWinFocus:
    def __init__(self, connection, changed, bus_name=BUS_NAME):
        self.connection = connection
        self.changed = changed
        self.bus_name = bus_name
        self.path = "/" + bus_name.replace(".", "/") + "/Focus"
        self.interface = f"{bus_name}.Focus"
        self.script_name = "linogi-focus" if bus_name == BUS_NAME else "linogi-qt-focus"
        self.directory = None
        self.registration = 0
        self.script_loaded = False
        self.owner = ""

    def start(self):
        if self.connection is None:
            return False
        try:
            self.owner, = self.connection.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "GetNameOwner", GLib.Variant("(s)", ("org.kde.KWin",)), None,
                Gio.DBusCallFlags.NONE, 1500, None,
            ).unpack()
            interface_xml = f"""
            <node><interface name="{self.interface}">
              <method name="Changed"><arg name="desktopFile" type="s" direction="in"/></method>
            </interface></node>
            """
            self.registration = self.connection.register_object(
                self.path, Gio.DBusNodeInfo.new_for_xml(interface_xml).interfaces[0],
                self.receive, None, None,
            )
            self.directory = tempfile.TemporaryDirectory(prefix="logi-kontrol-", dir=GLib.get_user_runtime_dir())
            path = Path(self.directory.name) / "focus.js"
            path.write_text(f"""
            function report(window) {{
                const app = window ? String(window.desktopFileName || window.resourceClass || "") : "";
                callDBus("{self.bus_name}", "{self.path}", "{self.interface}", "Changed", app);
            }}
            workspace.windowActivated.connect(report);
            report(workspace.activeWindow);
            """, encoding="utf-8")
            script_name = GLib.Variant("(s)", (self.script_name,))
            loaded, = self.call("/Scripting", "Scripting", "isScriptLoaded", script_name).unpack()
            if loaded:
                self.call("/Scripting", "Scripting", "unloadScript", script_name)
            script_id, = self.call("/Scripting", "Scripting", "loadScript",
                                   GLib.Variant("(ss)", (str(path), self.script_name))).unpack()
            if script_id < 0:
                self.close()
                return False
            self.script_loaded = True
            self.call(f"/Scripting/Script{script_id}", "Script", "run")
        except (GLib.Error, OSError):
            self.close()
            return False
        return True

    def receive(self, _connection, sender, _path, _interface, _method, parameters, invocation):
        if sender == self.owner:
            desktop_file, = parameters.unpack()
            app_id = Path(desktop_file).name
            if app_id and not app_id.endswith(".desktop"):
                app_id += ".desktop"
            self.changed(app_id)
        invocation.return_value(None)

    def call(self, path, interface, method, args=None):
        return self.connection.call_sync("org.kde.KWin", path, f"org.kde.kwin.{interface}", method,
                                         args, None, Gio.DBusCallFlags.NONE, 1500, None)

    def close(self):
        if self.script_loaded:
            try:
                self.call("/Scripting", "Scripting", "unloadScript", GLib.Variant("(s)", (self.script_name,)))
            except GLib.Error:
                pass
            self.script_loaded = False
        if self.registration:
            self.connection.unregister_object(self.registration)
            self.registration = 0
        if self.directory is not None:
            self.directory.cleanup()
            self.directory = None
