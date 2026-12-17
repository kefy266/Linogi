# SPDX-License-Identifier: GPL-2.0-or-later
"""Linogi's Linux HID++ packet transport.

HID++ report formats and receiver behavior are documented by Solaar.
The wire codec, I/O, deadlines and response matching below are Linogi's own.
"""

import itertools
import os
import secrets
import select
import struct
import time
from pathlib import Path
from threading import Lock


REPORT_SIZES = {0x10: 7, 0x11: 20, 0x20: 15, 0x21: 32}
SOFTWARE_IDS = itertools.cycle(range(8, 16))
RECEIVER_SLOT = 0xFF
NATIVE_RECEIVERS = {"c548", "c52b"}


def frame(slot, payload, long=False):
    report = 0x11 if long or len(payload) > 5 or payload[0] == 0x82 else 0x10
    size = REPORT_SIZES[report]
    if len(payload) > size - 2:
        raise ValueError("HID++ payload is too long.")
    return (bytes((report, slot)) + payload).ljust(size, b"\0")


def parse_report(packet):
    if len(packet) < 2 or REPORT_SIZES.get(packet[0]) != len(packet):
        return None
    return packet[0], packet[1], packet[2:]


def hid_properties(node):
    syspath = Path("/sys/class/hidraw") / Path(node).name / "device/uevent"
    try:
        rows = syspath.read_text().splitlines()
    except OSError:
        return {}
    return dict(row.split("=", 1) for row in rows if "=" in row)


def is_bolt_receiver(node, bus, model):
    if bus != "0003" or model != "C548":
        return False
    interface = (node / "device").resolve().parent / "bInterfaceNumber"
    try:
        return interface.read_text().strip() == "02"
    except OSError:
        return False


class Hidraw:
    def __init__(self, path):
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
        self.lock = Lock()

    def __int__(self):
        return self.fd

    def close(self):
        if self.fd >= 0:
            fd, self.fd = self.fd, -1
            os.close(fd)

    def read(self, timeout):
        deadline = time.monotonic() + timeout
        while True:
            readable, _, _ = select.select([self.fd], [], [], max(0, deadline - time.monotonic()))
            if not readable:
                return None
            try:
                packet = os.read(self.fd, max(REPORT_SIZES.values()))
            except BlockingIOError:
                packet = None
            if packet == b"":
                raise OSError("HID receiver disconnected.")
            if packet:
                report = parse_report(packet)
                if report is not None:
                    return report
            if time.monotonic() >= deadline:
                return None

    def drain(self, on_unmatched=None):
        for _ in range(32):
            packet = self.read(0)
            if packet is None:
                break
            if on_unmatched is not None:
                on_unmatched(packet)

    def send(self, slot, payload, long=False):
        report = frame(slot, payload, long)
        _, writable, _ = select.select([], [self.fd], [], 0.5)
        if not writable or os.write(self.fd, report) != len(report):
            raise OSError("HID++ report could not be sent.")

    def exchange(self, slot, payload, *, timeout, long=False, reply=True, match_parameter=False, marker=None,
                 on_unmatched=None):
        with self.lock:
            self.drain(on_unmatched)
            self.send(slot, payload, long)
            if not reply:
                return None
            deadline = time.monotonic() + timeout
            while (remaining := deadline - time.monotonic()) > 0:
                response = self.read(remaining)
                if response is None:
                    return None
                _report_id, sender, data = response
                if sender in (slot, slot ^ 0xFF):
                    if data[0] in (0x8F, 0xFF) and data[1:3] == payload[:2]:
                        return data[0], data[3]
                    if (data[:2] == payload[:2]
                            and (not match_parameter or data[2:3] == payload[2:3])
                            and (marker is None or data[4] == marker)):
                        return 0, data[2:]
                if on_unmatched is not None:
                    on_unmatched(response)
        return None


class NativeTransport:
    """Compatibility interface for Solaar's model and feature definitions."""

    def __init__(self, device_library):
        self.device_library = device_library

    def __getattr__(self, name):
        return getattr(self.device_library, name)

    @staticmethod
    def open_path(path):
        return Hidraw(path)

    @staticmethod
    def close(handle):
        if handle is not None:
            handle.close()

    @staticmethod
    def find_paired_node(receiver, slot, _timeout):
        parent = hid_properties(receiver).get("HID_PHYS")
        if not parent:
            return None
        expected = f"{parent}:{slot}"
        for node in Path("/sys/class/hidraw").glob("hidraw*"):
            if hid_properties(node).get("HID_PHYS") == expected:
                return f"/dev/{node.name}"
        return None

    @staticmethod
    def read(handle, timeout=2):
        from logitech_receiver.exceptions import NoReceiver

        try:
            return handle.read(timeout)
        except (OSError, ValueError) as error:
            raise NoReceiver(reason=error) from error

    @staticmethod
    def ping(handle, number, long_message=False):
        from logitech_receiver.exceptions import NoReceiver, NoSuchDevice

        mark = secrets.randbelow(256)
        payload = bytes((0, 0x10 | next(SOFTWARE_IDS), 0, 0, mark))
        try:
            response = handle.exchange(number, payload, timeout=2, long=long_message, marker=mark)
        except (OSError, ValueError) as error:
            raise NoReceiver(reason=error) from error
        if response is None:
            return None
        flag, body = response
        if flag == 0:
            return body[0] + body[1] / 10
        if flag == 0x8F and body == 1:  # HID++ 1.0 doesn't implement the ping sub-ID
            return 1.0
        if flag == 0x8F and body == 8:  # unknown device slot
            raise NoSuchDevice(number=number)
        return None

    @staticmethod
    def request(handle, number, command, *parameters, no_reply=False,
                return_error=False, long_message=False, protocol=1.0):
        from logitech_receiver.exceptions import FeatureCallError, NoReceiver
        from logitech_receiver.hidpp10_constants import ErrorCode

        if command < 0x8000 and (number != RECEIVER_SLOT or protocol >= 2.0):
            command = (command & 0xFFF0) | next(SOFTWARE_IDS)
        payload = struct.pack(">H", command) + b"".join(
            bytes((value,)) if isinstance(value, int) else value for value in parameters
        )
        timeout = (1.8 if command >> 8 == 0x83 else 0.9) if number == RECEIVER_SLOT else 2.0
        try:
            response = handle.exchange(number, payload, timeout=timeout, long=long_message, reply=not no_reply,
                                       match_parameter=number == RECEIVER_SLOT and command in (0x83B5, 0x81F1))
        except (OSError, ValueError) as error:
            raise NoReceiver(reason=error) from error
        if response is None:
            return None
        flag, body = response
        if flag == 0xFF:
            raise FeatureCallError(number=number, request=command, error=body, params=parameters)
        if flag == 0x8F:
            return ErrorCode(body) if return_error else None
        return body
