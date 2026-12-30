"""Hardware, USB, ALSA, and Linux kernel audio driver diagnostics."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


@dataclass
class AudioDeviceDriverInfo:
    card_index: int
    card_id: str
    role: str  # "Microfone", "Headset / Saída USB", "HDMI / GPU", "Áudio Interno"
    product_name: str
    manufacturer: str
    usb_id: str
    usb_bus_dev: str
    usb_controller: str
    usb_speed: str
    kernel_driver: str
    driver_details: str
    alsa_card_name: str
    active_profile: str
    playback_specs: str
    capture_specs: str
    mixer_summary: List[str] = field(default_factory=list)


def _run(cmd: List[str], timeout: float = 3.0) -> str:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return res.stdout or ""
    except Exception:
        return ""


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        return ""


def _parse_stream0(text: str) -> tuple[str, str]:
    playback, capture = [], []
    section = None
    fmt = chans = rates = ep = ""

    def flush() -> None:
        nonlocal fmt, chans, rates, ep
        if not (fmt or chans or rates):
            return
        desc = f"{chans}ch | {fmt} | {rates} Hz"
        if ep:
            desc += f" ({ep})"
        if section == "playback":
            playback.append(desc)
        elif section == "capture":
            capture.append(desc)
        fmt = chans = rates = ep = ""

    for line in text.splitlines():
        s = line.strip()
        if s.startswith("Playback:"):
            flush()
            section = "playback"
        elif s.startswith("Capture:"):
            flush()
            section = "capture"
        elif s.startswith("Altset"):
            flush()
        elif s.startswith("Format:"):
            fmt = s.split(":", 1)[1].strip()
        elif s.startswith("Channels:"):
            chans = s.split(":", 1)[1].strip()
        elif s.startswith("Rates:"):
            rates = s.split(":", 1)[1].strip()
        elif s.startswith("Endpoint:"):
            m = re.search(r"\((SYNC|ASYNC|ADAPTIVE|NONE)\)", s)
            if m:
                ep = m.group(1)
    flush()
    return (
        " / ".join(dict.fromkeys(playback)) or "Sem saída",
        " / ".join(dict.fromkeys(capture)) or "Sem captura",
    )


def _get_active_profiles_by_card_num() -> Dict[int, tuple[str, str]]:
    """Return {alsa_card_num: (pactl_card_name, active_profile_label)}."""
    out = _run(["pactl", "list", "cards"])
    result: Dict[int, tuple[str, str]] = {}
    cur_name = ""
    cur_alsa_card: Optional[int] = None
    cur_profile = ""
    profiles_map: Dict[str, str] = {}
    in_profiles = False

    def commit() -> None:
        if cur_alsa_card is not None:
            pretty = profiles_map.get(cur_profile, cur_profile)
            result[cur_alsa_card] = (cur_name, pretty)

    for line in out.splitlines():
        if line.startswith("Card #"):
            commit()
            cur_name = ""
            cur_alsa_card = None
            cur_profile = ""
            profiles_map = {}
            in_profiles = False
        elif line.strip().startswith("Name:"):
            cur_name = line.split(":", 1)[1].strip()
        elif "alsa.card =" in line:
            m = re.search(r'"(\d+)"', line)
            if m:
                cur_alsa_card = int(m.group(1))
        elif line.strip() == "Profiles:":
            in_profiles = True
        elif line.strip().startswith("Active Profile:"):
            in_profiles = False
            cur_profile = line.split(":", 1)[1].strip()
        elif line.strip() == "Ports:":
            in_profiles = False
        elif in_profiles and ":" in line:
            # e.g. output:analog-stereo: Saída Estéreo analógico (sinks: 1, ...)
            s = line.strip()
            parts = s.split(": ", 1)
            if len(parts) == 2:
                profiles_map[parts[0]] = parts[1].split(" (sinks:")[0].strip()
    commit()
    return result


def _parse_amixer_summary(card_idx: int) -> List[str]:
    out = _run(["amixer", "-c", str(card_idx)])
    summary: List[str] = []
    cur = ""
    for line in out.splitlines():
        if line.startswith("Simple mixer control"):
            m = re.search(r"'([^']+)'", line)
            cur = m.group(1) if m else line
        elif cur and ("Playback" in line or "Capture" in line) and "[" in line:
            summary.append(f"{cur}: {line.strip()}")
    return summary[:8]


def _get_modinfo_desc(driver: str) -> str:
    if not driver or driver == "Desconhecido":
        return "Driver padrão do kernel"
    mod = driver.replace("-", "_")
    out = _run(["modinfo", "-F", "description", mod])
    ver = _run(["uname", "-r"]).strip()
    desc = out.strip().splitlines()[0] if out.strip() else "Driver nativo do kernel Linux"
    return f"{desc} (Kernel {ver})"


def scan_audio_drivers() -> tuple[List[AudioDeviceDriverInfo], List[str]]:
    """Scan all ALSA/USB sound cards and detect USB hub sharing warnings."""
    devices: List[AudioDeviceDriverInfo] = []
    warnings: List[str] = []

    lsusb_out = _run(["lsusb"])
    lsusb_map: Dict[str, str] = {}
    for line in lsusb_out.splitlines():
        m = re.search(r"ID\s+([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\s+(.*)", line)
        if m:
            lsusb_map[m.group(1).lower()] = m.group(2).strip()

    profiles_by_card = _get_active_profiles_by_card_num()
    asound = Path("/proc/asound")
    card_dirs = sorted(
        [p for p in asound.glob("card[0-9]*") if p.is_dir()],
        key=lambda p: int(re.sub(r"\D", "", p.name) or "0"),
    )

    usb_controllers: Dict[str, List[str]] = {}

    for cdir in card_dirs:
        idx = int(re.sub(r"\D", "", cdir.name))
        card_id = _read_text(cdir / "id")
        usbid = _read_text(cdir / "usbid").lower()
        usbbus = _read_text(cdir / "usbbus")
        stream0 = _read_text(cdir / "stream0")

        sys_dev = Path(f"/sys/class/sound/card{idx}/device")
        driver_link = sys_dev / "driver"
        kernel_driver = os.path.basename(os.path.realpath(driver_link)) if driver_link.exists() else "Desconhecido"

        usb_controller = "PCI / Interno"
        usb_speed = "PCI"
        manufacturer = ""
        product_name = lsusb_map.get(usbid, "")

        if usbid:
            real_sys = os.path.realpath(sys_dev)
            # Walk up to find USB device directory with idVendor
            cur = Path(real_sys)
            for _ in range(5):
                if (cur / "idVendor").exists():
                    manufacturer = _read_text(cur / "manufacturer")
                    prod = _read_text(cur / "product")
                    if prod:
                        product_name = prod
                    spd = _read_text(cur / "speed")
                    if spd:
                        usb_speed = f"USB {spd} Mbps"
                    break
                cur = cur.parent
            m_ctrl = re.search(r"(0000:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-9])", real_sys)
            if m_ctrl:
                usb_controller = m_ctrl.group(1)
            playback_specs, capture_specs = _parse_stream0(stream0)
        else:
            if not product_name:
                product_name = card_id
            playback_specs, capture_specs = ("ALSA HDA / Digital", "ALSA HDA")

        # Determine friendly role
        low_all = f"{product_name} {manufacturer} {card_id}".lower()
        if "fifine" in low_all or "microphone" in low_all or "k658" in low_all:
            role = "Microfone USB"
        elif "generalplus" in low_all or (usbid == "1b3f:2008") or "usb audio" in low_all:
            role = "Headset USB"
        elif "hdmi" in low_all:
            role = "Monitor HDMI / GPU"
        else:
            role = "Áudio Interno (Placa-Mãe)"

        if usbid and usb_controller != "PCI / Interno":
            usb_controllers.setdefault(usb_controller, []).append(f"{role} ({product_name or usbid})")

        pactl_name, active_profile = profiles_by_card.get(idx, ("", "Indisponível / Off"))
        mixer_summary = _parse_amixer_summary(idx) if usbid else []

        devices.append(
            AudioDeviceDriverInfo(
                card_index=idx,
                card_id=card_id,
                role=role,
                product_name=product_name or card_id,
                manufacturer=manufacturer or ("USB Audio Class" if usbid else "PCI/HDA"),
                usb_id=usbid or "PCI",
                usb_bus_dev=usbbus or f"card{idx}",
                usb_controller=usb_controller,
                usb_speed=usb_speed,
                kernel_driver=kernel_driver,
                driver_details=_get_modinfo_desc(kernel_driver),
                alsa_card_name=pactl_name or f"card{idx}",
                active_profile=active_profile,
                playback_specs=playback_specs,
                capture_specs=capture_specs,
                mixer_summary=mixer_summary,
            )
        )

    # Sort so Microphone & Headset appear right at the top
    priority = {"Microfone USB": 0, "Headset USB": 1, "Monitor HDMI / GPU": 2, "Áudio Interno (Placa-Mãe)": 3}
    devices.sort(key=lambda d: (priority.get(d.role, 9), d.card_index))

    for ctrl, devs in usb_controllers.items():
        if len(devs) >= 2:
            warnings.append(
                f"Atenção de Hardware USB: {', '.join(devs)} compartilham a mesma controladora USB ({ctrl}). "
                "Se notar estalos sob carga pesada, plugue o Headset USB em uma porta USB traseira de outra controladora (ex.: USB 3.0 azul)."
            )

    return devices, warnings
