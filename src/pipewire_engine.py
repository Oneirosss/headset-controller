"""PipeWire, ALSA, and real-time DSP filter-chain engine for Headset Controller."""

from __future__ import annotations

import json
import math
import os
import re
import signal
import struct
import subprocess
import tempfile
import threading
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from .hrir_gen import ensure_hrir_wav
from .state import AppSettings, EQ_FREQS, STUDIO_QUANTUM

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
VOICE_PLUGIN_DIR = PROJECT_ROOT / "native"
HRIR_PATH = PROJECT_ROOT / "hrir" / "spatial_71_hrir.wav"
RUNTIME_DIR = Path.home() / ".local" / "state" / "headset-controller"

HEADSET_CARD_NAME = "alsa_card.usb-GeneralPlus_USB_Audio_Device-00"
HEADSET_SINK_NAME = "alsa_output.usb-GeneralPlus_USB_Audio_Device-00.analog-stereo"
FIFINE_SOURCE_NAME = "alsa_input.usb-FIFINE_Microphones_Fifine_K658_Microphone_REV1.0-00.analog-stereo"

DSP_SINK_NODE = "headset_ctrl_dsp_in"
DSP_PLAY_NODE = "headset_ctrl_dsp_out"
MIC_SOURCE_NODE = "headset_ctrl_mic_clean"
MIC_CAPTURE_NODE = "headset_ctrl_mic_capture"
MONITOR_NODE = "headset_ctrl_monitor"
LSP_URI = "http://lsp-plug.in/plugins/lv2/"


@dataclass
class AudioNodeInfo:
    node_id: int
    name: str
    description: str
    media_class: str
    is_default: bool = False
    is_virtual: bool = False


@dataclass
class LiveDiagnostics:
    sample_rate: str = "48000"
    quantum: str = "1024"
    force_quantum: str = "0"
    active_driver: str = "—"
    headset_state: str = "—"
    headset_errors: int = 0
    ardour_running: bool = False
    ardour_dsp_pct: float = 0.0
    ardour_errors: int = 0
    recent_pipewire_errors: int = 0
    headset_profile: str = "—"
    dsp_active: bool = False
    mic_filter_active: bool = False
    raw_lines: List[str] = None


@dataclass
class StudioStatus:
    ardour_open: bool = False
    direct: Set[str] = field(default_factory=set)  # tracks fed by the untreated microphone
    treated: Set[str] = field(default_factory=set)  # tracks fed by the voice chain (noise removal, gate...)
    swapped: Set[str] = field(default_factory=set)  # tracks this check moved from treated to direct
    quantum: int = 0  # samples per cycle Ardour is running at; 0 when unknown


# Fixed locale: keeps tool output parseable (pactl -f json emits invalid "0,00" floats under pt_BR)
_CMD_ENV = {**os.environ, "LC_ALL": "C.UTF-8"}


def _run(cmd: List[str], timeout: float = 4.0) -> Tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_CMD_ENV)
        return r.returncode, r.stdout or "", r.stderr or ""
    except Exception as exc:
        return 1, "", str(exc)


def _db_to_lin(db: float) -> float:
    return 10.0 ** (db / 20.0)


