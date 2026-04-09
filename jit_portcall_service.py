"""
JIT (Just-In-Time) Port Call Data Exchange Service
NMEA 데이터 기반 선박-육상 JIT Port Call 데이터 교환
IMO Compendium / ISO 28005 / DCSA JIT 표준 기반
"""

import sys
import os
import json
import math
import threading
import uuid
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass, field
from typing import Optional
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse
import xml.etree.ElementTree as ET
import xml.dom.minidom

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGridLayout, QGroupBox, QLabel, QLineEdit, QPushButton, QComboBox,
    QSpinBox, QDoubleSpinBox, QTabWidget, QTableWidget, QTableWidgetItem,
    QTextEdit, QHeaderView, QSplitter, QFileDialog, QMessageBox,
    QCheckBox, QStatusBar, QDateTimeEdit, QFormLayout, QFrame,
    QTreeWidget, QTreeWidgetItem, QDialog, QDialogButtonBox, QTextBrowser
)
from PyQt6.QtCore import Qt, QTimer, QThread, pyqtSignal, QDateTime
from PyQt6.QtGui import QColor, QFont, QAction, QTextCharFormat

from pymodbus.client import ModbusTcpClient


# =========================================================================
# Constants & Lookup Tables
# =========================================================================

# DCSA JIT Port Call timestamp types
TIMESTAMP_TYPES = {
    "ETA": "Estimated Time of Arrival",
    "RTA": "Requested Time of Arrival",
    "PTA": "Planned Time of Arrival",
    "ATA": "Actual Time of Arrival",
    "ETD": "Estimated Time of Departure",
    "RTD": "Requested Time of Departure",
    "PTD": "Planned Time of Departure",
    "ATD": "Actual Time of Departure",
    "ETS": "Estimated Time of Start",
    "ETC": "Estimated Time of Completion",
    "ATS": "Actual Time of Start",
    "ATC": "Actual Time of Completion",
}

# ISO 28005 service codes
SERVICE_CODES = {
    "3021": "ETD - Estimated Time of Departure",
    "3023": "PTD - Planned Time of Departure",
    "3024": "ATD - Actual Time of Departure",
    "3011": "ETA - Estimated Time of Arrival",
    "3013": "PTA - Planned Time of Arrival",
    "3014": "ATA - Actual Time of Arrival",
    "3031": "RTA - Requested Time of Arrival",
    "3041": "ETS - Estimated Time of Service Start",
    "3044": "ATS - Actual Time of Service Start",
    "3051": "ETC - Estimated Time of Completion",
    "3054": "ATC - Actual Time of Completion",
}

# DCSA JIT Port Call locations
PORT_LOCATIONS = {
    "Berth": "Berth",
    "PBP": "Pilot Boarding Place",
    "Anchorage": "Anchorage",
    "Terminal": "Terminal",
    "Port": "Port Area",
}

# Korean major ports (UN/LOCODE)
KOREAN_PORTS = {
    "KRPUS": {"name": "Busan", "lat": 35.0795, "lon": 129.0756},
    "KRINC": {"name": "Incheon", "lat": 37.4563, "lon": 126.5922},
    "KRPTK": {"name": "Pyeongtaek", "lat": 36.9910, "lon": 126.8236},
    "KRKAN": {"name": "Gwangyang", "lat": 34.9300, "lon": 127.6956},
    "KRULS": {"name": "Ulsan", "lat": 35.5000, "lon": 129.3833},
    "KRMOK": {"name": "Mokpo", "lat": 34.7933, "lon": 126.3817},
}

INTL_PORTS = {
    "CNSHA": {"name": "Shanghai", "lat": 31.2304, "lon": 121.4737},
    "SGSIN": {"name": "Singapore", "lat": 1.2644, "lon": 103.8200},
    "JPTYO": {"name": "Tokyo", "lat": 35.6528, "lon": 139.8395},
    "HKHKG": {"name": "Hong Kong", "lat": 22.2783, "lon": 114.1747},
    "VNHPH": {"name": "Haiphong", "lat": 20.8449, "lon": 106.6881},
}

ALL_PORTS = {**KOREAN_PORTS, **INTL_PORTS}

# Message function codes (ISO 28005)
MSG_FUNCTIONS = {
    "9": "Original",
    "1": "Cancellation",
    "4": "Change/Update",
    "5": "Replace",
}


# =========================================================================
# Data Models
# =========================================================================

@dataclass
class ShipInfo:
    imo_number: str = "9876543"
    ship_name: str = "K-MARIN ACE"
    call_sign: str = "DSKP5"
    mmsi: str = "440123456"
    flag_state: str = "KR"
    ship_type: str = "79"           # Container Ship
    gross_tonnage: float = 45321.0
    net_tonnage: float = 27800.0


@dataclass
class VoyageInfo:
    voyage_number: str = ""
    port_of_departure: str = "CNSHA"
    port_of_arrival: str = "KRPUS"
    ship_stay_ref: str = ""         # Port call reference


@dataclass
class NMEAData:
    """Current vessel NMEA navigation data."""
    latitude: float = 0.0
    longitude: float = 0.0
    speed_knots: float = 0.0
    course_over_ground: float = 0.0
    heading_true: float = 0.0
    depth: float = 0.0
    wind_speed: float = 0.0
    wind_angle: float = 0.0
    timestamp: str = ""


@dataclass
class JITTimestamp:
    """A single JIT Port Call timestamp event."""
    timestamp_id: str = ""
    timestamp_type: str = ""        # ETA, RTA, PTA, ATA, ...
    event_datetime: str = ""        # ISO 8601
    location_type: str = ""         # Berth, PBP, Anchorage, ...
    location_name: str = ""
    publisher: str = ""             # Carrier, Port Authority, ...
    direction: str = "Arrival"      # Arrival / Departure
    dcsa_code: int = 0
    imo_number_ref: str = ""
    service_code: str = ""
    status: str = "Pending"         # Pending, Accepted, Rejected


@dataclass
class JITMessage:
    """ISO 28005 JIT message."""
    message_id: str = ""
    message_ref: str = ""
    function_code: str = "9"
    created_time: str = ""
    sender_id: str = ""
    sender_name: str = ""
    sender_role: str = ""
    ship_imo: str = ""
    ship_name: str = ""
    direction: str = "A"            # A=Arrival, D=Departure
    service_code: str = ""
    time_type: str = ""             # Estimated, Planned, Actual, Requested
    event_datetime: str = ""
    location_code: str = ""
    location_name: str = ""
    port_code: str = ""
    voyage_number: str = ""
    ship_stay_ref: str = ""
    # Response fields
    message_status: int = 0         # 1=Accepted
    service_status: int = 0         # 1=Accepted
    is_response: bool = False
    is_final: bool = False
    xml_content: str = ""


# =========================================================================
# Navigation / ETA Calculator
# =========================================================================

def haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance in nautical miles."""
    R_nm = 3440.065  # Earth radius in nautical miles
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2 +
         math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
         math.sin(dlon / 2) ** 2)
    c = 2 * math.asin(math.sqrt(a))
    return R_nm * c


def calculate_eta(lat: float, lon: float, speed_kn: float,
                  dest_lat: float, dest_lon: float) -> tuple[float, Optional[datetime]]:
    """Calculate ETA given current position, speed, and destination.
    Returns (distance_nm, eta_datetime or None if speed is 0).
    """
    dist = haversine_nm(lat, lon, dest_lat, dest_lon)
    if speed_kn <= 0.1:
        return dist, None
    hours = dist / speed_kn
    eta = datetime.now(timezone.utc) + timedelta(hours=hours)
    return dist, eta


def bearing_to(lat1, lon1, lat2, lon2) -> float:
    """Calculate initial bearing from point 1 to point 2 in degrees."""
    lat1, lon1, lat2, lon2 = map(math.radians, [lat1, lon1, lat2, lon2])
    dlon = lon2 - lon1
    x = math.sin(dlon) * math.cos(lat2)
    y = (math.cos(lat1) * math.sin(lat2) -
         math.sin(lat1) * math.cos(lat2) * math.cos(dlon))
    return (math.degrees(math.atan2(x, y)) + 360) % 360


# =========================================================================
# ISO 28005 XML Message Builder / Parser
# =========================================================================

class ISO28005Builder:
    """Build ISO 28005 XML messages for JIT Port Call."""

    NS = "urn:iso:std:iso:28005:ed-1"

    @staticmethod
    def build_jit_message(msg: JITMessage) -> str:
        """Build a complete ISO 28005 JIT XML message."""
        root = ET.Element("EPCMessage")
        root.set("xmlns", ISO28005Builder.NS)

        # --- Header ---
        header = ET.SubElement(root, "EPCMessageHeader")
        ET.SubElement(header, "MessageFunctionCode").text = msg.function_code
        ET.SubElement(header, "SentTime").text = msg.created_time
        ET.SubElement(header, "MessageReference").text = msg.message_ref
        ET.SubElement(header, "Version").text = "1.0"

        ad = ET.SubElement(header, "ArrivalDeparture")
        ad.text = msg.direction

        if msg.is_response and msg.is_final:
            ET.SubElement(header, "Final").text = "true"

        # Ship ID
        ship_id = ET.SubElement(header, "ShipId")
        ET.SubElement(ship_id, "IMONumber").text = msg.ship_imo
        ET.SubElement(ship_id, "ShipName").text = msg.ship_name

        # Message manifest
        manifest = ET.SubElement(header, "MessageManifest")
        ET.SubElement(manifest, "HasBody").text = "true"
        ET.SubElement(manifest, "HasAttachments").text = "false"
        if msg.is_response:
            reply = ET.SubElement(manifest, "ReplyType")
            reply.text = "Response"

        # --- Body ---
        body = ET.SubElement(root, "EPCMessageBody")

        # Ship Agent (sender)
        contact = ET.SubElement(body, "Contact")
        ET.SubElement(contact, "ContactTypeCode").text = msg.sender_role
        ET.SubElement(contact, "Identifier").text = msg.sender_id
        ET.SubElement(contact, "Name").text = msg.sender_name

        # Voyage
        ET.SubElement(body, "VoyageNumber").text = msg.voyage_number

        # Ship Stay Reference
        if msg.ship_stay_ref:
            ET.SubElement(body, "ShipStayReference").text = msg.ship_stay_ref

        # Port of Arrival / Departure with timestamps
        if msg.direction == "A":
            port_elem = ET.SubElement(body, "PortOfArrival")
            time_elem_name = "Arrival"
        else:
            port_elem = ET.SubElement(body, "PortOfDeparture")
            time_elem_name = "Departure"

        location = ET.SubElement(port_elem, "Location")
        if msg.port_code:
            ET.SubElement(location, "UNLoCode").text = msg.port_code
        if msg.location_name:
            ET.SubElement(location, "Name").text = msg.location_name

        # Distance to destination
        if hasattr(msg, '_distance_nm') and msg._distance_nm:
            ET.SubElement(location, "NauticalMilesToDestination").text = (
                f"{msg._distance_nm:.1f}")

        # Position
        if hasattr(msg, '_latitude') and msg._latitude:
            pos = ET.SubElement(location, "Position")
            ET.SubElement(pos, "Latitude").text = f"{msg._latitude:.6f}"
            ET.SubElement(pos, "Longitude").text = f"{msg._longitude:.6f}"

        # Time element
        time_elem = ET.SubElement(port_elem, time_elem_name)
        ET.SubElement(time_elem, "TimeType").text = msg.time_type
        ET.SubElement(time_elem, "dateTime").text = msg.event_datetime

        # Location-specific elements (Berth, PBP, Anchorage, Terminal)
        if msg.location_code and msg.location_code != "Port":
            loc_type_map = {
                "Berth": "BerthArrival" if msg.direction == "A" else "BerthDeparture",
                "PBP": "PilotBoardingPlaceArrival" if msg.direction == "A" else "PilotBoardingPlaceDeparture",
                "Anchorage": "AnchorageArrival" if msg.direction == "A" else "AnchorageDeparture",
                "Terminal": "TerminalArrival" if msg.direction == "A" else "TerminalDeparture",
            }
            elem_name = loc_type_map.get(msg.location_code)
            if elem_name:
                loc_elem = ET.SubElement(body, elem_name)
                loc_sub = ET.SubElement(loc_elem, "Location")
                ET.SubElement(loc_sub, "Name").text = msg.location_name or msg.location_code
                time_sub = ET.SubElement(loc_elem, time_elem_name)
                ET.SubElement(time_sub, "TimeType").text = msg.time_type
                ET.SubElement(time_sub, "dateTime").text = msg.event_datetime

        # Service code
        if msg.service_code:
            svc = ET.SubElement(body, "ServiceCode")
            svc.text = msg.service_code

        # Response-specific: Message Status and Service Status
        if msg.is_response:
            ms = ET.SubElement(body, "MessageStatus")
            ET.SubElement(ms, "ReferenceCode").text = msg.message_ref
            ET.SubElement(ms, "StatusCode").text = str(msg.message_status)

            if msg.service_status:
                ss = ET.SubElement(body, "ServiceStatus")
                ET.SubElement(ss, "ServiceReference").text = "155"
                ET.SubElement(ss, "StatusCode").text = str(msg.service_status)

        # Pretty print
        rough = ET.tostring(root, encoding="unicode", xml_declaration=True)
        dom = xml.dom.minidom.parseString(rough)
        return dom.toprettyxml(indent="  ", encoding=None)

    @staticmethod
    def parse_jit_message(xml_str: str) -> JITMessage:
        """Parse an ISO 28005 XML JIT message."""
        root = ET.fromstring(xml_str)
        ns = {"": ISO28005Builder.NS}

        msg = JITMessage()
        msg.xml_content = xml_str

        # Strip namespace helper
        def find(parent, path):
            # Try with and without namespace
            elem = parent.find(path)
            if elem is None:
                elem = parent.find(path, ns)
            if elem is None:
                # Try stripping all namespaces
                for child in parent.iter():
                    tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                    if tag == path.split("/")[-1]:
                        return child
            return elem

        def text(parent, path, default=""):
            elem = find(parent, path)
            return elem.text if elem is not None and elem.text else default

        # Header
        header = root.find("EPCMessageHeader") or root.find(f"{{{ISO28005Builder.NS}}}EPCMessageHeader") or root[0]
        msg.function_code = text(header, "MessageFunctionCode")
        msg.created_time = text(header, "SentTime")
        msg.message_ref = text(header, "MessageReference")
        msg.direction = text(header, "ArrivalDeparture", "A")
        msg.is_final = text(header, "Final") == "true"

        ship_id = find(header, "ShipId")
        if ship_id is not None:
            msg.ship_imo = text(ship_id, "IMONumber")
            msg.ship_name = text(ship_id, "ShipName")

        # Body
        body = root.find("EPCMessageBody") or root.find(f"{{{ISO28005Builder.NS}}}EPCMessageBody")
        if body is None and len(root) > 1:
            body = root[1]

        if body is not None:
            msg.voyage_number = text(body, "VoyageNumber")
            msg.ship_stay_ref = text(body, "ShipStayReference")
            msg.service_code = text(body, "ServiceCode")

            contact = find(body, "Contact")
            if contact is not None:
                msg.sender_role = text(contact, "ContactTypeCode")
                msg.sender_id = text(contact, "Identifier")
                msg.sender_name = text(contact, "Name")

            # Find time data from PortOfArrival or PortOfDeparture
            for port_tag in ["PortOfArrival", "PortOfDeparture",
                             "BerthArrival", "PilotBoardingPlaceArrival",
                             "AnchorageArrival", "TerminalArrival"]:
                port_elem = find(body, port_tag)
                if port_elem is not None:
                    loc = find(port_elem, "Location")
                    if loc is not None:
                        msg.port_code = text(loc, "UNLoCode")
                        msg.location_name = text(loc, "Name")
                    for time_tag in ["Arrival", "Departure"]:
                        time_elem = find(port_elem, time_tag)
                        if time_elem is not None:
                            msg.time_type = text(time_elem, "TimeType")
                            msg.event_datetime = text(time_elem, "dateTime")
                            break
                    if msg.event_datetime:
                        break

            # Response fields
            ms = find(body, "MessageStatus")
            if ms is not None:
                msg.is_response = True
                msg.message_status = int(text(ms, "StatusCode", "0"))
            ss = find(body, "ServiceStatus")
            if ss is not None:
                msg.service_status = int(text(ss, "StatusCode", "0"))

        return msg


# =========================================================================
# NMEA Reader (from Modbus)
# =========================================================================

class NMEAModbusReader(QThread):
    """Read NMEA data from Modbus TCP server (from simulator or real device)."""
    data_updated = pyqtSignal(object)  # NMEAData
    log_signal = pyqtSignal(str)
    connection_changed = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.host = "127.0.0.1"
        self.port = 502
        self.unit_id = 1
        self.interval_ms = 1000
        self._running = False

        # NMEA register layout (matches simulator_server.py defaults)
        self.nmea_layout = {
            "GGA": (2000, 40),
            "RMC": (2040, 40),
            "HDT": (2080, 20),
            "VTG": (2100, 30),
            "MWV": (2130, 20),
            "DPT": (2150, 10),
        }

    def stop(self):
        self._running = False

    def run(self):
        self._running = True
        client = ModbusTcpClient(host=self.host, port=self.port, timeout=3)
        try:
            if not client.connect():
                self.log_signal.emit(f"Cannot connect to Modbus {self.host}:{self.port}")
                self.connection_changed.emit(False)
                return
        except Exception as e:
            self.log_signal.emit(f"Connection error: {e}")
            self.connection_changed.emit(False)
            return

        self.connection_changed.emit(True)
        self.log_signal.emit(f"Connected to Modbus {self.host}:{self.port}")

        while self._running:
            try:
                nmea = NMEAData(timestamp=datetime.now(timezone.utc).isoformat())
                for name, (start, count) in self.nmea_layout.items():
                    result = client.read_holding_registers(
                        start, count=count, device_id=self.unit_id)
                    if result.isError():
                        continue
                    regs = result.registers[:count]
                    sentence = self._regs_to_ascii(regs)
                    self._parse_sentence(name, sentence, nmea)

                self.data_updated.emit(nmea)
            except Exception as e:
                self.log_signal.emit(f"Read error: {e}")
                break
            self.msleep(self.interval_ms)

        client.close()
        self.connection_changed.emit(False)

    def _regs_to_ascii(self, regs: list[int]) -> str:
        chars = []
        for v in regs:
            hi = (v >> 8) & 0xFF
            lo = v & 0xFF
            chars.append(chr(hi) if 32 <= hi < 127 else '')
            chars.append(chr(lo) if 32 <= lo < 127 else '')
        raw = "".join(chars)
        start = raw.find('$')
        if start < 0:
            start = raw.find('!')
        if start < 0:
            return ""
        end = raw.find('\r', start)
        if end < 0:
            end = raw.find('\n', start)
        if end < 0:
            end = len(raw)
        return raw[start:end].strip('\x00. ')

    def _parse_sentence(self, name: str, sentence: str, nmea: NMEAData):
        if not sentence or not sentence.startswith('$'):
            return
        # Remove checksum
        if '*' in sentence:
            sentence = sentence[:sentence.index('*')]
        parts = sentence.split(',')

        if name == "GGA" and len(parts) >= 10:
            nmea.latitude = self._parse_lat(parts[2], parts[3])
            nmea.longitude = self._parse_lon(parts[4], parts[5])
        elif name == "RMC" and len(parts) >= 10:
            nmea.latitude = self._parse_lat(parts[3], parts[4])
            nmea.longitude = self._parse_lon(parts[5], parts[6])
            try:
                nmea.speed_knots = float(parts[7])
            except (ValueError, IndexError):
                pass
            try:
                nmea.course_over_ground = float(parts[8])
            except (ValueError, IndexError):
                pass
        elif name == "HDT" and len(parts) >= 2:
            try:
                nmea.heading_true = float(parts[1])
            except ValueError:
                pass
        elif name == "VTG" and len(parts) >= 6:
            try:
                nmea.course_over_ground = float(parts[1])
            except (ValueError, IndexError):
                pass
            try:
                nmea.speed_knots = float(parts[5])
            except (ValueError, IndexError):
                pass
        elif name == "MWV" and len(parts) >= 4:
            try:
                nmea.wind_angle = float(parts[1])
                nmea.wind_speed = float(parts[3])
            except (ValueError, IndexError):
                pass
        elif name == "DPT" and len(parts) >= 2:
            try:
                nmea.depth = float(parts[1])
            except ValueError:
                pass

    @staticmethod
    def _parse_lat(raw: str, ns: str) -> float:
        if not raw:
            return 0.0
        try:
            d = int(raw[:2])
            m = float(raw[2:])
            val = d + m / 60.0
            return -val if ns == 'S' else val
        except (ValueError, IndexError):
            return 0.0

    @staticmethod
    def _parse_lon(raw: str, ew: str) -> float:
        if not raw:
            return 0.0
        try:
            d = int(raw[:3])
            m = float(raw[3:])
            val = d + m / 60.0
            return -val if ew == 'W' else val
        except (ValueError, IndexError):
            return 0.0


# =========================================================================
# Shore-side HTTP API Server
# =========================================================================

class ShoreAPIHandler(BaseHTTPRequestHandler):
    """HTTP request handler for shore-side JIT API."""

    server_ref = None  # Will be set to the ShoreHTTPServer instance

    def log_message(self, format, *args):
        if self.server_ref and hasattr(self.server_ref, 'log_callback'):
            self.server_ref.log_callback(f"[API] {args[0]}")

    def do_POST(self):
        path = urlparse(self.path).path
        content_len = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(content_len).decode('utf-8') if content_len > 0 else ""

        if path == "/jit/message":
            self._handle_jit_message(body)
        elif path == "/jit/timestamp":
            self._handle_jit_timestamp(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path

        if path == "/jit/timestamps":
            self._get_timestamps()
        elif path == "/jit/status":
            self._send_json(200, {"status": "running", "role": "shore"})
        else:
            self.send_response(404)
            self.end_headers()

    def _handle_jit_message(self, xml_body: str):
        """Process incoming ISO 28005 JIT message from ship."""
        try:
            msg = ISO28005Builder.parse_jit_message(xml_body)
            msg.xml_content = xml_body

            if self.server_ref and hasattr(self.server_ref, 'message_callback'):
                self.server_ref.message_callback(msg)

            # Build response
            response_msg = JITMessage(
                message_id=str(uuid.uuid4()),
                message_ref=msg.message_ref,
                function_code=msg.function_code,
                created_time=datetime.now(timezone.utc).isoformat(),
                sender_id="PORT-AUTH-001",
                sender_name="Port Authority",
                sender_role="HA",  # Harbour Authority
                ship_imo=msg.ship_imo,
                ship_name=msg.ship_name,
                direction=msg.direction,
                service_code=msg.service_code,
                time_type=msg.time_type,
                event_datetime=msg.event_datetime,
                port_code=msg.port_code,
                location_name=msg.location_name,
                voyage_number=msg.voyage_number,
                ship_stay_ref=msg.ship_stay_ref,
                is_response=True,
                message_status=1,   # Accepted
                service_status=1,   # Accepted
                is_final=True,
            )
            response_xml = ISO28005Builder.build_jit_message(response_msg)
            self._send_xml(200, response_xml)

        except Exception as e:
            self._send_json(400, {"error": str(e)})

    def _handle_jit_timestamp(self, json_body: str):
        """Process JSON timestamp update."""
        try:
            data = json.loads(json_body)
            if self.server_ref and hasattr(self.server_ref, 'timestamp_callback'):
                self.server_ref.timestamp_callback(data)
            self._send_json(200, {"status": "accepted"})
        except Exception as e:
            self._send_json(400, {"error": str(e)})

    def _get_timestamps(self):
        timestamps = []
        if self.server_ref and hasattr(self.server_ref, 'get_timestamps'):
            timestamps = self.server_ref.get_timestamps()
        self._send_json(200, timestamps)

    def _send_json(self, code, data):
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def _send_xml(self, code, xml_str):
        self.send_response(code)
        self.send_header("Content-Type", "application/xml; charset=utf-8")
        self.end_headers()
        self.wfile.write(xml_str.encode("utf-8"))


class ShoreHTTPServer(threading.Thread):
    """Run shore-side HTTP server in a thread."""

    def __init__(self, host="0.0.0.0", port=8080):
        super().__init__(daemon=True)
        self.host = host
        self.port = port
        self.httpd = None
        self.message_callback = None
        self.timestamp_callback = None
        self.get_timestamps = None
        self.log_callback = None

    def run(self):
        ShoreAPIHandler.server_ref = self
        self.httpd = HTTPServer((self.host, self.port), ShoreAPIHandler)
        self.httpd.serve_forever()

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()


# =========================================================================
# Main Window
# =========================================================================

class JITPortCallWindow(QMainWindow):
    # Signals for thread-safe UI updates from HTTP callbacks
    _sig_message_received = pyqtSignal(object)
    _sig_timestamp_received = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("JIT Port Call Data Exchange Service")
        self.setMinimumSize(1360, 880)

        # State
        self.ship = ShipInfo()
        self.voyage = VoyageInfo()
        self.current_nmea = NMEAData()
        self.jit_timestamps: list[JITTimestamp] = []
        self.message_log: list[JITMessage] = []
        self.nmea_reader: Optional[NMEAModbusReader] = None
        self.shore_server: Optional[ShoreHTTPServer] = None
        self.nmea_connected = False

        self._build_ui()
        self._connect_signals()
        self._init_auto_update()

    # ==================================================================
    # UI Construction
    # ==================================================================
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(8, 8, 8, 8)

        # Top bar: connections
        top = QHBoxLayout()
        top.addWidget(self._build_modbus_group())
        top.addWidget(self._build_shore_api_group())
        top.addWidget(self._build_ship_info_group())
        layout.addLayout(top)

        # Tabs
        splitter = QSplitter(Qt.Orientation.Vertical)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_ship_tab(), "Ship (Navigation & ETA)")
        self.tabs.addTab(self._build_shore_tab(), "Shore (Port Operations)")
        self.tabs.addTab(self._build_timeline_tab(), "JIT Timeline")
        self.tabs.addTab(self._build_message_tab(), "ISO 28005 Messages")
        splitter.addWidget(self.tabs)

        splitter.addWidget(self._build_log_group())
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter)

        self.statusBar().showMessage("Ready - Connect to Modbus and start shore API")

    # -- Modbus Connection --------------------------------------------------
    def _build_modbus_group(self) -> QGroupBox:
        grp = QGroupBox("NMEA Source (Modbus TCP)")
        lay = QGridLayout(grp)
        lay.addWidget(QLabel("IP:"), 0, 0)
        self.modbus_ip = QLineEdit("127.0.0.1")
        lay.addWidget(self.modbus_ip, 0, 1)
        lay.addWidget(QLabel("Port:"), 1, 0)
        self.modbus_port = QSpinBox()
        self.modbus_port.setRange(1, 65535)
        self.modbus_port.setValue(502)
        lay.addWidget(self.modbus_port, 1, 1)
        self.modbus_connect_btn = QPushButton("Connect NMEA")
        self.modbus_connect_btn.setStyleSheet(
            "QPushButton{background:#4CAF50;color:white;font-weight:bold;padding:6px}")
        lay.addWidget(self.modbus_connect_btn, 2, 0, 1, 2)
        self.modbus_status = QLabel("● Disconnected")
        self.modbus_status.setStyleSheet("color:red;font-weight:bold")
        lay.addWidget(self.modbus_status, 3, 0, 1, 2)
        return grp

    # -- Shore API ----------------------------------------------------------
    def _build_shore_api_group(self) -> QGroupBox:
        grp = QGroupBox("Shore API Server")
        lay = QGridLayout(grp)
        lay.addWidget(QLabel("Bind IP:"), 0, 0)
        self.api_ip = QLineEdit("0.0.0.0")
        lay.addWidget(self.api_ip, 0, 1)
        lay.addWidget(QLabel("Port:"), 1, 0)
        self.api_port = QSpinBox()
        self.api_port.setRange(1, 65535)
        self.api_port.setValue(8080)
        lay.addWidget(self.api_port, 1, 1)
        self.api_start_btn = QPushButton("Start Shore API")
        self.api_start_btn.setStyleSheet(
            "QPushButton{background:#FF9800;color:white;font-weight:bold;padding:6px}")
        lay.addWidget(self.api_start_btn, 2, 0, 1, 2)
        self.api_status = QLabel("● Stopped")
        self.api_status.setStyleSheet("color:red;font-weight:bold")
        lay.addWidget(self.api_status, 3, 0, 1, 2)
        return grp

    # -- Ship Info ----------------------------------------------------------
    def _build_ship_info_group(self) -> QGroupBox:
        grp = QGroupBox("Ship & Voyage")
        lay = QGridLayout(grp)

        lay.addWidget(QLabel("IMO:"), 0, 0)
        self.imo_input = QLineEdit(self.ship.imo_number)
        lay.addWidget(self.imo_input, 0, 1)
        lay.addWidget(QLabel("Ship Name:"), 0, 2)
        self.ship_name_input = QLineEdit(self.ship.ship_name)
        lay.addWidget(self.ship_name_input, 0, 3)
        lay.addWidget(QLabel("Call Sign:"), 1, 0)
        self.callsign_input = QLineEdit(self.ship.call_sign)
        lay.addWidget(self.callsign_input, 1, 1)
        lay.addWidget(QLabel("MMSI:"), 1, 2)
        self.mmsi_input = QLineEdit(self.ship.mmsi)
        lay.addWidget(self.mmsi_input, 1, 3)
        lay.addWidget(QLabel("Voyage No:"), 2, 0)
        self.voyage_input = QLineEdit("KMA2025AUG15")
        lay.addWidget(self.voyage_input, 2, 1)

        # Departure port
        lay.addWidget(QLabel("Departure:"), 2, 2)
        self.departure_combo = QComboBox()
        self.departure_combo.setEditable(True)
        self.departure_combo.addItem("-- Custom (enter below) --", "CUSTOM")
        for code, info in ALL_PORTS.items():
            self.departure_combo.addItem(f"{code} - {info['name']}", code)
        self.departure_combo.setCurrentIndex(
            list(ALL_PORTS.keys()).index("CNSHA") + 1)
        self.departure_combo.currentIndexChanged.connect(self._on_departure_changed)
        lay.addWidget(self.departure_combo, 2, 3, 1, 3)

        # Departure custom coordinates
        lay.addWidget(QLabel("Dep Lat:"), 3, 0)
        self.dep_lat_spin = QDoubleSpinBox()
        self.dep_lat_spin.setRange(-90, 90)
        self.dep_lat_spin.setDecimals(4)
        self.dep_lat_spin.setValue(31.2304)
        lay.addWidget(self.dep_lat_spin, 3, 1)
        lay.addWidget(QLabel("Dep Lon:"), 3, 2)
        self.dep_lon_spin = QDoubleSpinBox()
        self.dep_lon_spin.setRange(-180, 180)
        self.dep_lon_spin.setDecimals(4)
        self.dep_lon_spin.setValue(121.4737)
        lay.addWidget(self.dep_lon_spin, 3, 3)
        lay.addWidget(QLabel("Dep Name:"), 3, 4)
        self.dep_name_input = QLineEdit("Shanghai")
        lay.addWidget(self.dep_name_input, 3, 5)

        # Arrival port
        lay.addWidget(QLabel("Arrival:"), 4, 0)
        self.arrival_combo = QComboBox()
        self.arrival_combo.setEditable(True)
        self.arrival_combo.addItem("-- Custom (enter below) --", "CUSTOM")
        for code, info in ALL_PORTS.items():
            self.arrival_combo.addItem(f"{code} - {info['name']}", code)
        self.arrival_combo.setCurrentIndex(
            list(ALL_PORTS.keys()).index("KRPUS") + 1)
        self.arrival_combo.currentIndexChanged.connect(self._on_arrival_changed)
        lay.addWidget(self.arrival_combo, 4, 1, 1, 5)

        # Arrival custom coordinates
        lay.addWidget(QLabel("Arr Lat:"), 5, 0)
        self.arr_lat_spin = QDoubleSpinBox()
        self.arr_lat_spin.setRange(-90, 90)
        self.arr_lat_spin.setDecimals(4)
        self.arr_lat_spin.setValue(35.0795)
        lay.addWidget(self.arr_lat_spin, 5, 1)
        lay.addWidget(QLabel("Arr Lon:"), 5, 2)
        self.arr_lon_spin = QDoubleSpinBox()
        self.arr_lon_spin.setRange(-180, 180)
        self.arr_lon_spin.setDecimals(4)
        self.arr_lon_spin.setValue(129.0756)
        lay.addWidget(self.arr_lon_spin, 5, 3)
        lay.addWidget(QLabel("Arr Name:"), 5, 4)
        self.arr_name_input = QLineEdit("Busan")
        lay.addWidget(self.arr_name_input, 5, 5)

        return grp

    def _on_departure_changed(self, index: int):
        """Sync coordinate spinboxes when a predefined port is selected."""
        code = self.departure_combo.currentData()
        if code and code != "CUSTOM" and code in ALL_PORTS:
            info = ALL_PORTS[code]
            self.dep_lat_spin.setValue(info['lat'])
            self.dep_lon_spin.setValue(info['lon'])
            self.dep_name_input.setText(info['name'])

    def _on_arrival_changed(self, index: int):
        """Sync coordinate spinboxes when a predefined port is selected."""
        code = self.arrival_combo.currentData()
        if code and code != "CUSTOM" and code in ALL_PORTS:
            info = ALL_PORTS[code]
            self.arr_lat_spin.setValue(info['lat'])
            self.arr_lon_spin.setValue(info['lon'])
            self.arr_name_input.setText(info['name'])

    # == Ship Tab ===========================================================
    def _build_ship_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)

        # Left: Navigation data
        nav_grp = QGroupBox("Current Navigation (NMEA)")
        nav_lay = QGridLayout(nav_grp)
        labels = [
            ("Latitude:", "lat_val"), ("Longitude:", "lon_val"),
            ("SOG (kn):", "sog_val"), ("COG (°):", "cog_val"),
            ("Heading (°):", "hdg_val"), ("Depth (m):", "depth_val"),
            ("Wind Spd (kn):", "wind_spd_val"), ("Wind Ang (°):", "wind_ang_val"),
        ]
        for i, (label, attr) in enumerate(labels):
            nav_lay.addWidget(QLabel(label), i, 0)
            lbl = QLabel("-")
            lbl.setStyleSheet("font-weight:bold;font-size:14px")
            nav_lay.addWidget(lbl, i, 1)
            setattr(self, attr, lbl)
        lay.addWidget(nav_grp)

        # Middle: ETA Calculation
        eta_grp = QGroupBox("ETA Calculation & JIT Submission")
        eta_lay = QVBoxLayout(eta_grp)

        eta_info = QGridLayout()
        for i, (label, attr) in enumerate([
            ("Distance (NM):", "dist_val"),
            ("ETA (UTC):", "eta_val"),
            ("Bearing (°):", "brg_val"),
            ("Destination:", "dest_val"),
        ]):
            eta_info.addWidget(QLabel(label), i, 0)
            lbl = QLabel("-")
            lbl.setStyleSheet("font-weight:bold;font-size:13px;color:#1565C0")
            eta_info.addWidget(lbl, i, 1)
            setattr(self, attr, lbl)
        eta_lay.addLayout(eta_info)

        # Separator
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        eta_lay.addWidget(line)

        # JIT message send controls
        send_form = QGridLayout()
        send_form.addWidget(QLabel("Timestamp Type:"), 0, 0)
        self.ts_type_combo = QComboBox()
        for code, desc in TIMESTAMP_TYPES.items():
            self.ts_type_combo.addItem(f"{code} - {desc}", code)
        send_form.addWidget(self.ts_type_combo, 0, 1)

        send_form.addWidget(QLabel("Location Type:"), 1, 0)
        self.loc_type_combo = QComboBox()
        for code, desc in PORT_LOCATIONS.items():
            self.loc_type_combo.addItem(f"{code} - {desc}", code)
        send_form.addWidget(self.loc_type_combo, 1, 1)

        send_form.addWidget(QLabel("Location Name:"), 2, 0)
        self.loc_name_input = QLineEdit("Busan New Port Terminal 1")
        send_form.addWidget(self.loc_name_input, 2, 1)

        send_form.addWidget(QLabel("Event Time:"), 3, 0)
        self.event_time_edit = QDateTimeEdit()
        self.event_time_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.event_time_edit.setCalendarPopup(True)
        self.event_time_edit.setDateTime(QDateTime.currentDateTime().addSecs(3600 * 24))
        send_form.addWidget(self.event_time_edit, 3, 1)

        self.use_calc_eta_check = QCheckBox("Use calculated ETA as event time")
        self.use_calc_eta_check.setChecked(True)
        send_form.addWidget(self.use_calc_eta_check, 4, 0, 1, 2)

        eta_lay.addLayout(send_form)

        send_form2 = QGridLayout()
        send_form2.addWidget(QLabel("Shore API URL:"), 0, 0)
        self.shore_url_input = QLineEdit("http://127.0.0.1:8080")
        send_form2.addWidget(self.shore_url_input, 0, 1)
        eta_lay.addLayout(send_form2)

        self.send_jit_btn = QPushButton("Send JIT Message to Shore")
        self.send_jit_btn.setStyleSheet(
            "QPushButton{background:#2196F3;color:white;font-weight:bold;"
            "padding:10px;font-size:13px}"
            "QPushButton:hover{background:#1976D2}")
        eta_lay.addWidget(self.send_jit_btn)

        self.send_status_label = QLabel("")
        eta_lay.addWidget(self.send_status_label)
        eta_lay.addStretch()

        lay.addWidget(eta_grp)
        return w

    # == Shore Tab ==========================================================
    def _build_shore_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        lay.addWidget(QLabel("Incoming Vessel JIT Timestamps:"))

        self.shore_table = QTableWidget()
        self.shore_table.setColumnCount(10)
        self.shore_table.setHorizontalHeaderLabels([
            "IMO", "Ship Name", "Type", "Direction", "Location",
            "Event Time (UTC)", "Port", "Voyage", "Status", "Received At"
        ])
        hdr = self.shore_table.horizontalHeader()
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.shore_table.setAlternatingRowColors(True)
        self.shore_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows)
        lay.addWidget(self.shore_table)

        # Shore response controls
        resp_lay = QHBoxLayout()

        resp_lay.addWidget(QLabel("Response:"))
        self.resp_type_combo = QComboBox()
        self.resp_type_combo.addItems(["RTA", "PTA"])
        resp_lay.addWidget(self.resp_type_combo)

        resp_lay.addWidget(QLabel("Time:"))
        self.resp_time_edit = QDateTimeEdit()
        self.resp_time_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.resp_time_edit.setCalendarPopup(True)
        self.resp_time_edit.setDateTime(QDateTime.currentDateTime().addSecs(3600 * 24))
        resp_lay.addWidget(self.resp_time_edit)

        resp_lay.addWidget(QLabel("Ship API URL:"))
        self.ship_url_input = QLineEdit("http://127.0.0.1:8081")
        resp_lay.addWidget(self.ship_url_input)

        self.send_rta_btn = QPushButton("Send RTA/PTA to Ship")
        self.send_rta_btn.setStyleSheet(
            "QPushButton{background:#FF9800;color:white;font-weight:bold;padding:8px}")
        resp_lay.addWidget(self.send_rta_btn)

        lay.addLayout(resp_lay)
        return w

    # == Timeline Tab =======================================================
    def _build_timeline_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        lay.addWidget(QLabel("DCSA JIT Port Call Timeline:"))

        self.timeline_tree = QTreeWidget()
        self.timeline_tree.setColumnCount(6)
        self.timeline_tree.setHeaderLabels([
            "Phase", "Event", "Time Type", "Date/Time (UTC)",
            "Publisher", "Status"
        ])
        self.timeline_tree.setAlternatingRowColors(True)
        hdr = self.timeline_tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)

        # Pre-populate DCSA 7 phases
        phases = [
            ("1. Berth Arrival Planning", [
                ("ETA Berth", "Carrier"), ("ETA PBP", "Carrier"),
                ("ETA Anchorage", "Carrier"),
                ("RTA Berth", "Terminal/Port Authority"),
                ("RTA PBP", "Port Authority"),
                ("PTA Berth", "Carrier"), ("PTA PBP", "Carrier"),
            ]),
            ("2. Services Planning", [
                ("ETS Pilotage Inbound", "Pilotage Provider"),
                ("ETS Towage Inbound", "Towage Provider"),
                ("ETS Mooring Inbound", "Mooring Provider"),
            ]),
            ("3. PBP Arrival Planning", [
                ("PTA PBP", "Carrier"),
                ("PTS Pilotage Inbound", "Pilotage Provider"),
            ]),
            ("4. PBP & Berth Arrival Execution", [
                ("ATA PBP", "Carrier"),
                ("ATA Anchorage", "Carrier"),
                ("ATA Berth (First Line Ashore)", "Carrier"),
            ]),
            ("5. Cargo Operations & Services", [
                ("ATS Cargo Operations", "Terminal"),
                ("ATS Pilotage", "Pilotage Provider"),
                ("ATS Towage", "Towage Provider"),
                ("ATS Mooring", "Mooring Provider"),
                ("ATC Cargo Operations", "Terminal"),
            ]),
            ("6. Services & Departure Planning", [
                ("ETD Berth", "Carrier"),
                ("RTD Berth", "Port Authority"),
                ("PTD Berth", "Carrier"),
            ]),
            ("7. Port Departure Execution", [
                ("ATD Berth (Last Line Released)", "Carrier"),
                ("ATD Anchorage", "Carrier"),
                ("SOSP (Start of Sea Passage)", "Carrier"),
            ]),
        ]

        for phase_name, events in phases:
            phase_item = QTreeWidgetItem([phase_name, "", "", "", "", ""])
            phase_item.setBackground(0, QColor("#E3F2FD"))
            font = phase_item.font(0)
            font.setBold(True)
            phase_item.setFont(0, font)
            for event_name, publisher in events:
                child = QTreeWidgetItem(["", event_name, "-", "-", publisher, "Pending"])
                child.setForeground(5, QColor("#999999"))
                phase_item.addChild(child)
            self.timeline_tree.addTopLevelItem(phase_item)
            phase_item.setExpanded(True)

        lay.addWidget(self.timeline_tree)
        return w

    # == Message Tab ========================================================
    def _build_message_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)

        # Message list
        left = QVBoxLayout()
        left.addWidget(QLabel("Message Exchange Log:"))
        self.msg_table = QTableWidget()
        self.msg_table.setColumnCount(7)
        self.msg_table.setHorizontalHeaderLabels([
            "Time", "Direction", "Type", "Ship", "Port",
            "Time Type", "Status"
        ])
        self.msg_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows)
        self.msg_table.setAlternatingRowColors(True)
        self.msg_table.currentCellChanged.connect(
            lambda row, *_: self._on_msg_selected(row))
        left.addWidget(self.msg_table)
        lay.addLayout(left, 2)

        # XML viewer
        right = QVBoxLayout()
        right.addWidget(QLabel("ISO 28005 XML Content:"))
        self.xml_viewer = QTextEdit()
        self.xml_viewer.setReadOnly(True)
        self.xml_viewer.setFont(QFont("Consolas", 10))
        self.xml_viewer.setStyleSheet(
            "background:#1e1e1e;color:#d4d4d4")
        right.addWidget(self.xml_viewer)
        lay.addLayout(right, 3)

        return w

    # -- Log ----------------------------------------------------------------
    def _build_log_group(self) -> QGroupBox:
        grp = QGroupBox("System Log")
        lay = QVBoxLayout(grp)
        lay.setContentsMargins(4, 4, 4, 4)
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setMaximumHeight(180)
        self.log_text.setFont(QFont("Consolas", 9))
        self.log_text.setStyleSheet("background:#1e1e1e;color:#d4d4d4")
        lay.addWidget(self.log_text)
        return grp

    # ==================================================================
    # Signal Connections
    # ==================================================================
    def _connect_signals(self):
        self.modbus_connect_btn.clicked.connect(self._on_modbus_toggle)
        self.api_start_btn.clicked.connect(self._on_api_toggle)
        self.send_jit_btn.clicked.connect(self._on_send_jit)
        self.send_rta_btn.clicked.connect(self._on_send_rta)
        self._sig_message_received.connect(self._on_shore_message)
        self._sig_timestamp_received.connect(self._on_shore_timestamp)

    def _init_auto_update(self):
        self.eta_timer = QTimer(self)
        self.eta_timer.timeout.connect(self._update_eta)
        self.eta_timer.start(2000)

    # ==================================================================
    # Modbus NMEA Connection
    # ==================================================================
    def _on_modbus_toggle(self):
        if self.nmea_connected:
            self._stop_nmea()
        else:
            self._start_nmea()

    def _start_nmea(self):
        self.nmea_reader = NMEAModbusReader()
        self.nmea_reader.host = self.modbus_ip.text().strip()
        self.nmea_reader.port = self.modbus_port.value()
        self.nmea_reader.data_updated.connect(self._on_nmea_data)
        self.nmea_reader.log_signal.connect(self._log)
        self.nmea_reader.connection_changed.connect(self._on_nmea_connection)
        self.nmea_reader.start()

    def _stop_nmea(self):
        if self.nmea_reader:
            self.nmea_reader.stop()
            self.nmea_reader.wait(3000)
        self.nmea_connected = False
        self.modbus_status.setText("● Disconnected")
        self.modbus_status.setStyleSheet("color:red;font-weight:bold")
        self.modbus_connect_btn.setText("Connect NMEA")

    def _on_nmea_connection(self, connected: bool):
        self.nmea_connected = connected
        if connected:
            self.modbus_status.setText("● Connected")
            self.modbus_status.setStyleSheet("color:#4CAF50;font-weight:bold")
            self.modbus_connect_btn.setText("Disconnect")
        else:
            self.modbus_status.setText("● Disconnected")
            self.modbus_status.setStyleSheet("color:red;font-weight:bold")
            self.modbus_connect_btn.setText("Connect NMEA")

    def _on_nmea_data(self, nmea: NMEAData):
        self.current_nmea = nmea
        self.lat_val.setText(f"{nmea.latitude:.6f}")
        self.lon_val.setText(f"{nmea.longitude:.6f}")
        self.sog_val.setText(f"{nmea.speed_knots:.1f}")
        self.cog_val.setText(f"{nmea.course_over_ground:.1f}")
        self.hdg_val.setText(f"{nmea.heading_true:.1f}")
        self.depth_val.setText(f"{nmea.depth:.1f}")
        self.wind_spd_val.setText(f"{nmea.wind_speed:.1f}")
        self.wind_ang_val.setText(f"{nmea.wind_angle:.1f}")

    # ==================================================================
    # ETA Calculation
    # ==================================================================
    def _get_arrival_info(self) -> tuple[str, str, float, float]:
        """Return (code, name, lat, lon) for the current arrival port."""
        code = self.arrival_combo.currentData()
        if code and code != "CUSTOM" and code in ALL_PORTS:
            info = ALL_PORTS[code]
            return code, info['name'], info['lat'], info['lon']
        return (
            "CUSTOM",
            self.arr_name_input.text().strip() or "Custom",
            self.arr_lat_spin.value(),
            self.arr_lon_spin.value(),
        )

    def _get_departure_info(self) -> tuple[str, str, float, float]:
        """Return (code, name, lat, lon) for the current departure port."""
        code = self.departure_combo.currentData()
        if code and code != "CUSTOM" and code in ALL_PORTS:
            info = ALL_PORTS[code]
            return code, info['name'], info['lat'], info['lon']
        return (
            "CUSTOM",
            self.dep_name_input.text().strip() or "Custom",
            self.dep_lat_spin.value(),
            self.dep_lon_spin.value(),
        )

    def _update_eta(self):
        arr_code, arr_name, dest_lat, dest_lon = self._get_arrival_info()
        self.dest_val.setText(f"{arr_code} - {arr_name}")

        lat = self.current_nmea.latitude
        lon = self.current_nmea.longitude
        spd = self.current_nmea.speed_knots

        if lat == 0.0 and lon == 0.0:
            return

        dist, eta = calculate_eta(lat, lon, spd, dest_lat, dest_lon)
        brg = bearing_to(lat, lon, dest_lat, dest_lon)

        self.dist_val.setText(f"{dist:.1f}")
        self.brg_val.setText(f"{brg:.1f}")

        if eta:
            self.eta_val.setText(eta.strftime("%Y-%m-%d %H:%M UTC"))
            if self.use_calc_eta_check.isChecked():
                qdt = QDateTime.fromString(
                    eta.strftime("%Y-%m-%d %H:%M:%S"), "yyyy-MM-dd HH:mm:ss")
                self.event_time_edit.setDateTime(qdt)
        else:
            self.eta_val.setText("N/A (speed too low)")

    # ==================================================================
    # Shore API Server
    # ==================================================================
    def _on_api_toggle(self):
        if self.shore_server:
            self.shore_server.stop()
            self.shore_server = None
            self.api_status.setText("● Stopped")
            self.api_status.setStyleSheet("color:red;font-weight:bold")
            self.api_start_btn.setText("Start Shore API")
            self._log("Shore API stopped")
        else:
            host = self.api_ip.text().strip()
            port = self.api_port.value()
            self.shore_server = ShoreHTTPServer(host, port)
            self.shore_server.message_callback = self._shore_on_message
            self.shore_server.timestamp_callback = self._shore_on_timestamp
            self.shore_server.get_timestamps = self._shore_get_timestamps
            self.shore_server.log_callback = lambda m: self._log(m)
            try:
                self.shore_server.start()
                self.api_status.setText(f"● Running ({host}:{port})")
                self.api_status.setStyleSheet("color:#4CAF50;font-weight:bold")
                self.api_start_btn.setText("Stop Shore API")
                self._log(f"Shore API started on {host}:{port}")
            except Exception as e:
                self._log(f"Shore API error: {e}")

    def _shore_on_message(self, msg: JITMessage):
        """Called from HTTP thread - emit signal for thread-safe UI update."""
        self._sig_message_received.emit(msg)

    def _shore_on_timestamp(self, data: dict):
        self._sig_timestamp_received.emit(data)

    def _shore_get_timestamps(self) -> list:
        return [
            {
                "type": ts.timestamp_type,
                "datetime": ts.event_datetime,
                "location": ts.location_name,
                "status": ts.status,
            }
            for ts in self.jit_timestamps
        ]

    def _on_shore_message(self, msg: JITMessage):
        """Process received JIT message (on GUI thread)."""
        self._log(f"[SHORE] Received {msg.time_type} from {msg.ship_name} "
                  f"(IMO {msg.ship_imo})")

        # Add to message log
        self.message_log.append(msg)
        self._add_msg_to_table(msg, "Received")

        # Add to shore vessel table
        self._add_to_shore_table(msg)

        # Update timeline
        self._update_timeline_from_msg(msg)

        # Create JIT timestamp
        ts = JITTimestamp(
            timestamp_id=str(uuid.uuid4()),
            timestamp_type=self._time_type_to_code(msg.time_type),
            event_datetime=msg.event_datetime,
            location_type=msg.location_code if msg.location_code else "Port",
            location_name=msg.location_name,
            publisher="Carrier",
            direction="Arrival" if msg.direction == "A" else "Departure",
            imo_number_ref=msg.ship_imo,
            service_code=msg.service_code,
            status="Accepted",
        )
        self.jit_timestamps.append(ts)

    def _on_shore_timestamp(self, data: dict):
        self._log(f"[SHORE] Timestamp update: {data}")

    # ==================================================================
    # Send JIT Message (Ship → Shore)
    # ==================================================================
    def _on_send_jit(self):
        self._sync_ship_info()

        ts_code = self.ts_type_combo.currentData()
        loc_code = self.loc_type_combo.currentData()
        loc_name = self.loc_name_input.text().strip()
        event_dt = self.event_time_edit.dateTime().toString("yyyy-MM-ddTHH:mm:ssZ")
        arr_code, arr_name, arr_lat, arr_lon = self._get_arrival_info()
        shore_url = self.shore_url_input.text().strip()

        # Map timestamp type to ISO 28005 time type
        time_type_map = {
            "ETA": "Estimated", "RTA": "Requested", "PTA": "Planned",
            "ATA": "Actual", "ETD": "Estimated", "RTD": "Requested",
            "PTD": "Planned", "ATD": "Actual", "ETS": "Estimated",
            "ETC": "Estimated", "ATS": "Actual", "ATC": "Actual",
        }
        time_type = time_type_map.get(ts_code, "Estimated")

        direction = "D" if ts_code in ("ETD", "RTD", "PTD", "ATD") else "A"

        # Service code mapping
        svc_map = {
            "ETA": "3011", "PTA": "3013", "ATA": "3014",
            "RTA": "3031", "ETD": "3021", "PTD": "3023", "ATD": "3024",
            "ETS": "3041", "ATS": "3044", "ETC": "3051", "ATC": "3054",
        }

        msg = JITMessage(
            message_id=str(uuid.uuid4()),
            message_ref=f"MSG-{datetime.now().strftime('%Y%m%d%H%M%S')}",
            function_code="9",
            created_time=datetime.now(timezone.utc).isoformat(),
            sender_id="SHIP-AGT-001",
            sender_name="Ship Agent",
            sender_role="AG",
            ship_imo=self.ship.imo_number,
            ship_name=self.ship.ship_name,
            direction=direction,
            service_code=svc_map.get(ts_code, "3011"),
            time_type=time_type,
            event_datetime=event_dt,
            port_code=arr_code,
            location_code=loc_code,
            location_name=loc_name,
            voyage_number=self.voyage_input.text(),
            ship_stay_ref=f"SSR-{self.ship.imo_number}-{arr_code}",
        )

        # Attach position info
        msg._latitude = self.current_nmea.latitude
        msg._longitude = self.current_nmea.longitude
        dist, _ = calculate_eta(
            self.current_nmea.latitude, self.current_nmea.longitude,
            self.current_nmea.speed_knots, arr_lat, arr_lon)
        msg._distance_nm = dist

        xml_content = ISO28005Builder.build_jit_message(msg)
        msg.xml_content = xml_content

        # Add to local message log
        self.message_log.append(msg)
        self._add_msg_to_table(msg, "Sent")

        # Add to local timeline
        ts = JITTimestamp(
            timestamp_id=msg.message_id,
            timestamp_type=ts_code,
            event_datetime=event_dt,
            location_type=loc_code,
            location_name=loc_name,
            publisher="Carrier",
            direction="Arrival" if direction == "A" else "Departure",
            imo_number_ref=self.ship.imo_number,
            service_code=msg.service_code,
            status="Sent",
        )
        self.jit_timestamps.append(ts)
        self._update_timeline_from_msg(msg)

        # Send via HTTP POST
        self._send_http_jit(shore_url, xml_content, msg)

    def _send_http_jit(self, base_url: str, xml_content: str, msg: JITMessage):
        """Send JIT message via HTTP POST to shore."""
        import urllib.request

        url = f"{base_url}/jit/message"
        self._log(f"[SHIP] Sending {msg.time_type} to {url}")

        def do_send():
            try:
                req = urllib.request.Request(
                    url, data=xml_content.encode('utf-8'),
                    headers={"Content-Type": "application/xml; charset=utf-8"},
                    method="POST")
                with urllib.request.urlopen(req, timeout=10) as resp:
                    resp_body = resp.read().decode('utf-8')
                    self._log(f"[SHIP] Response: {resp.status}")
                    # Parse response
                    try:
                        resp_msg = ISO28005Builder.parse_jit_message(resp_body)
                        resp_msg.xml_content = resp_body
                        resp_msg.is_response = True
                        self.message_log.append(resp_msg)
                        # Use signal for thread-safe UI
                        self._sig_message_received.emit(resp_msg)
                    except Exception:
                        self._log(f"[SHIP] Response (raw): {resp_body[:200]}")
            except Exception as e:
                self._log(f"[SHIP] Send error: {e}")
                self.send_status_label.setText(f"Send failed: {e}")

        threading.Thread(target=do_send, daemon=True).start()
        self.send_status_label.setText(f"Sent {msg.time_type} message")
        self.send_status_label.setStyleSheet("color:#4CAF50")

    # ==================================================================
    # Send RTA/PTA (Shore → Ship)
    # ==================================================================
    def _on_send_rta(self):
        row = self.shore_table.currentRow()
        if row < 0:
            QMessageBox.warning(self, "Warning",
                                "Select a vessel from the shore table first.")
            return

        ship_imo = self.shore_table.item(row, 0).text()
        ship_name = self.shore_table.item(row, 1).text()
        port_code = self.shore_table.item(row, 6).text()

        resp_type = self.resp_type_combo.currentText()
        resp_time = self.resp_time_edit.dateTime().toString("yyyy-MM-ddTHH:mm:ssZ")
        ship_url = self.ship_url_input.text().strip()

        time_type_map = {"RTA": "Requested", "PTA": "Planned"}
        svc_map = {"RTA": "3031", "PTA": "3013"}

        msg = JITMessage(
            message_id=str(uuid.uuid4()),
            message_ref=f"SHORE-{datetime.now().strftime('%Y%m%d%H%M%S')}",
            function_code="9",
            created_time=datetime.now(timezone.utc).isoformat(),
            sender_id="PORT-AUTH-001",
            sender_name="Port Authority",
            sender_role="HA",
            ship_imo=ship_imo,
            ship_name=ship_name,
            direction="A",
            service_code=svc_map.get(resp_type, "3031"),
            time_type=time_type_map.get(resp_type, "Requested"),
            event_datetime=resp_time,
            port_code=port_code,
            location_code="Berth",
            location_name="Assigned Berth",
            voyage_number="",
        )

        xml_content = ISO28005Builder.build_jit_message(msg)
        msg.xml_content = xml_content
        self.message_log.append(msg)
        self._add_msg_to_table(msg, "Sent (Shore)")

        ts = JITTimestamp(
            timestamp_id=msg.message_id,
            timestamp_type=resp_type,
            event_datetime=resp_time,
            location_type="Berth",
            location_name="Assigned Berth",
            publisher="Port Authority",
            direction="Arrival",
            imo_number_ref=ship_imo,
            status="Sent",
        )
        self.jit_timestamps.append(ts)
        self._update_timeline_from_msg(msg)

        self._log(f"[SHORE] Sent {resp_type} to ship {ship_name}")

        if ship_url:
            self._send_http_jit(ship_url, xml_content, msg)

    # ==================================================================
    # UI Helpers
    # ==================================================================
    def _sync_ship_info(self):
        self.ship.imo_number = self.imo_input.text().strip()
        self.ship.ship_name = self.ship_name_input.text().strip()
        self.ship.call_sign = self.callsign_input.text().strip()
        self.ship.mmsi = self.mmsi_input.text().strip()

    def _add_msg_to_table(self, msg: JITMessage, direction: str):
        row = self.msg_table.rowCount()
        self.msg_table.insertRow(row)
        self.msg_table.setItem(row, 0, QTableWidgetItem(
            msg.created_time[:19] if msg.created_time else "-"))
        self.msg_table.setItem(row, 1, QTableWidgetItem(direction))
        self.msg_table.setItem(row, 2, QTableWidgetItem(
            msg.service_code + " " + SERVICE_CODES.get(msg.service_code, "")))
        self.msg_table.setItem(row, 3, QTableWidgetItem(
            f"{msg.ship_name} ({msg.ship_imo})"))
        self.msg_table.setItem(row, 4, QTableWidgetItem(msg.port_code))
        self.msg_table.setItem(row, 5, QTableWidgetItem(msg.time_type))
        status = "Response" if msg.is_response else "Original"
        self.msg_table.setItem(row, 6, QTableWidgetItem(status))

        # Color-code
        color = QColor("#E8F5E9") if "Sent" in direction else QColor("#E3F2FD")
        if msg.is_response:
            color = QColor("#FFF3E0")
        for c in range(self.msg_table.columnCount()):
            item = self.msg_table.item(row, c)
            if item:
                item.setBackground(color)

    def _on_msg_selected(self, row: int):
        if 0 <= row < len(self.message_log):
            xml = self.message_log[row].xml_content
            self.xml_viewer.setPlainText(xml if xml else "(no XML content)")

    def _add_to_shore_table(self, msg: JITMessage):
        row = self.shore_table.rowCount()
        self.shore_table.insertRow(row)
        self.shore_table.setItem(row, 0, QTableWidgetItem(msg.ship_imo))
        self.shore_table.setItem(row, 1, QTableWidgetItem(msg.ship_name))
        ts_code = self._time_type_to_code(msg.time_type)
        self.shore_table.setItem(row, 2, QTableWidgetItem(ts_code))
        direction = "Arrival" if msg.direction == "A" else "Departure"
        self.shore_table.setItem(row, 3, QTableWidgetItem(direction))
        self.shore_table.setItem(row, 4, QTableWidgetItem(
            msg.location_name or msg.location_code or "-"))
        self.shore_table.setItem(row, 5, QTableWidgetItem(msg.event_datetime))
        self.shore_table.setItem(row, 6, QTableWidgetItem(msg.port_code))
        self.shore_table.setItem(row, 7, QTableWidgetItem(msg.voyage_number))
        self.shore_table.setItem(row, 8, QTableWidgetItem("Accepted"))
        self.shore_table.setItem(row, 9, QTableWidgetItem(
            datetime.now().strftime("%H:%M:%S")))

    def _update_timeline_from_msg(self, msg: JITMessage):
        """Update the DCSA timeline tree based on a JIT message."""
        ts_code = self._time_type_to_code(msg.time_type)
        loc = msg.location_name or msg.location_code or "Port"

        # Find matching event in timeline tree
        search_key = f"{ts_code} {loc}".lower()
        for i in range(self.timeline_tree.topLevelItemCount()):
            phase = self.timeline_tree.topLevelItem(i)
            for j in range(phase.childCount()):
                child = phase.child(j)
                event_text = child.text(1).lower()
                if ts_code.lower() in event_text:
                    child.setText(2, ts_code)
                    child.setText(3, msg.event_datetime)
                    child.setText(5, "Received" if msg.is_response else "Submitted")
                    child.setForeground(3, QColor("#1565C0"))
                    child.setForeground(5, QColor("#4CAF50"))
                    return

    @staticmethod
    def _time_type_to_code(time_type: str) -> str:
        mapping = {
            "Estimated": "ETA", "Requested": "RTA",
            "Planned": "PTA", "Actual": "ATA",
        }
        return mapping.get(time_type, time_type)

    def _log(self, message: str):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        self.log_text.append(f"[{ts}] {message}")
        sb = self.log_text.verticalScrollBar()
        sb.setValue(sb.maximum())

    def closeEvent(self, event):
        if self.nmea_reader:
            self.nmea_reader.stop()
            self.nmea_reader.wait(3000)
        if self.shore_server:
            self.shore_server.stop()
        event.accept()


# =========================================================================
# Entry Point
# =========================================================================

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
        QTabBar::tab{padding:8px 16px;min-width:140px}
        QTabBar::tab:selected{background:#1565C0;color:white}
        QTreeWidget{font-size:12px;border:1px solid #ccc}
        QTreeWidget::item{padding:3px}
    """)

    window = JITPortCallWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
