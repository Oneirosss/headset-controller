"""Main PyQt5 window and KDE system tray controller for Headset Controller."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional

from PyQt5.QtCore import QObject, Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QScrollArea,
    QSlider,
    QStackedWidget,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..hardware_info import AudioDeviceDriverInfo, scan_audio_drivers
from ..pipewire_engine import LiveDiagnostics, PipeWireEngine
from ..state import (
    AppSettings,
    BUFFER_PRESETS,
    EQ_PRESETS,
    SPATIAL_PRESETS,
    STUDIO_QUANTUM,
)
from .eq_widget import Equalizer10BandWidget, SpatialRadarWidget
from .studio_panel import StudioPanel
from .theme import DARK_QSS
from .voice_panel import VoicePanel

EQ_PRESET_LABELS = {  # short names, so that the whole row fits in the smallest window
    "Estúdio (Flat)": "Neutro",
    "Jogos FPS (Passos)": "Jogos FPS",
    "Cinema / Imersão": "Cinema",
}
EQ_PRESET_TIPS = {
    "Música Clara": "Para som abafado: menos grave, voz mais à frente e sem o eco de sala.\n"
                    "A sala volta sozinha quando você escolher outro ajuste.",
}
ICON_PATH = Path(__file__).resolve().parent.parent.parent / "assets" / "headset-controller.svg"


class WorkerThread(QThread):
    """Non-blocking background worker for PipeWire/ALSA shell tasks."""

    finished_with_result = pyqtSignal(object)

    def __init__(self, fn: Callable[[], object], parent=None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            res = self._fn()
        except Exception as exc:
            res = f"Erro: {exc}"
        self.finished_with_result.emit(res)


class HeadsetMainWindow(QMainWindow):
    def __init__(self, settings: AppSettings, engine: PipeWireEngine) -> None:
        super().__init__()
        self.settings = settings
        self.engine = engine
        self._workers: List[WorkerThread] = []
        self._block_ui = False
        self._last_driver_report = ""

        self.setWindowTitle("Headset Controller — Áudio, EQ, 7.1 & Fifine K658")
        self.setMinimumSize(980, 680)
        self.resize(1060, 720)
        if ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.setStyleSheet(DARK_QSS)

        # Debounce timer for live PipeWire EQ/Spatial parameter pushes
        self._dsp_debounce = QTimer(self)
        self._dsp_debounce.setSingleShot(True)
        self._dsp_debounce.setInterval(45)
        self._dsp_debounce.timeout.connect(self._flush_dsp_params)

        # Same for volume/balance, so dragging the sliders never blocks the window
        self._vol_debounce = QTimer(self)
        self._vol_debounce.setSingleShot(True)
        self._vol_debounce.setInterval(40)
        self._vol_debounce.timeout.connect(self._flush_volume)

        self._build_ui()
        self._setup_tray()

        # Background periodic health refresh when Stability tab is visible
        self._diag_timer = QTimer(self)
        self._diag_timer.setInterval(4000)
        self._diag_timer.timeout.connect(self._auto_refresh_diag)
        self._diag_timer.start()

        # Initial asynchronous startup sync
        QTimer.singleShot(150, self._initial_sync)

    # ------------------------------------------------------------------
    # Thread helper
    # ------------------------------------------------------------------
    def _run_async(self, fn: Callable[[], object], on_done: Optional[Callable[[object], None]] = None) -> None:
        w = WorkerThread(fn, self)
        self._workers.append(w)

        def _cleanup(res: object) -> None:
            if on_done:
                on_done(res)
            if w in self._workers:
                self._workers.remove(w)

        w.finished_with_result.connect(_cleanup)
        w.finished.connect(w.deleteLater)  # deleting before the thread has finished aborts the app
        w.start()

    # ------------------------------------------------------------------
    # UI Layout Construction
    # ------------------------------------------------------------------
    def _make_card(self, title: str = "") -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("Card")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        if title:
            lbl = QLabel(title)
            lbl.setObjectName("SectionTitle")
            lay.addWidget(lbl)
        return frame, lay

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        main_lay = QHBoxLayout(root)
        main_lay.setContentsMargins(0, 0, 0, 0)
        main_lay.setSpacing(0)

        # ---- Left Sidebar ----
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(235)
        sb_lay = QVBoxLayout(sidebar)
        sb_lay.setContentsMargins(14, 18, 14, 16)
        sb_lay.setSpacing(8)

        brand = QLabel("🎧 Headset Controller")
        brand.setObjectName("BrandTitle")
        sub = QLabel("GeneralPlus USB • Fifine K658")
        sub.setObjectName("BrandSub")
        sb_lay.addWidget(brand)
        sb_lay.addWidget(sub)
        sb_lay.addSpacing(14)

        self._nav_buttons: List[QPushButton] = []
        nav_items = [
            ("🎚️  Áudio && Equalizador", 0),
            ("🌐  Espacial / Surround 7.1", 1),
            ("🎙️  Microfone && Driver", 2),
            ("🛡️  Anti-Travamento", 3),
            ("🎼  Estúdio / Gravação", 4),
        ]
        for text, idx in nav_items:
            btn = QPushButton(text)
            btn.setObjectName("NavButton")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _, i=idx: self._switch_page(i))
            sb_lay.addWidget(btn)
            self._nav_buttons.append(btn)

        sb_lay.addStretch(1)

        # Live sidebar status box
        status_box, status_lay = self._make_card()
        self.lbl_sb_dsp = QLabel("DSP: Inicializando...")
        self.lbl_sb_dsp.setObjectName("StatusPillWarn")
        self.lbl_sb_mic = QLabel("Mic: Direto (Fifine)")
        self.lbl_sb_mic.setObjectName("MutedLabel")
        self.lbl_sb_buf = QLabel("Buffer: 1024 @ 48 kHz")
        self.lbl_sb_buf.setObjectName("MutedLabel")
        status_lay.addWidget(self.lbl_sb_dsp)
        status_lay.addWidget(self.lbl_sb_mic)
        status_lay.addWidget(self.lbl_sb_buf)

        btn_quick_rescue = QPushButton("🔧 Destravar Áudio")
        btn_quick_rescue.setObjectName("PrimaryBtn")
        btn_quick_rescue.setCursor(Qt.PointingHandCursor)
        btn_quick_rescue.clicked.connect(self._on_unlock_audio)
        status_lay.addWidget(btn_quick_rescue)

        sb_lay.addWidget(status_box)
        main_lay.addWidget(sidebar)

        # ---- Right Stacked Pages ----
        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_page_audio_eq())
        self.pages.addWidget(self._build_page_spatial())
        self.pages.addWidget(self._build_page_mic_driver())
        self.pages.addWidget(self._build_page_stability())
        self.studio_panel = StudioPanel(self.settings, self.engine, self._run_async, self._log)
        self.studio_panel.studio_changed.connect(self._on_studio_changed)
        self.studio_panel.gain_changed.connect(self.sl_mic_vol.setValue)
        self.sl_mic_vol.valueChanged.connect(self.studio_panel.set_gain)
        self.pages.addWidget(self.studio_panel)
        main_lay.addWidget(self.pages, 1)

        self._switch_page(0)

    def _switch_page(self, idx: int) -> None:
        self.pages.setCurrentIndex(idx)
        for i, b in enumerate(self._nav_buttons):
            b.setProperty("active", "true" if i == idx else "false")
            b.style().unpolish(b)
            b.style().polish(b)
        if idx == 2:
            self._refresh_drivers_and_mic()
        elif idx == 3:
            self._refresh_diagnostics()
        elif idx == 4:
            self.studio_panel.check()

    # ------------------------------------------------------------------
    # PAGE 0: Audio, Volume/Balance, Output Switch & 10-Band Real-Time EQ
    # ------------------------------------------------------------------
    def _build_page_audio_eq(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)

        # Card 1: Output Selector + Master Volume & Balance
        c_out, l_out = self._make_card()
        out_hdr = QHBoxLayout()
        t_out = QLabel("Saída de Áudio, Volume e Balanço")
        t_out.setObjectName("SectionTitle")
        out_hdr.addWidget(t_out)
        out_hdr.addStretch(1)
        self.chk_dsp = QCheckBox("Motor DSP Ativo (EQ + 7.1 no PC inteiro)")
        self.chk_dsp.setChecked(self.settings.dsp_enabled)
        self.chk_dsp.toggled.connect(self._on_dsp_toggled)
        out_hdr.addWidget(self.chk_dsp)
        l_out.addLayout(out_hdr)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        top_row.addWidget(QLabel("Dispositivo de Saída:"))
        self.combo_output = QComboBox()
        self.combo_output.currentIndexChanged.connect(self._on_output_changed)
        top_row.addWidget(self.combo_output, 1)

        btn_refresh_out = QPushButton("Atualizar")
        btn_refresh_out.clicked.connect(self._refresh_outputs)
        top_row.addWidget(btn_refresh_out)
        l_out.addLayout(top_row)

        # Volume row
        vol_row = QHBoxLayout()
        self.btn_mute = QPushButton("🔊 Som Ativo")
        self.btn_mute.setCheckable(True)
        self.btn_mute.setFixedWidth(125)
        self.btn_mute.clicked.connect(self._on_mute_clicked)
        vol_row.addWidget(self.btn_mute)

        self.sl_volume = QSlider(Qt.Horizontal)
        self.sl_volume.setRange(0, 150)
        self.sl_volume.setValue(self.settings.volume)
        self.sl_volume.valueChanged.connect(self._on_volume_changed)
        vol_row.addWidget(self.sl_volume, 1)

        self.lbl_volume = QLabel(f"{self.settings.volume}%")
        self.lbl_volume.setObjectName("ValueBadge")
        self.lbl_volume.setFixedWidth(48)
        vol_row.addWidget(self.lbl_volume)
        l_out.addLayout(vol_row)

        # Balance + Sound Test row
        bal_row = QHBoxLayout()
        bal_row.addWidget(QLabel("Balanço L/R:"))
        self.sl_balance = QSlider(Qt.Horizontal)
        self.sl_balance.setRange(-50, 50)
        self.sl_balance.setValue(self.settings.balance)
        self.sl_balance.valueChanged.connect(self._on_balance_changed)
        bal_row.addWidget(self.sl_balance, 1)

        self.lbl_balance = QLabel(self._balance_text(self.settings.balance))
        self.lbl_balance.setObjectName("ValueBadge")
        self.lbl_balance.setFixedWidth(68)
        bal_row.addWidget(self.lbl_balance)

        btn_center = QPushButton("Centralizar")
        btn_center.clicked.connect(lambda: self.sl_balance.setValue(0))
        bal_row.addWidget(btn_center)

        btn_test_l = QPushButton("Testar Esq")
        btn_test_l.clicked.connect(lambda: self._play_test("left"))
        btn_test_r = QPushButton("Testar Dir")
        btn_test_r.clicked.connect(lambda: self._play_test("right"))
        bal_row.addWidget(btn_test_l)
        bal_row.addWidget(btn_test_r)
        l_out.addLayout(bal_row)

        lay.addWidget(c_out)

        # Card 2: 10-Band Equalizer
        c_eq, l_eq = self._make_card()
        eq_hdr = QHBoxLayout()
        t_eq = QLabel("Equalizador Paramétrico em Tempo Real (10 Bandas)")
        t_eq.setObjectName("SectionTitle")
        eq_hdr.addWidget(t_eq)
        eq_hdr.addStretch(1)

        self.chk_eq_on = QCheckBox("EQ Ligado")
        self.chk_eq_on.setChecked(self.settings.eq_enabled)
        self.chk_eq_on.toggled.connect(self._on_eq_enabled_toggled)
        eq_hdr.addWidget(self.chk_eq_on)

        btn_flat = QPushButton("Zerar (Flat)")
        btn_flat.clicked.connect(lambda: self._apply_eq_preset("Estúdio (Flat)"))
        eq_hdr.addWidget(btn_flat)
        l_eq.addLayout(eq_hdr)

        # Preset pill row
        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        self._eq_preset_group = QButtonGroup(self)
        self._eq_preset_group.setExclusive(True)
        self._eq_preset_btns = {}
        for name in EQ_PRESETS:
            b = QPushButton(EQ_PRESET_LABELS.get(name, name))
            b.setObjectName("PresetBtn")
            b.setCheckable(True)
            b.setChecked(name == self.settings.eq_preset)
            b.setToolTip(EQ_PRESET_TIPS.get(name, name))
            b.clicked.connect(lambda _, n=name: self._apply_eq_preset(n))
            self._eq_preset_group.addButton(b)
            self._eq_preset_btns[name] = b
            preset_row.addWidget(b)
        l_eq.addLayout(preset_row)

        # Visual 10-band EQ rack
        self.eq_widget = Equalizer10BandWidget(self.settings.eq_gains)
        self.eq_widget.set_eq_enabled(self.settings.eq_enabled)
        self.eq_widget.gains_changed.connect(self._on_eq_gains_changed)
        l_eq.addWidget(self.eq_widget)

        # Preamp row
        pre_row = QHBoxLayout()
        pre_row.addWidget(QLabel("Pré-amplificação (Preamp):"))
        self.sl_preamp = QSlider(Qt.Horizontal)
        self.sl_preamp.setRange(-120, 60)
        self.sl_preamp.setValue(int(round(self.settings.preamp_db * 10)))
        self.sl_preamp.valueChanged.connect(self._on_preamp_changed)
        pre_row.addWidget(self.sl_preamp, 1)
        self.lbl_preamp = QLabel(f"{self.settings.preamp_db:+.1f} dB")
        self.lbl_preamp.setObjectName("ValueBadge")
        self.lbl_preamp.setFixedWidth(64)
        pre_row.addWidget(self.lbl_preamp)
        l_eq.addLayout(pre_row)

        note = QLabel(
            "Nota: O Ardour 9 permanece conectado diretamente ao headset (som 100% flat para mixagem), "
            "enquanto Chrome, jogos, Discord e o sistema passam por este equalizador em tempo real."
        )
        note.setObjectName("MutedLabel")
        note.setWordWrap(True)
        l_eq.addWidget(note)

        lay.addWidget(c_eq, 1)
        return page

    # ------------------------------------------------------------------
    # PAGE 1: Spatial Audio & Virtual Surround 7.1
    # ------------------------------------------------------------------
    def _build_page_spatial(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)

        c_top, l_top = self._make_card("Som Espacial & Virtual Surround 7.1")
        row_t = QHBoxLayout()

        self.chk_spatial = QCheckBox("Ativar Som Espacial / Ambiência")
        self.chk_spatial.setChecked(self.settings.spatial_enabled)
        self.chk_spatial.toggled.connect(self._on_spatial_toggled)
        row_t.addWidget(self.chk_spatial)

        self.chk_71_hrir = QCheckBox("Modo Virtual Surround 7.1 Real (8 canais Binaural HRIR para Jogos/Filmes)")
        self.chk_71_hrir.setChecked(self.settings.spatial_71_binaural)
        self.chk_71_hrir.toggled.connect(self._on_71_mode_toggled)
        row_t.addWidget(self.chk_71_hrir)
        row_t.addStretch(1)
        l_top.addLayout(row_t)

        # Presets row
        sp_row = QHBoxLayout()
        self._sp_preset_group = QButtonGroup(self)
        self._sp_preset_btns = {}
        for pname in SPATIAL_PRESETS:
            b = QPushButton(pname)
            b.setObjectName("PresetBtn")
            b.setCheckable(True)
            b.setChecked(pname == self.settings.spatial_preset)
            b.clicked.connect(lambda _, n=pname: self._apply_spatial_preset(n))
            self._sp_preset_group.addButton(b)
            self._sp_preset_btns[pname] = b
            sp_row.addWidget(b)
        l_top.addLayout(sp_row)
        lay.addWidget(c_top)

        # Center area: Radar visual + fine-tuning sliders
        c_mid, l_mid = self._make_card("Palco Sonoro e Ajuste Fino")
        mid_row = QHBoxLayout()
        mid_row.setSpacing(20)

        left_col = QVBoxLayout()
        left_col.setAlignment(Qt.AlignCenter)
        self.radar = SpatialRadarWidget()
        self.radar.update_state(
            self.settings.spatial_enabled,
            self.settings.spatial_71_binaural,
            self.settings.spatial_width,
            self.settings.spatial_wet,
        )
        left_col.addWidget(self.radar)

        btn_test_71 = QPushButton("🔊 Testar Som Espacial / 7.1")
        btn_test_71.setObjectName("PrimaryBtn")
        btn_test_71.clicked.connect(
            lambda: self._play_test("surround71" if self.settings.spatial_71_binaural else "lr")
        )
        left_col.addWidget(btn_test_71)
        mid_row.addLayout(left_col)

        grid = QGridLayout()
        grid.setSpacing(12)

        # Immersion (Wet)
        grid.addWidget(QLabel("Imersão / Reflexões da Sala:"), 0, 0)
        self.sl_sp_wet = QSlider(Qt.Horizontal)
        self.sl_sp_wet.setRange(0, 60)
        self.sl_sp_wet.setValue(int(self.settings.spatial_wet))
        self.sl_sp_wet.valueChanged.connect(self._on_spatial_sliders_changed)
        grid.addWidget(self.sl_sp_wet, 0, 1)
        self.lbl_sp_wet = QLabel(f"{int(self.settings.spatial_wet)}%")
        self.lbl_sp_wet.setObjectName("ValueBadge")
        grid.addWidget(self.lbl_sp_wet, 0, 2)

        # Stereo Width
        grid.addWidget(QLabel("Largura Estéreo (Palco):"), 1, 0)
        self.sl_sp_width = QSlider(Qt.Horizontal)
        self.sl_sp_width.setRange(50, 150)
        self.sl_sp_width.setValue(int(self.settings.spatial_width))
        self.sl_sp_width.valueChanged.connect(self._on_spatial_sliders_changed)
        grid.addWidget(self.sl_sp_width, 1, 1)
        self.lbl_sp_width = QLabel(f"{int(self.settings.spatial_width)}%")
        self.lbl_sp_width.setObjectName("ValueBadge")
        grid.addWidget(self.lbl_sp_width, 1, 2)

        # Room Size
        grid.addWidget(QLabel("Tamanho do Ambiente:"), 2, 0)
        self.sl_sp_size = QSlider(Qt.Horizontal)
        self.sl_sp_size.setRange(10, 50)
        self.sl_sp_size.setValue(int(self.settings.spatial_size))
        self.sl_sp_size.valueChanged.connect(self._on_spatial_sliders_changed)
        grid.addWidget(self.sl_sp_size, 2, 1)
        self.lbl_sp_size = QLabel(f"{int(self.settings.spatial_size)} m")
        self.lbl_sp_size.setObjectName("ValueBadge")
        grid.addWidget(self.lbl_sp_size, 2, 2)

        # LFE Bass Boost
        grid.addWidget(QLabel("Sub-Graves / LFE Espacial:"), 3, 0)
        self.sl_sp_lfe = QSlider(Qt.Horizontal)
        self.sl_sp_lfe.setRange(0, 60)
        self.sl_sp_lfe.setValue(int(round(self.settings.spatial_bass_lfe * 10)))
        self.sl_sp_lfe.valueChanged.connect(self._on_spatial_sliders_changed)
        grid.addWidget(self.sl_sp_lfe, 3, 1)
        self.lbl_sp_lfe = QLabel(f"+{self.settings.spatial_bass_lfe:.1f} dB")
        self.lbl_sp_lfe.setObjectName("ValueBadge")
        grid.addWidget(self.lbl_sp_lfe, 3, 2)

        info_sp = QLabel(
            "• Modo Estéreo + Dragonfly Early Reflections: adiciona palco sonoro e sensação de sala sem perder fidelidade em músicas.\n"
            "• Modo 7.1 Binaural HRIR: expõe um headset 7.1 real (FL, FR, FC, LFE, RL, RR, SL, SR) para jogos e filmes com convolução binaural (ITD + sombra acústica)."
        )
        info_sp.setObjectName("MutedLabel")
        info_sp.setWordWrap(True)
        grid.addWidget(info_sp, 4, 0, 1, 3)

        mid_row.addLayout(grid, 1)
        l_mid.addLayout(mid_row)
        lay.addWidget(c_mid)
        lay.addStretch(1)
        return page

    # ------------------------------------------------------------------
    # PAGE 2: Fifine K658 Microphone Control & Full Driver Identification
    # ------------------------------------------------------------------
    def _build_page_mic_driver(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)

        # Card 1: Fifine K658 Live Controls
        c_mic, l_mic = self._make_card("Controle do Microfone — Fifine K658")

        m_row = QHBoxLayout()
        self.btn_mic_mute = QPushButton("🎙️ Mic Ativo")
        self.btn_mic_mute.setCheckable(True)
        self.btn_mic_mute.setFixedWidth(130)
        self.btn_mic_mute.clicked.connect(self._on_mic_mute_clicked)
        m_row.addWidget(self.btn_mic_mute)

        self.sl_mic_vol = QSlider(Qt.Horizontal)
        self.sl_mic_vol.setRange(0, 150)
        self.sl_mic_vol.setValue(87)
        self.sl_mic_vol.valueChanged.connect(self._on_mic_vol_changed)
        m_row.addWidget(self.sl_mic_vol, 1)

        self.lbl_mic_vol = QLabel("87%")
        self.lbl_mic_vol.setObjectName("ValueBadge")
        self.lbl_mic_vol.setFixedWidth(48)
        m_row.addWidget(self.lbl_mic_vol)
        l_mic.addLayout(m_row)

        # Hear yourself on the headphones in use
        mon_row = QHBoxLayout()
        self.chk_monitor = QCheckBox("Ouvir a minha voz no headset")
        self.chk_monitor.setToolTip("Use só com fones: em caixas de som causa microfonia.")
        self.chk_monitor.setChecked(self.settings.mic_monitor_enabled)
        self.chk_monitor.toggled.connect(self._on_monitor_changed)
        mon_row.addWidget(self.chk_monitor)
        self.combo_monitor = QComboBox()
        self.combo_monitor.addItem("Direta (sem eco)", False)
        self.combo_monitor.addItem("Tratada (com atraso)", True)
        self.combo_monitor.setToolTip(
            "Direta: quase sem atraso, com o ruído do ambiente.\n"
            "Tratada: como os outros ouvem você, mas o atraso do tratamento soa como eco."
        )
        self.combo_monitor.setCurrentIndex(1 if self.settings.mic_monitor_treated else 0)
        self.combo_monitor.currentIndexChanged.connect(self._on_monitor_changed)
        mon_row.addWidget(self.combo_monitor)
        self.sl_monitor = QSlider(Qt.Horizontal)
        self.sl_monitor.setRange(0, 150)
        self.sl_monitor.setValue(self.settings.mic_monitor_volume)
        self.sl_monitor.valueChanged.connect(self._on_monitor_volume)
        mon_row.addWidget(self.sl_monitor, 1)
        self.lbl_monitor = QLabel(f"{self.settings.mic_monitor_volume}%")
        self.lbl_monitor.setObjectName("ValueBadge")
        self.lbl_monitor.setFixedWidth(48)
        mon_row.addWidget(self.lbl_monitor)
        l_mic.addLayout(mon_row)

        # Hardware Sidetone row
        st_row = QHBoxLayout()
        self.chk_sidetone = QCheckBox("Retorno do próprio K658 (fone ligado nele)")
        self.chk_sidetone.setChecked(self.settings.mic_sidetone_enabled)
        self.chk_sidetone.toggled.connect(self._on_sidetone_changed)
        st_row.addWidget(self.chk_sidetone)

        self.sl_sidetone = QSlider(Qt.Horizontal)
        self.sl_sidetone.setRange(0, 100)
        self.sl_sidetone.setValue(self.settings.mic_sidetone_volume)
        self.sl_sidetone.valueChanged.connect(self._on_sidetone_changed)
        st_row.addWidget(self.sl_sidetone, 1)
        self.lbl_sidetone = QLabel(f"{self.settings.mic_sidetone_volume}%")
        self.lbl_sidetone.setObjectName("ValueBadge")
        st_row.addWidget(self.lbl_sidetone)
        l_mic.addLayout(st_row)
        lay.addWidget(c_mic)

        self.voice_panel = VoicePanel(self.settings, self.engine, self._run_async, self._log)
        self.voice_panel.state_changed.connect(self._show_mic_state)
        lay.addWidget(self.voice_panel)

        # Card 2: Full Hardware & Driver Identification (requested explicitly by user!)
        c_drv, l_drv = self._make_card()
        drv_hdr = QHBoxLayout()
        t_drv = QLabel("Drivers e Hardware de Áudio")
        t_drv.setObjectName("SectionTitle")
        drv_hdr.addWidget(t_drv)
        drv_hdr.addStretch(1)

        btn_rescan = QPushButton("🔍 Reescanear Drivers")
        btn_rescan.clicked.connect(self._refresh_drivers_and_mic)
        drv_hdr.addWidget(btn_rescan)

        btn_copy_drv = QPushButton("📋 Copiar Relatório")
        btn_copy_drv.clicked.connect(self._copy_driver_report)
        drv_hdr.addWidget(btn_copy_drv)
        l_drv.addLayout(drv_hdr)

        self.lbl_usb_warn = QLabel("")
        self.lbl_usb_warn.setObjectName("StatusPillWarn")
        self.lbl_usb_warn.setWordWrap(True)
        self.lbl_usb_warn.hide()
        l_drv.addWidget(self.lbl_usb_warn)

        self.txt_drivers = QTextEdit()
        self.txt_drivers.setReadOnly(True)
        self.txt_drivers.setMinimumHeight(280)
        l_drv.addWidget(self.txt_drivers)

        lay.addWidget(c_drv, 1)
        scroll.setWidget(container)
        return scroll

    # ------------------------------------------------------------------
    # PAGE 3: Anti-Stutter, PipeWire Buffer & Ardour Rescue Panel
    # ------------------------------------------------------------------
    def _build_page_stability(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)

        # Card 1: Live Health Telemetry
        c_stat, l_stat = self._make_card()
        hdr = QHBoxLayout()
        t = QLabel("Monitor em Tempo Real — PipeWire, Headset USB & Ardour 9")
        t.setObjectName("SectionTitle")
        hdr.addWidget(t)
        hdr.addStretch(1)
        btn_ref = QPushButton("Atualizar Agora")
        btn_ref.clicked.connect(self._refresh_diagnostics)
        hdr.addWidget(btn_ref)
        l_stat.addLayout(hdr)

        grid = QGridLayout()
        grid.setSpacing(10)
        self.lbl_d_clock = QLabel("Taxa / Buffer: —")
        self.lbl_d_driver = QLabel("Relógio (Driver): —")
        self.lbl_d_profile = QLabel("Perfil Headset: —")
        self.lbl_d_hs_err = QLabel("Erros Headset: —")
        self.lbl_d_pw_err = QLabel("Erros PipeWire (30s): —")
        self.lbl_d_ardour = QLabel("Ardour 9: —")
        for lbl in (
            self.lbl_d_clock,
            self.lbl_d_driver,
            self.lbl_d_profile,
            self.lbl_d_hs_err,
            self.lbl_d_pw_err,
            self.lbl_d_ardour,
        ):
            lbl.setStyleSheet(
                "background-color: #0B0F17; border: 1px solid #1F2937; border-radius: 8px; padding: 8px 10px;"
            )
        grid.addWidget(self.lbl_d_clock, 0, 0)
        grid.addWidget(self.lbl_d_driver, 0, 1)
        grid.addWidget(self.lbl_d_profile, 1, 0)
        grid.addWidget(self.lbl_d_hs_err, 1, 1)
        grid.addWidget(self.lbl_d_pw_err, 2, 0)
        grid.addWidget(self.lbl_d_ardour, 2, 1)
        l_stat.addLayout(grid)
        lay.addWidget(c_stat)

        # Card 2: Buffer Quantum Selector & 1-Click Rescue Actions
        c_act, l_act = self._make_card("Proteção Anti-Travamento e Latência (Buffer PipeWire)")

        buf_row = QHBoxLayout()
        buf_row.addWidget(QLabel("Tamanho do Buffer:"))
        self.combo_buffer = QComboBox()
        for q, desc in BUFFER_PRESETS:
            self.combo_buffer.addItem(desc, q)
        idx_buf = next((i for i, (q, _) in enumerate(BUFFER_PRESETS) if q == self.settings.buffer_quantum), 3)
        self.combo_buffer.setCurrentIndex(idx_buf)
        buf_row.addWidget(self.combo_buffer, 1)

        btn_apply_buf = QPushButton("Aplicar Buffer")
        btn_apply_buf.setObjectName("PrimaryBtn")
        btn_apply_buf.clicked.connect(self._on_apply_buffer)
        buf_row.addWidget(btn_apply_buf)
        l_act.addLayout(buf_row)

        act_row = QHBoxLayout()
        act_row.setSpacing(10)

        btn_unlock = QPushButton("🔧 Destravar Headset (1 Clique)")
        btn_unlock.setObjectName("DangerBtn")
        btn_unlock.clicked.connect(self._on_unlock_audio)
        act_row.addWidget(btn_unlock)

        btn_stable = QPushButton("✅ Fixar Perfil Estável")
        btn_stable.setObjectName("SuccessBtn")
        btn_stable.clicked.connect(self._on_enforce_stable)
        act_row.addWidget(btn_stable)

        btn_ardour = QPushButton("🎹 Limpar USB no Ardour")
        btn_ardour.clicked.connect(self._on_clean_ardour)
        act_row.addWidget(btn_ardour)
        l_act.addLayout(act_row)

        self.chk_auto_stable = QCheckBox(
            "Aplicar perfil estável do Headset automaticamente ao abrir o aplicativo"
        )
        self.chk_auto_stable.setChecked(self.settings.auto_fix_headset_profile)
        self.chk_auto_stable.toggled.connect(self._on_auto_stable_toggled)
        l_act.addWidget(self.chk_auto_stable)

        self.txt_log = QTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setMinimumHeight(170)
        l_act.addWidget(self.txt_log)

        lay.addWidget(c_act, 1)
        return page

    # ------------------------------------------------------------------
    # KDE System Tray Icon
    # ------------------------------------------------------------------
    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(self)
        if ICON_PATH.exists():
            self.tray.setIcon(QIcon(str(ICON_PATH)))
        self.tray.setToolTip("Headset Controller — Áudio, EQ & Fifine K658")

        menu = QMenu()
        act_open = menu.addAction("Abrir Headset Controller")
        act_open.triggered.connect(self._show_and_raise)

        menu.addSeparator()
        act_mute_hs = menu.addAction("Mutar / Desmutar Headset")
        act_mute_hs.triggered.connect(lambda: self.btn_mute.click())

        act_mute_mic = menu.addAction("Mutar / Desmutar Microfone Fifine")
        act_mute_mic.triggered.connect(lambda: self.btn_mic_mute.click())

        eq_sub = menu.addMenu("Preset Rápido de EQ")
        for pname in EQ_PRESETS:
            a = eq_sub.addAction(pname)
            a.triggered.connect(lambda _, n=pname: self._apply_eq_preset(n))

        menu.addSeparator()
        act_fix = menu.addAction("🔧 Destravar Áudio (1 Clique)")
        act_fix.triggered.connect(self._on_unlock_audio)

        menu.addSeparator()
        act_quit = menu.addAction("Sair (Encerrar DSP)")
        act_quit.triggered.connect(self._quit_app)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if self.isVisible() and not self.isMinimized():
                self.hide()
            else:
                self._show_and_raise()

    def _show_and_raise(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:
        if self.settings.minimize_to_tray and self.tray.isVisible():
            event.ignore()
            self.hide()
            self.tray.showMessage(
                "Headset Controller",
                "Continuando em segundo plano na bandeja (EQ e áudio ativos).",
                QSystemTrayIcon.Information,
                2200,
            )
        else:
            self._quit_app()
            event.accept()

    def _quit_app(self) -> None:
        self._diag_timer.stop()
        self._dsp_debounce.stop()
        if self._vol_debounce.isActive():
            self._vol_debounce.stop()
            self.engine.set_volume_and_balance(self.settings.volume, self.settings.balance)
        for w in list(self._workers):
            if w.isRunning():
                w.wait(2500)
        self.voice_panel.shutdown()
        self.studio_panel.shutdown()
        if self.settings.studio_enabled:
            self.engine.leave_studio(push=False)  # the engine is about to stop anyway
        self.settings.save()
        self.engine.stop_voice_monitor()
        self.engine.stop_output_dsp()
        self.engine.stop_mic_filter()
        self.tray.hide()
        QApplication.instance().quit()

    # ------------------------------------------------------------------
    # Startup & Action Slots
    # ------------------------------------------------------------------
    def _log(self, msg: str) -> None:
        self.txt_log.append(f"• {msg}")

    def _initial_sync(self) -> None:
        def _boot():
            notes = []
            if self.settings.auto_fix_headset_profile:
                notes.append(self.engine.enforce_stable_headset_profile())
            if self.settings.studio_enabled:  # the app was closed abruptly while recording: carry on
                self.engine.force_quantum(STUDIO_QUANTUM)
            elif self.settings.buffer_applied:
                notes.append(self.engine.set_buffer_quantum(self.settings.buffer_quantum))
            sinks = self.engine.list_physical_sinks()
            vol, muted = self.engine.sync_volume_from_hardware()
            dsp_ok = self.engine.start_output_dsp() if self.settings.dsp_enabled else False
            mic_ok: object = False
            if self.settings.mic_filter_enabled:
                try:
                    mic_ok = self.engine.start_mic_filter()
                except Exception as exc:  # a broken voice chain must not block the rest of the window
                    mic_ok = f"Erro: {exc}"
            else:
                self.engine.sync_voice_monitor()
            mic_st = self.engine.get_mic_status()
            diag = self.engine.get_live_diagnostics()
            return (notes, sinks, vol, muted, dsp_ok, mic_ok, mic_st, diag)

        def _done(res):
            if not isinstance(res, tuple):
                self._log(str(res))
                return
            notes, sinks, vol, muted, dsp_ok, mic_ok, mic_st, diag = res
            for n in notes:
                self._log(n)
            self._populate_sinks_combo(sinks)
            self._show_volume(vol, muted)
            if not self.settings.buffer_applied and not self.settings.studio_enabled and diag.force_quantum.isdigit():
                # Show the buffer really in use instead of a saved value that was never applied
                self.combo_buffer.setCurrentIndex(max(0, self.combo_buffer.findData(int(diag.force_quantum))))
            self._block_ui = True
            self.sl_mic_vol.setValue(int(mic_st["volume"]))
            self.lbl_mic_vol.setText(f"{mic_st['volume']}%")
            self._update_mic_mute_btn(bool(mic_st["muted"]))
            self.chk_sidetone.setChecked(bool(mic_st["sidetone_on"]))
            self.sl_sidetone.setValue(int(mic_st["sidetone_pct"]))
            self.lbl_sidetone.setText(f"{mic_st['sidetone_pct']}%")
            self._block_ui = False
            if self.settings.mic_filter_enabled:
                self.voice_panel.on_chain_result(mic_ok)
            self._update_sidebar_badges(dsp_ok, mic_ok is True, diag)
            self._render_diagnostics(diag)
            self._refresh_drivers_and_mic()

        self._run_async(_boot, _done)

    def _populate_sinks_combo(self, sinks) -> None:
        self._block_ui = True
        self.combo_output.clear()
        sel_idx = 0
        for i, s in enumerate(sinks):
            self.combo_output.addItem(s.description, s.name)
            if s.name == self.settings.target_sink_name:
                sel_idx = i
        if self.combo_output.count() > 0:
            self.combo_output.setCurrentIndex(sel_idx)
        self._block_ui = False

    def _show_volume(self, vol: int, muted: bool) -> None:
        self._block_ui = True
        self.sl_volume.setValue(vol)
        self.lbl_volume.setText(f"{vol}%")
        self._update_mute_btn(muted)
        self._block_ui = False

    def _play_test(self, mode: str) -> None:
        self._run_async(lambda: self.engine.play_test_sound(mode))

    def _refresh_dsp_badge(self, ok: object) -> None:
        self._update_sidebar_badges(bool(ok), self.settings.mic_filter_enabled, None)

    def _ensure_dsp_on(self) -> None:
        """Spatial/7.1 only exist inside the DSP engine: switch it on instead of silently doing nothing."""
        if not self.settings.dsp_enabled:
            self.settings.dsp_enabled = True
            self._block_ui = True
            self.chk_dsp.setChecked(True)
            self._block_ui = False

    @staticmethod
    def _clear_preset_highlight(group: QButtonGroup) -> None:
        group.setExclusive(False)
        for b in group.buttons():
            b.setChecked(False)
        group.setExclusive(True)

    def _refresh_outputs(self) -> None:
        self._run_async(self.engine.list_physical_sinks, self._populate_sinks_combo)

    def _on_output_changed(self, idx: int) -> None:
        if self._block_ui or idx < 0:
            return
        name = self.combo_output.itemData(idx)
        if not name:
            return
        self.settings.target_sink_name = name
        self.settings.save()

        if self.chk_monitor.isChecked():
            self.chk_monitor.setChecked(False)  # the new output may be loudspeakers: avoid feedback howl

        def _done(_res):
            self._show_volume(self.settings.volume, self.settings.muted)
            self.settings.save()
            self._log(f"Saída alterada para: {self.combo_output.currentText()}")

        self._run_async(lambda: self.engine.select_output_sink(name), _done)

    def _on_dsp_toggled(self, checked: bool) -> None:
        if self._block_ui:
            return
        self.settings.dsp_enabled = checked
        self.settings.save()

        def _toggle():
            if checked:
                ok = self.engine.start_output_dsp()
                return ok
            self.engine.stop_output_dsp()
            return False

        def _done(ok):
            self._update_sidebar_badges(bool(ok), self.settings.mic_filter_enabled, None)
            self._log("Motor DSP PipeWire ativado." if ok else "Motor DSP desativado (saída direta no hardware).")

        self._run_async(_toggle, _done)

    def _on_volume_changed(self, val: int) -> None:
        self.lbl_volume.setText(f"{val}%")
        if self._block_ui:
            return
        self.settings.volume = val
        self.settings.save()
        self._vol_debounce.start()

    @staticmethod
    def _balance_text(val: int) -> str:
        if val == 0:
            return "Centro"
        return f"{'E' if val < 0 else 'D'} {abs(val)}%"

    def _on_balance_changed(self, val: int) -> None:
        self.lbl_balance.setText(self._balance_text(val))
        if self._block_ui:
            return
        self.settings.balance = val
        self.settings.save()
        self._vol_debounce.start()

    def _flush_volume(self) -> None:
        # Values are read inside the worker, so the last one always wins
        self._run_async(lambda: self.engine.set_volume_and_balance(self.settings.volume, self.settings.balance))

    def _update_mute_btn(self, muted: bool) -> None:
        self.btn_mute.setChecked(muted)
        if muted:
            self.btn_mute.setText("🔇 Mutado")
            self.btn_mute.setObjectName("DangerBtn")
        else:
            self.btn_mute.setText("🔊 Som Ativo")
            self.btn_mute.setObjectName("")
        self.btn_mute.style().unpolish(self.btn_mute)
        self.btn_mute.style().polish(self.btn_mute)

    def _on_mute_clicked(self) -> None:
        muted = self.btn_mute.isChecked()
        self._update_mute_btn(muted)
        self.engine.set_mute(muted)
        self.settings.save()

    def _on_eq_enabled_toggled(self, checked: bool) -> None:
        if self._block_ui:
            return
        self.settings.keep_user_choice("eq_enabled")
        self.settings.eq_enabled = checked
        self.eq_widget.set_eq_enabled(checked)
        self.settings.save()
        self._dsp_debounce.start()

    def _apply_eq_preset(self, name: str) -> None:
        if name not in EQ_PRESETS:
            return
        self.settings.select_eq_preset(name)
        if name in self._eq_preset_btns:
            self._eq_preset_btns[name].setChecked(True)
        self.eq_widget.set_gains(self.settings.eq_gains, emit=False)
        self._show_sound_state()
        self.settings.save()
        self._dsp_debounce.start()

    def _on_eq_gains_changed(self, gains: List[float]) -> None:
        self.settings.eq_gains = gains
        self.settings.eq_preset = "Personalizado"
        self._clear_preset_highlight(self._eq_preset_group)
        self.settings.save()
        self._dsp_debounce.start()

    def _on_preamp_changed(self, raw: int) -> None:
        db = round(raw / 10.0, 1)
        self.lbl_preamp.setText(f"{db:+.1f} dB")
        self.settings.preamp_db = db
        self.settings.save()
        self._dsp_debounce.start()

    def _flush_dsp_params(self) -> None:
        def _push() -> bool:
            self.engine.push_live_dsp_params()
            return self.settings.dsp_enabled

        self._run_async(_push, self._refresh_dsp_badge)

    def _show_sound_state(self) -> None:
        """EQ and room may be switched by a preset or by studio mode: show the state really in use."""
        s = self.settings
        self._block_ui = True
        self.chk_eq_on.setChecked(s.eq_enabled)
        self.chk_spatial.setChecked(s.spatial_enabled)
        self._block_ui = False
        self.eq_widget.set_eq_enabled(s.eq_enabled)
        self.radar.update_state(s.spatial_enabled, s.spatial_71_binaural, s.spatial_width, s.spatial_wet)

    def _on_studio_changed(self) -> None:
        self._show_sound_state()

        def _read():
            return self.engine.get_mic_status(), self.engine.get_live_diagnostics()

        def _done(res):
            if isinstance(res, tuple):
                self._show_mic_volume(int(res[0]["volume"]))
                self._render_diagnostics(res[1])

        self._run_async(_read, _done)

    def _show_mic_volume(self, volume: int) -> None:
        self._block_ui = True
        self.sl_mic_vol.setValue(volume)
        self.lbl_mic_vol.setText(f"{volume}%")
        self._block_ui = False

    # ---- Spatial ----
    def _apply_spatial_preset(self, name: str) -> None:
        p = SPATIAL_PRESETS.get(name)
        if not p:
            return
        self.settings.keep_user_choice("spatial_enabled")
        self._block_ui = True
        self.settings.spatial_preset = name
        self.settings.spatial_enabled = bool(p["enabled"])
        self.settings.spatial_wet = float(p["wet"])
        self.settings.spatial_size = float(p["size"])
        self.settings.spatial_width = float(p["width"])
        self.settings.spatial_program = int(p["program"])
        self.settings.spatial_low_cut = float(p["low_cut"])
        self.settings.spatial_high_cut = float(p["high_cut"])
        self.settings.spatial_bass_lfe = float(p["bass_lfe"])
        if "surround71" in p:
            self.settings.spatial_71_binaural = bool(p["surround71"])
            self.chk_71_hrir.setChecked(self.settings.spatial_71_binaural)

        self.chk_spatial.setChecked(self.settings.spatial_enabled)
        self.sl_sp_wet.setValue(int(self.settings.spatial_wet))
        self.lbl_sp_wet.setText(f"{int(self.settings.spatial_wet)}%")
        self.sl_sp_width.setValue(int(self.settings.spatial_width))
        self.lbl_sp_width.setText(f"{int(self.settings.spatial_width)}%")
        self.sl_sp_size.setValue(int(self.settings.spatial_size))
        self.lbl_sp_size.setText(f"{int(self.settings.spatial_size)} m")
        self.sl_sp_lfe.setValue(int(round(self.settings.spatial_bass_lfe * 10)))
        self.lbl_sp_lfe.setText(f"+{self.settings.spatial_bass_lfe:.1f} dB")
        if name in self._sp_preset_btns:
            self._sp_preset_btns[name].setChecked(True)
        self._block_ui = False
        if self.settings.spatial_enabled:
            self._ensure_dsp_on()

        self.radar.update_state(
            self.settings.spatial_enabled,
            self.settings.spatial_71_binaural,
            self.settings.spatial_width,
            self.settings.spatial_wet,
        )
        self.settings.save()
        self._dsp_debounce.start()

    def _on_spatial_toggled(self, checked: bool) -> None:
        if self._block_ui:
            return
        if checked and self.settings.spatial_wet == 0 and not self.settings.spatial_71_binaural:
            # Nothing would be audible at 0% immersion: start from a neutral room
            self._apply_spatial_preset("Sala de Estúdio")
            return
        self.settings.keep_user_choice("spatial_enabled")
        self.settings.spatial_enabled = checked
        if checked:
            self._ensure_dsp_on()
        self.radar.update_state(
            checked, self.settings.spatial_71_binaural, self.settings.spatial_width, self.settings.spatial_wet
        )
        self.settings.save()
        self._dsp_debounce.start()

    def _on_71_mode_toggled(self, checked: bool) -> None:
        if self._block_ui:
            return
        self.settings.spatial_71_binaural = checked
        if checked:
            self._ensure_dsp_on()
            if self.settings.spatial_preset == "Desligado":
                self.settings.spatial_preset = "Personalizado"
                self._clear_preset_highlight(self._sp_preset_group)
        if checked and not self.settings.spatial_enabled:
            self.settings.keep_user_choice("spatial_enabled")
            self.settings.spatial_enabled = True
            self._block_ui = True
            self.chk_spatial.setChecked(True)
            self._block_ui = False
        self.radar.update_state(
            self.settings.spatial_enabled, checked, self.settings.spatial_width, self.settings.spatial_wet
        )
        self.settings.save()

        def _done(ok):
            self._refresh_dsp_badge(ok)
            if not ok:
                self._log("Motor DSP não está ativo: o modo 7.1 não pôde ser alterado.")
            elif checked:
                self._log("Virtual Surround 7.1 Binaural (8 canais HRIR) ativado!")
            else:
                self._log("Modo DSP Estéreo restaurado.")

        self._run_async(self.engine.start_output_dsp, _done)

    def _on_spatial_sliders_changed(self) -> None:
        if self._block_ui:
            return
        self.settings.spatial_wet = float(self.sl_sp_wet.value())
        self.settings.spatial_width = float(self.sl_sp_width.value())
        self.settings.spatial_size = float(self.sl_sp_size.value())
        self.settings.spatial_bass_lfe = round(self.sl_sp_lfe.value() / 10.0, 1)
        self.lbl_sp_wet.setText(f"{int(self.settings.spatial_wet)}%")
        self.lbl_sp_width.setText(f"{int(self.settings.spatial_width)}%")
        self.lbl_sp_size.setText(f"{int(self.settings.spatial_size)} m")
        self.lbl_sp_lfe.setText(f"+{self.settings.spatial_bass_lfe:.1f} dB")
        self.settings.spatial_preset = "Personalizado"
        self._clear_preset_highlight(self._sp_preset_group)
        self.radar.update_state(
            self.settings.spatial_enabled,
            self.settings.spatial_71_binaural,
            self.settings.spatial_width,
            self.settings.spatial_wet,
        )
        self.settings.save()
        self._dsp_debounce.start()

    # ---- Microphone & Drivers ----
    def _on_mic_vol_changed(self, val: int) -> None:
        self.lbl_mic_vol.setText(f"{val}%")
        if self._block_ui:
            return
        self.engine.set_mic_volume(val)

    def _update_mic_mute_btn(self, muted: bool) -> None:
        self.btn_mic_mute.setChecked(muted)
        if muted:
            self.btn_mic_mute.setText("🔇 Mic Mutado")
            self.btn_mic_mute.setObjectName("DangerBtn")
        else:
            self.btn_mic_mute.setText("🎙️ Mic Ativo")
            self.btn_mic_mute.setObjectName("")
        self.btn_mic_mute.style().unpolish(self.btn_mic_mute)
        self.btn_mic_mute.style().polish(self.btn_mic_mute)

    def _on_mic_mute_clicked(self) -> None:
        muted = self.btn_mic_mute.isChecked()
        self._update_mic_mute_btn(muted)
        self.engine.set_mic_mute(muted)

    def _on_monitor_changed(self) -> None:
        self.settings.mic_monitor_enabled = self.chk_monitor.isChecked()
        self.settings.mic_monitor_treated = bool(self.combo_monitor.currentData())
        self.settings.save()

        def _done(running) -> None:
            if self.settings.mic_monitor_enabled and running is not True:
                self._log("Não foi possível ligar o retorno da sua voz.")
                self.chk_monitor.setChecked(False)

        self._run_async(self.engine.sync_voice_monitor, _done)

    def _on_monitor_volume(self, value: int) -> None:
        self.lbl_monitor.setText(f"{value}%")
        self.engine.set_voice_monitor_volume(value)
        self.settings.save()

    def _on_sidetone_changed(self) -> None:
        vol = self.sl_sidetone.value()
        self.lbl_sidetone.setText(f"{vol}%")
        if self._block_ui:
            return
        self.engine.set_mic_sidetone(self.chk_sidetone.isChecked(), vol)
        self.settings.save()

    def _show_mic_state(self, active: bool) -> None:
        self.lbl_sb_mic.setText("Mic: Voz Tratada" if active else "Mic: Direto (Fifine K658)")

    def _refresh_drivers_and_mic(self) -> None:
        def _scan():
            devs, warns = scan_audio_drivers()
            mic_st = self.engine.get_mic_status()
            return devs, warns, mic_st

        def _done(res):
            if not isinstance(res, tuple):
                return
            devs, warns, mic_st = res
            if warns:
                self.lbl_usb_warn.setText("⚠ " + "\n⚠ ".join(warns))
                self.lbl_usb_warn.show()
            else:
                self.lbl_usb_warn.hide()

            lines: List[str] = []
            for d in devs:
                lines.append(f"═══ [{d.role}] {d.product_name} (ALSA Card {d.card_index}) ═══")
                lines.append(f"  Fabricante / Chip : {d.manufacturer}   |   USB ID: {d.usb_id}")
                lines.append(f"  Driver do Kernel  : {d.kernel_driver}")
                lines.append(f"  Descrição Driver  : {d.driver_details}")
                lines.append(f"  Controladora USB  : {d.usb_controller} ({d.usb_speed}, Bus {d.usb_bus_dev})")
                lines.append(f"  Perfil PipeWire   : {d.active_profile}")
                lines.append(f"  Captura (Mic)     : {d.capture_specs}")
                lines.append(f"  Reprodução (Out)  : {d.playback_specs}")
                if d.mixer_summary:
                    lines.append("  Controles ALSA    :")
                    for m in d.mixer_summary:
                        lines.append(f"    • {m}")
                lines.append("")

            report = "\n".join(lines).strip()
            self._last_driver_report = report
            self.txt_drivers.setPlainText(report)

        self._run_async(_scan, _done)

    def _copy_driver_report(self) -> None:
        if self._last_driver_report:
            QApplication.clipboard().setText(self._last_driver_report)
            self._log("Relatório de drivers copiado para a área de transferência.")

    # ---- Stability & Anti-Stutter ----
    def _auto_refresh_diag(self) -> None:
        if self.isVisible() and self.pages.currentIndex() == 3:
            self._refresh_diagnostics()

    def _refresh_diagnostics(self) -> None:
        self._run_async(self.engine.get_live_diagnostics, self._render_diagnostics)

    def _update_sidebar_badges(self, dsp_ok: bool, mic_ok: bool, diag: Optional[LiveDiagnostics]) -> None:
        if dsp_ok:
            if self.settings.studio_enabled:
                mode = "Estúdio"
            elif self.settings.spatial_enabled and self.settings.spatial_71_binaural:
                mode = "7.1 HRIR"
            else:
                mode = "EQ + Espacial"
            self.lbl_sb_dsp.setText(f"● DSP Ativo ({mode})")
            self.lbl_sb_dsp.setObjectName("StatusPillOk")
        else:
            self.lbl_sb_dsp.setText("○ DSP Desligado (Direto)")
            self.lbl_sb_dsp.setObjectName("StatusPillWarn")
        self.lbl_sb_dsp.style().unpolish(self.lbl_sb_dsp)
        self.lbl_sb_dsp.style().polish(self.lbl_sb_dsp)

        self._show_mic_state(mic_ok)
        if diag:
            q = diag.force_quantum if diag.force_quantum != "0" else diag.quantum
            self.lbl_sb_buf.setText(f"Buffer: {q} @ {diag.sample_rate} Hz")

    def _render_diagnostics(self, diag: object) -> None:
        if not isinstance(diag, LiveDiagnostics):
            return
        q_eff = f"{diag.force_quantum} (Forçado)" if diag.force_quantum != "0" else f"{diag.quantum} (Auto)"
        self.lbl_d_clock.setText(f"Taxa / Buffer:  {diag.sample_rate} Hz  |  {q_eff}")
        drv_txt = diag.active_driver if diag.active_driver and diag.active_driver != "—" else "Ocioso (ativa ao reproduzir)"
        self.lbl_d_driver.setText(f"Clock Master:  {drv_txt}")

        prof_ok = diag.headset_profile == "output:analog-stereo"
        prof_tag = "ESTÁVEL ✅" if prof_ok else "ALERTA (Mic Mono Ativo ⚠)"
        self.lbl_d_profile.setText(f"Perfil Headset:  {diag.headset_profile}  [{prof_tag}]")

        hs_tag = "OK ✅" if diag.headset_errors == 0 else f"{diag.headset_errors} erros ⚠"
        self.lbl_d_hs_err.setText(f"Headset USB:  {diag.headset_state}  |  {hs_tag}")

        pw_tag = "0 erros ✅" if diag.recent_pipewire_errors == 0 else f"{diag.recent_pipewire_errors} erros recentes ❌"
        self.lbl_d_pw_err.setText(f"PipeWire (últimos 30s):  {pw_tag}")

        if diag.ardour_running:
            self.lbl_d_ardour.setText(f"Ardour 9:  Rodando ({diag.ardour_dsp_pct}% DSP | {diag.ardour_errors} xruns)")
        else:
            self.lbl_d_ardour.setText("Ardour 9:  Fechado")

        self._update_sidebar_badges(diag.dsp_active, diag.mic_filter_active, diag)

    def _on_apply_buffer(self) -> None:
        q = int(self.combo_buffer.currentData())
        self.settings.keep_user_choice("force_quantum")
        self.settings.buffer_quantum = q
        self.settings.buffer_applied = True
        self.settings.save()
        self._run_async(
            lambda: self.engine.set_buffer_quantum(q),
            lambda msg: (self._log(str(msg)), self._refresh_diagnostics()),
        )

    def _on_enforce_stable(self) -> None:
        self._run_async(
            self.engine.enforce_stable_headset_profile,
            lambda msg: (self._log(str(msg)), self._refresh_diagnostics()),
        )

    def _on_clean_ardour(self) -> None:
        self._run_async(
            self.engine.clean_ardour_usb_inputs,
            lambda msg: (self._log(str(msg)), self._refresh_diagnostics()),
        )

    def _on_unlock_audio(self) -> None:
        self._log("Executando recuperação completa do Headset USB e PipeWire...")
        self._run_async(
            self.engine.unlock_and_reset_audio,
            lambda msg: (
                self._log(str(msg)),
                self._show_volume(self.settings.volume, self.settings.muted),
                self._refresh_diagnostics(),
            ),
        )

    def _on_auto_stable_toggled(self, checked: bool) -> None:
        self.settings.auto_fix_headset_profile = checked
        self.settings.save()
