"""
RIMS Modbus TCP Server Simulator
Excel 태그맵 기반 AMS 데이터 + NMEA 센텐스 자동 생성
클라이언트(main.py) 연동 테스트용
"""

import sys
import math
import random
import struct
import time
from datetime import datetime, timezone
from dataclasses import dataclass
from typing import Optional

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGridLayout, QGroupBox, QLabel, QLineEdit, QPushButton, QComboBox,
    QSpinBox, QDoubleSpinBox, QTabWidget, QTableWidget, QTableWidgetItem,
    QTextEdit, QHeaderView, QSplitter, QFileDialog, QMessageBox,
    QCheckBox, QStatusBar, QProgressBar
)
from PyQt6.QtCore import Qt, QTimer, QThread, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QAction

from pymodbus.server import StartTcpServer, ServerStop
from pymodbus.datastore import (
    ModbusSequentialDataBlock,
    ModbusDeviceContext,
    ModbusServerContext,
)

import openpyxl


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------
@dataclass
class SimTag:
    address: int
    tag_name: str
    description: str
    unit: str
    signal_type: str       # digital / analog
    data_format: str       # BOOL / INT16 Signed
    # Simulation parameters
    sim_mode: str = "random"    # random, sine, fixed, ramp
    base_value: float = 0.0
    amplitude: float = 10.0
    current_value: float = 0.0


# ---------------------------------------------------------------------------
# Unit-based realistic value ranges
# ---------------------------------------------------------------------------
UNIT_RANGES = {
    "°C":     (20.0, 95.0),
    "bar":    (0.5, 8.0),
    "V":      (380.0, 460.0),
    "Hz":     (58.0, 62.0),
    "A":      (10.0, 500.0),
    "kW":     (50.0, 2000.0),
    "MW":     (0.5, 15.0),
    "kVAr":   (10.0, 500.0),
    "%":      (0.0, 100.0),
    "RPM":    (100.0, 1800.0),
    "m":      (0.5, 15.0),
    "knots":  (0.0, 22.0),
    "degree": (-15.0, 15.0),
    "mA":     (0.0, 500.0),
    "cSt":    (2.0, 20.0),
    "ppm":    (0.0, 50.0),
    "kNm":    (10.0, 500.0),
}


def get_range_for_unit(unit: str) -> tuple[float, float]:
    """Get realistic value range based on unit."""
    return UNIT_RANGES.get(unit, (0.0, 100.0))


