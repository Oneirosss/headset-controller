"""Correction that gives the headset the tonal balance of a studio headphone, plus the maths of the ear test."""

from __future__ import annotations

import cmath
import math
from typing import Dict, List, Optional

from .state import EQ_FREQS, HEADSET_ESTIMATE

RATE = 48000
MAX_CORRECTION_DB = 8.0  # beyond this a small driver distorts instead of correcting

# Ear test: each band is matched in loudness against REFERENCE_HZ. The level (dB above the reference) is where a
# studio headphone sounds equally loud: the ISO 226 contour at 60 phon, minus the slight tilt that good monitors
# have in a treated room (about +4.5 dB at 63 Hz and -3 dB at 12.5 kHz). So the listener's own offset from that
# level is directly what the headset lacks (or has in excess) in the band.
REFERENCE_HZ = 1000
TEST_LEVELS: Dict[int, float] = {
    250: 7.0, 125: 13.6, 64: 21.4, 500: 2.0, 2000: 0.0, 4000: -1.9, 8000: 13.7, 12500: 11.6,
}
TRUST = 0.7  # matching by ear is only good to a few dB: keep part of what is known from similar headsets


def _band_response(i: int, gain: float, hz: float) -> float:
    """Response (dB) at hz of EQ band i, the same filters the output engine loads into PipeWire."""
    a = 10.0 ** (gain / 40.0)
    w0 = 2.0 * math.pi * EQ_FREQS[i] / RATE
    cos = math.cos(w0)
    shelf = i in (0, len(EQ_FREQS) - 1)
    alpha = math.sin(w0) / (2.0 * (0.707 if shelf else 1.41))
    if not shelf:
        num = (1 + alpha * a, -2 * cos, 1 - alpha * a)
        den = (1 + alpha / a, -2 * cos, 1 - alpha / a)
    else:
        sign = 1.0 if i == 0 else -1.0  # the high shelf mirrors the low shelf
        root = 2.0 * math.sqrt(a) * alpha
        up, down = (a + 1), sign * (a - 1)
        num = (a * (up - down * cos + root), sign * 2 * a * ((a - 1) - sign * up * cos), a * (up - down * cos - root))
        den = (up + down * cos + root, sign * -2 * ((a - 1) + sign * up * cos), up + down * cos - root)
    z = cmath.exp(-2j * math.pi * hz / RATE)
    top = num[0] + num[1] * z + num[2] * z * z
    bottom = den[0] + den[1] * z + den[2] * z * z
    return 20.0 * math.log10(abs(top / bottom))


def response(gains: List[float], hz: float) -> float:
    """Response (dB) of the ten EQ bands together at one frequency."""
    return sum(_band_response(i, g, hz) for i, g in enumerate(gains) if g)


def headroom(gains: List[float]) -> float:
    """How much (dB) the curve can raise the loudest band: turned down beforehand, so that nothing clips."""
    return max(0.0, max(response(gains, 20.0 * 2.0 ** (k / 6.0)) for k in range(60)))


def _solve(wanted: List[float]) -> List[float]:
    """Band gains whose combined response passes through the wanted values: neighbouring bands overlap."""
    gains = [0.0] * len(wanted)
    for _ in range(12):
        errors = [want - response(gains, hz) for want, hz in zip(wanted, EQ_FREQS)]
        gains = [max(-10.0, min(10.0, g + 0.8 * e)) for g, e in zip(gains, errors)]
    return [round(g, 1) for g in gains]


def gains_from_ear_test(offsets: Dict[int, Optional[float]]) -> List[float]:
    """EQ gains from the listener's offsets; None (sound not heard) keeps the estimate for that band."""
    base = {hz: response(HEADSET_ESTIMATE, hz) for hz in (*TEST_LEVELS, *EQ_FREQS)}
    shift = {
        hz: 0.0 if offsets.get(hz) is None else TRUST * (offsets[hz] - base[hz])
        for hz in TEST_LEVELS
    }
    # Bands that were not tested follow their neighbour; the reference stays where it is
    shift.update({32: shift[64], 1000: 0.0, 16000: 0.5 * shift[12500]})
    return _solve([max(-MAX_CORRECTION_DB, min(MAX_CORRECTION_DB, base[hz] + shift[hz])) for hz in EQ_FREQS])
