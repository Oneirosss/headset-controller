"""Voice chain panel: noise removal, voice EQ, dynamics, live meters and A/B voice test."""

from __future__ import annotations

from statistics import median
from typing import Callable, Dict, List, NamedTuple, Optional

from PyQt5.QtCore import QRectF, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QLinearGradient, QPainter
from PyQt5.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ..mic_monitor import FLOOR_DB, LevelReader, TakePlayer
from ..pipewire_engine import FIFINE_SOURCE_NAME, MIC_SOURCE_NODE, PipeWireEngine
from ..state import AppSettings, MIC_PRESETS

TAKE_SECONDS = 6
CALIBRATION_SECONDS = 6
NEAR_MARGIN_DB = 10  # the gate opens this far below the user's own voice
CUSTOM_PRESET = "Personalizado"


class Control(NamedTuple):
    field: str  # AppSettings field without the "mic_" prefix
    label: str
    low: int
    high: int
    scale: int  # slider steps per unit
    unit: str
    tip: str
    off_text: str = ""  # shown at the minimum when it means "off"


CLEANING: List[Control] = [
    Control("nr_reduction", "Redução de ruído (IA)", 0, 60, 1, " dB",
            "Quanto o ruído de fundo é abaixado, inclusive enquanto você fala.", "Desligada"),
    Control("gate", "Silêncio entre falas", 0, 95, 1, "%",
            "Corta o som quando a IA não detecta voz. Mais alto corta teclado e cliques; "
            "se engolir palavras, diminua.", "Desligado"),
    Control("gate_hold", "Espera antes de cortar", 50, 1000, 1, " ms",
            "Tempo que o microfone continua aberto depois que você para de falar."),
    Control("hpf_freq", "Corte de graves", 20, 200, 1, " Hz",
            "Remove tudo abaixo desta frequência: vibração da mesa, vento e sopro.", "Desligado"),
    Control("near_level", "Só a minha voz", -70, -15, 1, " dB",
            "Silencia vozes mais fracas que este nível (outras pessoas, TV). É a linha amarela no medidor "
            "de entrada: a sua voz deve passar dela. Se cortar você, diminua.", "Desligado"),
]
VOICE: List[Control] = [
    Control("eq_low", "Corpo da voz", -60, 60, 10, " dB", "Graves em torno de 160 Hz: voz mais cheia ou mais fina."),
    Control("eq_mud", "Voz abafada", -60, 60, 10, " dB", "Médios em torno de 320 Hz: diminua se a voz soar abafada."),
    Control("eq_presence", "Clareza", -60, 60, 10, " dB", "Em torno de 4 kHz: deixa as palavras mais inteligíveis."),
    Control("eq_air", "Brilho", -60, 60, 10, " dB", "Acima de 9,5 kHz: sensação de ar e detalhe."),
    Control("deess", "Suavizar \"S\" e \"X\"", 0, 100, 1, "%", "De-esser: reduz só os sons sibilantes.", "Desligado"),
    Control("comp", "Compressor", 0, 100, 1, "%",
            "Volume constante: aproxima a voz baixa da voz alta.", "Desligado"),
    Control("output_gain", "Ganho de saída", -120, 180, 10, " dB",
            "Volume final. Um limitador impede que a voz estoure."),
]