# ---------------------------------------------------------------------------
# NMEA Sentence Generator
# ---------------------------------------------------------------------------
class NMEAGenerator:
    """Generate realistic NMEA 0183 sentences."""

    def __init__(self):
        self.lat = 35.0795      # Busan port area
        self.lon = 129.0756
        self.heading = 180.0
        self.speed_knots = 12.5
        self.depth = 25.0
        self.wind_angle = 45.0
        self.wind_speed = 15.0

    def _checksum(self, sentence: str) -> str:
        cs = 0
        for c in sentence:
            cs ^= ord(c)
        return f"{cs:02X}"

    def _format_sentence(self, body: str) -> str:
        cs = self._checksum(body)
        return f"${body}*{cs}\r\n"

    def update(self):
        """Apply small random drift to all values."""
        self.lat += random.uniform(-0.0001, 0.0001)
        self.lon += random.uniform(-0.0001, 0.0001)
        self.heading = (self.heading + random.uniform(-2.0, 2.0)) % 360
        self.speed_knots = max(0, self.speed_knots + random.uniform(-0.3, 0.3))
        self.depth = max(1, self.depth + random.uniform(-0.5, 0.5))
        self.wind_angle = (self.wind_angle + random.uniform(-5, 5)) % 360
        self.wind_speed = max(0, self.wind_speed + random.uniform(-0.5, 0.5))

    def _lat_nmea(self) -> tuple[str, str]:
        d = int(abs(self.lat))
        m = (abs(self.lat) - d) * 60
        ns = "N" if self.lat >= 0 else "S"
        return f"{d:02d}{m:07.4f}", ns

    def _lon_nmea(self) -> tuple[str, str]:
        d = int(abs(self.lon))
        m = (abs(self.lon) - d) * 60
        ew = "E" if self.lon >= 0 else "W"
        return f"{d:03d}{m:07.4f}", ew

    def _utc_time(self) -> str:
        now = datetime.now(timezone.utc)
        return now.strftime("%H%M%S.00")

    def _utc_date(self) -> str:
        now = datetime.now(timezone.utc)
        return now.strftime("%d%m%y")

    def generate_gga(self) -> str:
        t = self._utc_time()
        lat, ns = self._lat_nmea()
        lon, ew = self._lon_nmea()
        body = f"GPGGA,{t},{lat},{ns},{lon},{ew},1,08,0.9,15.0,M,0.0,M,,"
        return self._format_sentence(body)

    def generate_rmc(self) -> str:
        t = self._utc_time()
        d = self._utc_date()
        lat, ns = self._lat_nmea()
        lon, ew = self._lon_nmea()
        cog = f"{self.heading:.1f}"
        spd = f"{self.speed_knots:.1f}"
        body = f"GPRMC,{t},A,{lat},{ns},{lon},{ew},{spd},{cog},{d},,,A"
        return self._format_sentence(body)

    def generate_hdt(self) -> str:
        body = f"GPHDT,{self.heading:.1f},T"
        return self._format_sentence(body)

    def generate_vtg(self) -> str:
        kmh = self.speed_knots * 1.852
        body = (f"GPVTG,{self.heading:.1f},T,,M,"
                f"{self.speed_knots:.1f},N,{kmh:.1f},K,A")
        return self._format_sentence(body)

    def generate_mwv(self) -> str:
        body = f"WIMWV,{self.wind_angle:.1f},R,{self.wind_speed:.1f},N,A"
        return self._format_sentence(body)

    def generate_dpt(self) -> str:
        body = f"SDDPT,{self.depth:.1f},0.0,"
        return self._format_sentence(body)

    def generate_all(self) -> dict[str, str]:
        self.update()
        return {
            "GGA": self.generate_gga(),
            "RMC": self.generate_rmc(),
            "HDT": self.generate_hdt(),
            "VTG": self.generate_vtg(),
            "MWV": self.generate_mwv(),
            "DPT": self.generate_dpt(),
        }


def nmea_to_registers(sentence: str, reg_count: int) -> list[int]:
    """Convert NMEA ASCII string to Modbus register values (2 chars per register)."""
    raw = sentence.encode("ascii", errors="replace")
    # Pad to fill register count (2 bytes per register)
    raw = raw.ljust(reg_count * 2, b'\x00')
    regs = []
    for i in range(reg_count):
        hi = raw[i * 2]
        lo = raw[i * 2 + 1] if (i * 2 + 1) < len(raw) else 0
        regs.append((hi << 8) | lo)
    return regs


# ---------------------------------------------------------------------------
# Modbus Server Thread
# ---------------------------------------------------------------------------
class ModbusServerThread(QThread):
    """Runs pymodbus TCP server in a background thread."""
    started_signal = pyqtSignal(str, int)
    stopped_signal = pyqtSignal()
    error_signal = pyqtSignal(str)
    log_signal = pyqtSignal(str)

    def __init__(self, host: str, port: int, context: ModbusServerContext,
                 parent=None):
        super().__init__(parent)
        self.host = host
        self.port = port
        self.context = context
        self._running = False

    def run(self):
        self._running = True
        try:
            self.log_signal.emit(
                f"Starting Modbus TCP server on {self.host}:{self.port}")
            self.started_signal.emit(self.host, self.port)
            StartTcpServer(
                context=self.context,
                address=(self.host, self.port),
            )
        except OSError as e:
            self.error_signal.emit(f"Server error: {e}")
        except Exception as e:
            self.error_signal.emit(f"Server error: {e}")
        finally:
            self._running = False
            self.stopped_signal.emit()

    def stop(self):
        self._running = False
        try:
            ServerStop()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Main Simulator Window
