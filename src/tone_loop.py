"""Alternates two bands of noise on the headset for the ear test."""

from __future__ import annotations

import array
import math
import random
import subprocess
from typing import List, Optional

from PyQt5.QtCore import QThread, pyqtSignal

from .headphone_profile import REFERENCE_HZ, TEST_LEVELS

RATE = 48000
CHUNK = 960  # 20 ms
REFERENCE_DB = -44.0  # quiet on purpose: about the loudness of a normal conversation
LOUDEST_DB = -13.0  # leaves room for the peaks of the noise
SOUND, SHORT_PAUSE, LONG_PAUSE = 22, 5, 12  # in chunks
BURST = SOUND * CHUNK
PATTERN = (("reference", SOUND), ("", SHORT_PAUSE), ("test", SOUND), ("", LONG_PAUSE))


def noise_band(hz: float) -> List[float]:
    """One burst of steady noise, a third of an octave wide around hz, with average level 1.0.

    Every burst repeats these very samples: with fresh noise each time, the loudness itself would wander.
    """
    rng = random.Random(int(hz))
    low, high = hz * 2.0 ** (-1 / 6) * BURST / RATE, hz * 2.0 ** (1 / 6) * BURST / RATE  # in cycles per burst
    # Whole cycles add up to the exact level; at most 24 partials keeps this fast without numpy
    cycles = sorted({round(low + (high - low) * (k + 0.5) / 24) for k in range(24)})
    partials = [(2.0 * math.pi * c / BURST, rng.uniform(0, 2 * math.pi)) for c in cycles]
    scale = math.sqrt(2.0 / len(partials))
    return [scale * sum(math.sin(w * i + ph) for w, ph in partials) for i in range(BURST)]


class ToneLoop(QThread):
    """Plays reference, pause, test, pause... straight on one device, past the EQ, until stopped."""

    sounding = pyqtSignal(str)  # "reference", "test" or "" (pause)
    failed = pyqtSignal()

    def __init__(self, sink_name: str, parent=None) -> None:
        super().__init__(parent)
        self._sink = sink_name
        self._band = next(iter(TEST_LEVELS))
        self._offset = 0.0
        self._stopping = False
        self._proc: Optional[subprocess.Popen] = None

    def set_test(self, band: int, offset: float) -> None:
        self._band, self._offset = band, offset

    def _level(self, part: str) -> float:
        if not part:
            return 0.0
        db = REFERENCE_DB + (TEST_LEVELS[self._band] + self._offset if part == "test" else 0.0)
        return 32767.0 * 10.0 ** (min(db, LOUDEST_DB) / 20.0)

    def run(self) -> None:
        # All ready beforehand (about half a second): computing one while playing would stretch the pauses
        bands = {hz: noise_band(hz) for hz in (REFERENCE_HZ, *TEST_LEVELS)}
        props = '{ node.name = "headset_ctrl_ear_test" state.restore-props = false state.restore-target = false }'
        self._proc = subprocess.Popen(
            [
                "pw-cat", "--playback", "--raw", "--rate", str(RATE), "--channels", "2", "--format", "s16",
                "--latency", str(CHUNK), "--target", self._sink, "-P", props, "-",
            ],
            stdin=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            pipesize=8192,  # a short queue, so that the slider is heard at once
        )
        level = 0.0
        try:
            while not self._stopping:
                for part, chunks in PATTERN:
                    wave = bands[self._band if part == "test" else REFERENCE_HZ]
                    self.sounding.emit(part)
                    for k in range(chunks):
                        if self._stopping:
                            return
                        goal = self._level(part) if k < chunks - 1 else 0.0  # fades out inside its last chunk
                        out = array.array("h")
                        for i in range(CHUNK):
                            gain = level + (goal - level) * (i + 1) / CHUNK
                            v = max(-32767, min(32767, int(gain * wave[k * CHUNK + i])))
                            out.append(v)
                            out.append(v)
                        level = goal
                        self._proc.stdin.write(out.tobytes())
                        self._proc.stdin.flush()
        except (BrokenPipeError, ValueError):
            if not self._stopping:
                self.failed.emit()
        finally:
            self._end_process()

    def _end_process(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            self._proc.wait(timeout=2.0)

    def stop(self) -> None:
        self._stopping = True
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()  # unblocks the pending write
        self.wait(2500)
