"""Event bus: ring buffer (500), SSE subscribers, idle counter (docs/V2_API.md section 7.1)."""
from __future__ import annotations
import collections
import json
import queue
import threading
import time
from datetime import datetime, timezone

from . import API_VERSION

PING_S = 15.0
RING = 500


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class EventBus:
    def __init__(self, instance_id: str):
        self.instance_id = instance_id
        self._lock = threading.Lock()
        self._ring: collections.deque = collections.deque(maxlen=RING)    # (id, event, data)
        self._subs: set[queue.Queue] = set()
        self._next = 1
        self.last_client_gone = time.monotonic()

    # ---- publish
    def publish(self, event: str, data: dict) -> int:
        with self._lock:
            eid = self._next
            self._next += 1
            item = (eid, event, data)
            self._ring.append(item)
            subs = list(self._subs)
        for q in subs:
            q.put(item)
        return eid

    # ---- clients
    @property
    def clients(self) -> int:
        with self._lock:
            return len(self._subs)

    def idle_seconds(self) -> float:
        return 0.0 if self.clients else time.monotonic() - self.last_client_gone

    def subscribe(self, last_id: int | None):
        """-> (queue, replay items, resync flag). Subscribing first, then snapshotting the ring: no gap."""
        q: queue.Queue = queue.Queue()
        with self._lock:
            self._subs.add(q)
            ring = list(self._ring)
            resync = False
            if last_id is not None:
                if ring and last_id < ring[0][0] - 1:
                    resync = True
                replay = [i for i in ring if i[0] > last_id]
            else:
                replay = []
        return q, replay, resync

    def unsubscribe(self, q: queue.Queue):
        with self._lock:
            self._subs.discard(q)
            if not self._subs:
                self.last_client_gone = time.monotonic()

    # ---- SSE writer
    @staticmethod
    def frame(event: str, data: dict, eid: int | None = None) -> bytes:
        head = f"id: {eid}\n" if eid is not None else ""
        return (f"{head}event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n").encode("utf-8")

    def hello(self) -> bytes:
        return self.frame("hello", {"api": API_VERSION, "instance_id": self.instance_id, "server_time": now_iso()})

    def stream(self, wfile, last_id: int | None, stopping: threading.Event):
        """Blocks until the client disconnects or the server stops."""
        q, replay, resync = self.subscribe(last_id)
        try:
            wfile.write(self.hello())
            if resync:
                wfile.write(self.frame("resync", {}))
            sent = last_id or 0
            for eid, ev, data in replay:
                wfile.write(self.frame(ev, data, eid))
                sent = eid
            wfile.flush()
            idle = 0.0
            while not stopping.is_set():
                try:
                    eid, ev, data = q.get(timeout=1.0)
                except queue.Empty:
                    idle += 1.0
                    if idle >= PING_S:
                        wfile.write(b": ping\n\n")
                        wfile.flush()
                        idle = 0.0
                    continue
                idle = 0.0
                if eid <= sent:
                    continue
                sent = eid
                wfile.write(self.frame(ev, data, eid))
                wfile.flush()
        except (BrokenPipeError, ConnectionError, OSError):
            pass
        finally:
            self.unsubscribe(q)
