#!/usr/bin/env python3
"""
NMEA UDP Listener & Broadcast Relay (PyQt5 GUI)
UDP 포트에서 NMEA 데이터를 수신하여 로그를 표시하고, 브로드캐스트로 재전송합니다.
"""

import socket
import sys
from datetime import datetime

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGroupBox, QLabel, QLineEdit, QPushButton, QSpinBox,
    QTextEdit, QStatusBar
)
from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtGui import QFont


# ---------------------------------------------------------------------------
# NMEA 파싱
# ---------------------------------------------------------------------------
SENTENCE_TYPES = {
    "GGA": "GPS Fix Data",
    "GLL": "Geographic Position",
    "GSA": "GPS DOP and Active Satellites",
    "GSV": "Satellites in View",
    "RMC": "Recommended Minimum Navigation",
    "VTG": "Track Made Good and Ground Speed",
    "ZDA": "Time & Date",
    "HDT": "Heading True",
    "HDG": "Heading, Deviation & Variation",
    "ROT": "Rate of Turn",
    "MWV": "Wind Speed and Angle",
    "DBT": "Depth Below Transducer",
    "DPT": "Depth of Water",
    "MTW": "Mean Temperature of Water",
    "VHW": "Water Speed and Heading",
    "MDA": "Meteorological Composite",
    "XDR": "Transducer Measurement",
    "TTM": "Tracked Target Message",
    "TLL": "Target Latitude and Longitude",
    "OSD": "Own Ship Data",
}


def verify_checksum(sentence: str) -> bool:
    if "*" not in sentence:
        return False
    try:
        data, checksum_str = sentence.strip().split("*")
        data = data.lstrip("$!")
        calculated = 0
        for ch in data:
            calculated ^= ord(ch)
        return calculated == int(checksum_str, 16)
    except (ValueError, IndexError):
        return False


def parse_nmea_line(raw: str) -> dict:
    sentence = raw.strip()
    if not sentence.startswith(("$", "!")):
        return {"valid": False, "raw": sentence}

    checksum_ok = verify_checksum(sentence)
    body = sentence[1:]
    if "*" in body:
        body = body.split("*")[0]
    fields = body.split(",")

    talker_id = fields[0][:2] if len(fields[0]) >= 5 else fields[0][:2]
    sentence_type = fields[0][2:] if len(fields[0]) >= 5 else fields[0]
    description = SENTENCE_TYPES.get(sentence_type, "Unknown")

    return {
        "valid": True,
        "raw": sentence,
        "talker": talker_id,
        "type": sentence_type,
        "description": description,
        "fields": fields[1:],
        "checksum_ok": checksum_ok,
    }


# ---------------------------------------------------------------------------
# UDP 워커 스레드
# ---------------------------------------------------------------------------
class UdpWorker(QThread):
    log_signal = pyqtSignal(str, str)   # (message, level)  level: info|ok|error|data
    status_signal = pyqtSignal(str)

    def __init__(self, recv_port: int, fwd_ip: str, forward_port: int | None):
        super().__init__()
        self.recv_port = recv_port
        self.fwd_ip = fwd_ip
        self.forward_port = forward_port
        self._stop = False

    def run(self):
        try:
            recv_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            recv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            recv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            recv_sock.settimeout(1.0)
            recv_sock.bind(("0.0.0.0", self.recv_port))
        except OSError as e:
            self.log_signal.emit(f"소켓 생성 실패: {e}", "error")
            self.status_signal.emit("error")
            return

        sender = None
        if self.forward_port:
            sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sender.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            # 특정 인터페이스에 바인딩하여 올바른 UDP 패킷으로 전송
            sender.bind(("0.0.0.0", 0))

        self.log_signal.emit(
            f"수신 시작: 0.0.0.0:{self.recv_port}" +
            (f"  →  UDP 브로드캐스트: {self.fwd_ip}:{self.forward_port}" if self.forward_port else ""),
            "info"
        )
        self.status_signal.emit("running")

        count = 0
        while not self._stop:
            try:
                data, _ = recv_sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break

            if sender:
                try:
                    sender.sendto(data, (self.fwd_ip, self.forward_port))
                except OSError:
                    pass

            lines = data.decode("ascii", errors="replace").strip().splitlines()
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                parsed = parse_nmea_line(line)
                count += 1
                now = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                if parsed["valid"]:
                    level = "ok" if parsed["checksum_ok"] else "error"
                    msg = f"[{now}]  {parsed['raw']}"
                else:
                    msg = f"[{now}]  {parsed['raw']}"
                    level = "error"
                self.log_signal.emit(msg, level)

        recv_sock.close()
        if sender:
            sender.close()
        self.log_signal.emit(f"수신 종료. 총 {count}개 문장 처리.", "info")
        self.status_signal.emit("stopped")

    def stop(self):
        self._stop = True


