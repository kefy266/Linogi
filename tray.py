"""Plasma's StatusNotifierItem and DBusMenu protocols for the Linogi tray icon."""

from gi.repository import Gio, GLib

from focus import BUS_NAME


WATCHER = "org.kde.StatusNotifierWatcher"
ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/LinogiTrayMenu"
ITEM_XML = """
<node><interface name="org.kde.StatusNotifierItem">
  <method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <property name="Category" type="s" access="read"/>
  <property name="Id" type="s" access="read"/>
  <property name="Title" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="WindowId" type="u" access="read"/>
  <property name="IconName" type="s" access="read"/>
  <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
  <property name="ItemIsMenu" type="b" access="read"/>
  <property name="Menu" type="o" access="read"/>
</interface></node>
"""
MENU_XML = """
<node><interface name="com.canonical.dbusmenu">
  <method name="GetLayout">
    <arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="as" direction="in"/>
    <arg type="u" direction="out"/><arg type="(ia{sv}av)" direction="out"/>
  </method>
  <method name="GetGroupProperties"><arg type="ai" direction="in"/><arg type="as" direction="in"/><arg type="a(ia{sv})" direction="out"/></method>
  <method name="GetProperty"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="out"/></method>
  <method name="Event"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="in"/><arg type="u" direction="in"/></method>
  <method name="EventGroup"><arg type="a(isvu)" direction="in"/><arg type="ai" direction="out"/></method>
  <method name="AboutToShow"><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
  <method name="AboutToShowGroup"><arg type="ai" direction="in"/><arg type="ai" direction="out"/><arg type="ai" direction="out"/></method>
  <property name="Version" type="u" access="read"/>
  <property name="TextDirection" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="IconThemePath" type="as" access="read"/>
</interface></node>
"""


class Tray:
    def __init__(self, connection, show_settings, show_ring, quit_app):
        self.connection = connection
        self.show_settings = show_settings
        self.show_ring = show_ring
        self.entries = {
            1: ("Linogi’yi aç", BUS_NAME, show_settings),
            2: ("Action Ring’i aç", "view-grid-symbolic", show_ring),
            3: ("Tamamen çık", "application-exit-symbolic", quit_app),
        }
        self.registrations = []
        self.watch = 0
        self.available = False

    def start(self):
        if self.connection is None:
            return
        for path, xml, handle, props in (
            (ITEM_PATH, ITEM_XML, self.item_method, {
                "Category": GLib.Variant("s", "ApplicationStatus"),
                "Id": GLib.Variant("s", BUS_NAME),
                "Title": GLib.Variant("s", "Linogi"),
                "Status": GLib.Variant("s", "Active"),
                "WindowId": GLib.Variant("u", 0),
                "IconName": GLib.Variant("s", BUS_NAME),
                "ToolTip": GLib.Variant("(sa(iiay)ss)", (BUS_NAME, [], "Linogi", "Action Ring ve cihaz ayarları")),
                "ItemIsMenu": GLib.Variant("b", False),
                "Menu": GLib.Variant("o", MENU_PATH),
            }),
            (MENU_PATH, MENU_XML, self.menu_method, {
                "Version": GLib.Variant("u", 3),
                "TextDirection": GLib.Variant("s", "ltr"),
                "Status": GLib.Variant("s", "normal"),
                "IconThemePath": GLib.Variant("as", []),
            }),
        ):
            info = Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0]
            self.registrations.append(self.connection.register_object(
                path, info, handle, lambda _conn, _sender, _path, _interface, name, values=props: values.get(name), None
            ))
        self.watch = Gio.bus_watch_name_on_connection(self.connection, WATCHER, Gio.BusNameWatcherFlags.NONE,
                                                       self.watcher_started, self.watcher_stopped)

    def watcher_started(self, connection, _name, owner):
        def registered(source, result):
            try:
                source.call_finish(result)
            except GLib.Error:
                return
            self.available = self.watch != 0

        connection.call(owner, "/StatusNotifierWatcher", WATCHER, "RegisterStatusNotifierItem",
                        GLib.Variant("(s)", (ITEM_PATH,)), None, Gio.DBusCallFlags.NONE, 2000, None, registered)

    def watcher_stopped(self, _connection, _name):
        self.available = False

    def item_method(self, _connection, _sender, _path, _interface, method, _parameters, invocation):
        invocation.return_value(None)
        if method == "Activate":
            self.show_settings()
        elif method == "SecondaryActivate":
            self.show_ring()

    def menu_properties(self, item, names=()):
        if item == 0:
            properties = {"children-display": GLib.Variant("s", "submenu")}
        else:
            label, icon, _callback = self.entries[item]
            properties = {"label": GLib.Variant("s", label), "icon-name": GLib.Variant("s", icon)}
        return {name: value for name, value in properties.items() if not names or name in names}

    def menu_method(self, _connection, _sender, _path, _interface, method, params, invocation):
        arguments = params.unpack()
        if method == "GetLayout":
            item, depth, names = arguments
            if item != 0 and item not in self.entries:
                invocation.return_dbus_error("com.canonical.dbusmenu.Error", "Unknown menu item")
                return
            children = [GLib.Variant("(ia{sv}av)", (child, self.menu_properties(child, names), []))
                        for child in self.entries] if item == 0 and depth != 0 else []
            layout = (item, self.menu_properties(item, names), children)
            invocation.return_value(GLib.Variant("(u(ia{sv}av))", (1, layout)))
        elif method == "GetGroupProperties":
            items, names = arguments
            properties = [(item, self.menu_properties(item, names))
                          for item in items or [0, *self.entries] if item == 0 or item in self.entries]
            invocation.return_value(GLib.Variant("(a(ia{sv}))", (properties,)))
        elif method == "GetProperty":
            item, name = arguments
            properties = self.menu_properties(item) if item == 0 or item in self.entries else {}
            if name in properties:
                invocation.return_value(GLib.Variant("(v)", (properties[name],)))
            else:
                invocation.return_dbus_error("com.canonical.dbusmenu.Error", "Unknown menu property")
        elif method == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (False,)))
        elif method == "AboutToShowGroup":
            invocation.return_value(GLib.Variant("(aiai)", ([], [])))
        else:
            events = [arguments] if method == "Event" else arguments[0]
            reply = None if method == "Event" else GLib.Variant("(ai)", ([],))
            invocation.return_value(reply)
            for item, event, _value, _timestamp in events:
                if event == "clicked" and item in self.entries:
                    self.entries[item][2]()

    def close(self):
        if self.watch:
            Gio.bus_unwatch_name(self.watch)
            self.watch = 0
        for registration in self.registrations:
            self.connection.unregister_object(registration)
        self.registrations.clear()
        self.available = False
