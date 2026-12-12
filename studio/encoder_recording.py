"""RX-only logs compatible with the existing serial monitor and history viewer."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
import json
from math import degrees
from pathlib import Path
from queue import Empty, Full, Queue
from time import monotonic


class RxLog:
    """One input and one file. A bounded queue keeps file I/O off the serial reader."""
    def __init__(self, path, feed, model_sha256, baud):
        self.path = Path(path)
        self.feed = feed
        self.pending = Queue(maxsize=512)
        self.overflow = False
        self.at_boundary = True
        self.last = None
        self.received = 0
        self.origin = monotonic()
        self.utc = datetime.now(timezone.utc)
        self.out = self.path.open("x",encoding="utf8")
        try:
            self._write("open",self.origin,source=feed.source,port=feed.port,baud=baud,
                        model_sha256=model_sha256,receive_only=True)
            feed.attach(self)
        except BaseException:
            self.out.close()
            raise

    def enqueue(self,chunk,arrived):
        # Called inside the feed lock. Never block, open a port or write to disk here.
        if self.overflow:
            return
        if not self.at_boundary:
            if b"\n" not in chunk:
                return
            self.at_boundary = True
            chunk = chunk.partition(b"\n")[2]
            if not chunk:
                return
        try:
            self.pending.put_nowait((arrived,bytes(chunk)))
        except Full:
            self.overflow = True

    def _write(self,event,when,**data):
        elapsed = when-self.origin
        utc = (self.utc+timedelta(seconds=elapsed)).isoformat(timespec="milliseconds")
        row = dict(event=event,timestamp=utc,elapsed_s=elapsed,**data)
        self.out.write(json.dumps(row,ensure_ascii=False,allow_nan=False)+"\n")

    def drain(self):
        # Drain a finite snapshot even if data arrive faster than the GUI can persist it.
        for _ in range(self.pending.qsize()):
            try:
                when,chunk = self.pending.get_nowait()
            except Empty:
                break
            self._write("rx",when,base64=b64encode(chunk).decode("ascii"))
            self.received += len(chunk)
        self.out.flush()

    def observe(self,reading,sample):
        # A GUI observation is not a sensor sample. Never invent missing RX packets.
        key = (reading.segment,reading.board_ms,reading.status,sample["angles"],sample["reasons"])
        if self.received and key != self.last:
            self._write("encoder_observation",monotonic(),status=reading.status,segment=reading.segment,
                        board_ms=reading.board_ms,age_s=reading.age_s,sim_s=sample["sim_s"],
                        sim_deg={n:degrees(v) for n,v in sample["simulated"].items()},
                        observed_deg={n:degrees(v) for n,v in sample["angles"].items()},
                        delta_deg=sample["delta_deg"],reasons=sample["reasons"])
            self.last = key

    def close(self):
        self.feed.detach(self)
        try:
            self.drain()
            if self.overflow or not self.feed.connected:
                self._write("error",monotonic(),message="录制缓冲已满" if self.overflow else self.feed.reason)
            self._write("closed",monotonic())
        finally:
            self.out.close()
        if self.overflow:
            raise ValueError("录制缓冲已满，只保留溢出前的 RX")
