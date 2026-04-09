"""
RIMS Simulator I/O - Modbus TCP Data Collector
AMS & NMEA 데이터 수집 시스템 (PyQt6 + pymodbus)
"""

import sys
import os
import csv
import struct
from datetime import datetime
from dataclasses import dataclass, field
from typing import Optional

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGridLayout, QGroupBox, QLabel, QLineEdit, QPushButton, QComboBox,
    QSpinBox, QDoubleSpinBox, QTabWidget, QTableWidget, QTableWidgetItem,
    QTextEdit, QHeaderView, QSplitter, QFileDialog, QMessageBox,
    QCheckBox, QStatusBar
)
from PyQt6.QtCore import Qt, QTimer, QThread, pyqtSignal, QDateTime
from PyQt6.QtGui import QColor, QFont, QIcon, QAction

from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ModbusException, ConnectionException

import openpyxl


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------
@dataclass
class TagDefinition:
    address: int
    tag_name: str
    description: str
    unit: str
    signal_type: str      # digital / analog
    display_type: str     # Word / Signed Word
    data_format: str      # BOOL / INT16 Signed
    last_value: Optional[float] = None
    last_update: Optional[str] = None


@dataclass
class NMEARegisterGroup:
    name: str
    start_address: int
    count: int
    description: str
    data: str = ""
    last_update: Optional[str] = None


# ---------------------------------------------------------------------------
# Modbus Worker Thread
# ---------------------------------------------------------------------------
class ModbusWorker(QThread):
    """Modbus TCP 데이터 수집 워커 스레드"""
    data_received = pyqtSignal(int, list)         # (start_addr, values)
    nmea_data_received = pyqtSignal(str, list)    # (group_name, values)
    error_occurred = pyqtSignal(str)
    connection_status = pyqtSignal(bool)
    log_message = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.client: Optional[ModbusTcpClient] = None
        self._running = False
        self._connected = False

        # Connection params
        self.host = "127.0.0.1"
        self.port = 502
        self.unit_id = 1
        self.function_code = 3           # default: Read Holding Registers
        self.interval_ms = 1000

        # AMS tag groups (chunked for efficient reading)
        self.ams_tag_groups: list[tuple[int, int]] = []   # (start, count)
        # NMEA register groups
        self.nmea_groups: list[NMEARegisterGroup] = []

    # -- public API (called from GUI thread) --------------------------------
    def connect_to_server(self, host: str, port: int, unit_id: int):
        self.host = host
        self.port = port
        self.unit_id = unit_id

    def set_function_code(self, fc: int):
        self.function_code = fc

    def set_interval(self, ms: int):
        self.interval_ms = ms

    def set_ams_groups(self, groups: list[tuple[int, int]]):
        self.ams_tag_groups = groups

    def set_nmea_groups(self, groups: list[NMEARegisterGroup]):
        self.nmea_groups = groups

    def stop(self):
        self._running = False

    # -- thread entry -------------------------------------------------------
    def run(self):
        self._running = True
        self.client = ModbusTcpClient(host=self.host, port=self.port, timeout=3)
        try:
            connected = self.client.connect()
        except Exception as e:
            self.error_occurred.emit(f"Connection failed: {e}")
            self.connection_status.emit(False)
            return

        if not connected:
            self.error_occurred.emit(f"Cannot connect to {self.host}:{self.port}")
            self.connection_status.emit(False)
            return

        self._connected = True
        self.connection_status.emit(True)
        self.log_message.emit(f"Connected to {self.host}:{self.port} (Unit {self.unit_id})")

        while self._running and self._connected:
            try:
                self._poll_ams()
                self._poll_nmea()
            except ConnectionException:
                self.error_occurred.emit("Connection lost")
                self._connected = False
                self.connection_status.emit(False)
                break
            except Exception as e:
                self.error_occurred.emit(str(e))
            self.msleep(self.interval_ms)

        self._disconnect()

    def _disconnect(self):
        if self.client:
            try:
                self.client.close()
            except Exception:
                pass
        self._connected = False
        self.connection_status.emit(False)
        self.log_message.emit("Disconnected")

    # -- polling helpers ----------------------------------------------------
    def _read_registers(self, start: int, count: int):
        """Read registers using selected function code."""
        fc = self.function_code
        uid = self.unit_id
        if fc == 1:
            result = self.client.read_coils(start, count=count, device_id=uid)
        elif fc == 2:
            result = self.client.read_discrete_inputs(start, count=count, device_id=uid)
        elif fc == 3:
            result = self.client.read_holding_registers(start, count=count, device_id=uid)
        elif fc == 4:
            result = self.client.read_input_registers(start, count=count, device_id=uid)
        else:
            raise ValueError(f"Unsupported FC: {fc}")

        if result.isError():
            raise ModbusException(f"FC{fc} error @ {start}+{count}: {result}")

        if fc in (1, 2):
            return result.bits[:count]
        return result.registers[:count]

    def _poll_ams(self):
        for start, count in self.ams_tag_groups:
            try:
                values = self._read_registers(start, count)
                self.data_received.emit(start, list(values))
            except ModbusException as e:
                self.log_message.emit(f"[AMS] Read error @ {start}+{count}: {e}")
            except Exception as e:
                self.log_message.emit(f"[AMS] Unexpected error: {e}")

    def _poll_nmea(self):
        for group in self.nmea_groups:
            try:
                values = self._read_registers(group.start_address, group.count)
                self.nmea_data_received.emit(group.name, list(values))
            except ModbusException as e:
                self.log_message.emit(f"[NMEA] Read error ({group.name}): {e}")
            except Exception as e:
                self.log_message.emit(f"[NMEA] Unexpected error: {e}")


