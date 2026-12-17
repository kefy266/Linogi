# SPDX-License-Identifier: GPL-2.0-or-later
"""Native Linux support for POP Mouse and POP Icon Keys over Bolt or Bluetooth."""

from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from struct import pack, unpack_from

from hidpp_transport import Hidraw, SOFTWARE_IDS, hid_properties


MODELS = {"B030": ("Logi POP Mouse", "mouse"), "B38F": ("POP Icon Keys", "keyboard")}
CONTROL_NAMES = {
    80: "Sol düğme", 81: "Sağ düğme", 82: "Orta düğme", 110: "Masaüstünü göster",
    199: "Parlaklığı azalt", 200: "Parlaklığı artır", 212: "Ara", 231: "Sesi kapat veya aç",
    232: "Sesi azalt", 233: "Sesi artır", 259: "Dikte", 264: "Emoji",
    266: "Ekran görüntüsü", 321: "Oynat / duraklat",
    419: "Daire", 420: "Üçgen", 421: "Elmas", 422: "Yıldız",
}
DEFAULT_TASKS = {216: "Dikte", 221: "Emoji menüsü", 223: "Snipping Tool"}
FEATURE_BATTERY = 0x1004
FEATURE_KEYS = 0x1B04
FEATURE_DPI = 0x2201
FEATURE_HOST = 0x1814
FEATURE_HOST_INFO = 0x1815
FEATURE_FN = 0x40A3


def receiver_register(link, command, value=None):
    data = pack(">H", command) + (bytes((value,)) if value is not None else b"")
    reply = link.exchange(0xFF, data, timeout=0.95, match_parameter=value is not None)
    return reply[1] if reply and reply[0] == 0 else None


class NativeReader:
    @staticmethod
    def read(handle, timeout):
        return handle.read(timeout)


@dataclass
class Key:
    device: object
    code: int
    task: int
    flags: int
    group: int
    mask: int

    @property
    def name(self):
        return CONTROL_NAMES.get(self.code, f"Tuş 0x{self.code:04X}")

    @property
    def default_task(self):
        return DEFAULT_TASKS.get(self.task, self.name)

    def mapping(self):
        response = self.device.call(FEATURE_KEYS, 2, pack(">H", self.code))
        if not response or len(response) < 5:
            return None
        code, flags, mapped = unpack_from(">HBH", response)
        return (flags, mapped or self.code) if code == self.code else None

    def set_diverted(self, value):
        self.configure(3 if value else 2, 0)

    def configure(self, flags, target):
        response = self.device.call(FEATURE_KEYS, 3, pack(">HBH", self.code, flags, target))
        if response is None:
            raise OSError("Cihaz tuş ayarını onaylamadı.")


@dataclass
class Endpoint:
    path: str
    handle: Hidraw
    low_level = NativeReader()


