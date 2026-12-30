"""Pure-Python acoustic Binaural 7.1 HRIR generator (14-channel HeSuVi layout, 48 kHz)."""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

SR = 48000
IR_LEN = 2048  # ~42.7 ms: crisp directional HRIR + studio early reflections

# 7 virtual speaker azimuths in degrees (0 = front, + = right, - = left)
# HeSuVi 14-channel order:
# 0: FL->L, 1: FL->R, 2: SL->L, 3: SL->R, 4: RL->L, 5: RL->R, 6: FC->L,
# 7: FR->R, 8: FR->L, 9: SR->R, 10: SR->L, 11: RR->R, 12: RR->L, 13: FC->R


def _make_ear_ir(
    azimuth_deg: float,
    ear: str,
    seed: int,
) -> list[float]:
    """Synthesize physically grounded HRIR (Woodworth ITD + head-shadow ILD + early room reflections)."""
    buf = [0.0] * IR_LEN
    # Angle relative to the ear (+90 deg = right ear, -90 deg = left ear)
    ear_sign = 1.0 if ear == "R" else -1.0
    theta = math.radians(azimuth_deg)
    # Signed lateral projection: +1 = direct on this ear, -1 = opposite ear (shadowed)
    lateral = math.sin(theta) * ear_sign
    front_back = math.cos(theta)  # +1 = front, -1 = rear

    # Woodworth spherical head ITD (radius ~8.75 cm, c = 343 m/s -> max ~0.66 ms)
    # Base alignment offset of 48 samples (1.0 ms) so all delays are positive
    base_delay = 48.0
    itd_sec = (0.0875 / 343.0) * (abs(math.sin(theta)) + abs(theta) * 0.45)
    # Near ear arrives earlier, far ear arrives later
    delay_samples = base_delay + (-0.5 if lateral >= 0 else 0.5) * itd_sec * SR
    d_idx = max(1, min(IR_LEN - 64, int(round(delay_samples))))

    # ILD attenuation for contralateral (shadowed) ear and slight rear pinna dip
    if lateral >= 0:
        direct_gain = 0.86 + 0.10 * lateral
        lp_alpha = 0.08 if front_back >= 0 else 0.24  # rear sounds slightly warmer (pinna)
    else:
        shadow = abs(lateral)
        direct_gain = 0.78 * (1.0 - 0.42 * shadow)
        lp_alpha = 0.28 + 0.46 * shadow  # head shadow rolls off high frequencies

    # Main direct impulse
    buf[d_idx] += direct_gain
    # Subtle pinna notch reflection (~0.18–0.32 ms after direct sound)
    pinna_d = d_idx + (10 if front_back >= 0 else 16)
    buf[pinna_d] += direct_gain * (-0.16 if front_back < 0 else -0.08)

    # Studio listening room early reflections (subtle, crisp spatial cues: 5ms..34ms)
    reflections = [
        (0.0052, 0.11, 1.0),
        (0.0089, -0.09, 0.9),
        (0.0134, 0.08, 0.85),
        (0.0187, -0.065, 0.75),
        (0.0241, 0.05, 0.65),
        (0.0310, -0.035, 0.55),
    ]
    for i, (t_sec, amp, _) in enumerate(reflections):
        jitter = ((seed * 37 + i * 17) % 19 - 9) * 0.00012
        idx = d_idx + int((t_sec + jitter) * SR)
        if 0 < idx < IR_LEN - 8:
            buf[idx] += amp * (0.9 if ear == "L" else 0.92)

    # Apply one-pole head-shadow / pinna low-pass filter to the IR
    out = [0.0] * IR_LEN
    y = 0.0
    a = max(0.01, min(0.95, lp_alpha))
    for n in range(IR_LEN):
        y = (1.0 - a) * buf[n] + a * y
        out[n] = y

    # Smooth fade-out on last 256 samples to prevent truncation click
    fade_n = 256
    for k in range(fade_n):
        pos = IR_LEN - fade_n + k
        out[pos] *= 0.5 * (1.0 + math.cos(math.pi * k / fade_n))

    return out


def ensure_hrir_wav(path: Path) -> Path:
    """Create the 14-channel 48 kHz binaural 7.1 HRIR WAV if not present."""
    if path.exists() and path.stat().st_size > 10000:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)

    # Exact HeSuVi 14-channel order
    specs = [
        (-30.0, "L", 1),   # 0: FL -> L
        (-30.0, "R", 2),   # 1: FL -> R
        (-90.0, "L", 3),   # 2: SL -> L
        (-90.0, "R", 4),   # 3: SL -> R
        (-135.0, "L", 5),  # 4: RL -> L
        (-135.0, "R", 6),  # 5: RL -> R
        (0.0, "L", 7),     # 6: FC -> L
        (30.0, "R", 8),    # 7: FR -> R
        (30.0, "L", 9),    # 8: FR -> L
        (90.0, "R", 10),   # 9: SR -> R
        (90.0, "L", 11),   # 10: SR -> L
        (135.0, "R", 12),  # 11: RR -> R
        (135.0, "L", 13),  # 12: RR -> L
        (0.0, "R", 14),    # 13: FC -> R
    ]
    channels = [_make_ear_ir(az, ear, seed) for az, ear, seed in specs]

    # Normalize gently so stereo sum never clips
    peak = max(abs(x) for ch in channels for x in ch) or 1.0
    scale = 0.65 / peak

    frames = bytearray()
    for n in range(IR_LEN):
        for c in range(14):
            val = max(-1.0, min(1.0, channels[c][n] * scale))
            frames.extend(struct.pack("<h", int(round(val * 32767.0))))

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(14)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(bytes(frames))

    return path
