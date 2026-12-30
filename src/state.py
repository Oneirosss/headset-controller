"""Persistent application settings and audio presets."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Dict, List

CONFIG_DIR = Path.home() / ".config" / "headset-controller"
SETTINGS_FILE = CONFIG_DIR / "settings.json"

EQ_FREQS: List[int] = [32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
EQ_LABELS: List[str] = ["32", "64", "125", "250", "500", "1k", "2k", "4k", "8k", "16k"]

EQ_PRESETS: Dict[str, List[float]] = {
    "Estúdio (Flat)": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    "Música / Hi-Fi": [2.5, 3.5, 1.5, 0.0, -0.5, 0.0, 1.5, 2.5, 3.0, 2.0],
    # Neutral bass, less "box" around 250-500 Hz and more voice/detail: for headphones that sound muffled
    "Música Clara": [0.0, 0.0, -0.5, -2.0, -1.5, 0.0, 2.5, 3.5, 3.0, 2.0],
    "Jogos FPS (Passos)": [-2.0, -1.5, -1.0, 1.0, 2.0, 3.0, 4.5, 5.0, 2.5, 1.0],
    "Bass Boost": [6.5, 6.0, 4.0, 1.5, 0.0, 0.0, 0.5, 1.0, 1.0, 0.5],
    "Voz / Podcast": [-4.0, -2.5, -1.0, 0.5, 1.5, 2.5, 3.5, 2.0, 0.5, -1.0],
    "Cinema / Imersão": [4.5, 3.5, 1.5, -0.5, 0.0, 1.0, 2.0, 2.5, 2.0, 1.5],
}

# EQ presets that also switch the room effect off while they are selected
DRY_EQ_PRESETS = {"Música Clara"}

# Starting correction for the headset until the ear test is done: nobody has published a measurement of it. Median of
# what ten measured closed gaming headsets need to reach the reference curve of studio headphones (same ten bands).
# All ten have too much around 125 Hz and nearly all too little around 4 kHz, which is what sounds muffled. Above
# 6 kHz those measurements are unreliable, so the cut found there was halved at 8 kHz and dropped at 16 kHz.
HEADSET_ESTIMATE: List[float] = [2.0, 0.5, -3.0, -1.5, 2.0, 0.0, 1.0, 3.0, -1.5, 0.0]

# Dragonfly Early Reflections programs (0..7)
# "surround71" (optional): switches the 8-channel 7.1 mode on/off; presets without it keep the user's choice
SPATIAL_PRESETS: Dict[str, Dict[str, float]] = {
    "Desligado": {
        "enabled": False,
        "wet": 0.0,
        "size": 16.0,
        "width": 100.0,
        "program": 2,
        "low_cut": 140.0,
        "high_cut": 8500.0,
        "bass_lfe": 0.0,
        "surround71": False,
    },
    "Jogos FPS (Precisão)": {
        "enabled": True,
        "wet": 14.0,
        "size": 14.0,
        "width": 118.0,
        "program": 1,
        "low_cut": 180.0,
        "high_cut": 10500.0,
        "bass_lfe": 0.0,
    },
    "Cinema 7.1 (Imersivo)": {
        "enabled": True,
        "wet": 28.0,
        "size": 34.0,
        "width": 140.0,
        "program": 5,
        "low_cut": 110.0,
        "high_cut": 7800.0,
        "bass_lfe": 2.5,
        "surround71": True,
    },
    "Sala de Estúdio": {
        "enabled": True,
        "wet": 18.0,
        "size": 19.0,
        "width": 112.0,
        "program": 2,
        "low_cut": 140.0,
        "high_cut": 8500.0,
        "bass_lfe": 0.5,
    },
    "Crossfeed Natural": {
        "enabled": True,
        "wet": 10.0,
        "size": 11.0,
        "width": 90.0,
        "program": 0,
        "low_cut": 160.0,
        "high_cut": 6500.0,
        "bass_lfe": 0.0,
    },
}

# Voice chain presets: keys are the AppSettings fields without the "mic_" prefix
MIC_PRESETS: Dict[str, Dict[str, float]] = {
    "Natural": {
        "nr_reduction": 24, "gate": 0, "gate_hold": 300, "hpf_freq": 70,
        "eq_low": 0.0, "eq_mud": 0.0, "eq_presence": 1.0, "eq_air": 0.0,
        "deess": 0, "comp": 20, "output_gain": 0.0,
    },
    "Discord / Jogos": {
        # Tuned on a real voice: a stricter gate swallowed word endings and a higher cut thinned the voice
        "nr_reduction": 48, "gate": 60, "gate_hold": 350, "hpf_freq": 70,
        "eq_low": 0.0, "eq_mud": -1.0, "eq_presence": 1.5, "eq_air": 1.0,
        "deess": 20, "comp": 45, "output_gain": 6.0,
    },
    "Streaming": {
        "nr_reduction": 48, "gate": 50, "gate_hold": 300, "hpf_freq": 80,
        "eq_low": 1.5, "eq_mud": -2.0, "eq_presence": 2.5, "eq_air": 1.5,
        "deess": 40, "comp": 50, "output_gain": 0.0,
    },
    "Podcast": {
        "nr_reduction": 36, "gate": 0, "gate_hold": 300, "hpf_freq": 75,
        "eq_low": 2.5, "eq_mud": -2.5, "eq_presence": 2.0, "eq_air": 2.0,
        "deess": 45, "comp": 60, "output_gain": 0.0,
    },
    "Ambiente Ruidoso": {
        "nr_reduction": 60, "gate": 88, "gate_hold": 200, "hpf_freq": 120,
        "eq_low": -1.0, "eq_mud": -2.0, "eq_presence": 3.0, "eq_air": 0.0,
        "deess": 30, "comp": 40, "output_gain": 0.0,
    },
}

BUFFER_PRESETS: List[tuple[int, str]] = [
    (0, "Automático (PipeWire)"),
    (256, "256 samples (~5,3 ms — Jogos / Ultra Baixa Latência)"),
    (512, "512 samples (~10,7 ms — Balanceado / Discord)"),
    (1024, "1024 samples (~21,3 ms — Padrão Estável)"),
    (2048, "2048 samples (~42,7 ms — Máxima Estabilidade)"),
]


@dataclass
class AppSettings:
    # Output & EQ
    dsp_enabled: bool = True
    target_sink_name: str = "alsa_output.usb-GeneralPlus_USB_Audio_Device-00.analog-stereo"
    volume: int = 81  # 0..150 %
    balance: int = 0  # -50 (L) .. 0 (Center) .. +50 (R)
    muted: bool = False
    eq_enabled: bool = True
    eq_preset: str = "Estúdio (Flat)"
    eq_gains: List[float] = field(default_factory=lambda: [0.0] * 10)
    preamp_db: float = 0.0
    room_paused_by_eq: bool = False  # the room was on when a DRY_EQ_PRESETS preset switched it off

    # Studio headphone sound: corrects the headset itself, below the EQ. pro_restore holds what to give back on leaving
    pro_headset_enabled: bool = False
    pro_headset_gains: List[float] = field(default_factory=lambda: list(HEADSET_ESTIMATE))
    pro_headset_measured: bool = False  # True once the gains come from the user's own ear test
    pro_restore: Dict[str, bool] = field(default_factory=dict)

    # Spatial 7.1
    spatial_preset: str = "Desligado"
    spatial_enabled: bool = False
    spatial_71_binaural: bool = False  # True = 8-channel 7.1 HRIR sink, False = 2.0 Stereo + Dragonfly
    spatial_wet: float = 18.0
    spatial_size: float = 19.0
    spatial_width: float = 112.0
    spatial_program: int = 2
    spatial_low_cut: float = 140.0
    spatial_high_cut: float = 8500.0
    spatial_bass_lfe: float = 0.0

    # Microphone (Fifine K658)
    mic_filter_enabled: bool = False
    mic_preset: str = "Discord / Jogos"
    mic_nr_reduction: int = 48  # dB
    mic_gate: int = 60  # minimum speech probability (%) that opens the gate; 0 = always open
    mic_gate_hold: int = 350  # ms
    mic_near_level: int = -70  # dBFS; quieter voices are muted (-70 = off). Calibrated per user, not by presets
    mic_hpf_freq: int = 70  # Hz
    mic_eq_low: float = 0.0  # dB
    mic_eq_mud: float = -1.0
    mic_eq_presence: float = 1.5
    mic_eq_air: float = 1.0
    mic_deess: int = 20  # %
    mic_comp: int = 45  # %
    mic_output_gain: float = 6.0  # dB
    mic_sidetone_enabled: bool = False
    mic_sidetone_volume: int = 50
    mic_monitor_enabled: bool = False  # hear yourself on the selected output (software, any headphone)
    mic_monitor_treated: bool = False  # True: after the voice chain, whose +33 ms sound like an echo of yourself
    mic_monitor_volume: int = 100  # 0..150 %

    # Stability
    buffer_quantum: int = 1024
    buffer_applied: bool = False  # True once the user clicks "Aplicar Buffer": re-applied on every start
    auto_fix_headset_profile: bool = True
    minimize_to_tray: bool = True

    # ---- EQ preset + room effect ----
    def select_eq_preset(self, name: str) -> None:
        """Apply an EQ preset; the dry ones pause the room effect and the next preset brings it back."""
        self.eq_preset = name
        self.eq_gains = list(EQ_PRESETS[name])
        if name in DRY_EQ_PRESETS:
            if self._room_wanted():
                self.room_paused_by_eq = True
                self._want_room(False)
        elif self.room_paused_by_eq:
            self.room_paused_by_eq = False
            self._want_room(True)

    def _room_wanted(self) -> bool:
        return bool(self.pro_restore.get("spatial_enabled", self.spatial_enabled))

    def _want_room(self, on: bool) -> None:
        if "spatial_enabled" in self.pro_restore:  # the studio headphone sound keeps it off for now
            self.pro_restore["spatial_enabled"] = on
        else:
            self.spatial_enabled = on

    def keep_user_choice(self, key: str) -> None:
        """The user changed this by hand: no preset or mode may undo it later."""
        self.pro_restore.pop(key, None)
        if key == "spatial_enabled":
            self.room_paused_by_eq = False

    # ---- studio headphone sound ----
    def set_pro_headset(self, on: bool) -> None:
        """Nothing but the correction while it is on: EQ, room and 7.1 pause and come back afterwards."""
        if on == self.pro_headset_enabled:
            return
        self.pro_headset_enabled = on
        if on:
            self.pro_restore = {k: getattr(self, k) for k in ("dsp_enabled", "eq_enabled", "spatial_enabled")}
            self.dsp_enabled, self.eq_enabled, self.spatial_enabled = True, False, False
        else:
            back, self.pro_restore = self.pro_restore, {}
            for key, value in back.items():
                setattr(self, key, bool(value))

    def save(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(
            json.dumps(asdict(self), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    @classmethod
    def load(cls) -> "AppSettings":
        if not SETTINGS_FILE.exists():
            return cls()
        try:
            raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            obj = cls()
            for k, v in raw.items():
                if hasattr(obj, k):
                    setattr(obj, k, v)
            if not isinstance(obj.eq_gains, list) or len(obj.eq_gains) != 10:
                obj.eq_gains = [0.0] * 10
            if not isinstance(obj.pro_headset_gains, list) or len(obj.pro_headset_gains) != 10:
                obj.pro_headset_gains, obj.pro_headset_measured = list(HEADSET_ESTIMATE), False
            if not isinstance(obj.pro_restore, dict):
                obj.pro_restore = {}
            return obj
        except Exception:
            return cls()