class LevelMeter(QWidget):
    """Horizontal dBFS meter with peak hold and the recommended speaking zone."""

    MIN_DB = -60.0

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        self._title = title
        self._rms = self._peak = self._hold = FLOOR_DB
        self._active = False
        self._marker = FLOOR_DB
        self.setMinimumHeight(26)

    def set_level(self, rms: float, peak: float) -> None:
        self._active = True
        self._rms = max(rms, self._rms - 3.0)  # quick rise, smooth fall
        self._peak = peak
        self._hold = max(peak, self._hold - 0.8)
        self.update()

    def set_marker(self, db: float) -> None:
        self._marker = db
        self.update()

    def clear(self) -> None:
        self._active = False
        self._rms = self._peak = self._hold = FLOOR_DB
        self.update()

    def _x(self, db: float, bar: QRectF) -> float:
        return bar.left() + bar.width() * min(1.0, max(0.0, 1.0 - db / self.MIN_DB))

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(QFont("Noto Sans", 9))
        p.setPen(QColor("#CBD5E1"))
        p.drawText(QRectF(0, 0, 66, self.height()), int(Qt.AlignVCenter | Qt.AlignLeft), self._title)
        bar = QRectF(70, 6, self.width() - 150, self.height() - 12)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#0B0F17"))
        p.drawRoundedRect(bar, 5, 5)
        p.setBrush(QColor(52, 211, 153, 38))  # ideal zone for speech peaks
        p.drawRect(QRectF(self._x(-18, bar), bar.top(), self._x(-6, bar) - self._x(-18, bar), bar.height()))
        if self._active:
            grad = QLinearGradient(bar.left(), 0, bar.right(), 0)
            for pos, color in ((0.0, "#0284C7"), (0.70, "#34D399"), (0.90, "#FBBF24"), (1.0, "#EF4444")):
                grad.setColorAt(pos, QColor(color))
            p.setBrush(grad)
            p.drawRoundedRect(QRectF(bar.left(), bar.top(), self._x(self._rms, bar) - bar.left(), bar.height()), 5, 5)
            if self._hold > self.MIN_DB:
                p.setBrush(QColor("#EF4444" if self._hold > -1.0 else "#F8FAFC"))
                p.drawRect(QRectF(min(self._x(self._hold, bar), bar.right() - 2), bar.top(), 2, bar.height()))
        if self._marker > self.MIN_DB:
            p.setBrush(QColor("#FBBF24"))
            p.drawRect(QRectF(self._x(self._marker, bar) - 1, bar.top() - 3, 2, bar.height() + 6))
        text = "—" if not self._active else "silêncio" if self._hold <= self.MIN_DB else f"{self._hold:.0f} dB"
        p.setPen(QColor("#38BDF8"))
        p.drawText(QRectF(self.width() - 74, 0, 74, self.height()), int(Qt.AlignVCenter | Qt.AlignRight), text)


