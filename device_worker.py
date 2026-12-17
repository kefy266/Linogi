"""Private stdio worker: Solaar's GTK 3 dependency stays outside the GTK 4 app."""

import json
import fcntl
import os
import sys
from pathlib import Path
from dataclasses import asdict
from threading import Lock

from gi.repository import GLib

import backend
import shortcuts


def main():
    wire = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    lock = Lock()

    def send(**reply):
        with lock:
            wire.write(json.dumps(reply, ensure_ascii=False) + "\n")
            wire.flush()

    def show_ring():
        send(event="ring", value=None)

    runtime_lock = Path(GLib.get_user_runtime_dir(), "linogi-input.lock").open("a")
    try:
        fcntl.flock(runtime_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        send(event="worker-error", value="Linogi’nin diğer sürümü açık. Önce o sürümde Tamamen çık’ı seç.")
        runtime_lock.close()
        wire.close()
        return

    service = shortcuts.ShortcutService(lambda message: send(event="status", value=message), show_ring)
    try:
        for line in sys.stdin:
            request = json.loads(line)
            job = request["job"]
            request_id = request.get("id")
            try:
                if job == "scan":
                    result = [asdict(device) for device in backend.scan(
                        lambda devices: send(event="devices", value=[asdict(device) for device in devices])
                    )]
                elif job == "details":
                    result = asdict(backend.details(backend.Device(**request["device"])))
                elif job == "write":
                    result = backend.write(backend.Device(**request["device"]),
                                           backend.Control(**request["control"]), request["value"])
                elif job == "shortcuts":
                    service.replace(request["bindings"])
                    continue
                elif job == "action":
                    shortcuts.run_once(request["text"], show_ring)
                    continue
                else:
                    raise ValueError(f"Bilinmeyen işlem: {job}")
                send(id=request_id, result=result)
            except Exception as error:
                if request_id is None:
                    send(event="error", value=str(error) or type(error).__name__)
                else:
                    send(id=request_id, error=str(error) or type(error).__name__)
    finally:
        service.close()
        runtime_lock.close()
        wire.close()


if __name__ == "__main__":
    main()
