"""Private stdio worker: Solaar's GTK 3 dependency stays outside the GTK 4 app."""

import json
import os
import sys
from dataclasses import asdict
from threading import Lock

import backend
import bolt_pairing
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

    service = shortcuts.ShortcutService(lambda message: send(event="status", value=message), show_ring)
    actions = shortcuts.ActionRunner(show_ring)
    try:
        actions.prepare()
    except OSError:
        pass  # Read-only device management still works if uinput is unavailable.
    pairing = None
    pairing_id = None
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
                    actions.run(request["text"])
                    continue
                elif job == "bolt-start":
                    token = request["session"]

                    def report(state, *, session=token, **value):
                        send(event="bolt", value={"session": session, "state": state, **value})

                    if pairing is not None and not pairing.finished.is_set():
                        report("failed", message="Önceki Bolt oturumu kapanıyor. Biraz sonra tekrar dene.")
                    else:
                        pairing = bolt_pairing.Session(request["path"], report)
                        pairing_id = token
                        pairing.thread.start()
                    continue
                elif job in ("bolt-select", "bolt-cancel"):
                    if pairing is not None and request["session"] == pairing_id:
                        if job == "bolt-select":
                            pairing.selection.put(request["candidate"])
                        else:
                            pairing.cancelled.set()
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
        if pairing is not None:
            pairing.cancelled.set()
            pairing.thread.join()
        service.close()
        actions.close()
        wire.close()


if __name__ == "__main__":
    main()