# ---------------------------------------------------------------------------
# 메인 윈도우
# ---------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("NMEA UDP Relay")
        self.setMinimumSize(800, 560)
        self.worker: UdpWorker | None = None

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setSpacing(8)
        root.setContentsMargins(10, 10, 10, 10)

        root.addWidget(self._build_settings())
        root.addWidget(self._build_log(), stretch=1)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("대기 중")

    # -- 설정 패널 -----------------------------------------------------------
    def _build_settings(self) -> QGroupBox:
        grp = QGroupBox("서버 설정")
        lay = QHBoxLayout(grp)
        lay.setSpacing(16)

        # 수신 IP
        lay.addWidget(QLabel("수신 IP:"))
        self.recv_ip = QLineEdit("0.0.0.0")
        self.recv_ip.setFixedWidth(130)
        self.recv_ip.setReadOnly(True)
        self.recv_ip.setStyleSheet("color: gray;")
        lay.addWidget(self.recv_ip)

        # 수신 Port
        lay.addWidget(QLabel("수신 Port:"))
        self.recv_port = QSpinBox()
        self.recv_port.setRange(1, 65535)
        self.recv_port.setValue(10000)
        self.recv_port.setFixedWidth(90)
        lay.addWidget(self.recv_port)

        # 송신 IP
        lay.addWidget(QLabel("송신 IP:"))
        self.fwd_ip = QLineEdit("255.255.255.255")
        self.fwd_ip.setFixedWidth(140)
        self.fwd_ip.setPlaceholderText("예: 192.168.1.255")
        lay.addWidget(self.fwd_ip)

        # 송신 Port
        lay.addWidget(QLabel("송신 Port:"))
        self.fwd_port = QSpinBox()
        self.fwd_port.setRange(0, 65535)
        self.fwd_port.setValue(12000)
        self.fwd_port.setSpecialValueText("사용 안 함")
        self.fwd_port.setFixedWidth(110)
        lay.addWidget(self.fwd_port)

        lay.addStretch()

        # 시작 / 정지 버튼
        self.start_btn = QPushButton("▶  시작")
        self.start_btn.setFixedWidth(100)
        self.start_btn.setStyleSheet(
            "QPushButton{background:#4CAF50;color:white;font-weight:bold;padding:6px}"
            "QPushButton:hover{background:#45a049}"
            "QPushButton:disabled{background:#ccc}"
        )
        self.start_btn.clicked.connect(self._on_start)
        lay.addWidget(self.start_btn)

        self.stop_btn = QPushButton("■  정지")
        self.stop_btn.setFixedWidth(100)
        self.stop_btn.setEnabled(False)
        self.stop_btn.setStyleSheet(
            "QPushButton{background:#f44336;color:white;font-weight:bold;padding:6px}"
            "QPushButton:hover{background:#d32f2f}"
            "QPushButton:disabled{background:#ccc}"
        )
        self.stop_btn.clicked.connect(self._on_stop)
        lay.addWidget(self.stop_btn)

        return grp

    # -- 로그 패널 -----------------------------------------------------------
    def _build_log(self) -> QGroupBox:
        grp = QGroupBox("수신 로그")
        lay = QVBoxLayout(grp)
        lay.setContentsMargins(6, 6, 6, 6)

        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(QFont("Consolas", 9))
        self.log_view.setStyleSheet("background:#1e1e1e; color:#d4d4d4;")
        lay.addWidget(self.log_view)

        clear_btn = QPushButton("로그 지우기")
        clear_btn.setFixedWidth(100)
        clear_btn.clicked.connect(self.log_view.clear)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_row.addWidget(clear_btn)
        lay.addLayout(btn_row)

        return grp

    # -- 이벤트 핸들러 -------------------------------------------------------
    def _on_start(self):
        recv_port = self.recv_port.value()
        fwd_ip = self.fwd_ip.text().strip() or "255.255.255.255"
        fwd = self.fwd_port.value()
        forward_port = fwd if fwd > 0 else None

        self.worker = UdpWorker(recv_port, fwd_ip, forward_port)
        self.worker.log_signal.connect(self._append_log)
        self.worker.status_signal.connect(self._on_status)
        self.worker.start()

        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.recv_port.setEnabled(False)
        self.fwd_ip.setEnabled(False)
        self.fwd_port.setEnabled(False)

    def _on_stop(self):
        if self.worker:
            self.worker.stop()
            self.worker.wait(3000)
            self.worker = None
        self._set_stopped_ui()

    def _set_stopped_ui(self):
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.recv_port.setEnabled(True)
        self.fwd_ip.setEnabled(True)
        self.fwd_port.setEnabled(True)

    def _on_status(self, status: str):
        if status == "running":
            fwd_info = (
                f"  →  {self.fwd_ip.text()}:{self.fwd_port.value()}"
                if self.fwd_port.value() > 0 else ""
            )
            self.status_bar.showMessage(
                f"실행 중  |  수신 0.0.0.0:{self.recv_port.value()}{fwd_info}"
            )
        elif status == "stopped":
            self.status_bar.showMessage("정지됨")
            self._set_stopped_ui()
        elif status == "error":
            self.status_bar.showMessage("오류 발생 - 설정을 확인하세요")
            self._set_stopped_ui()

    # 색상 매핑
    _COLORS = {
        "info":  "#569cd6",   # 파란색
        "ok":    "#6a9955",   # 녹색
        "error": "#f44747",   # 빨간색
        "data":  "#d4d4d4",   # 흰색
    }

    def _append_log(self, message: str, level: str):
        color = self._COLORS.get(level, "#d4d4d4")
        # HTML 특수문자 이스케이프 처리 후 색상 적용
        escaped = (
            message
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        self.log_view.append(f'<span style="color:{color}">{escaped}</span>')
        self.log_view.verticalScrollBar().setValue(
            self.log_view.verticalScrollBar().maximum()
        )

    def closeEvent(self, event):
        if self.worker:
            self.worker.stop()
            self.worker.wait(2000)
        event.accept()


# ---------------------------------------------------------------------------
# 진입점
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = MainWindow()
    win.show()
    sys.exit(app.exec())
