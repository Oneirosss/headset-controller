"""Studio page: neutral sound, recording level and Ardour input check for recording music."""

from __future__ import annotations

from collections import deque
from typing import Callable, Deque, Optional

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget

from ..mic_monitor import FLOOR_DB, LevelReader
from ..pipewire_engine import FIFINE_SOURCE_NAME, PipeWireEngine, StudioStatus
from ..state import AppSettings, STUDIO_QUANTUM
from .voice_panel import LevelMeter

PEAK_BLOCKS = 160  # 8 s of 50 ms blocks: long enough to hold the loudest part of a phrase


def level_advice(peak: float) -> str:
    """What to do about the loudest recent peak (dBFS). Digital clipping cannot be repaired afterwards."""
    if peak > -1.0:
        return "🔴 Estourou. Baixe o ganho: isso não dá para consertar depois."
    if peak > -6.0:
        return "🟠 Alto demais. Baixe um pouco o ganho para ter folga."
    if peak >= -18.0:
        return "🟢 Nível bom para gravar."
    if peak >= -45.0:
        return "🔵 Baixo. Chegue mais perto do microfone ou aumente o ganho."
    return "Cante ou toque o trecho mais forte da música para acertar o nível."


def ardour_report(status: StudioStatus, studio_on: bool) -> str:
    if not status.ardour_open:
        return "O Ardour está fechado. Abra o seu projeto e clique em \"Conferir Ardour\"."
    lines = []
    if status.direct:
        lines.append(f"✅ Microfone direto em: {', '.join(sorted(status.direct))}.")
    if status.swapped:
        lines.append(f"Troquei a voz tratada pelo microfone direto em: {', '.join(sorted(status.swapped))}.")
    if status.treated:
        names = ", ".join(sorted(status.treated))
        hint = "Não consegui trocar sozinho: escolha a entrada na própria faixa." if studio_on else "Ligue o modo estúdio."
        lines.append(f"⚠ Voz tratada em: {names}. O corte de ruído estraga canto e instrumento. {hint}")
    if not status.direct and not status.treated:
        lines.append(
            "⚠ Nenhuma faixa recebe o microfone. Na faixa, escolha a entrada do Fifine K658 "
            "que não diz \"Voz Tratada\"."
        )
    if studio_on and status.quantum > STUDIO_QUANTUM:
        lines.append(
            f"⚠ O Ardour está com {status.quantum} amostras ({status.quantum / 48:.0f} ms de atraso). "
            f"Em Window > Audio/MIDI Setup, escolha {STUDIO_QUANTUM}."
        )
    return "\n".join(lines)


