"""Device-specific Action Ring triggers from Linux evdev key and button events."""

import json
import os
from dataclasses import asdict, dataclass

import pyudev
from evdev import InputDevice, ecodes
from gi.repository import GLib

import shortcuts


CONFIG = shortcuts.CONFIG.with_name("ring-triggers.json")
INPUT_TYPES = ("ID_INPUT_KEYBOARD", "ID_INPUT_MOUSE", "ID_INPUT_TOUCHPAD", "ID_INPUT_JOYSTICK")


@dataclass(frozen=True)
class Source:
    identity: str
    name: str
    path: str


@dataclass(frozen=True)
class Trigger:
    device: str
    name: str
    code: int


def devices():
    available = []
    for device in pyudev.Context().list_devices(subsystem="input"):
        if not device.sys_name.startswith("event") or not device.device_node:
            continue
        if not any(device.get(flag) == "1" for flag in INPUT_TYPES):
            continue
        parent = device.parent
        if parent is None or parent.sys_path.startswith("/sys/devices/virtual/input/"):
            continue
        name = parent.attributes.asstring("name") or device.sys_name
        phys = parent.attributes.asstring("phys") or ""
        uniq = parent.attributes.asstring("uniq") or ""
        links = sorted(link for link in device.device_links if "/by-id/" in link)
        if links:
            location = os.path.basename(links[0])
        elif uniq:
            location = f"{uniq}:{phys.rpartition('/')[2]}"
        else:
            location = device.get("ID_PATH") or phys
        if location:
            identity = f"{location}:{name}:{phys.rpartition('/')[2]}"
            available.append(Source(identity, name, device.device_node))
    return sorted(available, key=lambda item: (item.name.casefold(), item.path))


def button_name(code):
    friendly = {ecodes.BTN_LEFT: "Sol düğme", ecodes.BTN_RIGHT: "Sağ düğme", ecodes.BTN_MIDDLE: "Orta düğme",
                ecodes.BTN_SIDE: "Yan düğme", ecodes.BTN_EXTRA: "Ek düğme"}
    if code in friendly:
        return friendly[code]
    name = ecodes.bytype[ecodes.EV_KEY].get(code, f"Tuş {code}")
    if isinstance(name, (list, tuple)):
        name = name[0]
    return name.removeprefix("KEY_").removeprefix("BTN_").replace("_", " ")


def load():
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ()
    if not isinstance(data, list):
        raise ValueError("Action Ring tuş dosyası geçersiz.")
    try:
        entries = tuple(Trigger(**item) for item in data)
    except TypeError as error:
        raise ValueError("Action Ring tuş dosyası geçersiz.") from error
    if any(not isinstance(item.device, str) or not item.device or not isinstance(item.name, str)
           or type(item.code) is not int or not 0 < item.code <= ecodes.KEY_MAX for item in entries):
        raise ValueError("Action Ring tuş dosyası geçersiz.")
    return entries


class Watch:
    def __init__(self, path, event, disconnected):
        self.device = InputDevice(path)
        self.event = event
        self.disconnected = disconnected
        channel = GLib.IOChannel.unix_new(self.device.fd)
        self.source = GLib.io_add_watch(channel, GLib.PRIORITY_DEFAULT,
                                      GLib.IO_IN | GLib.IO_ERR | GLib.IO_HUP | GLib.IO_NVAL, self.read)

    def read(self, _channel, condition):
        if not condition & (GLib.IO_ERR | GLib.IO_HUP | GLib.IO_NVAL):
            try:
                for event in self.device.read():
                    if event.type == ecodes.EV_KEY:
                        self.event(event.code, event.value)
                    if self.device is None:
                        return GLib.SOURCE_REMOVE
                return GLib.SOURCE_CONTINUE
            except BlockingIOError:
                return GLib.SOURCE_CONTINUE
            except OSError:
                pass
        self.source = 0
        self.close()
        self.disconnected()
        return GLib.SOURCE_REMOVE

    def close(self):
        if self.source:
            GLib.source_remove(self.source)
            self.source = 0
        if self.device is not None:
            self.device.close()
            self.device = None


class RingInputs:
    def __init__(self, show_ring):
        self.show_ring = show_ring
        self.entries = ()
        self.error = None
        self.paused = False
        self.watches = {}
        self.monitor = None
        try:
            self.entries = load()
        except (OSError, ValueError) as error:
            self.error = str(error)

    def start(self):
        self.refresh()
        if self.monitor is None:
            monitor = pyudev.Monitor.from_netlink(pyudev.Context())
            monitor.filter_by(subsystem="input")
            monitor.start()
            channel = GLib.IOChannel.unix_new(monitor.fileno())
            source = GLib.io_add_watch(channel, GLib.PRIORITY_DEFAULT, GLib.IO_IN, self.changed)
            self.monitor = monitor, source

    def changed(self, _channel, _condition):
        monitor, _source = self.monitor
        while monitor.poll(timeout=0) is not None:
            pass
        self.refresh()
        return GLib.SOURCE_CONTINUE

    def save(self, entries):
        if self.error:
            raise ValueError(self.error)
        shortcuts.save_json(CONFIG, [asdict(item) for item in entries])
        self.entries = tuple(entries)
        self.refresh()

    def refresh(self):
        targets = {}
        for item in self.entries:
            targets.setdefault(item.device, set()).add(item.code)
        active = {item.path: (item.identity, targets[item.identity]) for item in devices()
                  if item.identity in targets} if targets else {}
        for path, (selection, watch) in list(self.watches.items()):
            if active.get(path) != selection:
                watch.close()
                del self.watches[path]
        for path, selection in active.items():
            if path in self.watches:
                continue
            try:
                self.watch(path, selection)
            except OSError:
                continue  # Some devices are unavailable or seat permissions have not been granted.

    def watch(self, path, selection):
        _identity, codes = selection
        pressed = set()

        def event(code, value):
            if code not in codes:
                return
            if value == 1 and not self.paused:
                pressed.add(code)
            elif value == 0 and code in pressed:
                pressed.remove(code)
                if not self.paused:
                    self.show_ring()

        self.watches[path] = (selection, Watch(path, event, lambda: self.watches.pop(path, None)))

    def close(self):
        for _selection, watch in self.watches.values():
            watch.close()
        self.watches.clear()
        if self.monitor is not None:
            GLib.source_remove(self.monitor[1])
            self.monitor = None
