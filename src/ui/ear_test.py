"""Ear test: the user matches the loudness of eight sounds against a reference."""

from __future__ import annotations

from typing import Dict, List, Optional

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout

from ..headphone_profile import TEST_LEVELS, gains_from_ear_test
from ..tone_loop import ToneLoop

RANGE_DB = 14


class EarTestDialog(QDialog):
    """Accepted once all bands were matched; gains() then gives the correction."""

    def __init__(self, sink_name: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Acertar pelo seu ouvido")
        self.setMinimumWidth(560)
        self._bands = list(TEST_LEVELS)
        self._step = 0
        self._offsets: Dict[int, Optional[float]] = {}
        self._build()
        self._loop = ToneLoop(sink_name, self)
        self._loop.sounding.connect(self._show_sounding)
        self._loop.failed.connect(self._on_failed)
        self._show_step()
        self._loop.start()

    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(14)
        self.lbl_step = QLabel()
        self.lbl_step.setObjectName("SectionTitle")
        lay.addWidget(self.lbl_step)
        self.lbl_help = QLabel(
            "Dois sons se alternam: a referência e o teste. Mexa no controle até os dois parecerem ter o "
            "mesmo volume. Um é mais grave ou mais agudo que o outro: compare só o volume."
        )
        self.lbl_help.setWordWrap(True)
        lay.addWidget(self.lbl_help)

        lamps = QHBoxLayout()
        self._lamps = {}
        for key, text in (("reference", "Referência"), ("test", "Teste")):
            lamp = QLabel(text)
            lamp.setAlignment(Qt.AlignCenter)
            lamp.setMinimumHeight(44)
            self._lamps[key] = lamp
            lamps.addWidget(lamp)
        lay.addLayout(lamps)
        self._show_sounding("")

        row = QHBoxLayout()
        row.addWidget(QLabel("Teste mais baixo"))
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(-RANGE_DB * 2, RANGE_DB * 2)  # half-dB steps
        self.slider.setSingleStep(1)
        self.slider.setPageStep(4)
        self.slider.valueChanged.connect(lambda v: self._loop.set_test(self._bands[self._step], v / 2.0))
        row.addWidget(self.slider, 1)
        row.addWidget(QLabel("Teste mais alto"))
        lay.addLayout(row)

        buttons = QHBoxLayout()
        self.btn_back = QPushButton("Voltar")
        self.btn_back.clicked.connect(self._on_back)
        self.btn_skip = QPushButton("Não ouço o teste")
        self.btn_skip.clicked.connect(lambda: self._answer(None))
        self.btn_next = QPushButton()
        self.btn_next.setObjectName("PrimaryBtn")
        self.btn_next.setDefault(True)
        self.btn_next.clicked.connect(lambda: self._answer(self.slider.value() / 2.0))
        buttons.addWidget(self.btn_back)
        buttons.addStretch(1)
        buttons.addWidget(self.btn_skip)
        buttons.addWidget(self.btn_next)
        lay.addLayout(buttons)

    def _show_step(self) -> None:
        band = self._bands[self._step]
        offset = self._offsets.get(band) or 0.0
        self.lbl_step.setText(f"Som {self._step + 1} de {len(self._bands)}")
        self.btn_back.setVisible(self._step > 0)
        self.btn_next.setText("Iguais: concluir" if self._step == len(self._bands) - 1 else "Iguais: próximo")
        self.slider.setValue(int(offset * 2))
        self.slider.setFocus()
        self._loop.set_test(band, offset)

    def _show_sounding(self, part: str) -> None:
        for key, lamp in self._lamps.items():
            colors = "#0284C7; color: #FFFFFF" if key == part else "#0B0F17; color: #64748B"
            lamp.setStyleSheet(f"background-color: {colors}; border-radius: 8px; font-weight: 600;")

    def _answer(self, offset: Optional[float]) -> None:
        self._offsets[self._bands[self._step]] = offset
        if self._step == len(self._bands) - 1:
            self.accept()
            return
        self._step += 1
        self._show_step()

    def _on_back(self) -> None:
        self._step -= 1
        self._show_step()

    def _on_failed(self) -> None:
        self.lbl_help.setText("Não consegui tocar os sons no headset. Feche esta janela e tente de novo.")
        self.btn_next.setEnabled(False)
        self.btn_skip.setEnabled(False)

    def gains(self) -> List[float]:
        return gains_from_ear_test(self._offsets)

    def done(self, result: int) -> None:  # accepted, cancelled or closed
        self._loop.stop()
        super().done(result)