class Peripheral:
    native = True
    low_level = NativeReader()

    def __init__(self, endpoint, number, model, serial, receiver, ping):
        self.handle = endpoint.handle
        self.receiver = endpoint if receiver else None
        self.number = number
        self.name, self.kind = MODELS[model]
        self.wpid = model
        self.tid_map = {}
        self.id = serial
        self.features = {}
        if ping:
            information = self.call(0x0003, 0)
            self.online = bool(information)
            if information and len(information) >= 13:
                self.id = information[1:5].hex().upper()
                pids = [information[i:i + 2].hex().upper() for i in (7, 9, 11)]
                self.tid_map = {i: pid for i, pid in enumerate(pids) if pid != "0000"}
        else:
            self.online = False

    def request(self, index, function, parameters=b""):
        request = bytes((index, (function << 4) | next(SOFTWARE_IDS))) + parameters
        reply = self.handle.exchange(self.number, request, timeout=1.65, long=True)
        return reply[1] if reply and reply[0] == 0 else None

    def feature(self, identifier):
        if identifier not in self.features:
            response = self.request(0, 0, pack(">H", identifier))
            self.features[identifier] = response[0] if response else 0
        return self.features[identifier]

    def call(self, feature, function, parameters=b""):
        index = self.feature(feature)
        return self.request(index, function, parameters) if index else None

    @cached_property
    def keys(self):
        count = self.call(FEATURE_KEYS, 0)
        keys = {}
        for index in range(min(count[0], 64)) if count else ():
            data = self.call(FEATURE_KEYS, 1, bytes((index,)))
            if data and len(data) >= 8:
                code, task, flags, _position, group, mask = unpack_from(">HHBBBB", data)
                keys[code] = Key(self, code, task, flags, group, mask)
        return keys

    def shortcut_keys(self):
        return {code: key.name for code, key in self.keys.items()
                if key.flags & 0x20 and not key.flags & 0x80 and code not in (80, 81)}

    def battery_label(self):
        response = self.call(FEATURE_BATTERY, 1)
        return f"%{response[0]}" if response and response[0] <= 100 else "Pil bilgisi yok"

    def hosts(self):
        response = self.call(FEATURE_HOST, 0)
        if not response or len(response) < 2:
            return ()
        count, current = response[:2]
        slots = []
        for index in range(min(count, 8)):
            info = self.call(FEATURE_HOST_INFO, 1, bytes((index,)))
            slots.append((index + 1, index == current, bool(info[1]) if info and len(info) > 1 else None))
        return tuple(slots)

    def current_host(self):
        hosts = self.call(FEATURE_HOST_INFO, 0)
        return hosts[3:4] if hosts and len(hosts) >= 4 else b"\xff"

    def dpi_levels(self):
        levels = []
        for page in range(16):
            response = self.call(FEATURE_DPI, 1, bytes((0, page)))
            if not response:
                break
            for offset in range(1, len(response) - 1, 2):
                reading, = unpack_from(">H", response, offset)
                if not reading:
                    return levels
                if reading & 0xE000 == 0xE000:
                    if not levels or offset + 3 >= len(response) or not reading & 0x1FFF:
                        return levels
                    top, = unpack_from(">H", response, offset + 2)
                    step = reading & 0x1FFF
                    levels.extend(range(levels[-1] + step, top + 1, step))
                    return levels
                levels.append(reading)
        return levels

    def controls(self, control):
        if self.feature(FEATURE_FN):
            response = self.call(FEATURE_FN, 0, self.current_host())
            if response and len(response) > 1:
                yield control("native:fn", "Klavye", "F1–F12 tuşlarını varsayılan yap", "", bool(response[1]))
        if self.feature(FEATURE_DPI):
            response = self.call(FEATURE_DPI, 2, b"\0")
            if response and len(response) >= 5:
                dpi, fallback = unpack_from(">HH", response, 1)
                choices = tuple((value, f"{value} DPI") for value in self.dpi_levels())
                if choices:
                    yield control("native:dpi", "İşaretçi ve kaydırma", "İşaretçi hassasiyeti", "", dpi or fallback,
                                  options=choices)
        for key in self.keys.values():
            if key.code in (80, 81) or not key.flags & 0x10 or not key.mask:
                continue
            options = tuple((pick.code, pick.default_task) for pick in self.keys.values()
                            if pick.code == key.code or pick.group and key.mask & (1 << (pick.group - 1)))
            state = key.mapping()
            if state and len(options) > 1:
                yield control("native:button", "Tuşlar ve düğmeler", key.name, "", state[1],
                              key=key.code, options=options)

    def write(self, control, value):
        if control.name == "native:button":
            self.keys[control.key].configure(0, value)
            return value
        if control.name == "native:fn":
            response = self.call(FEATURE_FN, 1, self.current_host() + bytes((int(value),)))
        else:
            response = self.call(FEATURE_DPI, 3, pack(">BH", 0, value))
        if response is None:
            raise OSError("Cihaz değişikliği onaylamadı.")
        return value


def discover(path, selected_slot, opened):
    """Yield paired POP devices and the HID nodes that don't need a fallback."""
    devices = []
    complete = set()
    blocked = []
    for node in sorted(Path("/sys/class/hidraw").glob("hidraw*")):
        devpath = f"/dev/{node.name}"
        if path is not None and devpath != path:
            continue
        parts = hid_properties(node).get("HID_ID", "").split(":")
        if len(parts) != 3 or parts[1][-4:].casefold() != "046d":
            continue
        bus, _vendor, product = parts
        model = product[-4:].upper()
        receiver = bus == "0003" and model == "C548"
        if receiver:
            interface = (node / "device").resolve().parent / "bInterfaceNumber"
            try:
                if interface.read_text().strip() != "02":
                    continue
            except OSError:
                continue
        elif bus != "0005" or model not in MODELS:
            continue
        try:
            handle = Hidraw(devpath)
        except PermissionError:
            blocked.append(devpath)
            continue
        opened.callback(handle.close)
        endpoint = Endpoint(devpath, handle)
        if not receiver:
            complete.add(devpath)
            devices.append((endpoint, Peripheral(endpoint, 0xFF, model, "", False, True), "Bluetooth"))
            continue
        connected = receiver_register(handle, 0x8102)
        if not connected or len(connected) < 2:
            continue
        remaining = connected[1]
        fallback = False
        for slot in range(1, 8):
            if not remaining:
                break
            info = receiver_register(handle, 0x83B5, 0x50 + slot)
            if not info or len(info) < 8:
                continue
            remaining -= 1
            paired_model = info[2:4][::-1].hex().upper()
            if paired_model not in MODELS:
                fallback = True
                continue
            dev = Peripheral(endpoint, slot, paired_model, info[4:8].hex().upper(), True,
                             selected_slot is None or selected_slot == slot)
            devices.append((endpoint, dev, "Bolt Alıcı"))
        if not fallback and not remaining:
            complete.add(devpath)
    return devices, complete, blocked
