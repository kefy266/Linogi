#!/usr/bin/env python3
"""Control the local Windows 11 VM used to inspect Logi Options+."""

import argparse
import json
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path


VM_DIR = Path.home() / ".local/share/qemu/windows11-options"
WINDOWS_ISO = Path.home() / "İndirilenler/Windows11_Client_x64_tr-tr_26300_9457.iso"
FIRMWARE = Path("/usr/share/edk2/x64/OVMF_CODE.secboot.4m.fd")
HMP_PROMPT = b"(qemu) "
TERMINAL_ESCAPE = re.compile(rb"\x1b\[[0-9;]*[A-Za-z]")


@contextmanager
def connect(path):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(5)
        connection.connect(str(path))
        yield connection


class Qmp:
    def __init__(self, connection):
        self.stream = connection.makefile("rwb", buffering=0)

    def receive(self):
        line = self.stream.readline()
        if not line:
            raise ConnectionError("QEMU bağlantıyı kapattı.")
        return json.loads(line)

    def request(self, command, **arguments):
        message = {"execute": command, "arguments": arguments}
        self.stream.write(json.dumps(message).encode() + b"\n")
        while True:
            reply = self.receive()
            if "error" in reply:
                raise RuntimeError(reply["error"]["desc"])
            if "return" in reply:
                return reply["return"]

    def screen(self, path):
        self.request("screendump", filename=str(path), format="png")

    def status(self):
        return self.request("query-status")["status"]

    def key(self, keys):
        combination = [{"type": "qcode", "data": key} for key in keys.split("-")]
        self.request("send-key", keys=combination)

    def click(self, x, y):
        tablet = next((mouse for mouse in self.request("query-mice") if mouse["absolute"]), None)
        if tablet is None:
            raise RuntimeError("QEMU'nun mutlak konumlu USB tableti etkin değil.")

        with tempfile.TemporaryDirectory(dir=VM_DIR) as scratch:
            image = Path(scratch) / "screen.png"
            self.screen(image)
            with image.open("rb") as snapshot:
                snapshot.seek(16)  # PNG IHDR width and height
                width, height = struct.unpack(">II", snapshot.read(8))

        if not (0 <= x < width and 0 <= y < height):
            raise ValueError(f"Koordinat {width}×{height} ekranın dışında.")

        if not tablet["current"]:
            result = self.request("human-monitor-command", **{"command-line": f"mouse_set {tablet['index']}"})
            if result.strip():
                raise RuntimeError(result.strip())

        position = [
            {"type": "abs", "data": {"axis": "x", "value": x * 32768 // width}},
            {"type": "abs", "data": {"axis": "y", "value": y * 32768 // height}},
        ]
        self.request("input-send-event", events=position)
        time.sleep(0.08)
        self.request("input-send-event", events=[{"type": "btn", "data": {"button": "left", "down": True}}])
        time.sleep(0.09)
        self.request("input-send-event", events=[{"type": "btn", "data": {"button": "left", "down": False}}])


class Hmp:
    """Keyboard and screenshots for the VM already running without QMP."""

    def __init__(self, connection):
        self.connection = connection
        self.receive()

    def receive(self):
        output = bytearray()
        while not output.endswith(HMP_PROMPT):
            chunk = self.connection.recv(65536)
            if not chunk:
                raise ConnectionError("QEMU bağlantıyı kapattı.")
            output.extend(chunk)
        return TERMINAL_ESCAPE.sub(b"", output).decode(errors="replace")

    def command(self, command):
        self.connection.sendall(command.encode() + b"\n")
        return self.receive().partition("\r\n")[2].removesuffix("(qemu) ").strip()

    def screen(self, path):
        quoted = str(path).replace("\\", "\\\\").replace('"', '\\"')
        output = self.command(f'screendump "{quoted}" -f png')
        if output:
            raise RuntimeError(output)

    def status(self):
        return self.command("info status").removeprefix("VM status: ")

    def key(self, keys):
        output = self.command(f"sendkey {keys}")
        if output:
            raise RuntimeError(output)

    def click(self, _x, _y):
        raise RuntimeError("Mevcut oturumda yalnızca klavye kullanılabilir. Fare için VM'i kapatıp bu araçla başlat.")


@contextmanager
def monitor():
    qmp_path = VM_DIR / "qmp.sock"
    if qmp_path.exists():
        with connect(qmp_path) as connection:
            qmp = Qmp(connection)
            with qmp.stream:
                if "QMP" not in qmp.receive():
                    raise RuntimeError("Geçersiz QMP bağlantısı.")
                qmp.request("qmp_capabilities")
                yield qmp
    else:
        with connect(VM_DIR / "monitor.sock") as connection:
            yield Hmp(connection)


def start():
    if (VM_DIR / "monitor.sock").exists() or (VM_DIR / "qmp.sock").exists():
        raise RuntimeError("VM zaten açık veya QEMU soketi hâlâ mevcut.")

    disk = VM_DIR / "windows11.qcow2"
    variables = VM_DIR / "OVMF_VARS.secboot.fd"
    for path in (disk, variables, WINDOWS_ISO, FIRMWARE):
        if not path.is_file():
            raise FileNotFoundError(f"VM dosyası bulunamadı: {path}")

    options_iso = VM_DIR / "options-plus.iso"
    with tempfile.TemporaryDirectory(prefix="run-", dir=VM_DIR) as runtime:
        tpm_socket = Path(runtime) / "tpm.sock"
        tpm = subprocess.Popen([
            "swtpm", "socket", "--tpm2", "--tpmstate", f"dir={VM_DIR / 'tpm'}",
            "--ctrl", f"type=unixio,path={tpm_socket},terminate",
        ])
        try:
            deadline = time.monotonic() + 3
            while not tpm_socket.is_socket():
                if tpm.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("Sanal TPM başlatılamadı.")
                time.sleep(0.05)

            command = [
                "qemu-system-x86_64", "-name", "Windows 11 — Options+",
                "-machine", "q35,accel=kvm,smm=on", "-cpu", "host", "-smp", "4", "-m", "4096",
                "-global", "driver=cfi.pflash01,property=secure,value=on",
                "-drive", f"if=pflash,format=raw,readonly=on,file={FIRMWARE}",
                "-drive", f"if=pflash,format=raw,file={variables}",
                "-chardev", f"socket,id=chrtpm,path={tpm_socket}",
                "-tpmdev", "emulator,id=tpm0,chardev=chrtpm", "-device", "tpm-crb,tpmdev=tpm0",
                "-drive", f"if=none,id=windows,format=qcow2,file={disk}",
                "-device", "ide-hd,drive=windows,bus=ide.0,bootindex=1",
                "-drive", f"if=none,id=installer,media=cdrom,readonly=on,format=raw,file={WINDOWS_ISO}",
                "-device", "ide-cd,drive=installer,bus=ide.1,bootindex=2",
                "-nic", "user,model=e1000e", "-device", "qemu-xhci", "-device", "usb-tablet",
                "-vga", "std", "-display", "gtk",
                "-qmp", f"unix:{VM_DIR / 'qmp.sock'},server=on,wait=off",
            ]
            if options_iso.is_file():
                command.extend([
                    "-drive", f"if=none,id=optionsiso,media=cdrom,readonly=on,format=raw,file={options_iso}",
                    "-device", "usb-storage,drive=optionsiso",
                ])
            subprocess.run(command, check=True, umask=0o077)
        finally:
            tpm.terminate()
            tpm.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("start", help="Start the existing VM with QMP mouse support")
    commands.add_parser("status", help="Read the VM run state")
    screen = commands.add_parser("screen", help="Save an image of the VM in PNG format")
    screen.add_argument("output", type=Path)
    key = commands.add_parser("key", help="Send QEMU key combinations in order")
    key.add_argument("keys", nargs="+", help="For example: tab tab ret or ctrl-esc")
    click = commands.add_parser("click", help="Left-click a pixel in the QMP display")
    click.add_argument("x", type=int)
    click.add_argument("y", type=int)
    args = parser.parse_args()

    if args.action == "key" and not all(re.fullmatch(r"[a-z0-9_]+(?:-[a-z0-9_]+)*", key) for key in args.keys):
        parser.error("Geçersiz QEMU tuş adı.")

    try:
        if args.action == "start":
            start()
            return
        with monitor() as vm:
            if args.action == "status":
                print(vm.status())
            elif args.action == "screen":
                with tempfile.TemporaryDirectory(dir=VM_DIR) as scratch:
                    screenshot = Path(scratch) / "screen.png"
                    vm.screen(screenshot)
                    with args.output.open("xb") as output:
                        output.write(screenshot.read_bytes())
                print(args.output)
            elif args.action == "key":
                for combination in args.keys:
                    vm.key(combination)
                    time.sleep(0.2)
            elif args.action == "click":
                vm.click(args.x, args.y)
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
