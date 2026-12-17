"""GTK 4 side of the local Solaar worker connection."""

import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from queue import Empty, Queue
from threading import Lock, Thread

import backend


class DeviceClient:
    def __init__(self, events):
        self.events = events
        self.failure = None
        self.responses = Queue()
        self.lock = Lock()
        self.send_lock = Lock()
        self.process = subprocess.Popen(
            [sys.executable, "-u", str(Path(__file__).with_name("device_worker.py").resolve())],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.reader = Thread(target=self.read, name="logi-worker-responses", daemon=True)
        self.reader.start()
        self.request_id = 0

    def read(self):
        try:
            for line in self.process.stdout:
                reply = json.loads(line)
                if "event" in reply:
                    if reply["event"] == "worker-error":
                        self.failure = reply["value"]
                    else:
                        self.events(reply["event"], reply["value"])
                else:
                    self.responses.put(reply)
        finally:
            self.failure = self.failure or "Cihaz sürücüsü kapandı."
            self.responses.put({"error": self.failure})

    def send(self, job, **arguments):
        if self.failure:
            raise RuntimeError(self.failure)
        try:
            with self.send_lock:
                self.process.stdin.write(json.dumps({"job": job, **arguments}, ensure_ascii=False) + "\n")
                self.process.stdin.flush()
        except (OSError, ValueError) as error:
            raise RuntimeError(self.failure or "Cihaz sürücüsüne bağlanılamadı.") from error

    def call(self, job, **arguments):
        with self.lock:
            self.request_id += 1
            self.send(job, id=self.request_id, **arguments)
            while True:
                try:
                    reply = self.responses.get(timeout=35)
                except Empty as error:
                    raise RuntimeError("Cihaz sürücüsü zamanında yanıt vermedi.") from error
                if reply.get("id", self.request_id) != self.request_id:
                    continue
                if "error" in reply:
                    raise RuntimeError(reply["error"])
                return reply["result"]

    def scan(self):
        return [backend.Device(**item) for item in self.call("scan")]

    def details(self, device):
        data = self.call("details", device=asdict(device))
        data["controls"] = tuple(backend.Control(**item) for item in data["controls"])
        return backend.Details(**data)

    def write(self, device, control, value):
        return self.call("write", device=asdict(device), control=asdict(control), value=value)

    def replace(self, bindings):
        self.send("shortcuts", bindings=bindings)

    def close(self):
        with self.send_lock:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=7)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=2)
