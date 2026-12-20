"""Obtain the active desktop application on Plasma through its scripting API."""

import os
import tempfile
from pathlib import Path

from gi.repository import Gio, GLib


BUS_NAME = "io.github.Linogi"
PATH = "/io/github/Linogi/Focus"
INTERFACE = f"{BUS_NAME}.Focus"
SCRIPT_NAME = "linogi-focus"
RING_TITLE = "Action Ring"
SCRIPT = f"""
function isRing(window) {{
    return window && window.pid === {os.getpid()} && window.caption === "{RING_TITLE}";
}}
function raiseRing(window) {{
    if (isRing(window)) {{
        window.keepAbove = true;
        window.desktops = [workspace.currentDesktop];
        const cursor = workspace.cursorPos;
        const area = workspace.clientArea(KWin.PlacementArea, workspace.screenAt(cursor), workspace.currentDesktop);
        const frame = window.frameGeometry;
        const x = Math.max(area.x, Math.min(cursor.x - frame.width / 2, area.x + area.width - frame.width));
        const y = Math.max(area.y, Math.min(cursor.y - frame.height / 2, area.y + area.height - frame.height));
        window.frameGeometry = {{x, y, width: frame.width, height: frame.height}};
        workspace.activeWindow = window;
    }}
}}
function report(window) {{
    if (isRing(window))
        return;
    const app = window ? String(window.desktopFileName || window.resourceClass || "") : "";
    callDBus("{BUS_NAME}", "{PATH}", "{INTERFACE}", "Changed", app);
}}
workspace.windowAdded.connect(raiseRing);
workspace.windowActivated.connect(report);
report(workspace.activeWindow);
"""
INTERFACE_XML = f"""
<node><interface name="{INTERFACE}">
  <method name="Changed"><arg name="desktopFile" type="s" direction="in"/></method>
</interface></node>
"""


class KWinFocus:
    def __init__(self, connection, changed):
        self.connection = connection
        self.changed = changed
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
            self.registration = self.connection.register_object(
                PATH, Gio.DBusNodeInfo.new_for_xml(INTERFACE_XML).interfaces[0],
                self.receive, None, None,
            )
            self.directory = tempfile.TemporaryDirectory(prefix="logi-kontrol-", dir=GLib.get_user_runtime_dir())
            path = Path(self.directory.name) / "focus.js"
            path.write_text(SCRIPT, encoding="utf-8")
            script_name = GLib.Variant("(s)", (SCRIPT_NAME,))
            loaded, = self.call("/Scripting", "Scripting", "isScriptLoaded", script_name).unpack()
            if loaded:
                self.call("/Scripting", "Scripting", "unloadScript", script_name)
            script_id, = self.call("/Scripting", "Scripting", "loadScript",
                                   GLib.Variant("(ss)", (str(path), SCRIPT_NAME))).unpack()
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
                self.call("/Scripting", "Scripting", "unloadScript", GLib.Variant("(s)", (SCRIPT_NAME,)))
            except GLib.Error:
                pass
            self.script_loaded = False
        if self.registration:
            self.connection.unregister_object(self.registration)
            self.registration = 0
        if self.directory is not None:
            self.directory.cleanup()
            self.directory = None