class StudioPanel(QWidget):
    """Owns the studio switch, the recording level meter and the Ardour check."""

    studio_changed = pyqtSignal()  # settings were switched: the other pages must show the new state
    gain_changed = pyqtSignal(int)

    def __init__(self, settings: AppSettings, engine: PipeWireEngine, run_async: Callable, log: Callable) -> None:
        super().__init__()
        self.settings = settings
        self.engine = engine
        self._run_async = run_async
        self._log = log
        self._reader: Optional[LevelReader] = None
        self._peaks: Deque[float] = deque(maxlen=PEAK_BLOCKS)
        self._build()
        self.show_state()

    # ---- layout ----
    @staticmethod
    def _card(title: str) -> tuple[QFrame, QVBoxLayout, QHBoxLayout]:
        frame = QFrame()
        frame.setObjectName("Card")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        header = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("SectionTitle")
        header.addWidget(label)
        header.addStretch(1)
        lay.addLayout(header)
        return frame, lay, header

    @staticmethod
    def _text(text: str = "", muted: bool = True) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        if muted:
            label.setObjectName("MutedLabel")
        return label

    def _build(self) -> None:
        page = QVBoxLayout(self)
        page.setContentsMargins(20, 18, 20, 18)
        page.setSpacing(14)

        card, lay, header = self._card("Modo Estúdio")
        self.btn_studio = QPushButton()
        self.btn_studio.setCheckable(True)
        self.btn_studio.setCursor(Qt.PointingHandCursor)
        self.btn_studio.clicked.connect(self._on_toggle)
        header.addWidget(self.btn_studio)
        self.lbl_state = self._text(muted=False)
        lay.addWidget(self.lbl_state)
        lay.addWidget(self._text(
            "• Som neutro no headset: sem equalizador, sem sala e sem 7.1.\n"
            f"• Atraso curto: buffer de {STUDIO_QUANTUM} amostras (cerca de {STUDIO_QUANTUM / 48:.0f} ms).\n"
            "• Microfone direto no Ardour, sem corte de ruído. O Discord continua com a voz tratada.\n"
            "• Ao desligar, tudo volta como estava, inclusive o ganho do microfone."
        ))
        page.addWidget(card)

        card, lay, _ = self._card("Nível de Gravação")
        self.meter = LevelMeter("Direto")
        lay.addWidget(self.meter)
        self.lbl_level = self._text(level_advice(FLOOR_DB), muted=False)
        lay.addWidget(self.lbl_level)
        row = QHBoxLayout()
        row.addWidget(QLabel("Ganho do microfone:"))
        self.sl_gain = QSlider(Qt.Horizontal)
        self.sl_gain.setRange(0, 100)  # above 100% PipeWire only multiplies the samples, noise included
        self.sl_gain.valueChanged.connect(self._on_gain)
        row.addWidget(self.sl_gain, 1)
        self.lbl_gain = QLabel("—")
        self.lbl_gain.setObjectName("ValueBadge")
        self.lbl_gain.setFixedWidth(64)
        row.addWidget(self.lbl_gain)
        lay.addLayout(row)
        page.addWidget(card)

        card, lay, header = self._card("Ardour")
        self.btn_check = QPushButton("Conferir Ardour")
        self.btn_check.clicked.connect(self.check)
        header.addWidget(self.btn_check)
        self.lbl_ardour = self._text(muted=False)
        lay.addWidget(self.lbl_ardour)
        lay.addWidget(self._text(
            "1. Crie uma faixa Mono e arme a gravação no botão vermelho dela.\n"
            "2. Cante ou toque o trecho mais forte e deixe a marca do medidor na zona verde.\n"
            "3. Para se ouvir sem atraso, ligue um fone de plugue P2 no próprio K658, ative \"Retorno do próprio "
            "K658\" na página do microfone e escolha o K658 como saída no Ardour."
        ))
        page.addWidget(card)
        page.addStretch(1)

    # ---- studio switch ----
    def show_state(self) -> None:
        on = self.settings.studio_enabled
        self.btn_studio.setChecked(on)
        self.btn_studio.setText("🔴 Desligar modo estúdio" if on else "Ligar modo estúdio")
        self.lbl_state.setText(
            "Ligado: pronto para gravar." if on else "Desligado: vale o som normal do dia a dia."
        )

    def _on_toggle(self, on: bool) -> None:
        self.btn_studio.setEnabled(False)
        self.btn_studio.setText("Aguarde...")
        self._run_async(self.engine.enter_studio if on else self.engine.leave_studio, self._on_toggled)

    def _on_toggled(self, result: object) -> None:
        self.btn_studio.setEnabled(True)
        self.show_state()
        if isinstance(result, str):  # error text from the worker
            self._log(result)
            self.lbl_state.setText("Não consegui concluir a troca. Veja o registro em Anti-Travamento.")
        self.studio_changed.emit()
        if isinstance(result, StudioStatus):
            self._show_ardour(result)
        else:
            self.check()

    # ---- Ardour ----
    def check(self) -> None:
        self.btn_check.setEnabled(False)
        self._run_async(self.engine.check_studio, self._show_ardour)

    def _show_ardour(self, result: object) -> None:
        self.btn_check.setEnabled(True)
        if isinstance(result, StudioStatus):
            self.lbl_ardour.setText(ardour_report(result, self.settings.studio_enabled))
        else:
            self._log(str(result))
            self.lbl_ardour.setText("Não consegui ler as ligações do Ardour.")

    # ---- level ----
    def set_gain(self, value: int) -> None:
        """Show a gain set elsewhere, without sending it again."""
        self.sl_gain.blockSignals(True)
        self.sl_gain.setValue(value)
        self.sl_gain.blockSignals(False)
        self.lbl_gain.setText(f"{value}%")

    def _on_gain(self, value: int) -> None:
        self.lbl_gain.setText(f"{value}%")
        self._peaks.clear()  # old peaks were read with another gain
        self.gain_changed.emit(value)

    def _on_level(self, rms: float, peak: float) -> None:
        self.meter.set_level(rms, peak)
        self._peaks.append(peak)
        self.lbl_level.setText(level_advice(max(self._peaks)))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._start_meter()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._stop_meter()

    def _start_meter(self) -> None:
        self._stop_meter()
        self._reader = LevelReader(FIFINE_SOURCE_NAME, self)
        self._reader.level.connect(self._on_level)
        self._reader.start()

    def _stop_meter(self) -> None:
        reader, self._reader = self._reader, None
        if reader:
            reader.level.disconnect()
            reader.stop()
            reader.deleteLater()
        self._peaks.clear()
        self.meter.clear()

    def shutdown(self) -> None:
        self._stop_meter()
