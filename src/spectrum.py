"""Live spectrum of what the headphones are playing, analysed in memory only."""

from __future__ import annotations

import subprocess
from typing import List, Optional

from PyQt5.QtCore import QThread, pyqtSignal

from .state import EQ_FREQS

try:
    import numpy as np
except ImportError:  # the app works without it, just without the moving spectrum
    np = None

RATE = 48000
BLOCK = 1024  # 21 ms: about 47 readings per second
WINDOW = 4096  # 85 ms: tells bass notes apart and still follows the beat
BANDS = 72  # 8 per octave
SILENCE_DB = -120.0
TILT_DB = 1.5  # per octave: music loses energy towards the treble, this keeps the picture balanced


class SpectrumAnalyzer:
    """Turns stereo blocks into BANDS levels (dBFS), spread like the frequency axis of the EQ graph."""

    def __init__(self) -> None:
        # The graph gives the same width to each step of EQ_FREQS, so interpolate between them
        steps = np.linspace(0, len(EQ_FREQS) - 1, BANDS + 1)
        edges = np.exp(np.interp(steps, np.arange(len(EQ_FREQS)), np.log(EQ_FREQS)))
        self._edge_bins = edges * WINDOW / RATE
        self._tilt = TILT_DB * np.log2(np.sqrt(edges[:-1] * edges[1:]) / 1000.0)
        window = np.hanning(WINDOW)
        self._window = window[:, None]
        # Scaled so that a full-scale sine reads 0 dB whatever the band
        self._scale = 2.0 / (WINDOW * float((window ** 2).sum()))
        self._history = np.zeros((WINDOW, 2))

    def feed(self, block: bytes) -> List[float]:
        new = np.frombuffer(block, "<f4").reshape(-1, 2)
        self._history = np.concatenate([self._history[len(new):], new])
        power = (np.abs(np.fft.rfft(self._history * self._window, axis=0)) ** 2).mean(axis=1) * self._scale * 2.0
        # Bin k covers k-0.5..k+0.5; interpolating the running total also works for bands narrower than a bin
        total = np.concatenate([[0.0], np.cumsum(power)])
        band = np.diff(np.interp(self._edge_bins + 0.5, np.arange(len(total)), total))
        levels = 10.0 * np.log10(np.maximum(band, 1e-12))
        return np.where(band > 1e-12, levels + self._tilt, SILENCE_DB).tolist()


class SpectrumReader(QThread):
    """Listens to one output device (after the EQ) and reports the level of each band."""

    levels = pyqtSignal(list)

    def __init__(self, sink_name: str, parent=None) -> None:
        super().__init__(parent)
        self.sink_name = sink_name
        self._proc: Optional[subprocess.Popen] = None
        self._stopping = False

    @staticmethod
    def available() -> bool:
        return np is not None

    def run(self) -> None:
        # Monitor + passive: only looks, so it neither changes the delay nor keeps an idle device awake
        props = (
            '{ node.name = "headset_ctrl_spectrum" stream.capture.sink = true stream.monitor = true '
            'node.passive = true state.restore-target = false state.restore-props = false }'
        )
        self._proc = subprocess.Popen(
            [
                "pw-cat", "--record", "--raw", "--rate", str(RATE), "--channels", "2", "--format", "f32",
                "--latency", str(BLOCK), "--target", self.sink_name, "-P", props, "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        analyzer = SpectrumAnalyzer()
        size = BLOCK * 2 * 4
        while not self._stopping:
            block = self._proc.stdout.read(size)
            if len(block) < size:
                break
            self.levels.emit(analyzer.feed(block))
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
