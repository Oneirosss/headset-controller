"""Live level metering and in-memory A/B voice takes for the microphone page."""

from __future__ import annotations

import array
import math
import subprocess
from typing import Optional

from PyQt5.QtCore import QThread, pyqtSignal

RATE = 48000
BLOCK = 2400  # 50 ms
FLOOR_DB = -90.0
RAW_FORMAT = ["--raw", "--rate", str(RATE), "--channels", "1", "--format", "s16"]


def _to_db(value: float) -> float:
    return max(FLOOR_DB, 20.0 * math.log10(value)) if value > 0 else FLOOR_DB


class LevelReader(QThread):
    """Reads one PipeWire source through pw-cat, reporting levels and optionally keeping a short take in memory."""

    level = pyqtSignal(float, float)  # rms dBFS, peak dBFS
    take_ready = pyqtSignal(bytes)

    def __init__(self, node_name: str, parent=None) -> None:
        super().__init__(parent)
        self._node = node_name
        self._proc: Optional[subprocess.Popen] = None
        self._stopping = False
        self._take: Optional[bytearray] = None
        self._take_bytes = 0

    def start_take(self, seconds: float) -> None:
        self._take_bytes = int(seconds * RATE) * 2
        self._take = bytearray()

    def run(self) -> None:
        props = '{ node.name = "headset_ctrl_meter" state.restore-target = false }'
        self._proc = subprocess.Popen(
            ["pw-cat", "--record", *RAW_FORMAT, "--latency", "50ms", "--target", self._node, "-P", props, "-"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        while not self._stopping:
            chunk = self._proc.stdout.read(BLOCK * 2)
            if len(chunk) < BLOCK * 2:
                break
            samples = array.array("h", chunk)
            peak = max(max(samples), -min(samples)) / 32768.0
            rms = math.sqrt(sum(s * s for s in samples) / BLOCK) / 32768.0
            self.level.emit(_to_db(rms), _to_db(peak))
            if self._take is not None:
                self._take += chunk
                if len(self._take) >= self._take_bytes:
                    take, self._take = bytes(self._take), None
                    self.take_ready.emit(take)
        self._end_process()

    def _end_process(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            self._proc.wait(timeout=2.0)

    def stop(self) -> None:
        self._stopping = True
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()  # unblocks the pending read
        self.wait(2500)


class TakePlayer(QThread):
    """Plays a take from memory on the default output: voice recordings never touch the disk."""

    def __init__(self, take: bytes, parent=None) -> None:
        super().__init__(parent)
        self._take = take
        self._proc: Optional[subprocess.Popen] = None

    def run(self) -> None:
        self._proc = subprocess.Popen(
            ["pw-cat", "--playback", *RAW_FORMAT, "-"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        try:
            self._proc.communicate(self._take)
        except (BrokenPipeError, ValueError):
            pass

    def stop(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
        self.wait(2500)
