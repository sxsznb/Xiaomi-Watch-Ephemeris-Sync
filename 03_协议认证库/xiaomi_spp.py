"""
xiaomi_spp.py - Xiaomi Watch SPP Protocol (V1 + V2)

Implements both V1 (BA DC FE) and V2 (A5 A5) frame formats as reverse-engineered
from Gadgetbridge source and captured Bluetooth HCI logs.

V1: Simple framed protocol with channel multiplexing
V2: Go-back-N ARQ with session config, sliding window, CRC16/ARC
"""

import struct
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Optional, List, Tuple


# ============================================================
# CRC-16/ARC (polynomial 0x8005, init 0, reflect in/out)
# ============================================================

_CRC16_TABLE: Optional[List[int]] = None

def _build_crc16_table() -> List[int]:
    table = []
    for i in range(256):
        crc = i
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
        table.append(crc)
    return table

def crc16_arc(data: bytes) -> int:
    """CRC-16/ARC: poly=0x8005, init=0, refin=True, refout=True, xorout=0"""
    global _CRC16_TABLE
    if _CRC16_TABLE is None:
        _CRC16_TABLE = _build_crc16_table()
    crc = 0
    for b in data:
        crc = _CRC16_TABLE[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc & 0xFFFF


# ============================================================
# V1 Frame Format: BA DC FE
# ============================================================

class V1Channel(IntEnum):
    VERSION    = 0
    PROTO_RX   = 1   # watch -> phone
    PROTO_TX   = 2   # phone -> watch
    FITNESS    = 3
    VOICE      = 4
    MASS_DATA  = 5
    OTA        = 7

class V1OpCode(IntEnum):
    READ = 0x00
    SEND = 0x02

class V1DataType(IntEnum):
    PLAIN    = 0x00
    ENCRYPTED = 0x01
    AUTH     = 0x02

@dataclass
class V1Frame:
    channel: int
    needs_response: bool = False
    op_code: int = V1OpCode.SEND
    frame_serial: int = 0
    data_type: int = V1DataType.PLAIN
    payload: bytes = b""

    def encode(self) -> bytes:
        """Encode V1 frame to wire format."""
        flags = 0
        if self.needs_response:
            flags |= 0x40  # bit6

        inner_payload = bytes([self.op_code, self.frame_serial & 0xFF, self.data_type]) + self.payload
        payload_len = len(inner_payload)

        frame = bytearray()
        frame.extend(b'\xBA\xDC\xFE')                    # preamble
        frame.append(self.channel & 0x0F)                # channel (lower nibble)
        frame.append(flags)                               # flags
        frame.extend(struct.pack('<H', payload_len))      # payload length
        frame.extend(inner_payload)                       # payload
        frame.append(0xEF)                                # epilogue
        return bytes(frame)

    @classmethod
    def decode(cls, data: bytes) -> Optional['V1Frame']:
        """Decode V1 frame from wire format."""
        if len(data) < 11 or data[:3] != b'\xBA\xDC\xFE' or data[-1] != 0xEF:
            return None

        channel = data[3] & 0x0F
        flags = data[4]
        payload_len = struct.unpack('<H', data[5:7])[0]
        needs_response = bool(flags & 0x40)

        inner = data[7:7 + payload_len]
        if len(inner) < 3:
            return None

        op_code = inner[0]
        frame_serial = inner[1]
        data_type = inner[2]
        payload = inner[3:]

        return cls(
            channel=channel,
            needs_response=needs_response,
            op_code=op_code,
            frame_serial=frame_serial,
            data_type=data_type,
            payload=payload,
        )


# ============================================================
# V2 Frame Format: A5 A5
# ============================================================

class V2PacketType(IntEnum):
    NACK           = 0
    ACK            = 1
    SESSION_CONFIG = 2
    DATA           = 3

class V2RawChannel(IntEnum):
    PROTOBUF = 1   # encrypted after auth
    DATA     = 2   # plaintext
    ACTIVITY = 5   # encrypted

class V2OpCode(IntEnum):
    SEND_PLAINTEXT = 1
    SEND_ENCRYPTED = 2

class V2SessionOpCode(IntEnum):
    START_REQUEST  = 1
    START_RESPONSE = 2
    STOP_REQUEST   = 3
    STOP_RESPONSE  = 4

class V2SessionTLVKey(IntEnum):
    VERSION       = 1
    MAX_PACKET    = 2
    TX_WINDOW     = 3
    SEND_TIMEOUT  = 4

@dataclass
class V2Frame:
    packet_type: int
    seq_num: int = 0
    payload: bytes = b""

    def encode(self) -> bytes:
        """Encode V2 frame to wire format."""
        crc = crc16_arc(self.payload)
        frame = bytearray()
        frame.extend(b'\xA5\xA5')
        frame.append(self.packet_type & 0x0F)
        frame.append(self.seq_num & 0xFF)
        frame.extend(struct.pack('<H', len(self.payload)))
        frame.extend(struct.pack('<H', crc))
        frame.extend(self.payload)
        return bytes(frame)

    @classmethod
    def decode(cls, data: bytes) -> Optional['V2Frame']:
        """Decode V2 frame from wire format. Returns (frame, consumed_bytes)."""
        if len(data) < 8 or data[:2] != b'\xA5\xA5':
            return None

        packet_type = data[2] & 0x0F
        seq_num = data[3]
        payload_len = struct.unpack('<H', data[4:6])[0]
        crc = struct.unpack('<H', data[6:8])[0]

        if len(data) < 8 + payload_len:
            return None

        payload = data[8:8 + payload_len]
        actual_crc = crc16_arc(payload)
        if crc != actual_crc:
            return None  # CRC mismatch

        return cls(packet_type=packet_type, seq_num=seq_num, payload=payload)

    @property
    def total_len(self) -> int:
        return 8 + len(self.payload)


def make_v2_ack(seq_num: int) -> V2Frame:
    """Create ACK frame."""
    return V2Frame(packet_type=V2PacketType.ACK, seq_num=seq_num)


def make_v2_nack(seq_num: int) -> V2Frame:
    """Create NACK frame."""
    return V2Frame(packet_type=V2PacketType.NACK, seq_num=seq_num)


def make_session_config(
    op_code: int,
    version: bytes = b'\x01\x00\x00',
    max_packet: int = 0xFC00,
    tx_window: int = 0x0020,
    send_timeout: int = 0x2710,
) -> V2Frame:
    """Build a SessionConfig frame with TLV pairs."""
    payload = bytearray([op_code])

    # Version TLV
    payload.append(V2SessionTLVKey.VERSION)
    payload.extend(struct.pack('<H', len(version)))
    payload.extend(version)

    # MaxPacketSize TLV
    payload.append(V2SessionTLVKey.MAX_PACKET)
    payload.extend(struct.pack('<H', 2))
    payload.extend(struct.pack('<H', max_packet))

    # TxWin TLV
    payload.append(V2SessionTLVKey.TX_WINDOW)
    payload.extend(struct.pack('<H', 2))
    payload.extend(struct.pack('<H', tx_window))

    # SendTimeout TLV
    payload.append(V2SessionTLVKey.SEND_TIMEOUT)
    payload.extend(struct.pack('<H', 2))
    payload.extend(struct.pack('<H', send_timeout))

    return V2Frame(packet_type=V2PacketType.SESSION_CONFIG, seq_num=0, payload=bytes(payload))


def make_v2_data_frame(
    raw_channel: int,
    op_code: int,
    data: bytes,
    seq_num: int = 0,
) -> V2Frame:
    """Build a V2 Data frame."""
    payload = bytes([raw_channel & 0x0F, op_code]) + data
    return V2Frame(packet_type=V2PacketType.DATA, seq_num=seq_num, payload=payload)


def parse_v2_data_frame(payload: bytes) -> Optional[Tuple[int, int, bytes]]:
    """Parse V2 Data frame payload. Returns (raw_channel, op_code, data)."""
    if len(payload) < 2:
        return None
    raw_channel = payload[0] & 0x0F
    op_code = payload[1]
    data = payload[2:]
    return (raw_channel, op_code, data)


def parse_session_config(payload: bytes) -> dict:
    """Parse SessionConfig payload into dict of TLV values."""
    if len(payload) < 1:
        return {}
    result = {'op_code': payload[0]}
    offset = 1
    while offset + 3 <= len(payload):
        key = payload[offset]
        value_size = struct.unpack('<H', payload[offset+1:offset+3])[0]
        offset += 3
        if offset + value_size > len(payload):
            break
        value = payload[offset:offset + value_size]
        if key == V2SessionTLVKey.VERSION:
            result['version'] = value
        elif key == V2SessionTLVKey.MAX_PACKET:
            result['max_packet'] = struct.unpack('<H', value)[0] if len(value) >= 2 else None
        elif key == V2SessionTLVKey.TX_WINDOW:
            result['tx_window'] = struct.unpack('<H', value)[0] if len(value) >= 2 else None
        elif key == V2SessionTLVKey.SEND_TIMEOUT:
            result['send_timeout'] = struct.unpack('<H', value)[0] if len(value) >= 2 else None
        offset += value_size
    return result


# ============================================================
# Frame Parser (stream-oriented, handles partial reads)
# ============================================================

class FrameParser:
    """Stream parser that extracts V1/V2 frames from raw byte stream."""

    def __init__(self):
        self._buf = bytearray()
        self._protocol_version = None  # None=auto, 1=V1, 2=V2

    def feed(self, data: bytes):
        """Add bytes to the parse buffer."""
        self._buf.extend(data)

    def set_version(self, version: int):
        """Force protocol version (1 or 2)."""
        self._protocol_version = version

    def try_extract(self) -> List:
        """Try to extract all complete frames. Returns list of V1Frame or V2Frame."""
        frames = []
        while True:
            frame = self._try_extract_one()
            if frame is None:
                break
            frames.append(frame)
        return frames

    def _try_extract_one(self):
        if len(self._buf) < 3:
            return None

        # Try V2 first (A5 A5)
        if self._buf[0] == 0xA5 and self._buf[1] == 0xA5:
            if len(self._buf) < 8:
                return None
            payload_len = struct.unpack('<H', self._buf[4:6])[0]
            total = 8 + payload_len
            if len(self._buf) < total:
                return None
            frame_data = bytes(self._buf[:total])
            del self._buf[:total]
            return V2Frame.decode(frame_data)

        # Try V1 (BA DC FE)
        if self._buf[0] == 0xBA and self._buf[1] == 0xDC and self._buf[2] == 0xFE:
            if len(self._buf) < 11:
                return None
            payload_len = struct.unpack('<H', self._buf[5:7])[0]
            total = 7 + payload_len + 1  # header + payload + epilogue
            if len(self._buf) < total:
                return None
            if self._buf[total - 1] != 0xEF:
                # Skip bad byte
                del self._buf[:1]
                return None
            frame_data = bytes(self._buf[:total])
            del self._buf[:total]
            return V1Frame.decode(frame_data)

        # Unknown byte, skip
        del self._buf[:1]
        return None