# ---------------------------------------------------------------------------
# Main Window
# ---------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("RIMS Simulator I/O - Modbus TCP Data Collector")
        self.setMinimumSize(1280, 820)

        # State
        self.ams_tags: dict[int, TagDefinition] = {}  # address -> tag
        self.nmea_groups: list[NMEARegisterGroup] = []
        self.worker: Optional[ModbusWorker] = None
        self.is_connected = False

        # Recording state
        self.is_recording = False
        self.record_dir = ""
        self.ams_csv_file = None
        self.ams_csv_writer = None
        self.nmea_csv_file = None
        self.nmea_csv_writer = None
        self.record_count = 0

        self._build_ui()
        self._connect_signals()
        self._load_default_nmea_groups()

    # ======================================================================
    # UI Construction
    # ======================================================================
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(8, 8, 8, 8)
        main_layout.setSpacing(6)

        # --- Menu Bar ---
        self._build_menu()

        # --- Top: Connection & Control Panel ---
        top_layout = QHBoxLayout()
        top_layout.addWidget(self._build_connection_group())
        top_layout.addWidget(self._build_modbus_settings_group())
        top_layout.addWidget(self._build_control_group())
        main_layout.addLayout(top_layout)

        # --- Middle: Splitter (Tabs + Log) ---
        splitter = QSplitter(Qt.Orientation.Vertical)

        self.tab_widget = QTabWidget()
        self.tab_widget.addTab(self._build_ams_tab(), "AMS Data")
        self.tab_widget.addTab(self._build_nmea_tab(), "NMEA Data")
        splitter.addWidget(self.tab_widget)

        splitter.addWidget(self._build_log_group())
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        main_layout.addWidget(splitter)

        # --- Status Bar ---
        self.statusBar().showMessage("Ready - Load Excel or configure tags to begin")

    def _build_menu(self):
        menubar = self.menuBar()

        file_menu = menubar.addMenu("File")

        load_action = QAction("Load Excel Tag Map...", self)
        load_action.triggered.connect(self._on_load_excel)
        file_menu.addAction(load_action)

        export_ams_action = QAction("Export AMS Data to CSV...", self)
        export_ams_action.triggered.connect(lambda: self._on_export_csv("ams"))
        file_menu.addAction(export_ams_action)

        export_nmea_action = QAction("Export NMEA Data to CSV...", self)
        export_nmea_action.triggered.connect(lambda: self._on_export_csv("nmea"))
        file_menu.addAction(export_nmea_action)

        file_menu.addSeparator()

        exit_action = QAction("Exit", self)
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)

    # -- Connection Group ---------------------------------------------------
    def _build_connection_group(self) -> QGroupBox:
        group = QGroupBox("Connection")
        layout = QGridLayout(group)

        layout.addWidget(QLabel("IP Address:"), 0, 0)
        self.ip_input = QLineEdit("127.0.0.1")
        self.ip_input.setPlaceholderText("e.g. 192.168.0.100")
        self.ip_input.setMinimumWidth(140)
        layout.addWidget(self.ip_input, 0, 1)

        layout.addWidget(QLabel("Port:"), 1, 0)
        self.port_input = QSpinBox()
        self.port_input.setRange(1, 65535)
        self.port_input.setValue(502)
        layout.addWidget(self.port_input, 1, 1)

        layout.addWidget(QLabel("Unit ID:"), 2, 0)
        self.unit_id_input = QSpinBox()
        self.unit_id_input.setRange(0, 255)
        self.unit_id_input.setValue(1)
        layout.addWidget(self.unit_id_input, 2, 1)

        self.connect_btn = QPushButton("Connect")
        self.connect_btn.setStyleSheet(
            "QPushButton { background-color: #4CAF50; color: white; font-weight: bold; padding: 6px; }"
            "QPushButton:hover { background-color: #45a049; }"
        )
        layout.addWidget(self.connect_btn, 3, 0, 1, 2)

        self.connection_indicator = QLabel("● Disconnected")
        self.connection_indicator.setStyleSheet("color: red; font-weight: bold;")
        layout.addWidget(self.connection_indicator, 4, 0, 1, 2)

        return group

    # -- Modbus Settings Group ----------------------------------------------
    def _build_modbus_settings_group(self) -> QGroupBox:
        group = QGroupBox("Modbus Settings")
        layout = QGridLayout(group)

        layout.addWidget(QLabel("Function Code:"), 0, 0)
        self.fc_combo = QComboBox()
        self.fc_combo.addItems([
            "FC01 - Read Coils",
            "FC02 - Read Discrete Inputs",
            "FC03 - Read Holding Registers",
            "FC04 - Read Input Registers",
        ])
        self.fc_combo.setCurrentIndex(2)  # default FC03
        layout.addWidget(self.fc_combo, 0, 1)

        layout.addWidget(QLabel("Polling Interval:"), 1, 0)
        interval_layout = QHBoxLayout()
        self.interval_spin = QDoubleSpinBox()
        self.interval_spin.setRange(0.1, 60.0)
        self.interval_spin.setValue(1.0)
        self.interval_spin.setSingleStep(0.1)
        self.interval_spin.setSuffix(" sec")
        self.interval_spin.setDecimals(1)
        interval_layout.addWidget(self.interval_spin)
        layout.addLayout(interval_layout, 1, 1)

        layout.addWidget(QLabel("Max Registers/Read:"), 2, 0)
        self.max_regs_spin = QSpinBox()
        self.max_regs_spin.setRange(1, 125)
        self.max_regs_spin.setValue(125)
        self.max_regs_spin.setToolTip("Modbus standard max: 125 registers (FC03/04), 2000 coils (FC01/02)")
        layout.addWidget(self.max_regs_spin, 2, 1)

        # Manual register read section
        layout.addWidget(QLabel("Start Address:"), 3, 0)
        self.manual_start_spin = QSpinBox()
        self.manual_start_spin.setRange(0, 65535)
        self.manual_start_spin.setValue(101)
        layout.addWidget(self.manual_start_spin, 3, 1)

        layout.addWidget(QLabel("Register Count:"), 4, 0)
        self.manual_count_spin = QSpinBox()
        self.manual_count_spin.setRange(1, 125)
        self.manual_count_spin.setValue(10)
        layout.addWidget(self.manual_count_spin, 4, 1)

        self.manual_read_btn = QPushButton("Single Read")
        self.manual_read_btn.setEnabled(False)
        layout.addWidget(self.manual_read_btn, 5, 0, 1, 2)

        return group

    # -- Control Group ------------------------------------------------------
    def _build_control_group(self) -> QGroupBox:
        group = QGroupBox("Control")
        layout = QVBoxLayout(group)

        self.start_btn = QPushButton("▶  Start Polling")
        self.start_btn.setEnabled(False)
        self.start_btn.setStyleSheet(
            "QPushButton { background-color: #2196F3; color: white; font-weight: bold;"
            " padding: 10px; font-size: 14px; }"
            "QPushButton:hover { background-color: #1976D2; }"
            "QPushButton:disabled { background-color: #cccccc; }"
        )
        layout.addWidget(self.start_btn)

        self.stop_btn = QPushButton("■  Stop Polling")
        self.stop_btn.setEnabled(False)
        self.stop_btn.setStyleSheet(
            "QPushButton { background-color: #f44336; color: white; font-weight: bold;"
            " padding: 10px; font-size: 14px; }"
            "QPushButton:hover { background-color: #d32f2f; }"
            "QPushButton:disabled { background-color: #cccccc; }"
        )
        layout.addWidget(self.stop_btn)

        self.load_excel_btn = QPushButton("Load Excel Tag Map")
        layout.addWidget(self.load_excel_btn)

        self.clear_log_btn = QPushButton("Clear Log")
        layout.addWidget(self.clear_log_btn)

        # --- Recording ---
        rec_group = QGroupBox("Recording")
        rec_layout = QVBoxLayout(rec_group)

        dir_layout = QHBoxLayout()
        self.record_dir_input = QLineEdit()
        self.record_dir_input.setPlaceholderText("Save directory...")
        self.record_dir_input.setReadOnly(True)
        dir_layout.addWidget(self.record_dir_input)
        self.browse_dir_btn = QPushButton("...")
        self.browse_dir_btn.setFixedWidth(30)
        self.browse_dir_btn.clicked.connect(self._on_browse_record_dir)
        dir_layout.addWidget(self.browse_dir_btn)
        rec_layout.addLayout(dir_layout)

        self.record_btn = QPushButton("●  Start Recording")
        self.record_btn.setEnabled(False)
        self.record_btn.setStyleSheet(
            "QPushButton { background-color: #FF9800; color: white; font-weight: bold; padding: 6px; }"
            "QPushButton:hover { background-color: #F57C00; }"
            "QPushButton:disabled { background-color: #cccccc; }"
        )
        rec_layout.addWidget(self.record_btn)

        self.record_status_label = QLabel("Not recording")
        self.record_status_label.setStyleSheet("color: gray;")
        rec_layout.addWidget(self.record_status_label)

        self.record_count_label = QLabel("Saved rows: 0")
        rec_layout.addWidget(self.record_count_label)

        layout.addWidget(rec_group)

        # Stats
        stats_layout = QGridLayout()
        stats_layout.addWidget(QLabel("Poll Count:"), 0, 0)
        self.poll_count_label = QLabel("0")
        self.poll_count_label.setStyleSheet("font-weight: bold;")
        stats_layout.addWidget(self.poll_count_label, 0, 1)

        stats_layout.addWidget(QLabel("Tags Loaded:"), 1, 0)
        self.tag_count_label = QLabel("0")
        self.tag_count_label.setStyleSheet("font-weight: bold;")
        stats_layout.addWidget(self.tag_count_label, 1, 1)

        stats_layout.addWidget(QLabel("Last Update:"), 2, 0)
        self.last_update_label = QLabel("-")
        self.last_update_label.setStyleSheet("font-weight: bold; font-size: 11px;")
        stats_layout.addWidget(self.last_update_label, 2, 1)

        layout.addLayout(stats_layout)
        layout.addStretch()
        return group

    # -- AMS Tab ------------------------------------------------------------
    def _build_ams_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(4, 4, 4, 4)

        # Filter bar
        filter_layout = QHBoxLayout()
        filter_layout.addWidget(QLabel("Filter:"))
        self.ams_filter_input = QLineEdit()
        self.ams_filter_input.setPlaceholderText("Search tag name, description...")
        self.ams_filter_input.textChanged.connect(self._on_ams_filter_changed)
        filter_layout.addWidget(self.ams_filter_input)

        self.ams_type_filter = QComboBox()
        self.ams_type_filter.addItems(["All", "analog", "digital"])
        self.ams_type_filter.currentTextChanged.connect(self._on_ams_filter_changed)
        filter_layout.addWidget(self.ams_type_filter)

        layout.addLayout(filter_layout)

        # Table
        self.ams_table = QTableWidget()
        self.ams_table.setColumnCount(8)
        self.ams_table.setHorizontalHeaderLabels([
            "Address", "Tag Name", "Description", "Value",
            "Unit", "Signal Type", "Data Format", "Last Update"
        ])
        header = self.ams_table.horizontalHeader()
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        self.ams_table.setAlternatingRowColors(True)
        self.ams_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.ams_table.setSortingEnabled(True)
        self.ams_table.setStyleSheet(
            "QTableWidget { gridline-color: #ddd; }"
            "QTableWidget::item { padding: 2px 6px; }"
        )
        layout.addWidget(self.ams_table)
        return widget

    # -- NMEA Tab -----------------------------------------------------------
    def _build_nmea_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(4, 4, 4, 4)

        # NMEA group config
        config_layout = QHBoxLayout()
        config_layout.addWidget(QLabel("Group Name:"))
        self.nmea_name_input = QLineEdit()
        self.nmea_name_input.setPlaceholderText("e.g. GGA, RMC, HDT...")
        config_layout.addWidget(self.nmea_name_input)

        config_layout.addWidget(QLabel("Start Addr:"))
        self.nmea_start_spin = QSpinBox()
        self.nmea_start_spin.setRange(0, 65535)
        self.nmea_start_spin.setValue(2000)
        config_layout.addWidget(self.nmea_start_spin)

        config_layout.addWidget(QLabel("Count:"))
        self.nmea_count_spin = QSpinBox()
        self.nmea_count_spin.setRange(1, 125)
        self.nmea_count_spin.setValue(40)
        config_layout.addWidget(self.nmea_count_spin)

        config_layout.addWidget(QLabel("Description:"))
        self.nmea_desc_input = QLineEdit()
        self.nmea_desc_input.setPlaceholderText("Description of NMEA sentence")
        config_layout.addWidget(self.nmea_desc_input)

        self.nmea_add_btn = QPushButton("Add Group")
        config_layout.addWidget(self.nmea_add_btn)

        self.nmea_remove_btn = QPushButton("Remove Selected")
        config_layout.addWidget(self.nmea_remove_btn)

        layout.addLayout(config_layout)

        # NMEA groups table
        self.nmea_config_table = QTableWidget()
        self.nmea_config_table.setColumnCount(5)
        self.nmea_config_table.setHorizontalHeaderLabels([
            "Group Name", "Start Address", "Count", "Description", "Enabled"
        ])
        self.nmea_config_table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.Stretch
        )
        self.nmea_config_table.setMaximumHeight(150)
        layout.addWidget(self.nmea_config_table)

        # NMEA data display
        layout.addWidget(QLabel("NMEA Raw Data / Decoded:"))

        self.nmea_data_table = QTableWidget()
        self.nmea_data_table.setColumnCount(5)
        self.nmea_data_table.setHorizontalHeaderLabels([
            "Group", "Register Data (Hex)", "ASCII Decoded", "NMEA Sentence", "Last Update"
        ])
        nmea_header = self.nmea_data_table.horizontalHeader()
        nmea_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        nmea_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        nmea_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.nmea_data_table.setAlternatingRowColors(True)
        layout.addWidget(self.nmea_data_table)

        return widget

    # -- Log Group ----------------------------------------------------------
    def _build_log_group(self) -> QGroupBox:
        group = QGroupBox("Communication Log")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(4, 4, 4, 4)

        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setMaximumHeight(200)
        self.log_text.setFont(QFont("Consolas", 9))
        self.log_text.setStyleSheet("background-color: #1e1e1e; color: #d4d4d4;")
        layout.addWidget(self.log_text)

        return group

    # ======================================================================
    # Signal connections
    # ======================================================================
    def _connect_signals(self):
        self.connect_btn.clicked.connect(self._on_connect_toggle)
        self.start_btn.clicked.connect(self._on_start_polling)
        self.stop_btn.clicked.connect(self._on_stop_polling)
        self.load_excel_btn.clicked.connect(self._on_load_excel)
        self.clear_log_btn.clicked.connect(self.log_text.clear)
        self.manual_read_btn.clicked.connect(self._on_manual_read)
        self.nmea_add_btn.clicked.connect(self._on_add_nmea_group)
        self.nmea_remove_btn.clicked.connect(self._on_remove_nmea_group)
        self.record_btn.clicked.connect(self._on_record_toggle)
        self.poll_counter = 0

    # ======================================================================
    # Default NMEA groups
    # ======================================================================
    def _load_default_nmea_groups(self):
        defaults = [
            NMEARegisterGroup("GGA", 2000, 40, "GPS Fix Data"),
            NMEARegisterGroup("RMC", 2040, 40, "Recommended Minimum Navigation"),
            NMEARegisterGroup("HDT", 2080, 20, "Heading True"),
            NMEARegisterGroup("VTG", 2100, 30, "Course Over Ground & Speed"),
            NMEARegisterGroup("MWV", 2130, 20, "Wind Speed & Angle"),
            NMEARegisterGroup("DPT", 2150, 10, "Depth"),
        ]
        for g in defaults:
            self.nmea_groups.append(g)
        self._refresh_nmea_config_table()

    # ======================================================================
    # Connection
    # ======================================================================
    def _on_connect_toggle(self):
        if self.is_connected:
            self._disconnect()
        else:
            self._connect()

    def _connect(self):
        host = self.ip_input.text().strip()
        port = self.port_input.value()
        unit_id = self.unit_id_input.value()

        if not host:
            QMessageBox.warning(self, "Warning", "IP Address is required.")
            return

        self._log(f"Connecting to {host}:{port} (Unit ID: {unit_id})...")

        self.worker = ModbusWorker()
        self.worker.connect_to_server(host, port, unit_id)
        self.worker.connection_status.connect(self._on_connection_status)
        self.worker.error_occurred.connect(self._on_error)
        self.worker.log_message.connect(self._log)
        self.worker.data_received.connect(self._on_ams_data)
        self.worker.nmea_data_received.connect(self._on_nmea_data)

        # Build AMS read groups
        self._build_ams_read_groups()

        fc = self.fc_combo.currentIndex() + 1
        self.worker.set_function_code(fc)
        self.worker.set_interval(int(self.interval_spin.value() * 1000))
        self.worker.set_nmea_groups(self.nmea_groups)

        # Do a quick connect test before starting thread
        client = ModbusTcpClient(host=host, port=port, timeout=3)
        try:
            if client.connect():
                client.close()
                self.is_connected = True
                self._update_connection_ui(True)
                self._log("Connection test successful")
            else:
                QMessageBox.critical(self, "Error", f"Cannot connect to {host}:{port}")
                self._log("Connection test failed")
                return
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Connection error: {e}")
            self._log(f"Connection error: {e}")
            return

    def _disconnect(self):
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.wait(3000)
        self.is_connected = False
        self._update_connection_ui(False)
        self._log("Disconnected")

    def _on_connection_status(self, connected: bool):
        self.is_connected = connected
        self._update_connection_ui(connected)

    def _update_connection_ui(self, connected: bool):
        if connected:
            self.connection_indicator.setText("● Connected")
            self.connection_indicator.setStyleSheet("color: #4CAF50; font-weight: bold;")
            self.connect_btn.setText("Disconnect")
            self.connect_btn.setStyleSheet(
                "QPushButton { background-color: #f44336; color: white; font-weight: bold; padding: 6px; }"
                "QPushButton:hover { background-color: #d32f2f; }"
            )
            self.start_btn.setEnabled(True)
            self.manual_read_btn.setEnabled(True)
            self.ip_input.setEnabled(False)
            self.port_input.setEnabled(False)
            self.unit_id_input.setEnabled(False)
            self.statusBar().showMessage(f"Connected to {self.ip_input.text()}:{self.port_input.value()}")
        else:
            self.connection_indicator.setText("● Disconnected")
            self.connection_indicator.setStyleSheet("color: red; font-weight: bold;")
            self.connect_btn.setText("Connect")
            self.connect_btn.setStyleSheet(
                "QPushButton { background-color: #4CAF50; color: white; font-weight: bold; padding: 6px; }"
                "QPushButton:hover { background-color: #45a049; }"
            )
            self.start_btn.setEnabled(False)
            self.stop_btn.setEnabled(False)
            self.manual_read_btn.setEnabled(False)
            self.ip_input.setEnabled(True)
            self.port_input.setEnabled(True)
            self.unit_id_input.setEnabled(True)
            self.statusBar().showMessage("Disconnected")

    # ======================================================================
    # Polling
    # ======================================================================
    def _on_start_polling(self):
        if not self.is_connected or not self.worker:
            return

        # Update settings before starting
        self._build_ams_read_groups()
        fc = self.fc_combo.currentIndex() + 1
        self.worker.set_function_code(fc)
        self.worker.set_interval(int(self.interval_spin.value() * 1000))
        self.worker.set_nmea_groups(self.nmea_groups)

        self.worker.start()
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.record_btn.setEnabled(True)
        self.fc_combo.setEnabled(False)
        self._log(f"Polling started (FC{fc}, interval={self.interval_spin.value()}s)")
        self.statusBar().showMessage("Polling...")

    def _on_stop_polling(self):
        if self.is_recording:
            self._stop_recording()
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.wait(3000)
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.record_btn.setEnabled(False)
        self.fc_combo.setEnabled(True)
        self._log("Polling stopped")
        self.statusBar().showMessage("Polling stopped")

    # ======================================================================
    # Manual Read
    # ======================================================================
    def _on_manual_read(self):
        if not self.is_connected:
            return

        host = self.ip_input.text().strip()
        port = self.port_input.value()
        unit_id = self.unit_id_input.value()
        start = self.manual_start_spin.value()
        count = self.manual_count_spin.value()
        fc = self.fc_combo.currentIndex() + 1

        client = ModbusTcpClient(host=host, port=port, timeout=3)
        try:
            if not client.connect():
                self._log("[Manual] Connection failed")
                return

            if fc == 1:
                result = client.read_coils(start, count=count, device_id=unit_id)
            elif fc == 2:
                result = client.read_discrete_inputs(start, count=count, device_id=unit_id)
            elif fc == 3:
                result = client.read_holding_registers(start, count=count, device_id=unit_id)
            elif fc == 4:
                result = client.read_input_registers(start, count=count, device_id=unit_id)
            else:
                self._log(f"[Manual] Unsupported FC: {fc}")
                return

            if result.isError():
                self._log(f"[Manual] Error: {result}")
                return

            if fc in (1, 2):
                values = result.bits[:count]
            else:
                values = result.registers[:count]

            self._log(f"[Manual] FC{fc} @ {start}+{count} => {values}")

            # Update AMS table if addresses match
            now = datetime.now().strftime("%H:%M:%S.%f")[:-3]
            for i, val in enumerate(values):
                addr = start + i
                if addr in self.ams_tags:
                    tag = self.ams_tags[addr]
                    tag.last_value = self._convert_value(val, tag.data_format)
                    tag.last_update = now
            self._refresh_ams_table_values()

        except Exception as e:
            self._log(f"[Manual] Error: {e}")
        finally:
            client.close()

    # ======================================================================
    # AMS Data Handling
    # ======================================================================
    def _build_ams_read_groups(self):
        """Build optimized register groups for AMS tags."""
        if not self.ams_tags:
            if self.worker:
                self.worker.set_ams_groups([])
            return

        addresses = sorted(self.ams_tags.keys())
        max_chunk = self.max_regs_spin.value()
        groups = []
        chunk_start = addresses[0]
        chunk_end = addresses[0]

        for addr in addresses[1:]:
            if addr - chunk_start < max_chunk and addr - chunk_end <= 10:
                chunk_end = addr
            else:
                groups.append((chunk_start, chunk_end - chunk_start + 1))
                chunk_start = addr
                chunk_end = addr
        groups.append((chunk_start, chunk_end - chunk_start + 1))

        if self.worker:
            self.worker.set_ams_groups(groups)
        self._log(f"AMS read groups: {len(groups)} groups covering {len(addresses)} tags")

    def _on_ams_data(self, start_addr: int, values: list):
        """Handle received AMS data from worker."""
        now = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.poll_counter += 1
        self.poll_count_label.setText(str(self.poll_counter))
        self.last_update_label.setText(now)

        for i, raw_val in enumerate(values):
            addr = start_addr + i
            if addr in self.ams_tags:
                tag = self.ams_tags[addr]
                tag.last_value = self._convert_value(raw_val, tag.data_format)
                tag.last_update = now

        self._refresh_ams_table_values()
        self._record_ams_row()

    def _convert_value(self, raw_val, data_format: str) -> float:
        """Convert raw register value based on data format."""
        if data_format == "BOOL":
            if isinstance(raw_val, bool):
                return 1.0 if raw_val else 0.0
            return 1.0 if raw_val else 0.0
        elif data_format == "INT16 Signed":
            if isinstance(raw_val, bool):
                return 1.0 if raw_val else 0.0
            if raw_val > 32767:
                raw_val -= 65536
            return float(raw_val)
        return float(raw_val) if not isinstance(raw_val, bool) else (1.0 if raw_val else 0.0)

    def _refresh_ams_table_values(self):
        """Update AMS table cell values only (not rebuilding rows)."""
        for row_idx in range(self.ams_table.rowCount()):
            addr_item = self.ams_table.item(row_idx, 0)
            if addr_item is None:
                continue
            addr = int(addr_item.text())
            tag = self.ams_tags.get(addr)
            if tag is None:
                continue

            # Value column (3)
            val_str = f"{tag.last_value:.1f}" if tag.last_value is not None else "-"
            val_item = self.ams_table.item(row_idx, 3)
            if val_item:
                val_item.setText(val_str)
                # Color-code based on signal type
                if tag.signal_type == "digital":
                    if tag.last_value is not None and tag.last_value != 0:
                        val_item.setBackground(QColor("#FFCDD2"))  # red-ish
                    else:
                        val_item.setBackground(QColor("#C8E6C9"))  # green-ish
                else:
                    val_item.setBackground(QColor("#E3F2FD"))  # blue-ish

            # Last update column (7)
            time_item = self.ams_table.item(row_idx, 7)
            if time_item and tag.last_update:
                time_item.setText(tag.last_update)

    # ======================================================================
    # NMEA Data Handling
    # ======================================================================
    def _on_nmea_data(self, group_name: str, values: list):
        """Handle received NMEA register data."""
        now = datetime.now().strftime("%H:%M:%S.%f")[:-3]

        # Find group
        for group in self.nmea_groups:
            if group.name == group_name:
                group.last_update = now
                break

        # Convert registers to hex and ASCII
        hex_str = " ".join(f"{v:04X}" for v in values)
        ascii_chars = []
        for v in values:
            hi = (v >> 8) & 0xFF
            lo = v & 0xFF
            ascii_chars.append(chr(hi) if 32 <= hi < 127 else '.')
            ascii_chars.append(chr(lo) if 32 <= lo < 127 else '.')
        ascii_str = "".join(ascii_chars)

        # Try to extract NMEA sentence (starts with $ or !)
        nmea_sentence = ""
        start_idx = ascii_str.find('$')
        if start_idx == -1:
            start_idx = ascii_str.find('!')
        if start_idx >= 0:
            end_idx = ascii_str.find('\r', start_idx)
            if end_idx == -1:
                end_idx = ascii_str.find('\n', start_idx)
            if end_idx == -1:
                end_idx = len(ascii_str)
            nmea_sentence = ascii_str[start_idx:end_idx].rstrip('.\x00')

        self._update_nmea_data_table(group_name, hex_str, ascii_str, nmea_sentence, now)
        self._record_nmea_row(group_name, nmea_sentence)

    def _update_nmea_data_table(self, group_name, hex_str, ascii_str, nmea_sentence, timestamp):
        """Update NMEA data display table."""
        # Find existing row or add new one
        target_row = -1
        for row in range(self.nmea_data_table.rowCount()):
            item = self.nmea_data_table.item(row, 0)
            if item and item.text() == group_name:
                target_row = row
                break

        if target_row == -1:
            target_row = self.nmea_data_table.rowCount()
            self.nmea_data_table.insertRow(target_row)

        self.nmea_data_table.setItem(target_row, 0, QTableWidgetItem(group_name))
        self.nmea_data_table.setItem(target_row, 1, QTableWidgetItem(hex_str))
        self.nmea_data_table.setItem(target_row, 2, QTableWidgetItem(ascii_str))
        self.nmea_data_table.setItem(target_row, 3, QTableWidgetItem(nmea_sentence))
        self.nmea_data_table.setItem(target_row, 4, QTableWidgetItem(timestamp))

    # ======================================================================
    # NMEA Config
    # ======================================================================
    def _on_add_nmea_group(self):
        name = self.nmea_name_input.text().strip()
        if not name:
            QMessageBox.warning(self, "Warning", "Group name is required.")
            return

        # Check duplicate
        for g in self.nmea_groups:
            if g.name == name:
                QMessageBox.warning(self, "Warning", f"Group '{name}' already exists.")
                return

        group = NMEARegisterGroup(
            name=name,
            start_address=self.nmea_start_spin.value(),
            count=self.nmea_count_spin.value(),
            description=self.nmea_desc_input.text().strip()
        )
        self.nmea_groups.append(group)
        self._refresh_nmea_config_table()
        self.nmea_name_input.clear()
        self.nmea_desc_input.clear()
        self._log(f"[NMEA] Added group: {name} @ {group.start_address}+{group.count}")

    def _on_remove_nmea_group(self):
        row = self.nmea_config_table.currentRow()
        if row < 0:
            return
        name = self.nmea_config_table.item(row, 0).text()
        self.nmea_groups = [g for g in self.nmea_groups if g.name != name]
        self._refresh_nmea_config_table()
        self._log(f"[NMEA] Removed group: {name}")

    def _refresh_nmea_config_table(self):
        self.nmea_config_table.setRowCount(len(self.nmea_groups))
        for i, group in enumerate(self.nmea_groups):
            self.nmea_config_table.setItem(i, 0, QTableWidgetItem(group.name))
            self.nmea_config_table.setItem(i, 1, QTableWidgetItem(str(group.start_address)))
            self.nmea_config_table.setItem(i, 2, QTableWidgetItem(str(group.count)))
            self.nmea_config_table.setItem(i, 3, QTableWidgetItem(group.description))
            chk = QTableWidgetItem()
            chk.setCheckState(Qt.CheckState.Checked)
            self.nmea_config_table.setItem(i, 4, chk)

    # ======================================================================
    # Excel Loading
    # ======================================================================
    def _on_load_excel(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Open Excel Tag Map", "",
            "Excel Files (*.xlsx *.xls);;All Files (*)"
        )
        if not file_path:
            return
        self._load_excel(file_path)

    def _load_excel(self, file_path: str):
        try:
            wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
            ws = wb.active
            self.ams_tags.clear()

            row_count = 0
            for row in ws.iter_rows(min_row=2, values_only=True):
                if row[0] is None:
                    continue
                try:
                    addr = int(row[0])
                except (ValueError, TypeError):
                    continue

                tag = TagDefinition(
                    address=addr,
                    tag_name=str(row[1] or ""),
                    description=str(row[2] or ""),
                    unit=str(row[3] or "").replace("'", ""),
                    signal_type=str(row[4] or ""),
                    display_type=str(row[5] or ""),
                    data_format=str(row[6] or ""),
                )
                self.ams_tags[addr] = tag
                row_count += 1

            wb.close()
            self._populate_ams_table()
            self._build_ams_read_groups()
            self.tag_count_label.setText(str(row_count))
            self._log(f"Loaded {row_count} tags from {file_path}")
            self.statusBar().showMessage(f"Loaded {row_count} tags")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to load Excel:\n{e}")
            self._log(f"Excel load error: {e}")

    def _populate_ams_table(self):
        """Rebuild AMS table from loaded tags."""
        self.ams_table.setSortingEnabled(False)
        sorted_tags = sorted(self.ams_tags.values(), key=lambda t: t.address)
        self.ams_table.setRowCount(len(sorted_tags))

        for i, tag in enumerate(sorted_tags):
            self.ams_table.setItem(i, 0, QTableWidgetItem(str(tag.address)))
            self.ams_table.setItem(i, 1, QTableWidgetItem(tag.tag_name))
            self.ams_table.setItem(i, 2, QTableWidgetItem(tag.description))
            self.ams_table.setItem(i, 3, QTableWidgetItem("-"))
            self.ams_table.setItem(i, 4, QTableWidgetItem(tag.unit))
            self.ams_table.setItem(i, 5, QTableWidgetItem(tag.signal_type))
            self.ams_table.setItem(i, 6, QTableWidgetItem(tag.data_format))
            self.ams_table.setItem(i, 7, QTableWidgetItem("-"))

            # Make address column sortable as number
            addr_item = self.ams_table.item(i, 0)
            addr_item.setData(Qt.ItemDataRole.UserRole, tag.address)

        self.ams_table.setSortingEnabled(True)

    # ======================================================================
    # AMS Filter
    # ======================================================================
    def _on_ams_filter_changed(self):
        text = self.ams_filter_input.text().strip().lower()
        type_filter = self.ams_type_filter.currentText()

        for row in range(self.ams_table.rowCount()):
            tag_item = self.ams_table.item(row, 1)
            desc_item = self.ams_table.item(row, 2)
            sig_item = self.ams_table.item(row, 5)

            if tag_item is None:
                continue

            tag_match = text in tag_item.text().lower() or text in desc_item.text().lower()
            type_match = type_filter == "All" or sig_item.text() == type_filter

            show = (not text or tag_match) and type_match
            self.ams_table.setRowHidden(row, not show)

    # ======================================================================
    # CSV Export
    # ======================================================================
    def _on_export_csv(self, data_type: str):
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"RIMS_{data_type}_{timestamp}.csv"
        file_path, _ = QFileDialog.getSaveFileName(
            self, f"Export {data_type.upper()} Data", default_name,
            "CSV Files (*.csv);;All Files (*)"
        )
        if not file_path:
            return

        try:
            with open(file_path, 'w', newline='', encoding='utf-8-sig') as f:
                writer = csv.writer(f)

                if data_type == "ams":
                    writer.writerow([
                        "Address", "Tag Name", "Description", "Value",
                        "Unit", "Signal Type", "Data Format", "Last Update"
                    ])
                    for addr in sorted(self.ams_tags.keys()):
                        tag = self.ams_tags[addr]
                        writer.writerow([
                            tag.address, tag.tag_name, tag.description,
                            tag.last_value if tag.last_value is not None else "",
                            tag.unit, tag.signal_type, tag.data_format,
                            tag.last_update or ""
                        ])
                else:
                    writer.writerow(["Group", "Hex Data", "ASCII", "NMEA Sentence", "Last Update"])
                    for row in range(self.nmea_data_table.rowCount()):
                        row_data = []
                        for col in range(self.nmea_data_table.columnCount()):
                            item = self.nmea_data_table.item(row, col)
                            row_data.append(item.text() if item else "")
                        writer.writerow(row_data)

            self._log(f"Exported {data_type.upper()} data to {file_path}")
            self.statusBar().showMessage(f"Exported to {file_path}")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Export failed:\n{e}")

    # ======================================================================
    # Recording
    # ======================================================================
    def _on_browse_record_dir(self):
        directory = QFileDialog.getExistingDirectory(self, "Select Save Directory")
        if directory:
            self.record_dir_input.setText(directory)

    def _on_record_toggle(self):
        if self.is_recording:
            self._stop_recording()
        else:
            self._start_recording()

    def _start_recording(self):
        save_dir = self.record_dir_input.text().strip()
        if not save_dir:
            # Default: 'data' subfolder next to the script
            save_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
            self.record_dir_input.setText(save_dir)

        os.makedirs(save_dir, exist_ok=True)

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        # AMS CSV
        ams_path = os.path.join(save_dir, f"AMS_{timestamp}.csv")
        self.ams_csv_file = open(ams_path, 'w', newline='', encoding='utf-8-sig')
        self.ams_csv_writer = csv.writer(self.ams_csv_file)
        # Header: Timestamp + all tag addresses as columns
        ams_addrs = sorted(self.ams_tags.keys())
        header = ["Timestamp"]
        for addr in ams_addrs:
            tag = self.ams_tags[addr]
            header.append(f"{addr}_{tag.tag_name}")
        self.ams_csv_writer.writerow(header)
        self._ams_record_addrs = ams_addrs

        # NMEA CSV
        nmea_path = os.path.join(save_dir, f"NMEA_{timestamp}.csv")
        self.nmea_csv_file = open(nmea_path, 'w', newline='', encoding='utf-8-sig')
        self.nmea_csv_writer = csv.writer(self.nmea_csv_file)
        self.nmea_csv_writer.writerow(["Timestamp", "Group", "NMEA Sentence"])

        self.is_recording = True
        self.record_count = 0
        self.record_count_label.setText("Saved rows: 0")
        self.record_btn.setText("■  Stop Recording")
        self.record_btn.setStyleSheet(
            "QPushButton { background-color: #f44336; color: white; font-weight: bold; padding: 6px; }"
            "QPushButton:hover { background-color: #d32f2f; }"
        )
        self.record_status_label.setText(f"● Recording to {save_dir}")
        self.record_status_label.setStyleSheet("color: #f44336; font-weight: bold;")
        self._log(f"[REC] Started → AMS: {ams_path}")
        self._log(f"[REC] Started → NMEA: {nmea_path}")

    def _stop_recording(self):
        if self.ams_csv_file:
            self.ams_csv_file.close()
            self.ams_csv_file = None
            self.ams_csv_writer = None
        if self.nmea_csv_file:
            self.nmea_csv_file.close()
            self.nmea_csv_file = None
            self.nmea_csv_writer = None

        self.is_recording = False
        self.record_btn.setText("●  Start Recording")
        self.record_btn.setStyleSheet(
            "QPushButton { background-color: #FF9800; color: white; font-weight: bold; padding: 6px; }"
            "QPushButton:hover { background-color: #F57C00; }"
            "QPushButton:disabled { background-color: #cccccc; }"
        )
        self.record_status_label.setText("Not recording")
        self.record_status_label.setStyleSheet("color: gray;")
        self._log(f"[REC] Stopped (total {self.record_count} rows saved)")

    def _record_ams_row(self):
        """Write one row of all AMS tag values to CSV."""
        if not self.is_recording or not self.ams_csv_writer:
            return
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        row = [now]
        for addr in self._ams_record_addrs:
            tag = self.ams_tags.get(addr)
            if tag and tag.last_value is not None:
                row.append(f"{tag.last_value:.1f}")
            else:
                row.append("")
        self.ams_csv_writer.writerow(row)
        self.ams_csv_file.flush()
        self.record_count += 1
        self.record_count_label.setText(f"Saved rows: {self.record_count}")

    def _record_nmea_row(self, group_name: str, nmea_sentence: str):
        """Write one NMEA sentence to CSV."""
        if not self.is_recording or not self.nmea_csv_writer:
            return
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        self.nmea_csv_writer.writerow([now, group_name, nmea_sentence])
        self.nmea_csv_file.flush()

    # ======================================================================
    # Error handling
    # ======================================================================
    def _on_error(self, message: str):
        self._log(f"[ERROR] {message}")
        self.statusBar().showMessage(f"Error: {message}")

    # ======================================================================
    # Logging
    # ======================================================================
    def _log(self, message: str):
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        self.log_text.append(f"[{timestamp}] {message}")
        # Auto-scroll to bottom
        scrollbar = self.log_text.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    # ======================================================================
    # Cleanup
    # ======================================================================
    def closeEvent(self, event):
        if self.is_recording:
            self._stop_recording()
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.wait(3000)
        event.accept()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")

    # Global stylesheet
    app.setStyleSheet("""
        QMainWindow { background-color: #f5f5f5; }
        QGroupBox {
            font-weight: bold;
            border: 1px solid #cccccc;
            border-radius: 4px;
            margin-top: 8px;
            padding-top: 12px;
        }
        QGroupBox::title {
            subcontrol-origin: margin;
            left: 10px;
            padding: 0 4px;
        }
        QTableWidget {
            font-size: 12px;
            border: 1px solid #ccc;
        }
        QTableWidget::item:selected {
            background-color: #bbdefb;
            color: black;
        }
        QHeaderView::section {
            background-color: #e0e0e0;
            padding: 4px;
            border: 1px solid #ccc;
            font-weight: bold;
        }
        QTabWidget::pane { border: 1px solid #ccc; }
        QTabBar::tab {
            padding: 8px 16px;
            min-width: 120px;
        }
        QTabBar::tab:selected {
            background-color: #2196F3;
            color: white;
        }
    """)

    window = MainWindow()
    window.show()

    # Auto-load Excel if it exists alongside the script
    import os
    default_excel = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "Simulator_Modbus_IO_RIMS.xlsx")
    if os.path.exists(default_excel):
        window._load_excel(default_excel)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