class PipeWireEngine:
    """Manages PipeWire sinks, live EQ + Spatial 7.1 filter-chain, Fifine mic filter, and anti-stutter tools."""

    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        self._dsp_proc: Optional[subprocess.Popen] = None
        self._mic_proc: Optional[subprocess.Popen] = None
        self._monitor_proc: Optional[subprocess.Popen] = None
        self._monitor_id: Optional[int] = None
        self._dsp_node_id: Optional[int] = None
        self._last_dsp_mode_71: Optional[bool] = None
        self._last_dsp_target: Optional[str] = None
        # UI actions run in worker threads: serialize everything that starts/stops/updates a DSP process
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # Discovery & Basic Volume / Balance / Mute / Output Routing
    # ------------------------------------------------------------------
    def _pw_dump(self) -> List[dict]:
        rc, out, _ = _run(["pw-dump"], timeout=4.0)
        if rc != 0 or not out.strip():
            return []
        try:
            return json.loads(out)
        except Exception:
            return []

    def get_defaults(self) -> Tuple[str, str]:
        """Return (default_sink_name, default_source_name)."""
        _, out, _ = _run(["pactl", "info"])
        sink = src = ""
        for line in out.splitlines():
            if line.startswith("Default Sink:") or line.startswith("Destino padrão:"):
                sink = line.split(":", 1)[1].strip()
            elif line.startswith("Default Source:") or line.startswith("Fonte padrão:"):
                src = line.split(":", 1)[1].strip()
        return sink, src

    def list_physical_sinks(self) -> List[AudioNodeInfo]:
        default_sink, _ = self.get_defaults()
        items = self._pw_dump()
        sinks: List[AudioNodeInfo] = []
        for obj in items:
            if obj.get("type") != "PipeWire:Interface:Node":
                continue
            props = obj.get("info", {}).get("props", {})
            mc = props.get("media.class", "")
            if mc != "Audio/Sink":
                continue
            name = props.get("node.name", "")
            if name.startswith("headset_ctrl_"):
                continue
            desc = props.get("node.description") or props.get("node.nick") or name
            if "GeneralPlus" in name:
                desc = f"Headset USB ({desc})"
            elif "FIFINE" in name:
                desc = f"Saída P2 Fifine K658 ({desc})"
            elif "hdmi" in name.lower():
                desc = f"Monitor HDMI ({desc})"
            sinks.append(
                AudioNodeInfo(
                    node_id=int(obj["id"]),
                    name=name,
                    description=desc,
                    media_class=mc,
                    is_default=(name == default_sink),
                )
            )
        # Put GeneralPlus headset first
        sinks.sort(key=lambda s: (0 if "GeneralPlus" in s.name else (1 if "FIFINE" in s.name else 2), s.description))
        return sinks

    def find_node_id(self, node_name: str) -> Optional[int]:
        for obj in self._pw_dump():
            if obj.get("type") != "PipeWire:Interface:Node":
                continue
            if obj.get("info", {}).get("props", {}).get("node.name") == node_name:
                return int(obj["id"])
        return None

    def get_active_output_sink_name(self) -> str:
        """Return the sink currently controlling user volume (virtual DSP sink if active, else physical target)."""
        if self.settings.dsp_enabled and self.find_node_id(DSP_SINK_NODE):
            return DSP_SINK_NODE
        return self.settings.target_sink_name or HEADSET_SINK_NAME

    def set_volume_and_balance(self, volume_pct: int, balance: int) -> None:
        """Apply volume (0..150%) and L/R balance (-50..+50) cleanly via pactl."""
        self.settings.volume = max(0, min(150, int(volume_pct)))
        self.settings.balance = max(-50, min(50, int(balance)))

        # Compute left/right percentages preserving max channel at volume_pct
        if self.settings.balance < 0:
            left = self.settings.volume
            right = int(round(self.settings.volume * (1.0 + self.settings.balance / 50.0)))
        elif self.settings.balance > 0:
            left = int(round(self.settings.volume * (1.0 - self.settings.balance / 50.0)))
            right = self.settings.volume
        else:
            left = right = self.settings.volume

        # Always apply to physical target sink so both DSP & non-DSP stay synced
        # (the DSP sink volume belongs to the Plasma volume keys: resetting it here would cause a sudden loud jump)
        phys = self.settings.target_sink_name or HEADSET_SINK_NAME
        _run(["pactl", "set-sink-volume", phys, f"{left}%", f"{right}%"])

    def set_mute(self, muted: bool) -> None:
        self.settings.muted = bool(muted)
        phys = self.settings.target_sink_name or HEADSET_SINK_NAME
        val = "1" if self.settings.muted else "0"
        _run(["pactl", "set-sink-mute", phys, val])
        if self.find_node_id(DSP_SINK_NODE):
            _run(["pactl", "set-sink-mute", DSP_SINK_NODE, val])

    def _read_sink_volume(self, sink_name: str) -> Optional[int]:
        rc, out, _ = _run(["pactl", "get-sink-volume", sink_name])
        pcts = [int(x) for x in re.findall(r"(\d+)%", out)] if rc == 0 else []
        return max(pcts) if pcts else None

    def sync_volume_from_hardware(self) -> Tuple[int, bool]:
        """Adopt the target device's current volume/mute, so starting the DSP never changes loudness."""
        self.settings.volume, self.settings.muted = self.read_physical_volume_and_mute()
        return self.settings.volume, self.settings.muted

    def read_physical_volume_and_mute(self) -> Tuple[int, bool]:
        phys = self.settings.target_sink_name or HEADSET_SINK_NAME
        hw_vol = self._read_sink_volume(phys)
        vol = self.settings.volume if hw_vol is None else hw_vol
        rc2, out2, _ = _run(["pactl", "get-sink-mute", phys])
        muted = ("yes" in out2.lower() or "sim" in out2.lower()) if rc2 == 0 else self.settings.muted
        return vol, muted

    def select_output_sink(self, sink_name: str) -> None:
        self.settings.target_sink_name = sink_name
        self.sync_volume_from_hardware()  # each device keeps its own level
        if self.settings.dsp_enabled:
            self.restart_output_dsp()
        else:
            _run(["pactl", "set-default-sink", sink_name])
            self._move_all_streams_to_sink(sink_name)

    def _move_all_streams_to_sink(self, sink_name: str) -> None:
        # JSON output is required here: the "short" listing carries no node names
        rc, out, _ = _run(["pactl", "-f", "json", "list", "sink-inputs"])
        if rc != 0:
            return
        try:
            streams = json.loads(out)
        except ValueError:
            return
        for stream in streams:
            # Never move our own DSP playback stream onto itself!
            if str(stream.get("properties", {}).get("node.name", "")).startswith("headset_ctrl_"):
                continue
            _run(["pactl", "move-sink-input", str(stream["index"]), sink_name])

    # ------------------------------------------------------------------
    # Output DSP PipeWire Filter-Chain (10-Band EQ + Dragonfly Spatial / 7.1 HRIR)
    # ------------------------------------------------------------------
    def _has_dragonfly_early(self) -> bool:
        return (Path.home() / ".lv2" / "DragonflyEarlyReflections.lv2").is_dir()

    def _spatial_controls(self) -> Dict[str, float]:
        """Dragonfly control values, keyed by LV2 port *symbol*.

        PipeWire silently ignores the human-readable port names ("Wet Level"...), leaving the plugin at its
        defaults (80% dry / 20% reverb), so the keys must match lv2:symbol in DragonflyEarlyReflections_dsp.ttl.
        """
        on = self.settings.spatial_enabled
        return {
            "dry_level": 100.0,
            "early_level": float(self.settings.spatial_wet) if on else 0.0,
            "program": float(int(self.settings.spatial_program)),
            "size": float(self.settings.spatial_size),
            "width": float(self.settings.spatial_width) if on else 100.0,
            "low_cut": float(self.settings.spatial_low_cut),
            "high_cut": float(self.settings.spatial_high_cut),
        }

    def _generate_output_dsp_conf(self) -> Path:
        target = self.settings.target_sink_name or HEADSET_SINK_NAME
        use_71 = bool(self.settings.spatial_enabled and self.settings.spatial_71_binaural)
        use_dragonfly = self._has_dragonfly_early()

        gains = list(self.settings.eq_gains) if self.settings.eq_enabled else [0.0] * 10
        preamp = float(self.settings.preamp_db) if self.settings.eq_enabled else 0.0
        lfe_boost = float(self.settings.spatial_bass_lfe) if self.settings.spatial_enabled else 0.0

        nodes: List[str] = []
        links: List[str] = []

        # Helper to build 10-band stereo EQ (L and R explicit so it connects cleanly to stereo LV2 / 7.1 HRIR)
        for ch_idx, ch in enumerate(["L", "R"]):
            for i, freq in enumerate(EQ_FREQS):
                label = "bq_lowshelf" if i == 0 else ("bq_highshelf" if i == 9 else "bq_peaking")
                q = 0.707 if i in (0, 9) else 1.41
                g = float(gains[i])
                if i in (0, 1) and lfe_boost:
                    g = max(-12.0, min(12.0, g + lfe_boost))
                # Fold preamp evenly onto shelf/bands or dedicated bq_highshelf at 10Hz?
                # Better: dedicated mixer gain node before EQ!
                nodes.append(
                    f'                    {{ type = builtin name = eq{i + 1}_{ch} label = {label} '
                    f'control = {{ "Freq" = {float(freq):.1f} "Q" = {q:.3f} "Gain" = {g:.2f} }} }}'
                )
            # Preamp / gain stage per channel using builtin mixer (1 input with Gain linear)
            lin_pre = round(10.0 ** (preamp / 20.0), 5)
            nodes.append(
                f'                    {{ type = builtin name = pre_{ch} label = mixer '
                f'control = {{ "Gain 1" = {lin_pre:.5f} }} }}'
            )
            links.append(f'                    {{ output = "pre_{ch}:Out" input = "eq1_{ch}:In" }}')
            for i in range(1, 10):
                links.append(f'                    {{ output = "eq{i}_{ch}:Out" input = "eq{i + 1}_{ch}:In" }}')

        if use_71:
            # True 8-channel 7.1 Virtual Surround via HeSuVi 14-ch Binaural Convolver -> Stereo EQ!
            hrir_file = ensure_hrir_wav(HRIR_PATH)
            for name in ["copyFL", "copyFR", "copyFC", "copyRL", "copyRR", "copySL", "copySR", "copyLFE"]:
                nodes.append(f"                    {{ type = builtin label = copy name = {name} }}")
            convs = [
                ("convFL_L", 0), ("convFL_R", 1),
                ("convSL_L", 2), ("convSL_R", 3),
                ("convRL_L", 4), ("convRL_R", 5),
                ("convFC_L", 6), ("convFR_R", 7),
                ("convFR_L", 8), ("convSR_R", 9),
                ("convSR_L", 10), ("convRR_R", 11),
                ("convRR_L", 12), ("convFC_R", 13),
            ]
            for cname, ch_num in convs:
                nodes.append(
                    f'                    {{ type = builtin label = convolver name = {cname} '
                    f'config = {{ filename = "{hrir_file}" channel = {ch_num} }} }}'
                )
            nodes.append('                    { type = builtin label = mixer name = mixL }')
            nodes.append('                    { type = builtin label = mixer name = mixR }')

            # Wire 7.1 copies to convolvers & mixers
            links.extend([
                '                    { output = "copyFL:Out"  input = "convFL_L:In" }',
                '                    { output = "copyFL:Out"  input = "convFL_R:In" }',
                '                    { output = "copySL:Out"  input = "convSL_L:In" }',
                '                    { output = "copySL:Out"  input = "convSL_R:In" }',
                '                    { output = "copyRL:Out"  input = "convRL_L:In" }',
                '                    { output = "copyRL:Out"  input = "convRL_R:In" }',
                '                    { output = "copyFC:Out"  input = "convFC_L:In" }',
                '                    { output = "copyFR:Out"  input = "convFR_R:In" }',
                '                    { output = "copyFR:Out"  input = "convFR_L:In" }',
                '                    { output = "copySR:Out"  input = "convSR_R:In" }',
                '                    { output = "copySR:Out"  input = "convSR_L:In" }',
                '                    { output = "copyRR:Out"  input = "convRR_R:In" }',
                '                    { output = "copyRR:Out"  input = "convRR_L:In" }',
                '                    { output = "copyFC:Out"  input = "convFC_R:In" }',
                '                    { output = "convFL_L:Out" input = "mixL:In 1" }',
                '                    { output = "convFL_R:Out" input = "mixR:In 1" }',
                '                    { output = "convSL_L:Out" input = "mixL:In 2" }',
                '                    { output = "convSL_R:Out" input = "mixR:In 2" }',
                '                    { output = "convRL_L:Out" input = "mixL:In 3" }',
                '                    { output = "convRL_R:Out" input = "mixR:In 3" }',
                '                    { output = "convFC_L:Out" input = "mixL:In 4" }',
                '                    { output = "convFC_R:Out" input = "mixR:In 4" }',
                '                    { output = "convFR_R:Out" input = "mixR:In 5" }',
                '                    { output = "convFR_L:Out" input = "mixL:In 5" }',
                '                    { output = "convSR_R:Out" input = "mixR:In 6" }',
                '                    { output = "convSR_L:Out" input = "mixL:In 6" }',
                '                    { output = "convRR_R:Out" input = "mixR:In 7" }',
                '                    { output = "convRR_L:Out" input = "mixL:In 7" }',
                '                    { output = "copyLFE:Out"  input = "mixL:In 8" }',
                '                    { output = "copyLFE:Out"  input = "mixR:In 8" }',
                '                    { output = "mixL:Out"     input = "pre_L:In 1" }',
                '                    { output = "mixR:Out"     input = "pre_R:In 1" }',
            ])
            inputs_str = '[ "copyFL:In" "copyFR:In" "copyFC:In" "copyLFE:In" "copyRL:In" "copyRR:In" "copySL:In" "copySR:In" ]'
            cap_channels = 8
            cap_pos = "[ FL FR FC LFE RL RR SL SR ]"
            desc = "Headset Controller (EQ + Surround 7.1)"
        else:
            inputs_str = '[ "pre_L:In 1" "pre_R:In 1" ]'
            cap_channels = 2
            cap_pos = "[ FL FR ]"
            desc = "Headset Controller (EQ + Espacial)"

        if use_dragonfly:
            controls = " ".join(f'"{k}" = {v:.1f}' for k, v in self._spatial_controls().items())
            nodes.append(
                '                    {\n'
                '                        type = lv2\n'
                '                        name = spatial\n'
                '                        plugin = "urn:dragonfly:early"\n'
                f'                        control = {{ {controls} }}\n'
                '                    }'
            )
            links.append('                    { output = "eq10_L:Out" input = "spatial:lv2_audio_in_1" }')
            links.append('                    { output = "eq10_R:Out" input = "spatial:lv2_audio_in_2" }')
            last_l, last_r = "spatial:lv2_audio_out_1", "spatial:lv2_audio_out_2"
        else:
            last_l, last_r = "eq10_L:Out", "eq10_R:Out"

        if self._has_lsp():
            # The 7.1 mix, EQ boosts and several apps together (game + call) can exceed full scale and
            # clip at the sound card. The limiter only acts on those peaks; ceiling at -1 dBFS. The 10 ms
            # look-ahead is half a 50 Hz cycle: shorter values distort loud bass.
            nodes.append(
                f'                    {{ type = lv2 name = limit plugin = "{LSP_URI}limiter_stereo" control = {{ '
                f'"th" = {_db_to_lin(-1.0):.5f} "boost" = 0.0 "alr" = 0.0 "lk" = 10.0 "at" = 10.0 "rt" = 20.0 }} }}'
            )
            links.append(f'                    {{ output = "{last_l}" input = "limit:in_l" }}')
            links.append(f'                    {{ output = "{last_r}" input = "limit:in_r" }}')
            last_l, last_r = "limit:out_l", "limit:out_r"
        outputs_str = f'[ "{last_l}" "{last_r}" ]'

        conf_text = f"""# Auto-generated by Headset Controller
context.properties = {{
    log.level = 1
}}
context.spa-libs = {{
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}}
context.modules = [
    {{ name = libpipewire-module-rt args = {{ rt.prio = 83 }} flags = [ ifexists nofail ] }}
    {{ name = libpipewire-module-protocol-native }}
    {{ name = libpipewire-module-client-node }}
    {{ name = libpipewire-module-adapter }}
    {{ name = libpipewire-module-filter-chain
        args = {{
            node.description = "{desc}"
            media.name       = "{desc}"
            filter.graph = {{
                nodes = [
{chr(10).join(nodes)}
                ]
                links = [
{chr(10).join(links)}
                ]
                inputs  = {inputs_str}
                outputs = {outputs_str}
            }}
            capture.props = {{
                node.name      = "{DSP_SINK_NODE}"
                media.class    = Audio/Sink
                audio.channels = {cap_channels}
                audio.position = {cap_pos}
                priority.session = 1500
            }}
            playback.props = {{
                node.name      = "{DSP_PLAY_NODE}"
                node.passive   = true
                audio.channels = 2
                audio.position = [ FL FR ]
                target.object  = "{target}"
            }}
        }}
    }}
]
"""
        conf_path = CONFIG_DIR / "dsp_output.conf"
        conf_path.write_text(conf_text, encoding="utf-8")
        return conf_path

    def _kill_pid_file(self, pid_file: Path, marker: str = "") -> None:
        if pid_file.exists():
            try:
                pid = int(pid_file.read_text().strip())
                # After a crash/reboot this PID may belong to an unrelated program: only kill our own filter
                cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
                if (marker or str(CONFIG_DIR / f"{pid_file.stem}.conf")).encode() in cmdline:
                    os.kill(pid, signal.SIGTERM)
                    time.sleep(0.25)
            except Exception:
                pass
            try:
                pid_file.unlink()
            except Exception:
                pass

    def stop_output_dsp(self) -> None:
        with self._lock:
            self._stop_output_dsp()

    def _stop_output_dsp(self) -> None:
        # Only hand the default output back if we own it (the user may have picked another one in Plasma)
        owned_default = self.get_defaults()[0] == DSP_SINK_NODE
        if self._dsp_proc and self._dsp_proc.poll() is None:
            self._dsp_proc.terminate()
            try:
                self._dsp_proc.wait(timeout=2.0)
            except Exception:
                self._dsp_proc.kill()
        self._dsp_proc = None
        self._kill_pid_file(RUNTIME_DIR / "dsp_output.pid")
        self._dsp_node_id = None
        if owned_default:
            phys = self.settings.target_sink_name or HEADSET_SINK_NAME
            _run(["pactl", "set-default-sink", phys])
            self._move_all_streams_to_sink(phys)

    def start_output_dsp(self) -> bool:
        with self._lock:
            return self._start_output_dsp()

    def _start_output_dsp(self) -> bool:
        if not self.settings.dsp_enabled:
            self.stop_output_dsp()
            return False

        use_71 = bool(self.settings.spatial_enabled and self.settings.spatial_71_binaural)
        target = self.settings.target_sink_name or HEADSET_SINK_NAME

        # If already alive with same channel topology & target, just live-update params!
        existing_id = self.find_node_id(DSP_SINK_NODE)
        if existing_id and self._last_dsp_mode_71 == use_71 and self._last_dsp_target == target:
            self._dsp_node_id = existing_id
            self.push_live_dsp_params()
            return True

        # Keep the level set with the Plasma volume keys across restarts
        dsp_volume = (self._read_sink_volume(DSP_SINK_NODE) if existing_id else None) or 100
        self.stop_output_dsp()
        conf_path = self._generate_output_dsp_conf()
        log_path = RUNTIME_DIR / "dsp_output.log"
        log_f = open(log_path, "w", encoding="utf-8")
        self._dsp_proc = subprocess.Popen(
            ["pipewire", "-c", str(conf_path)],
            stdout=log_f,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        (RUNTIME_DIR / "dsp_output.pid").write_text(str(self._dsp_proc.pid), encoding="utf-8")
        self._last_dsp_mode_71 = use_71
        self._last_dsp_target = target

        # Wait up to 2.5s for PipeWire node registration
        for _ in range(25):
            time.sleep(0.1)
            nid = self.find_node_id(DSP_SINK_NODE)
            if nid:
                self._dsp_node_id = nid
                _run(["pactl", "set-default-sink", DSP_SINK_NODE])
                _run(["pactl", "set-sink-volume", DSP_SINK_NODE, f"{dsp_volume}%"])
                self._move_all_streams_to_sink(DSP_SINK_NODE)
                self.set_volume_and_balance(self.settings.volume, self.settings.balance)
                self.set_mute(self.settings.muted)
                return True
        return False

    def restart_output_dsp(self) -> bool:
        with self._lock:
            self._last_dsp_mode_71 = None
            self._last_dsp_target = None
            return self.start_output_dsp()

    def push_live_dsp_params(self) -> None:
        """Update ALL 10 EQ bands, preamp, and Dragonfly Spatial params LIVE in <5ms via pw-cli!"""
        with self._lock:
            self._push_live_dsp_params()

    def _push_live_dsp_params(self) -> None:
        if not self.settings.dsp_enabled:
            return
        use_71 = bool(self.settings.spatial_enabled and self.settings.spatial_71_binaural)
        if self._last_dsp_mode_71 is not None and self._last_dsp_mode_71 != use_71:
            self.restart_output_dsp()
            return

        if self._dsp_proc and self._dsp_proc.poll() is not None:
            self._dsp_node_id = None  # filter process died: the cached id is stale
        nid = self._dsp_node_id or self.find_node_id(DSP_SINK_NODE)
        if not nid:
            self.start_output_dsp()
            return
        self._dsp_node_id = nid

        gains = list(self.settings.eq_gains) if self.settings.eq_enabled else [0.0] * 10
        preamp = float(self.settings.preamp_db) if self.settings.eq_enabled else 0.0
        lfe_boost = float(self.settings.spatial_bass_lfe) if self.settings.spatial_enabled else 0.0
        lin_pre = round(10.0 ** (preamp / 20.0), 5)

        parts: List[str] = [
            f'"pre_L:Gain 1" {lin_pre:.5f}',
            f'"pre_R:Gain 1" {lin_pre:.5f}',
        ]
        for i in range(10):
            g = float(gains[i])
            if i in (0, 1) and lfe_boost:
                g = max(-12.0, min(12.0, g + lfe_boost))
            parts.append(f'"eq{i + 1}_L:Gain" {g:.2f}')
            parts.append(f'"eq{i + 1}_R:Gain" {g:.2f}')

        if self._has_dragonfly_early():
            parts.extend(f'"spatial:{k}" {v:.1f}' for k, v in self._spatial_controls().items())

        param_str = "{ params = [ " + " ".join(parts) + " ] }"
        _run(["pw-cli", "s", str(nid), "Props", param_str], timeout=2.0)

    # ------------------------------------------------------------------
    # Microphone (Fifine K658) Hardware Controls + Voice Chain
    # ------------------------------------------------------------------
    def get_fifine_card_index(self) -> Optional[int]:
        for p in sorted(Path("/proc/asound").glob("card[0-9]*")):
            usbid = (p / "usbid")
            if usbid.exists() and "3142:0658" in usbid.read_text(errors="ignore").lower():
                return int(re.sub(r"\D", "", p.name))
        return None

    def get_mic_status(self) -> Dict[str, object]:
        rc, out, _ = _run(["pactl", "get-source-volume", FIFINE_SOURCE_NAME])
        vol = 87
        if rc == 0:
            pcts = [int(x) for x in re.findall(r"(\d+)%", out)]
            if pcts:
                vol = pcts[0]
        rc2, out2, _ = _run(["pactl", "get-source-mute", FIFINE_SOURCE_NAME])
        muted = ("yes" in out2.lower() or "sim" in out2.lower()) if rc2 == 0 else False

        sidetone_on = False
        sidetone_pct = 50
        card = self.get_fifine_card_index()
        if card is not None:
            _, am, _ = _run(["amixer", "-c", str(card), "get", "Mic"])
            m_pb = re.search(r"Front Left: Playback \d+ \[(\d+)%\].*?\[(on|off)\]", am)
            if m_pb:
                sidetone_pct = int(m_pb.group(1))
                sidetone_on = (m_pb.group(2) == "on")

        return {
            "volume": vol,
            "muted": muted,
            "sidetone_on": sidetone_on,
            "sidetone_pct": sidetone_pct,
            "filter_active": self.find_node_id(MIC_SOURCE_NODE) is not None,
            "card_index": card,
        }

    def set_mic_volume(self, pct: int) -> None:
        pct = max(0, min(150, int(pct)))
        # Only the hardware source: the filtered source is fed by it, so setting both would attenuate twice
        _run(["pactl", "set-source-volume", FIFINE_SOURCE_NAME, f"{pct}%"])

    def set_mic_mute(self, muted: bool) -> None:
        val = "1" if muted else "0"
        _run(["pactl", "set-source-mute", FIFINE_SOURCE_NAME, val])
        if self.find_node_id(MIC_SOURCE_NODE):
            _run(["pactl", "set-source-mute", MIC_SOURCE_NODE, val])
        if self._monitor_id:
            _run(["wpctl", "set-mute", str(self._monitor_id), val])

    def set_mic_sidetone(self, enabled: bool, volume_pct: int) -> None:
        self.settings.mic_sidetone_enabled = enabled
        self.settings.mic_sidetone_volume = max(0, min(100, int(volume_pct)))
        card = self.get_fifine_card_index()
        if card is None:
            return
        state = "unmute" if enabled else "mute"
        _run(["amixer", "-c", str(card), "set", "Mic", "playback", f"{self.settings.mic_sidetone_volume}%", state])

    def _has_lsp(self) -> bool:
        return any((d / "lsp-plugins.lv2").is_dir() for d in (Path.home() / ".lv2", Path("/usr/lib/lv2")))

    def _ensure_voice_plugin(self) -> Path:
        """Return the voice denoiser plugin, compiling it when missing or older than its source."""
        lib = VOICE_PLUGIN_DIR / "voice_denoise.so"
        source = VOICE_PLUGIN_DIR / "voice_denoise.c"
        if not lib.exists() or lib.stat().st_mtime < source.stat().st_mtime:
            rc, _, err = _run([str(VOICE_PLUGIN_DIR / "build.sh")], timeout=30.0)
            if rc != 0:
                raise RuntimeError(f"não foi possível compilar o removedor de ruído: {err.strip()[-300:]}")
        return lib

    def _voice_controls(self) -> Dict[str, float]:
        """Every live control of the voice chain ("node:port" -> value). Ports are LADSPA names / LV2 symbols."""
        s = self.settings
        hpf = float(s.mic_hpf_freq) if s.mic_hpf_freq > 20 else 10.0  # 20 Hz = off
        controls = {
            # 4th-order Butterworth high-pass made of two biquads
            "hpf1:Freq": hpf,
            "hpf2:Freq": hpf,
            "denoise:Reduction (dB)": float(s.mic_nr_reduction),
            "denoise:Voice Gate (%)": float(s.mic_gate),
            "denoise:Gate Hold (ms)": float(s.mic_gate_hold),
            "denoise:Near Voice (dB)": float(s.mic_near_level),
            "low:Gain": float(s.mic_eq_low),
            "mud:Gain": float(s.mic_eq_mud),
            "presence:Gain": float(s.mic_eq_presence),
            "air:Gain": float(s.mic_eq_air),
        }
        if self._has_lsp():
            deess = s.mic_deess / 100.0
            comp = s.mic_comp / 100.0
            threshold, ratio = -16.0 - 14.0 * comp, 1.5 + 2.5 * comp
            # Give back about what a normal voice (peaks near -12 dBFS) loses to the compressor
            makeup = 0.6 * (-12.0 - threshold) * (1.0 - 1.0 / ratio) if comp else 0.0
            controls.update({
                "deess:enabled": 1.0 if deess else 0.0,
                "deess:thresh": _db_to_lin(-24.0 - 20.0 * deess),
                "deess:ratio": 2.0 + 4.0 * deess,
                "comp:enabled": 1.0 if comp else 0.0,
                "comp:al": _db_to_lin(threshold),
                "comp:cr": ratio,
                "limit:g_in": _db_to_lin(makeup + float(s.mic_output_gain)),
            })
        else:
            controls["gain:Gain 1"] = _db_to_lin(float(s.mic_output_gain))
        return controls

    def _generate_mic_filter_conf(self) -> Path:
        """High-pass -> neural denoiser + voice gate -> voice EQ -> de-esser -> compressor -> limiter."""
        plugin = self._ensure_voice_plugin()
        stages = [
            ("hpf1", "type = builtin label = bq_highpass", {"Q": 0.541}),
            ("hpf2", "type = builtin label = bq_highpass", {"Q": 1.307}),
            ("denoise", f'type = ladspa plugin = "{plugin}" label = hc_voice_denoise', {}),
            ("low", "type = builtin label = bq_lowshelf", {"Freq": 160.0, "Q": 0.707}),
            ("mud", "type = builtin label = bq_peaking", {"Freq": 320.0, "Q": 1.0}),
            ("presence", "type = builtin label = bq_peaking", {"Freq": 4200.0, "Q": 0.8}),
            ("air", "type = builtin label = bq_highshelf", {"Freq": 9500.0, "Q": 0.707}),
        ]
        if self._has_lsp():
            stages += [
                ("deess", f'type = lv2 plugin = "{LSP_URI}deesser_mono"', {"att": 2.0, "rel": 40.0}),
                ("comp", f'type = lv2 plugin = "{LSP_URI}compressor_mono"', {"at": 8.0, "rt": 120.0, "kn": 0.355}),
                # "boost"/"alr" would raise the level by themselves; the ceiling is -1.5 dBFS
                ("limit", f'type = lv2 plugin = "{LSP_URI}limiter_mono"',
                 {"th": _db_to_lin(-1.5), "boost": 0.0, "alr": 0.0, "lk": 3.0, "at": 2.0, "rt": 10.0}),
            ]
        else:
            stages.append(("gain", "type = builtin label = mixer", {}))

        live: Dict[str, Dict[str, float]] = {}
        for key, value in self._voice_controls().items():
            node, port = key.split(":", 1)
            live.setdefault(node, {})[port] = value

        def ports(name: str, kind: str) -> Tuple[str, str]:
            if "ladspa" in kind:
                return f"{name}:Input", f"{name}:Output"
            if "lv2" in kind:
                return f"{name}:in", f"{name}:out"
            return (f"{name}:In 1" if "mixer" in kind else f"{name}:In"), f"{name}:Out"

        nodes, links, previous = [], [], ""
        for name, kind, fixed in stages:
            control = " ".join(f'"{k}" = {v:.5f}' for k, v in {**fixed, **live.get(name, {})}.items())
            nodes.append(f"                    {{ name = {name} {kind} control = {{ {control} }} }}")
            port_in, port_out = ports(name, kind)
            if previous:
                links.append(f'                    {{ output = "{previous}" input = "{port_in}" }}')
            previous = port_out

        conf_text = f"""# Auto-generated by Headset Controller (voice chain for Fifine K658)
context.properties = {{
    log.level = 1
}}
context.spa-libs = {{
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}}
context.modules = [
    {{ name = libpipewire-module-rt args = {{ rt.prio = 83 }} flags = [ ifexists nofail ] }}
    {{ name = libpipewire-module-protocol-native }}
    {{ name = libpipewire-module-client-node }}
    {{ name = libpipewire-module-adapter }}
    {{ name = libpipewire-module-filter-chain
        args = {{
            node.description = "Fifine K658 (Voz Tratada)"
            media.name       = "Fifine K658 (Voz Tratada)"
            audio.rate       = 48000
            filter.graph = {{
                nodes = [
{chr(10).join(nodes)}
                ]
                links = [
{chr(10).join(links)}
                ]
                inputs  = [ "hpf1:In" ]
                outputs = [ "{previous}" ]
            }}
            capture.props = {{
                node.name      = "{MIC_CAPTURE_NODE}"
                target.object  = "{FIFINE_SOURCE_NAME}"
                node.passive   = true
                audio.channels = 1
                audio.position = [ MONO ]
                state.restore-props  = false
                state.restore-target = false
            }}
            playback.props = {{
                node.name      = "{MIC_SOURCE_NODE}"
                media.class    = Audio/Source
                audio.channels = 1
                audio.position = [ MONO ]
                priority.session = 1600
            }}
        }}
    }}
]
"""
        conf_path = CONFIG_DIR / "dsp_mic.conf"
        conf_path.write_text(conf_text, encoding="utf-8")
        return conf_path

    def push_live_mic_params(self) -> None:
        """Apply every voice chain control without interrupting the microphone."""
        with self._lock:
            nid = self.find_node_id(MIC_CAPTURE_NODE) if self.settings.mic_filter_enabled else None
            if nid:
                params = " ".join(f'"{k}" {v:.5f}' for k, v in self._voice_controls().items())
                _run(["pw-cli", "s", str(nid), "Props", f"{{ params = [ {params} ] }}"], timeout=2.0)

    def stop_mic_filter(self) -> None:
        with self._lock:
            self._stop_mic_filter()

    def _stop_mic_filter(self) -> None:
        owned_default = self.get_defaults()[1] == MIC_SOURCE_NODE
        if self._mic_proc and self._mic_proc.poll() is None:
            self._mic_proc.terminate()
            try:
                self._mic_proc.wait(timeout=2.0)
            except Exception:
                self._mic_proc.kill()
        self._mic_proc = None
        self._kill_pid_file(RUNTIME_DIR / "dsp_mic.pid")
        if owned_default:
            _run(["pactl", "set-default-source", FIFINE_SOURCE_NAME])

    def start_mic_filter(self) -> bool:
        with self._lock:
            try:
                return self._start_mic_filter()
            finally:
                self.sync_voice_monitor()  # its source node was just replaced

    def _start_mic_filter(self) -> bool:
        if not self.settings.mic_filter_enabled:
            self.stop_mic_filter()
            return False
        self.stop_mic_filter()
        conf_path = self._generate_mic_filter_conf()
        log_f = open(RUNTIME_DIR / "dsp_mic.log", "w", encoding="utf-8")
        self._mic_proc = subprocess.Popen(
            ["pipewire", "-c", str(conf_path)],
            stdout=log_f,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        (RUNTIME_DIR / "dsp_mic.pid").write_text(str(self._mic_proc.pid), encoding="utf-8")
        for _ in range(25):
            time.sleep(0.1)
            if self.find_node_id(MIC_SOURCE_NODE):
                _run(["pactl", "set-default-source", MIC_SOURCE_NODE])
                _run(["pactl", "set-source-volume", MIC_SOURCE_NODE, "100%"])
                return True
        return False

    # ------------------------------------------------------------------
    # Voice monitor: hear your own voice on the headphones
    # ------------------------------------------------------------------
    def stop_voice_monitor(self) -> None:
        with self._lock:
            if self._monitor_proc and self._monitor_proc.poll() is None:
                self._monitor_proc.terminate()
                try:
                    self._monitor_proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    self._monitor_proc.kill()
            self._monitor_proc = self._monitor_id = None
            self._kill_pid_file(RUNTIME_DIR / "monitor.pid", marker=MONITOR_NODE)

    def sync_voice_monitor(self) -> bool:
        """(Re)start the monitor according to the settings. Returns True when it is running."""
        with self._lock:
            self.stop_voice_monitor()
            s = self.settings
            if not s.mic_monitor_enabled:
                return False
            treated = s.mic_monitor_treated and self.find_node_id(MIC_SOURCE_NODE)
            source = MIC_SOURCE_NODE if treated else FIFINE_SOURCE_NAME
            # Straight to the device: the 7.1/EQ engine would add delay and room effect to the own voice
            sink = s.target_sink_name or HEADSET_SINK_NAME
            common = "node.latency = 256/48000 state.restore-props = false state.restore-target = false"
            self._monitor_proc = subprocess.Popen(
                [
                    "pw-loopback", "-n", MONITOR_NODE, "-c", "1", "-m", "[ MONO ]",
                    "--capture-props", f'{{ node.name = "{MONITOR_NODE}_in" target.object = "{source}" {common} }}',
                    "--playback-props", f'{{ node.name = "{MONITOR_NODE}" target.object = "{sink}" {common} }}',
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            (RUNTIME_DIR / "monitor.pid").write_text(str(self._monitor_proc.pid), encoding="utf-8")
            for _ in range(20):
                time.sleep(0.05)
                self._monitor_id = self.find_node_id(MONITOR_NODE)
                if self._monitor_id:
                    self.set_voice_monitor_volume(s.mic_monitor_volume)
                    return True
            return False

    def set_voice_monitor_volume(self, volume_pct: int) -> None:
        self.settings.mic_monitor_volume = max(0, min(150, int(volume_pct)))
        if self._monitor_id:
            _run(["wpctl", "set-volume", str(self._monitor_id), f"{self.settings.mic_monitor_volume}%"])

    # ------------------------------------------------------------------
    # Anti-Stutter, Buffer Quantum, Ardour Cleanup & 1-Click Audio Rescue
    # ------------------------------------------------------------------
    def enforce_stable_headset_profile(self) -> str:
        """Lock GeneralPlus USB headset to Stereo Output ONLY (kills broken mono input!)."""
        rc, _, err = _run(["pactl", "set-card-profile", HEADSET_CARD_NAME, "output:analog-stereo"])
        if rc == 0:
            return "Perfil estável aplicado: Saída Estéreo Analógico (entrada mono defeituosa desativada)."
        return f"Aviso ao ajustar perfil: {err.strip()}"

    def force_quantum(self, quantum: int) -> Tuple[int, str]:
        rc, _, err = _run(["pw-metadata", "-n", "settings", "0", "clock.force-quantum", str(int(quantum))])
        return rc, err

    def read_forced_quantum(self) -> int:
        _, out, _ = _run(["pw-metadata", "-n", "settings", "0", "clock.force-quantum"])
        m = re.search(r"clock\.force-quantum' value:'(\d+)'", out)
        return int(m.group(1)) if m else 0

    def set_buffer_quantum(self, quantum: int) -> str:
        self.settings.buffer_quantum = int(quantum)
        rc, err = self.force_quantum(quantum)
        if rc == 0:
            return f"Buffer PipeWire definido para {quantum} samples." if quantum > 0 else "Buffer PipeWire em modo Automático."
        return f"Erro ao ajustar buffer: {err.strip()}"

    def clean_ardour_usb_inputs(self) -> str:
        """Unlink physical USB microphone/capture ports from Ardour playback tracks & monitor to prevent clock conflicts.

        In studio mode the Fifine stays linked to the tracks: that link is the recording.
        """
        keep = f"{FIFINE_SOURCE_NAME}:" if self.settings.studio_enabled else None
        _, out, _ = _run(["pw-link", "-l"])
        unlinked = 0
        cur_src = ""
        for line in out.splitlines():
            if not line.startswith(" "):
                cur_src = line.strip()
            elif "|->" in line and "ardour:" in line:
                dst = line.split("|->", 1)[1].strip()
                if keep and cur_src.startswith(keep) and "/audio_in" in dst:
                    continue
                if "alsa_input." in cur_src and (
                    "physical_audio_input_monitor_enable" in dst or "/audio_in" in dst
                ):
                    rc, _, _ = _run(["pw-link", "-d", cur_src, dst])
                    if rc == 0:
                        unlinked += 1
        # Also ensure Ardour Master is linked directly to physical headset
        _run(["pw-link", "ardour:Master/audio_out 1", f"{HEADSET_SINK_NAME}:playback_FL"])
        _run(["pw-link", "ardour:Master/audio_out 2", f"{HEADSET_SINK_NAME}:playback_FR"])
        return (
            f"Limpeza concluída: {unlinked} conexão(ões) USB conflitante(s) removida(s) do Ardour e Master ligado ao Headset."
        )

    # ------------------------------------------------------------------
    # Studio mode (recording in Ardour)
    # ------------------------------------------------------------------
    def enter_studio(self) -> StudioStatus:
        """Neutral sound, short buffer and the untreated microphone in Ardour."""
        with self._lock:
            if not self.settings.studio_enabled:
                self.settings.enter_studio(self.read_forced_quantum(), int(self.get_mic_status()["volume"]))
                self.settings.save()
            self.force_quantum(STUDIO_QUANTUM)
            self._push_live_dsp_params()
            return self.check_studio()

    def leave_studio(self, push: bool = True) -> None:
        with self._lock:
            back = self.settings.leave_studio()
            self.settings.save()
            if "force_quantum" in back:
                self.force_quantum(int(back["force_quantum"]))
            if "mic_volume" in back:
                self.set_mic_volume(int(back["mic_volume"]))
            if push:
                self._push_live_dsp_params()

    def check_studio(self) -> StudioStatus:
        """Look at Ardour's inputs and, in studio mode, swap the treated microphone for the direct one."""
        status = StudioStatus()
        _, ports, _ = _run(["pw-link", "-i"])
        status.ardour_open = any(p.startswith("ardour:") for p in ports.splitlines())
        if not status.ardour_open:
            return status
        _, links, _ = _run(["pw-link", "-l"])
        source = ""
        for line in links.splitlines():
            if not line.startswith(" "):
                source = line.strip()
                continue
            if "|->" not in line:
                continue
            target = line.split("|->", 1)[1].strip()
            m = re.match(r"ardour:(.+)/audio_in \d+$", target)
            if not m or m.group(1) in ("Master", "Monitor"):
                continue
            track = m.group(1)
            if source.startswith(f"{FIFINE_SOURCE_NAME}:"):
                status.direct.add(track)
            elif source.startswith(f"{MIC_SOURCE_NODE}:"):
                raw = f"{FIFINE_SOURCE_NAME}:capture_FL"
                if self.settings.studio_enabled and self._swap_link(source, raw, target):
                    status.direct.add(track)
                    status.swapped.add(track)
                else:
                    status.treated.add(track)
        status.quantum = self._ardour_quantum()
        return status

    @staticmethod
    def _swap_link(old: str, new: str, target: str) -> bool:
        """Link the new source before dropping the old one, so a failure never leaves the track without input."""
        rc, _, err = _run(["pw-link", new, target])
        if rc != 0 and "exist" not in err.lower():
            return False
        _run(["pw-link", "-d", old, target])
        return True

    @staticmethod
    def _ardour_quantum() -> int:
        """Ardour may ask PipeWire for a buffer size of its own, so read the one really in use."""
        _, out, _ = _run(["timeout", "2.2", "pw-top", "-b", "-n", "2"], timeout=3.5)
        driver = 0
        for line in out.split("S   ID  QUANT")[-1].splitlines():
            parts = line.split()
            if len(parts) < 9 or not parts[2].isdigit():
                continue
            if not re.search(r"\s[+=]\s", line):  # followers are marked with + or =
                driver = int(parts[2])
            if parts[-1] == "ardour":
                return driver
        return 0

    def unlock_and_reset_audio(self) -> str:
        """1-Click rescue when GeneralPlus USB ALSA enters Broken Pipe / Bad FD state."""
        logs: List[str] = []
        # 1. Cycle profile off -> output:analog-stereo to reset ALSA PCM handle cleanly
        _run(["pactl", "set-card-profile", HEADSET_CARD_NAME, "off"])
        time.sleep(0.5)
        rc, _, _ = _run(["pactl", "set-card-profile", HEADSET_CARD_NAME, "output:analog-stereo"])
        time.sleep(0.6)
        logs.append("Headset reiniciado no perfil Saída Estéreo Analógico." if rc == 0 else "Perfil aplicado com aviso.")

        # 2. Unmute ALSA hardware Speaker on GeneralPlus card
        for p in Path("/proc/asound").glob("card[0-9]*"):
            u = p / "usbid"
            if u.exists() and "1b3f:2008" in u.read_text(errors="ignore").lower():
                cidx = re.sub(r"\D", "", p.name)
                _run(["amixer", "-c", cidx, "set", "Speaker", "unmute", "90%"])
                break

        # 3. Clean Ardour USB conflicts
        logs.append(self.clean_ardour_usb_inputs())

        # 4. Restart DSP if enabled, else set physical sink default
        if self.settings.dsp_enabled:
            ok = self.restart_output_dsp()
            logs.append("Motor EQ/Espacial reconectado." if ok else "Falha ao reconectar motor EQ.")
        else:
            _run(["pactl", "set-default-sink", self.settings.target_sink_name or HEADSET_SINK_NAME])

        # 5. Restore volume & unmute
        self.set_mute(False)
        self.set_volume_and_balance(self.settings.volume, self.settings.balance)
        return " ".join(logs)

    def get_live_diagnostics(self) -> LiveDiagnostics:
        diag = LiveDiagnostics(raw_lines=[])
        _, meta, _ = _run(["pw-metadata", "-n", "settings"])
        for line in meta.splitlines():
            if "clock.rate" in line:
                m = re.search(r"value:'([^']+)'", line)
                if m:
                    diag.sample_rate = m.group(1)
            elif "clock.quantum" in line and "min" not in line and "max" not in line and "force" not in line:
                m = re.search(r"value:'([^']+)'", line)
                if m:
                    diag.quantum = m.group(1)
            elif "clock.force-quantum" in line:
                m = re.search(r"value:'([^']+)'", line)
                if m:
                    diag.force_quantum = m.group(1)

        # Quick pw-top snapshot (2 iterations)
        _, ptop, _ = _run(["timeout", "2.2", "pw-top", "-b", "-n", "2"], timeout=3.5)
        blocks = ptop.split("S   ID  QUANT")
        last_block = blocks[-1] if len(blocks) > 1 else ptop
        for line in last_block.splitlines():
            s = line.strip()
            if not s or s.startswith("ID"):
                continue
            parts = s.split()
            if len(parts) < 9:
                continue
            state_ch = parts[0]
            quant = parts[2]
            err_str = parts[8] if parts[8].isdigit() else "0"
            err_val = int(err_str)
            if state_ch == "R" and quant.isdigit() and int(quant) > 0 and "+" not in s:
                diag.active_driver = parts[-1]
            if "GeneralPlus" in s and "alsa_output" in s:
                diag.headset_state = f"{state_ch} ({quant} @ {parts[3]} Hz)" if quant != "0" else f"{state_ch} (Suspenso/Inativo)"
                diag.headset_errors = err_val
                diag.raw_lines.append(s)
            elif "ardour" in s.lower():
                diag.ardour_running = True
                diag.ardour_errors = err_val
                try:
                    bq = float(parts[7].replace(",", "."))
                    diag.ardour_dsp_pct = round(bq * 100.0, 1)
                except Exception:
                    pass
                diag.raw_lines.append(s)
            elif "headset_ctrl_" in s or "FIFINE" in s:
                diag.raw_lines.append(s)

        _, jout, _ = _run(["journalctl", "--user", "-u", "pipewire", "--since", "30 seconds ago", "--no-pager"])
        err_lines = [l for l in jout.splitlines() if any(k in l.lower() for k in ["pipe quebrado", "broken pipe", "resync", "bad file", "mal estado"])]
        diag.recent_pipewire_errors = len(err_lines)

        _, cards_out, _ = _run(["pactl", "list", "cards"])
        in_gp = False
        for line in cards_out.splitlines():
            if HEADSET_CARD_NAME in line:
                in_gp = True
            elif in_gp and line.strip().startswith("Active Profile:"):
                diag.headset_profile = line.split(":", 1)[1].strip()
                break
            elif in_gp and line.startswith("Card #"):
                break

        diag.dsp_active = self.find_node_id(DSP_SINK_NODE) is not None
        diag.mic_filter_active = self.find_node_id(MIC_SOURCE_NODE) is not None
        return diag

    # ------------------------------------------------------------------
    # Pleasant Studio Sound Test (L, R, Center, 7.1 Surround Sweep)
    # ------------------------------------------------------------------
    def play_test_sound(self, mode: str = "lr") -> None:
        """Play a smooth non-harsh musical chord chime in L/R or 7.1 Surround via pw-cat."""
        sr = 48000
        tmp = Path(tempfile.gettempdir()) / f"headset_ctrl_test_{mode}.wav"

        def tone(freq: float, dur: float, amp: float = 0.22) -> List[float]:
            n = int(sr * dur)
            out = []
            for i in range(n):
                t = i / sr
                env = min(1.0, t / 0.02) * math.exp(-t * 4.5)
                s = (math.sin(2 * math.pi * freq * t) + 0.3 * math.sin(4 * math.pi * freq * t)) * env * amp
                out.append(s)
            return out

        if mode == "surround71" and self.settings.spatial_enabled and self.settings.spatial_71_binaural:
            # 8-channel sequential chime around all 7.1 speakers: FL, FC, FR, SR, RR, RL, SL, LFE
            order = [0, 2, 1, 7, 5, 4, 6, 3]
            freqs = [330, 392, 440, 494, 523, 440, 392, 95]
            ch_len = int(sr * 0.42)
            total = ch_len * len(order)
            data = [[0.0] * 8 for _ in range(total)]
            for idx, (ch_i, fr) in enumerate(zip(order, freqs)):
                sig = tone(fr, 0.38, 0.28 if ch_i != 3 else 0.35)
                off = idx * ch_len
                for k, v in enumerate(sig):
                    if off + k < total:
                        data[off + k][ch_i] = v
            with wave.open(str(tmp), "wb") as wf:
                wf.setnchannels(8)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                raw = bytearray()
                for row in data:
                    for v in row:
                        raw.extend(struct.pack("<h", int(max(-1.0, min(1.0, v)) * 32767)))
                wf.writeframes(bytes(raw))
            target = DSP_SINK_NODE
        else:
            # Stereo chime: Left, Right, or Both
            sig_l = tone(440.0, 0.45)
            sig_r = tone(554.37, 0.45)
            gap = [0.0] * int(sr * 0.12)
            frames = bytearray()
            if mode == "left":
                pairs = [(v, 0.0) for v in sig_l]
            elif mode == "right":
                pairs = [(0.0, v) for v in sig_r]
            else:
                pairs = [(v, 0.0) for v in sig_l] + [(0.0, 0.0) for _ in gap] + [(0.0, v) for v in sig_r]
            for l, r in pairs:
                frames.extend(struct.pack("<hh", int(l * 32767), int(r * 32767)))
            with wave.open(str(tmp), "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(bytes(frames))
            target = self.get_active_output_sink_name()

        subprocess.Popen(
            ["pw-cat", "--playback", f"--target={target}", str(tmp)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
