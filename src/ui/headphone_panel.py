"""Studio headphone page: one switch for the corrected sound, and the ear test that fine-tunes it."""

from __future__ import annotations

from typing import Callable

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..pipewire_engine import HEADSET_SINK_NAME, PipeWireEngine
from ..state import AppSettings, HEADSET_ESTIMATE
from .ear_test import EarTestDialog
from .eq_widget import EQCurveCanvas


class HeadphonePanel(QWidget):
    """Owns the studio headphone switch, the correction graph and the ear test."""

    sound_changed = pyqtSignal(bool)  # settings were switched: the other pages must show the new state (engine on?)

    def __init__(self, settings: AppSettings, engine: PipeWireEngine, run_async: Callable, log: Callable) -> None:
        super().__init__()
        self.settings = settings
        self.engine = engine
        self._run_async = run_async
        self._log = log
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

        card, lay, header = self._card("Som de Fone Profissional")
        self.btn_switch = QPushButton()
        self.btn_switch.setCheckable(True)
        self.btn_switch.setCursor(Qt.PointingHandCursor)
        self.btn_switch.clicked.connect(self._on_switch)
        header.addWidget(self.btn_switch)
        self.lbl_state = self._text(muted=False)
        lay.addWidget(self.lbl_state)
        lay.addWidget(self._text(
            "• Corrige o próprio headset: graves, vozes e agudos no equilíbrio de um fone de produção musical.\n"
            "• Sem eco, sem sala e sem 7.1. O microfone não muda.\n"
            "• Para comparar, ligue e desligue com uma música tocando. Ao desligar, seus ajustes voltam como estavam."
        ))
        page.addWidget(card)

        card, lay, _ = self._card("Correção do Seu Headset")
        self.canvas = EQCurveCanvas()
        lay.addWidget(self.canvas, 1)
        lay.addWidget(self._text(
            "Acima do zero, o que falta no headset e o app repõe. Abaixo do zero, o que sobra e o app retira."
        ))
        page.addWidget(card, 1)

        card, lay, header = self._card("Acertar pelo Seu Ouvido")
        self.btn_reset = QPushButton("Voltar à estimativa")
        self.btn_reset.clicked.connect(self._on_reset)
        header.addWidget(self.btn_reset)
        self.btn_test = QPushButton("Começar o teste")
        self.btn_test.setObjectName("PrimaryBtn")
        self.btn_test.clicked.connect(self._on_test)
        header.addWidget(self.btn_test)
        self.lbl_source = self._text(muted=False)
        lay.addWidget(self.lbl_source)
        lay.addWidget(self._text(
            "Leva uns 2 minutos: você compara o volume de 8 pares de sons. Faça num lugar silencioso, "
            "com a música pausada e o headset no volume de sempre."
        ))
        page.addWidget(card)

    # ---- state ----
    def show_state(self) -> None:
        s = self.settings
        on = s.pro_headset_enabled
        self.btn_switch.setChecked(on)
        self.btn_switch.setText("Desligar" if on else "Ligar som profissional")
        if not on:
            state = "Desligado: vale o som normal, com o equalizador e os efeitos que você escolheu."
        elif not s.dsp_enabled:
            state = "Sem efeito: o Motor DSP está desligado na página Áudio & Equalizador."
        elif (s.target_sink_name or HEADSET_SINK_NAME) != HEADSET_SINK_NAME:
            state = "Em espera: a correção é só do Headset USB, e o som está saindo por outro aparelho."
        elif s.eq_enabled or s.spatial_enabled:
            state = "Ligado, somado ao equalizador ou efeito que você ativou por cima."
        else:
            state = "Ligado: tudo o que toca no headset passa pela correção."
        self.lbl_state.setText(state)
        self.canvas.set_curve(s.pro_headset_gains, on)
        self.btn_reset.setVisible(s.pro_headset_measured)
        self.btn_test.setText("Refazer o teste" if s.pro_headset_measured else "Começar o teste")
        self.lbl_source.setText(
            "Em uso: o ajuste feito pelo seu ouvido." if s.pro_headset_measured else
            "Em uso: uma estimativa, a média do que headsets fechados parecidos precisam. "
            "O teste troca a estimativa por um ajuste feito no seu headset, pelo que você ouve."
        )

    # ---- actions ----
    def _on_switch(self, on: bool) -> None:
        self.btn_switch.setEnabled(False)
        self.btn_switch.setText("Aguarde...")
        self._run_async(lambda: self.engine.set_pro_headset(on), self._on_switched)

    def _on_switched(self, result: object) -> None:
        self.btn_switch.setEnabled(True)
        if isinstance(result, str):  # error text from the worker
            self._log(result)
        self.show_state()
        self.sound_changed.emit(result is True)

    def _use(self, gains: list, measured: bool) -> None:
        self.settings.pro_headset_gains = list(gains)
        self.settings.pro_headset_measured = measured
        self.settings.save()
        if self.settings.pro_headset_enabled:
            self._run_async(self.engine.push_live_dsp_params)
            self.show_state()
        else:
            self._on_switch(True)  # whoever adjusts the sound wants to hear it

    def _on_reset(self) -> None:
        self._use(HEADSET_ESTIMATE, False)

    def _on_test(self) -> None:
        if not self.engine.find_node_id(HEADSET_SINK_NAME):
            self.lbl_source.setText("Não encontrei o Headset USB. Conecte o headset e tente de novo.")
            return
        dialog = EarTestDialog(HEADSET_SINK_NAME, self)
        if dialog.exec_():
            self._use(dialog.gains(), True)