class VoicePanel(QFrame):
    """Owns every control of the microphone voice chain."""

    state_changed = pyqtSignal(bool)  # chain running?

    def __init__(self, settings: AppSettings, engine: PipeWireEngine, run_async: Callable, log: Callable) -> None:
        super().__init__()
        self.setObjectName("Card")
        self.settings = settings
        self.engine = engine
        self._run_async = run_async
        self._log = log
        self._block = False
        self._active = False
        self._readers: Dict[str, LevelReader] = {}
        self._takes: Dict[str, bytes] = {}
        self._player: Optional[TakePlayer] = None
        self._sliders: Dict[str, QSlider] = {}
        self._values: Dict[str, QLabel] = {}

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(45)
        self._debounce.timeout.connect(lambda: self._run_async(self.engine.push_live_mic_params))
        self._calibration: Optional[List[float]] = None  # input levels while the user speaks
        self._countdown = QTimer(self)
        self._countdown.setInterval(1000)
        self._countdown.timeout.connect(self._tick_countdown)
        self._build()

    # ---- layout ----
    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("Tratamento de Voz")
        title.setObjectName("SectionTitle")
        header.addWidget(title)
        header.addStretch(1)
        self.chk_enabled = QCheckBox("Tratamento Ativo")
        self.chk_enabled.setChecked(self.settings.mic_filter_enabled)
        self.chk_enabled.toggled.connect(self._on_enabled)
        header.addWidget(self.chk_enabled)
        lay.addLayout(header)

        self.lbl_status = QLabel()
        self.lbl_status.setObjectName("MutedLabel")
        self.lbl_status.setWordWrap(True)
        lay.addWidget(self.lbl_status)

        presets = QHBoxLayout()
        presets.setSpacing(6)
        self._preset_group = QButtonGroup(self)
        self.preset_buttons: Dict[str, QPushButton] = {}
        for name in MIC_PRESETS:
            b = QPushButton(name)
            b.setObjectName("PresetBtn")
            b.setCheckable(True)
            b.setMinimumWidth(60)  # let the row shrink with the window
            b.setChecked(name == self.settings.mic_preset)
            b.clicked.connect(lambda _, n=name: self.apply_preset(n))
            self._preset_group.addButton(b)
            self.preset_buttons[name] = b
            presets.addWidget(b)
        lay.addLayout(presets)

        self.meter_in = LevelMeter("Entrada")
        self.meter_out = LevelMeter("Tratado")
        lay.addWidget(self.meter_in)
        lay.addWidget(self.meter_out)

        columns = QHBoxLayout()
        columns.setSpacing(26)
        cleaning = self._build_group("Limpeza", CLEANING)
        self.btn_calibrate = QPushButton("🎯 Calibrar com a minha voz")
        self.btn_calibrate.setToolTip("Fale normalmente por alguns segundos, com os outros em silêncio.")
        self.btn_calibrate.clicked.connect(self._on_calibrate)
        cleaning.addWidget(self.btn_calibrate, len(CLEANING) + 1, 0, 1, 3)
        self.meter_in.set_marker(self.settings.mic_near_level)
        columns.addLayout(cleaning, 1)
        columns.addLayout(self._build_group("Voz", VOICE), 1)
        lay.addLayout(columns)

        test = QHBoxLayout()
        self.btn_record = QPushButton(f"⏺ Gravar teste ({TAKE_SECONDS} s)")
        self.btn_record.setObjectName("PrimaryBtn")
        self.btn_record.clicked.connect(self._on_record)
        self.btn_play_raw = QPushButton("▶ Ouvir original")
        self.btn_play_raw.clicked.connect(lambda: self._play("raw"))
        self.btn_play_clean = QPushButton("▶ Ouvir tratado")
        self.btn_play_clean.clicked.connect(lambda: self._play("clean"))
        for b in (self.btn_record, self.btn_play_raw, self.btn_play_clean):
            test.addWidget(b)
        self.btn_play_raw.setEnabled(False)
        self.btn_play_clean.setEnabled(False)
        note = QLabel("Fica só na memória.")
        note.setObjectName("MutedLabel")
        test.addWidget(note)
        test.addStretch(1)
        lay.addLayout(test)
        self._show_status()

    def _build_group(self, title: str, controls: List[Control]) -> QGridLayout:
        grid = QGridLayout()
        grid.setVerticalSpacing(9)
        grid.setColumnStretch(1, 1)
        head = QLabel(title)
        head.setObjectName("ValueBadge")
        grid.addWidget(head, 0, 0, 1, 3)
        for row, c in enumerate(controls, start=1):
            label = QLabel(c.label)
            slider = QSlider(Qt.Horizontal)
            slider.setRange(c.low, c.high)
            slider.setMinimumWidth(60)
            slider.setValue(int(round(getattr(self.settings, f"mic_{c.field}") * c.scale)))
            value = QLabel(self._format(c, slider.value()))
            value.setObjectName("ValueBadge")
            value.setMinimumWidth(72)
            value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            for w in (label, slider):
                w.setToolTip(c.tip)
            slider.valueChanged.connect(lambda raw, ctl=c: self._on_slider(ctl, raw))
            grid.addWidget(label, row, 0)
            grid.addWidget(slider, row, 1)
            grid.addWidget(value, row, 2)
            self._sliders[c.field] = slider
            self._values[c.field] = value
        grid.setRowStretch(len(controls) + 2, 1)
        return grid

    @staticmethod
    def _format(c: Control, raw: int) -> str:
        if c.off_text and raw == c.low:
            return c.off_text
        return f"{raw / c.scale:+.1f}{c.unit}" if c.scale > 1 else f"{raw}{c.unit}"

    # ---- settings ----
    def _on_slider(self, c: Control, raw: int) -> None:
        self._values[c.field].setText(self._format(c, raw))
        if c.field == "near_level":
            self.meter_in.set_marker(raw)
        if self._block:
            return
        setattr(self.settings, f"mic_{c.field}", raw / c.scale if c.scale > 1 else raw)
        if c.field in MIC_PRESETS.get(self.settings.mic_preset, {}):
            self.settings.mic_preset = CUSTOM_PRESET
            self._preset_group.setExclusive(False)
            for b in self._preset_group.buttons():
                b.setChecked(False)
            self._preset_group.setExclusive(True)
        self.settings.save()
        self._debounce.start()

    def apply_preset(self, name: str) -> None:
        self._block = True
        for field, value in MIC_PRESETS[name].items():
            setattr(self.settings, f"mic_{field}", value)
            c = next(c for c in CLEANING + VOICE if c.field == field)
            self._sliders[field].setValue(int(round(value * c.scale)))
        self._block = False
        self.settings.mic_preset = name
        self.preset_buttons[name].setChecked(True)
        self.settings.save()
        self._debounce.start()

    def _on_enabled(self, checked: bool) -> None:
        if self._block:
            return
        self.settings.mic_filter_enabled = checked
        self.settings.save()
        self.chk_enabled.setEnabled(False)
        self._run_async(self.engine.start_mic_filter, self.on_chain_result)

    def on_chain_result(self, result: object) -> None:
        self.chk_enabled.setEnabled(True)
        wanted = self.settings.mic_filter_enabled
        self.set_active(result is True)
        if wanted and result is not True:
            self.lbl_status.setText("Não foi possível ligar o tratamento. Usando o microfone direto.")
            self._log(result if isinstance(result, str) else "O tratamento de voz não iniciou no PipeWire.")
            self.settings.mic_filter_enabled = False
            self.settings.save()
            self._block = True
            self.chk_enabled.setChecked(False)
            self._block = False
            self._run_async(self.engine.stop_mic_filter)

    def set_active(self, active: bool) -> None:
        self._active = active
        self._show_status()
        self.state_changed.emit(active)
        if self.isVisible():
            self._start_meters()

    def _show_status(self) -> None:
        self.lbl_status.setText(
            "Ativo. Nos aplicativos, use o microfone \"Fifine K658 (Voz Tratada)\" ou \"Padrão\"."
            if self._active
            else "Desligado: os aplicativos recebem o som direto do microfone."
        )

    # ---- meters (the microphone is only opened while this panel is on screen) ----
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._start_meters()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._stop_meters()

    def _start_meters(self) -> None:
        self._stop_meters()
        sources = {"raw": (FIFINE_SOURCE_NAME, self.meter_in)}
        if self._active:
            sources["clean"] = (MIC_SOURCE_NODE, self.meter_out)
        for key, (node, meter) in sources.items():
            reader = LevelReader(node, self)
            reader.level.connect(meter.set_level)
            if key == "raw":
                reader.level.connect(self._on_input_level)
            reader.take_ready.connect(lambda take, k=key: self._on_take(k, take))
            self._readers[key] = reader
            reader.start()

    def _stop_meters(self) -> None:
        readers, self._readers = self._readers, {}
        for reader in readers.values():
            reader.level.disconnect()
            reader.take_ready.disconnect()
            reader.stop()
            reader.deleteLater()
        self.meter_in.clear()
        self.meter_out.clear()
        if self._calibration is not None:
            self._end_calibration()
        if self._countdown.isActive():
            self._countdown.stop()
            self._finish_take()

    # ---- calibration of "Só a minha voz" ----
    def _on_calibrate(self) -> None:
        self._calibration = []
        self.btn_calibrate.setEnabled(False)

    def _end_calibration(self, text: str = "🎯 Calibrar com a minha voz") -> None:
        self._calibration = None
        self.btn_calibrate.setText(text)
        self.btn_calibrate.setEnabled(True)

    def _on_input_level(self, rms: float, _peak: float) -> None:
        if self._calibration is None:
            return
        self._calibration.append(rms)
        left = CALIBRATION_SECONDS - len(self._calibration) // 20  # one level every 50 ms
        self.btn_calibrate.setText(f"🎙 Fale normalmente... {left}")
        if left > 0:
            return
        levels = sorted(self._calibration)
        loudest = levels[int(len(levels) * 0.95)]
        voice = median(v for v in levels if v > loudest - 15.0)
        noise = levels[len(levels) // 10]
        if voice < -50.0 or voice - noise < 10.0:
            self._end_calibration("Não ouvi sua voz. Tentar de novo")
            return
        self._sliders["near_level"].setValue(int(round(voice - NEAR_MARGIN_DB)))
        self._end_calibration("✔ Calibrado. Calibrar de novo")

    # ---- A/B test ----
    def _on_record(self) -> None:
        self._stop_player()
        self._takes.clear()
        for b in (self.btn_record, self.btn_play_raw, self.btn_play_clean):
            b.setEnabled(False)
        self._seconds_left = TAKE_SECONDS
        self.btn_record.setText(f"⏺ Fale agora... {self._seconds_left}")
        self._countdown.start()
        for reader in self._readers.values():
            reader.start_take(TAKE_SECONDS)

    def _tick_countdown(self) -> None:
        self._seconds_left -= 1
        if self._seconds_left > -3:
            self.btn_record.setText(f"⏺ Fale agora... {max(0, self._seconds_left)}")
            return
        self._countdown.stop()  # a stream stalled: finish with whatever was captured
        self._finish_take()

    def _on_take(self, key: str, take: bytes) -> None:
        self._takes[key] = take
        if len(self._takes) == len(self._readers):
            self._countdown.stop()
            self._finish_take()

    def _finish_take(self) -> None:
        self.btn_record.setText(f"⏺ Gravar teste ({TAKE_SECONDS} s)")
        self.btn_record.setEnabled(True)
        self.btn_play_raw.setEnabled("raw" in self._takes)
        self.btn_play_clean.setEnabled("clean" in self._takes)

    def _stop_player(self) -> None:
        if self._player:
            self._player.stop()
            self._player.deleteLater()
            self._player = None

    def _play(self, key: str) -> None:
        self._stop_player()
        self._player = TakePlayer(self._takes[key], self)
        self._player.start()

    def shutdown(self) -> None:
        self._debounce.stop()
        self._stop_meters()
        self._stop_player()
        self._takes.clear()
