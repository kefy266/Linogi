# SPDX-License-Identifier: GPL-2.0-or-later
"""Logi Bolt discovery and authenticated pairing over HID++."""

import logging
from collections import deque
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic

from hidpp_transport import Hidraw, RECEIVER_SLOT, hid_properties, is_bolt_receiver


LOG = logging.getLogger(__name__)
DISCOVERY_TIMEOUT = 30
PAIRING_TIMEOUT = 60
DISCOVERY = b"\x80\xc0"
PAIRING = b"\x82\xc1"
READ_FLAGS = b"\x81\x00"
WRITE_FLAGS = b"\x80\x00"
WIRELESS_NOTIFICATIONS = 0x01  # Second byte of the three-byte notification register.
DISCOVERED, DISCOVERY_STATUS, PAIRING_STATUS, PASSKEY = 0x4F, 0x53, 0x54, 0x4D


def receivers():
    paths = []
    for node in sorted(Path("/sys/class/hidraw").glob("hidraw*")):
        parts = hid_properties(node).get("HID_ID", "").upper().split(":")
        if len(parts) != 3:
            continue
        bus, vendor, product = parts
        if vendor[-4:] == "046D" and is_bolt_receiver(node, bus, product[-4:]):
            paths.append(f"/dev/{node.name}")
    return paths


class Session:
    def __init__(self, path, notify):
        self.path = path
        self.notify = notify
        self.cancelled = Event()
        self.finished = Event()
        self.selection = SimpleQueue()
        self.thread = Thread(target=self.run, name="linogi-bolt-pairing")
        self.packets = deque(maxlen=128)

    def request(self, command, parameters=b"", *, collect=False):
        reply = self.link.exchange(RECEIVER_SLOT, command + parameters, timeout=0.9,
                                   on_unmatched=self.packets.append if collect else None)
        if reply is None:
            raise OSError("Bolt alıcısı zamanında yanıt vermedi.")
        flag, data = reply
        if flag:
            message = {
                0x05: "Bolt alıcısı dolu; yeni cihaz için boş bir yuva gerekli.",
                0x06: "Bu cihaz zaten alıcıya eşleştirilmiş.",
                0x07: "Bolt alıcısı meşgul. Biraz sonra yeniden dene.",
            }.get(data, f"Bolt alıcısı isteği reddetti (0x{data:02X}).")
            raise OSError(message)
        return data

    def cleanup(self, command, parameters):
        try:
            self.request(command, parameters)
        except (OSError, ValueError):
            LOG.debug("Bolt alıcısında oturum ayarı temizlenemedi: %s", command.hex(), exc_info=True)

    def notifications(self, timeout):
        deadline = monotonic() + timeout
        while not self.cancelled.is_set() and (remaining := deadline - monotonic()) > 0:
            packet = self.packets.popleft() if self.packets else self.link.read(min(0.15, remaining))
            if packet:
                report, slot, data = packet
                if report in (0x10, 0x11) and slot == RECEIVER_SLOT:
                    yield data[0], data[1], data[2:]
                    continue
            yield None, None, b""

    def discover(self):
        self.notify("searching")
        parts, candidates, seen = {}, {}, set()
        for feature, address, data in self.notifications(DISCOVERY_TIMEOUT + 1):
            if feature == DISCOVERY_STATUS and (address or data[0]):
                if data[0] not in (0, 1):
                    raise OSError(f"Bolt araması başarısız oldu (0x{data[0]:02X}).")
                break
            if feature == DISCOVERED and len(data) >= 3:
                counter = (data[0] << 8) | address
                fields = parts.setdefault(counter, {})
                if data[1] == 0 and len(data) >= 15:
                    fields.update(kind=data[3], address=data[6:12], authentication=data[14])
                elif data[1] == 1 and 0 < data[2] <= len(data) - 3:
                    fields["name"] = data[3:3 + data[2]].decode("utf-8", errors="replace").strip()
                if fields.get("name") and fields.get("address") and fields["address"] not in seen:
                    seen.add(fields["address"])
                    candidates[counter] = fields.copy()
                    self.notify("found", candidate=counter, name=fields["name"])
            try:
                selected = self.selection.get_nowait()
            except Empty:
                continue
            if selected in candidates:
                return candidates[selected]
        if not self.cancelled.is_set():
            raise OSError("Arama süresi doldu. Cihazı yeniden eşleştirme moduna alıp tekrar dene.")

    def authenticate(self, device):
        name, auth = device["name"], device["authentication"]
        for feature, address, data in self.notifications(PAIRING_TIMEOUT):
            if feature == PASSKEY and len(data) >= 6 and data[:6].isdigit():
                code = data[:6].decode("ascii")
                if auth & 1:
                    self.notify("code", name=name, code=code)
                elif int(code) < 1024:
                    self.notify("buttons", name=name, buttons=[bit == "1" for bit in f"{int(code):010b}"])
            elif feature == PAIRING_STATUS:
                if data[0]:
                    reason = "Cihaz zamanında yanıt vermedi." if data[0] == 1 else "Cihaz doğrulanamadı."
                    raise OSError(reason)
                if address == 2 and len(data) >= 8 and data[7]:
                    return True
                if address:
                    raise OSError("Bolt alıcısı eşleştirmeyi tamamlamadan kapattı.")
        if not self.cancelled.is_set():
            raise OSError("Eşleştirme süresi doldu.")
        return False

    def pair(self):
        paths = receivers()
        path = self.path or (paths[0] if len(paths) == 1 else None)
        if path not in paths:
            if len(paths) > 1:
                raise OSError("Birden fazla Bolt alıcısı var. Cihaz ekleme ekranını yeniden açıp alıcı seç.")
            raise OSError("Logi Bolt alıcısı bulunamadı. Alıcıyı takıp tekrar dene.")
        try:
            self.link = Hidraw(path)
        except PermissionError as error:
            raise OSError("Bolt alıcısına erişim izni yok. Linogi udev kurallarını kurup alıcıyı yeniden tak.") from error
        flags = None
        scanning = pairing = paired = False
        try:
            current = self.request(READ_FLAGS)[:3]
            if not current[1] & WIRELESS_NOTIFICATIONS:
                flags = current
                self.request(WRITE_FLAGS, bytes((current[0], current[1] | WIRELESS_NOTIFICATIONS, current[2])))
            if self.cancelled.is_set():
                return
            self.request(DISCOVERY, bytes((DISCOVERY_TIMEOUT, 1)), collect=True)
            scanning = True
            device = self.discover()
            if device is not None and not self.cancelled.is_set():
                self.notify("pairing", name=device["name"])
                entropy = 20 if device["kind"] == 1 else 10
                params = b"\x01\x00" + device["address"] + bytes((device["authentication"], entropy))
                self.request(PAIRING, params, collect=True)
                pairing = True
                paired = self.authenticate(device)
                if paired:
                    return device["name"]
        finally:
            if pairing and not paired:
                self.cleanup(PAIRING, b"\x02" + bytes(9))
            if scanning:
                self.cleanup(DISCOVERY, bytes((DISCOVERY_TIMEOUT, 2)))
            if flags is not None:
                self.cleanup(WRITE_FLAGS, flags)
            self.link.close()

    def run(self):
        try:
            name = self.pair()
        except (OSError, ValueError) as error:
            if not self.cancelled.is_set():
                outcome, data = "failed", {"message": str(error)}
            else:
                outcome, data = "cancelled", {}
        else:
            if name is not None:
                outcome, data = "paired", {"name": name}
            else:
                outcome, data = "cancelled", {}
        self.finished.set()
        self.notify(outcome, **data)