# ---------------------------------------------------------------------------
class SimulatorWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("RIMS Modbus TCP Server Simulator")
        self.setMinimumSize(1200, 780)

        # State
        self.tags: dict[int, SimTag] = {}
        self.nmea_gen = NMEAGenerator()
        self.server_thread: Optional[ModbusServerThread] = None
        self.context: Optional[ModbusServerContext] = None
        self.is_running = False
        self.tick_count = 0
        self.update_timer = QTimer(self)
        self.update_timer.timeout.connect(self._on_tick)

        # NMEA register layout (must match client defaults)
        self.nmea_layout = {
            "GGA": (2000, 40),
            "RMC": (2040, 40),
            "HDT": (2080, 20),
            "VTG": (2100, 30),
            "MWV": (2130, 20),
            "DPT": (2150, 10),
        }

        self._build_ui()
        self._connect_signals()

    # ==================================================================
    # UI
    # ==================================================================
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self._build_menu()

        # Top row
        top = QHBoxLayout()
        top.addWidget(self._build_server_group())
        top.addWidget(self._build_sim_settings_group())
        top.addWidget(self._build_nmea_settings_group())
        layout.addLayout(top)

        # Tabs + Log
        splitter = QSplitter(Qt.Orientation.Vertical)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_ams_tab(), "AMS Tags (Register Values)")
        self.tabs.addTab(self._build_nmea_tab(), "NMEA Sentences")
        splitter.addWidget(self.tabs)
        splitter.addWidget(self._build_log_group())
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter)

        self.statusBar().showMessage("Ready - Load Excel and start server")

    def _build_menu(self):
        menubar = self.menuBar()
        file_menu = menubar.addMenu("File")
        load_act = QAction("Load Excel Tag Map...", self)
        load_act.triggered.connect(self._on_load_excel)
        file_menu.addAction(load_act)
        file_menu.addSeparator()
        exit_act = QAction("Exit", self)
        exit_act.triggered.connect(self.close)
        file_menu.addAction(exit_act)

    # -- Server Group -------------------------------------------------------
    def _build_server_group(self) -> QGroupBox:
        grp = QGroupBox("Server")
        lay = QGridLayout(grp)

        lay.addWidget(QLabel("Bind IP:"), 0, 0)
        self.ip_input = QLineEdit("0.0.0.0")
        self.ip_input.setMinimumWidth(130)
        lay.addWidget(self.ip_input, 0, 1)

        lay.addWidget(QLabel("Port:"), 1, 0)
        self.port_input = QSpinBox()
        self.port_input.setRange(1, 65535)
        self.port_input.setValue(502)
        lay.addWidget(self.port_input, 1, 1)

        self.start_btn = QPushButton("▶  Start Server")
        self.start_btn.setStyleSheet(
            "QPushButton{background:#4CAF50;color:white;font-weight:bold;padding:8px}"
            "QPushButton:hover{background:#45a049}"
            "QPushButton:disabled{background:#ccc}")
        lay.addWidget(self.start_btn, 2, 0, 1, 2)

        self.stop_btn = QPushButton("■  Stop Server")
        self.stop_btn.setEnabled(False)
        self.stop_btn.setStyleSheet(
            "QPushButton{background:#f44336;color:white;font-weight:bold;padding:8px}"
            "QPushButton:hover{background:#d32f2f}"
            "QPushButton:disabled{background:#ccc}")
        lay.addWidget(self.stop_btn, 3, 0, 1, 2)

        self.status_label = QLabel("● Stopped")
        self.status_label.setStyleSheet("color:red;font-weight:bold")
        lay.addWidget(self.status_label, 4, 0, 1, 2)

        lay.addWidget(QLabel("Tick:"), 5, 0)
        self.tick_label = QLabel("0")
        self.tick_label.setStyleSheet("font-weight:bold")
        lay.addWidget(self.tick_label, 5, 1)

        lay.addWidget(QLabel("Tags:"), 6, 0)
        self.tag_count_label = QLabel("0")
        self.tag_count_label.setStyleSheet("font-weight:bold")
        lay.addWidget(self.tag_count_label, 6, 1)

        return grp

    # -- Simulation Settings ------------------------------------------------
    def _build_sim_settings_group(self) -> QGroupBox:
        grp = QGroupBox("AMS Simulation")
        lay = QGridLayout(grp)

        lay.addWidget(QLabel("Update Interval:"), 0, 0)
        self.interval_spin = QDoubleSpinBox()
        self.interval_spin.setRange(0.1, 60.0)
        self.interval_spin.setValue(1.0)
        self.interval_spin.setSingleStep(0.1)
        self.interval_spin.setSuffix(" sec")
        lay.addWidget(self.interval_spin, 0, 1)

        lay.addWidget(QLabel("Analog Mode:"), 1, 0)
        self.analog_mode_combo = QComboBox()
        self.analog_mode_combo.addItems(["sine", "random", "ramp", "fixed"])
        lay.addWidget(self.analog_mode_combo, 1, 1)

        lay.addWidget(QLabel("Noise (%):"), 2, 0)
        self.noise_spin = QDoubleSpinBox()
        self.noise_spin.setRange(0, 50)
        self.noise_spin.setValue(5.0)
        self.noise_spin.setSingleStep(1.0)
        self.noise_spin.setSuffix(" %")
        lay.addWidget(self.noise_spin, 2, 1)

        lay.addWidget(QLabel("Digital Toggle Rate:"), 3, 0)
        self.toggle_spin = QDoubleSpinBox()
        self.toggle_spin.setRange(0, 100)
        self.toggle_spin.setValue(5.0)
        self.toggle_spin.setSingleStep(1.0)
        self.toggle_spin.setSuffix(" %")
        self.toggle_spin.setToolTip("Probability of digital value toggling each tick")
        lay.addWidget(self.toggle_spin, 3, 1)

        self.load_excel_btn = QPushButton("Load Excel Tag Map")
        lay.addWidget(self.load_excel_btn, 4, 0, 1, 2)

        self.clear_log_btn = QPushButton("Clear Log")
        lay.addWidget(self.clear_log_btn, 5, 0, 1, 2)

        return grp

    # -- NMEA Settings ------------------------------------------------------
    def _build_nmea_settings_group(self) -> QGroupBox:
        grp = QGroupBox("NMEA Simulation")
        lay = QGridLayout(grp)

        lay.addWidget(QLabel("Latitude:"), 0, 0)
        self.lat_spin = QDoubleSpinBox()
        self.lat_spin.setRange(-90, 90)
        self.lat_spin.setValue(35.0795)
        self.lat_spin.setDecimals(4)
        lay.addWidget(self.lat_spin, 0, 1)

        lay.addWidget(QLabel("Longitude:"), 1, 0)
        self.lon_spin = QDoubleSpinBox()
        self.lon_spin.setRange(-180, 180)
        self.lon_spin.setValue(129.0756)
        self.lon_spin.setDecimals(4)
        lay.addWidget(self.lon_spin, 1, 1)

        lay.addWidget(QLabel("Heading (°):"), 2, 0)
        self.heading_spin = QDoubleSpinBox()
        self.heading_spin.setRange(0, 360)
        self.heading_spin.setValue(180.0)
        self.heading_spin.setDecimals(1)
        lay.addWidget(self.heading_spin, 2, 1)

        lay.addWidget(QLabel("Speed (kn):"), 3, 0)
        self.speed_spin = QDoubleSpinBox()
        self.speed_spin.setRange(0, 50)
        self.speed_spin.setValue(12.5)
        self.speed_spin.setDecimals(1)
        lay.addWidget(self.speed_spin, 3, 1)

        lay.addWidget(QLabel("Depth (m):"), 4, 0)
        self.depth_spin = QDoubleSpinBox()
        self.depth_spin.setRange(0, 999)
        self.depth_spin.setValue(25.0)
        self.depth_spin.setDecimals(1)
        lay.addWidget(self.depth_spin, 4, 1)

        lay.addWidget(QLabel("Wind Speed (kn):"), 5, 0)
        self.wind_speed_spin = QDoubleSpinBox()
        self.wind_speed_spin.setRange(0, 100)
        self.wind_speed_spin.setValue(15.0)
        self.wind_speed_spin.setDecimals(1)
        lay.addWidget(self.wind_speed_spin, 5, 1)

        self.nmea_drift_check = QCheckBox("Enable drift (random walk)")
        self.nmea_drift_check.setChecked(True)
        lay.addWidget(self.nmea_drift_check, 6, 0, 1, 2)

        return grp

    # -- AMS Tab ------------------------------------------------------------
    def _build_ams_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)

        filter_lay = QHBoxLayout()
        filter_lay.addWidget(QLabel("Filter:"))
        self.ams_filter = QLineEdit()
        self.ams_filter.setPlaceholderText("Search tag/description...")
        self.ams_filter.textChanged.connect(self._on_ams_filter)
        filter_lay.addWidget(self.ams_filter)
        self.type_filter = QComboBox()
        self.type_filter.addItems(["All", "analog", "digital"])
        self.type_filter.currentTextChanged.connect(self._on_ams_filter)
        filter_lay.addWidget(self.type_filter)
        lay.addLayout(filter_lay)

        self.ams_table = QTableWidget()
        self.ams_table.setColumnCount(8)
        self.ams_table.setHorizontalHeaderLabels([
            "Address", "Tag Name", "Description", "Raw Value",
            "Converted", "Unit", "Type", "Sim Mode"
        ])
        hdr = self.ams_table.horizontalHeader()
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.ams_table.setAlternatingRowColors(True)
        self.ams_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows)
        self.ams_table.setSortingEnabled(True)
        lay.addWidget(self.ams_table)
        return w

    # -- NMEA Tab -----------------------------------------------------------
    def _build_nmea_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)

        self.nmea_table = QTableWidget()
        self.nmea_table.setColumnCount(5)
        self.nmea_table.setHorizontalHeaderLabels([
            "Type", "Start Addr", "Reg Count", "NMEA Sentence", "Last Update"
        ])
        nhdr = self.nmea_table.horizontalHeader()
        nhdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.nmea_table.setAlternatingRowColors(True)
        self.nmea_table.setRowCount(len(self.nmea_layout))
        for i, (name, (addr, cnt)) in enumerate(self.nmea_layout.items()):
            self.nmea_table.setItem(i, 0, QTableWidgetItem(name))
            self.nmea_table.setItem(i, 1, QTableWidgetItem(str(addr)))
            self.nmea_table.setItem(i, 2, QTableWidgetItem(str(cnt)))
            self.nmea_table.setItem(i, 3, QTableWidgetItem("-"))
            self.nmea_table.setItem(i, 4, QTableWidgetItem("-"))
        lay.addWidget(self.nmea_table)
        return w

    # -- Log ----------------------------------------------------------------
    def _build_log_group(self) -> QGroupBox:
        grp = QGroupBox("Server Log")
        lay = QVBoxLayout(grp)
        lay.setContentsMargins(4, 4, 4, 4)
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setMaximumHeight(200)
        self.log_text.setFont(QFont("Consolas", 9))
        self.log_text.setStyleSheet(
            "background-color:#1e1e1e;color:#d4d4d4;")
        lay.addWidget(self.log_text)
        return grp

    # ==================================================================
    # Signals
    # ==================================================================
    def _connect_signals(self):
        self.start_btn.clicked.connect(self._on_start)
        self.stop_btn.clicked.connect(self._on_stop)
        self.load_excel_btn.clicked.connect(self._on_load_excel)
        self.clear_log_btn.clicked.connect(self.log_text.clear)

    # ==================================================================
    # Server start / stop
    # ==================================================================
    def _on_start(self):
        if not self.tags:
            QMessageBox.warning(
                self, "Warning",
                "No tags loaded. Please load the Excel tag map first.")
            return

        self._init_datastore()

        host = self.ip_input.text().strip() or "0.0.0.0"
        port = self.port_input.value()

        self.server_thread = ModbusServerThread(host, port, self.context)
        self.server_thread.started_signal.connect(self._on_server_started)
        self.server_thread.stopped_signal.connect(self._on_server_stopped)
        self.server_thread.error_signal.connect(self._on_server_error)
        self.server_thread.log_signal.connect(self._log)
        self.server_thread.start()

        interval_ms = int(self.interval_spin.value() * 1000)
        self.update_timer.start(interval_ms)
        self.is_running = True

        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.ip_input.setEnabled(False)
        self.port_input.setEnabled(False)

    def _on_stop(self):
        self.update_timer.stop()
        if self.server_thread:
            self.server_thread.stop()
            self.server_thread.wait(3000)
            self.server_thread = None
        self.is_running = False
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.ip_input.setEnabled(True)
        self.port_input.setEnabled(True)
        self.status_label.setText("● Stopped")
        self.status_label.setStyleSheet("color:red;font-weight:bold")
        self.statusBar().showMessage("Server stopped")
        self._log("Server stopped")

    def _on_server_started(self, host, port):
        self.status_label.setText(f"● Running ({host}:{port})")
        self.status_label.setStyleSheet("color:#4CAF50;font-weight:bold")
        self.statusBar().showMessage(f"Server running on {host}:{port}")
        self._log(f"Server listening on {host}:{port}")

    def _on_server_stopped(self):
        if self.is_running:
            self._on_stop()

    def _on_server_error(self, msg):
        self._log(f"[ERROR] {msg}")
        QMessageBox.critical(self, "Server Error", msg)
        self._on_stop()

    # ==================================================================
    # Datastore
    # ==================================================================
    def _init_datastore(self):
        """Create Modbus datastore covering AMS + NMEA address space."""
        # Determine total range needed
        ams_max = max(self.tags.keys()) if self.tags else 0
        nmea_max = max(a + c for a, c in self.nmea_layout.values())
        total = max(ams_max, nmea_max) + 1

        # Create blocks for all four function code areas
        # Using 0-based addresses internally, offset=0
        block_hr = ModbusSequentialDataBlock(0, [0] * (total + 1))
        block_ir = ModbusSequentialDataBlock(0, [0] * (total + 1))
        block_co = ModbusSequentialDataBlock(0, [0] * (total + 1))
        block_di = ModbusSequentialDataBlock(0, [0] * (total + 1))

        slave = ModbusDeviceContext(
            di=block_di,   # FC02
            co=block_co,   # FC01
            hr=block_hr,   # FC03
            ir=block_ir,   # FC04
        )
        self.context = ModbusServerContext(devices=slave, single=True)
        self._log(f"Datastore initialized: {total + 1} registers "
                  f"(AMS max={ams_max}, NMEA max={nmea_max})")

    # ==================================================================
    # Simulation Tick
    # ==================================================================
    def _on_tick(self):
        if not self.context:
            return

        self.tick_count += 1
        self.tick_label.setText(str(self.tick_count))

        self._update_ams_values()
        self._update_nmea_values()
        self._refresh_ams_table_values()

    def _update_ams_values(self):
        """Generate new AMS values and write to datastore."""
        mode = self.analog_mode_combo.currentText()
        noise_pct = self.noise_spin.value() / 100.0
        toggle_pct = self.toggle_spin.value() / 100.0
        t = self.tick_count

        slave = self.context[0]     # single slave

        for addr, tag in self.tags.items():
            if tag.signal_type == "digital":
                # Toggle with probability
                if random.random() < toggle_pct:
                    tag.current_value = 0.0 if tag.current_value else 1.0
                raw = int(tag.current_value)
            else:
                lo, hi = get_range_for_unit(tag.unit)
                mid = (lo + hi) / 2
                amp = (hi - lo) / 2

                if mode == "sine":
                    phase = (addr % 100) * 0.1   # offset per tag
                    val = mid + amp * math.sin(t * 0.1 + phase)
                elif mode == "ramp":
                    cycle = 100
                    val = lo + (hi - lo) * ((t + addr) % cycle) / cycle
                elif mode == "fixed":
                    val = mid
                else:  # random
                    val = random.uniform(lo, hi)

                # Apply noise
                if noise_pct > 0:
                    val += random.uniform(-amp * noise_pct, amp * noise_pct)
                val = max(lo - amp * 0.1, min(hi + amp * 0.1, val))
                tag.current_value = val

                # Convert to INT16 register value
                if tag.data_format == "INT16 Signed":
                    # Store value * 10 for one decimal place
                    raw_int = int(val * 10)
                    raw_int = max(-32768, min(32767, raw_int))
                    raw = raw_int & 0xFFFF
                else:
                    raw = 1 if val > mid else 0

            # Write to all register types so any FC works
            try:
                slave.setValues(3, addr, [raw])    # FC03 Holding Registers
                slave.setValues(4, addr, [raw])    # FC04 Input Registers
                bit = bool(raw)
                slave.setValues(1, addr, [bit])    # FC01 Coils
                slave.setValues(2, addr, [bit])    # FC02 Discrete Inputs
            except Exception:
                pass

    def _update_nmea_values(self):
        """Generate NMEA sentences and write to register datastore."""
        # Sync generator with GUI settings
        if not self.nmea_drift_check.isChecked():
            self.nmea_gen.lat = self.lat_spin.value()
            self.nmea_gen.lon = self.lon_spin.value()
            self.nmea_gen.heading = self.heading_spin.value()
            self.nmea_gen.speed_knots = self.speed_spin.value()
            self.nmea_gen.depth = self.depth_spin.value()
            self.nmea_gen.wind_speed = self.wind_speed_spin.value()

        sentences = self.nmea_gen.generate_all()
        now = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        slave = self.context[0]

        for i, (name, sentence) in enumerate(sentences.items()):
            if name not in self.nmea_layout:
                continue
            start_addr, reg_count = self.nmea_layout[name]
            regs = nmea_to_registers(sentence, reg_count)

            try:
                slave.setValues(3, start_addr, regs)
                slave.setValues(4, start_addr, regs)
            except Exception:
                pass

            # Update NMEA table
            if i < self.nmea_table.rowCount():
                self.nmea_table.item(i, 3).setText(sentence.strip())
                self.nmea_table.item(i, 4).setText(now)

        # Update GUI spinboxes if drifting
        if self.nmea_drift_check.isChecked():
            self.lat_spin.blockSignals(True)
            self.lon_spin.blockSignals(True)
            self.heading_spin.blockSignals(True)
            self.speed_spin.blockSignals(True)
            self.depth_spin.blockSignals(True)
            self.wind_speed_spin.blockSignals(True)

            self.lat_spin.setValue(self.nmea_gen.lat)
            self.lon_spin.setValue(self.nmea_gen.lon)
            self.heading_spin.setValue(self.nmea_gen.heading)
            self.speed_spin.setValue(self.nmea_gen.speed_knots)
            self.depth_spin.setValue(self.nmea_gen.depth)
            self.wind_speed_spin.setValue(self.nmea_gen.wind_speed)

            self.lat_spin.blockSignals(False)
            self.lon_spin.blockSignals(False)
            self.heading_spin.blockSignals(False)
            self.speed_spin.blockSignals(False)
            self.depth_spin.blockSignals(False)
            self.wind_speed_spin.blockSignals(False)

    # ==================================================================
    # AMS Table
    # ==================================================================
    def _refresh_ams_table_values(self):
        now = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        for row in range(self.ams_table.rowCount()):
            addr_item = self.ams_table.item(row, 0)
            if addr_item is None:
                continue
            if self.ams_table.isRowHidden(row):
                continue
            addr = int(addr_item.text())
            tag = self.tags.get(addr)
            if not tag:
                continue

            # Raw register value
            if tag.signal_type == "digital":
                raw_str = str(int(tag.current_value))
            elif tag.data_format == "INT16 Signed":
                raw_int = int(tag.current_value * 10)
                raw_int = max(-32768, min(32767, raw_int))
                raw_str = f"{raw_int & 0xFFFF}  (0x{raw_int & 0xFFFF:04X})"
            else:
                raw_str = "1" if tag.current_value > 0 else "0"

            raw_item = self.ams_table.item(row, 3)
            if raw_item:
                raw_item.setText(raw_str)

            # Converted value
            conv_item = self.ams_table.item(row, 4)
            if conv_item:
                conv_item.setText(f"{tag.current_value:.1f}")
                if tag.signal_type == "digital":
                    if tag.current_value:
                        conv_item.setBackground(QColor("#FFCDD2"))
                    else:
                        conv_item.setBackground(QColor("#C8E6C9"))
                else:
                    conv_item.setBackground(QColor("#E3F2FD"))

    def _on_ams_filter(self):
        text = self.ams_filter.text().strip().lower()
        type_f = self.type_filter.currentText()
        for row in range(self.ams_table.rowCount()):
            name_item = self.ams_table.item(row, 1)
            desc_item = self.ams_table.item(row, 2)
            sig_item = self.ams_table.item(row, 6)
            if name_item is None:
                continue
            text_ok = (not text
                       or text in name_item.text().lower()
                       or text in desc_item.text().lower())
            type_ok = type_f == "All" or sig_item.text() == type_f
            self.ams_table.setRowHidden(row, not (text_ok and type_ok))

    # ==================================================================
    # Excel loading
    # ==================================================================
    def _on_load_excel(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Excel Tag Map", "",
            "Excel Files (*.xlsx *.xls);;All Files (*)")
        if not path:
            return
        self._load_excel(path)

    def _load_excel(self, path: str):
        try:
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            ws = wb.active
            self.tags.clear()
            for row in ws.iter_rows(min_row=2, values_only=True):
                if row[0] is None:
                    continue
                try:
                    addr = int(row[0])
                except (ValueError, TypeError):
                    continue
                unit = str(row[3] or "").replace("'", "").strip()
                # Fix encoding: replace garbled degree symbol
                if "C" in unit and len(unit) >= 2:
                    unit = unit.replace("\ufffd\ufffdC", "°C")
                    if unit.endswith("C") and not unit.startswith("°"):
                        unit = "°C"

                self.tags[addr] = SimTag(
                    address=addr,
                    tag_name=str(row[1] or ""),
                    description=str(row[2] or ""),
                    unit=unit,
                    signal_type=str(row[4] or ""),
                    data_format=str(row[6] or ""),
                )
            wb.close()
            self._populate_ams_table()
            self.tag_count_label.setText(str(len(self.tags)))
            self._log(f"Loaded {len(self.tags)} tags from {path}")
            self.statusBar().showMessage(
                f"Loaded {len(self.tags)} tags - ready to start")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Excel load failed:\n{e}")
            self._log(f"Excel error: {e}")

    def _populate_ams_table(self):
        self.ams_table.setSortingEnabled(False)
        sorted_tags = sorted(self.tags.values(), key=lambda t: t.address)
        self.ams_table.setRowCount(len(sorted_tags))
        for i, tag in enumerate(sorted_tags):
            self.ams_table.setItem(i, 0, QTableWidgetItem(str(tag.address)))
            self.ams_table.setItem(i, 1, QTableWidgetItem(tag.tag_name))
            self.ams_table.setItem(i, 2, QTableWidgetItem(tag.description))
            self.ams_table.setItem(i, 3, QTableWidgetItem("-"))
            self.ams_table.setItem(i, 4, QTableWidgetItem("-"))
            self.ams_table.setItem(i, 5, QTableWidgetItem(tag.unit))
            self.ams_table.setItem(i, 6, QTableWidgetItem(tag.signal_type))
            self.ams_table.setItem(i, 7, QTableWidgetItem(tag.sim_mode))
        self.ams_table.setSortingEnabled(True)

    # ==================================================================
    # Logging
    # ==================================================================
    def _log(self, msg: str):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        self.log_text.append(f"[{ts}] {msg}")
        sb = self.log_text.verticalScrollBar()
        sb.setValue(sb.maximum())

    # ==================================================================
    # Cleanup
    # ==================================================================
    def closeEvent(self, event):
        self.update_timer.stop()
        if self.server_thread:
            self.server_thread.stop()
            self.server_thread.wait(3000)
        event.accept()


# ---------------------------------------------------------------------------
# Entry
# ---------------------------------------------------------------------------
def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet("""
        QMainWindow{background:#f5f5f5}
        QGroupBox{font-weight:bold;border:1px solid #ccc;border-radius:4px;
                  margin-top:8px;padding-top:12px}
        QGroupBox::title{subcontrol-origin:margin;left:10px;padding:0 4px}
        QTableWidget{font-size:12px;border:1px solid #ccc}
        QTableWidget::item:selected{background:#bbdefb;color:black}
        QHeaderView::section{background:#e0e0e0;padding:4px;
                             border:1px solid #ccc;font-weight:bold}
        QTabWidget::pane{border:1px solid #ccc}
        QTabBar::tab{padding:8px 16px;min-width:120px}
        QTabBar::tab:selected{background:#FF9800;color:white}
    """)

    win = SimulatorWindow()
    win.show()

    # Auto-load Excel if next to script
    import os
    xlsx = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "Simulator_Modbus_IO_RIMS.xlsx")
    if os.path.exists(xlsx):
        win._load_excel(xlsx)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
