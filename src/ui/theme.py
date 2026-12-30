"""Modern dark studio/gamer QSS theme for Headset Controller."""

DARK_QSS = """
QMainWindow, QWidget {
    background-color: #0E1117;
    color: #E2E8F0;
    font-family: "Noto Sans", "Inter", "Segoe UI", sans-serif;
    font-size: 13px;
}

QLabel {
    background-color: transparent;
}

#Sidebar {
    background-color: #131823;
    border-right: 1px solid #1F2937;
}

#BrandTitle {
    font-size: 16px;
    font-weight: 700;
    color: #F8FAFC;
    letter-spacing: 0.4px;
}

#BrandSub {
    font-size: 11px;
    color: #94A3B8;
}

QPushButton#NavButton {
    background-color: transparent;
    color: #94A3B8;
    border: none;
    border-radius: 10px;
    padding: 11px 14px;
    text-align: left;
    font-size: 13px;
    font-weight: 600;
}

QPushButton#NavButton:hover {
    background-color: #1C2333;
    color: #F1F5F9;
}

QPushButton#NavButton[active="true"] {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1D3557, stop:1 #1E293B);
    color: #38BDF8;
    border: 1px solid #264B73;
}

QFrame#Card {
    background-color: #151B27;
    border: 1px solid #232D3F;
    border-radius: 12px;
}

QLabel#SectionTitle {
    font-size: 14px;
    font-weight: 700;
    color: #F8FAFC;
    background: transparent;
}

QLabel#MutedLabel {
    color: #94A3B8;
    font-size: 12px;
    background: transparent;
}

QLabel#ValueBadge {
    color: #38BDF8;
    font-weight: 700;
    font-size: 13px;
    background: transparent;
}

QLabel#StatusPillOk {
    background-color: #064E3B;
    color: #34D399;
    border: 1px solid #059669;
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 700;
}

QLabel#StatusPillWarn {
    background-color: #78350F;
    color: #FBBF24;
    border: 1px solid #D97706;
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 700;
}

QLabel#StatusPillErr {
    background-color: #7F1D1D;
    color: #F87171;
    border: 1px solid #DC2626;
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 700;
}

QPushButton {
    background-color: #1E2636;
    color: #E2E8F0;
    border: 1px solid #2E3A50;
    border-radius: 8px;
    padding: 7px 13px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #263147;
    border-color: #38BDF8;
}

QPushButton:pressed {
    background-color: #172030;
}

QPushButton:checked, QPushButton#PrimaryBtn {
    background-color: #0284C7;
    border-color: #38BDF8;
    color: #FFFFFF;
}

QPushButton#PrimaryBtn:hover {
    background-color: #0369A1;
}

QPushButton#DangerBtn {
    background-color: #991B1B;
    border-color: #EF4444;
    color: #FFFFFF;
}

QPushButton#DangerBtn:hover {
    background-color: #B91C1C;
}

QPushButton#SuccessBtn {
    background-color: #047857;
    border-color: #10B981;
    color: #FFFFFF;
}

QPushButton#SuccessBtn:hover {
    background-color: #059669;
}

QPushButton#PresetBtn {
    background-color: #1B2230;
    border: 1px solid #2B364B;
    border-radius: 8px;
    padding: 6px 10px;
    font-size: 12px;
}

QPushButton#PresetBtn:checked {
    background-color: #1E3A5F;
    border-color: #38BDF8;
    color: #38BDF8;
}

QComboBox {
    background-color: #1A2232;
    border: 1px solid #2E3B52;
    border-radius: 8px;
    padding: 6px 10px;
    color: #F1F5F9;
}

QComboBox::drop-down {
    border: none;
    width: 24px;
}

QComboBox QAbstractItemView {
    background-color: #151B27;
    border: 1px solid #334155;
    selection-background-color: #0284C7;
    color: #F1F5F9;
}

QCheckBox {
    spacing: 8px;
    color: #E2E8F0;
    background: transparent;
}

QCheckBox::indicator {
    width: 18px;
    height: 18px;
    border-radius: 5px;
    border: 1px solid #475569;
    background-color: #111622;
}

QCheckBox::indicator:checked {
    background-color: #0284C7;
    border-color: #38BDF8;
}

QSlider::groove:horizontal {
    height: 6px;
    background: #1F2937;
    border-radius: 3px;
}

QSlider::sub-page:horizontal {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0284C7, stop:1 #38BDF8);
    border-radius: 3px;
}

QSlider::handle:horizontal {
    background: #F8FAFC;
    border: 2px solid #38BDF8;
    width: 15px;
    height: 15px;
    margin: -5px 0;
    border-radius: 8px;
}

QSlider::groove:vertical {
    width: 6px;
    background: #1F2937;
    border-radius: 3px;
}

QSlider::add-page:vertical {
    background: qlineargradient(x1:0, y1:1, x2:0, y2:0, stop:0 #0284C7, stop:1 #38BDF8);
    border-radius: 3px;
}

QSlider::handle:vertical {
    background: #F8FAFC;
    border: 2px solid #38BDF8;
    height: 14px;
    width: 14px;
    margin: 0 -5px;
    border-radius: 8px;
}

QTextEdit, QPlainTextEdit {
    background-color: #0B0F17;
    border: 1px solid #1F2937;
    border-radius: 8px;
    color: #CBD5E1;
    font-family: "JetBrains Mono", "Fira Code", monospace;
    font-size: 11px;
    padding: 6px;
}

QScrollArea {
    border: none;
    background: transparent;
}

QScrollBar:vertical {
    background: #0E1117;
    width: 8px;
    border-radius: 4px;
}

QScrollBar::handle:vertical {
    background: #334155;
    border-radius: 4px;
    min-height: 24px;
}
"""
