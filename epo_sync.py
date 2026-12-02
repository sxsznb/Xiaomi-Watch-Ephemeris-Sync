#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
epo_sync.py — REDMI Watch 5 eSIM 星历自主推送 (单文件版)
========================================================
从公开广播星历(RINEX)生成 Airoha/MediaTek EPO, 经蓝牙 RFCOMM/SPP 推送到手表,
全程不依赖小米运动健康。也可从云端 API 下载预生成 EPO 直接推送。

用法:
  python epo_sync.py --cloud https://download.sxsznb.cn/api/Ephemeris
  python epo_sync.py --brdc BRDC00IGS_R_20263330000_01D_MN.rnx.gz
  python epo_sync.py --gen-only --brdc latest.rnx
  python epo_sync.py --daemon                 # 常驻, 抓手表自动同步
  python epo_sync.py --url "astrobox-eph://push?addr=MAC&cloud=URL"   # AstroBox 插件唤起

依赖: Python 3.10+ 标准库 + pycryptodome (Crypto)。Windows 蓝牙 RFCOMM。
由 brdc2epo_push.py 及其依赖模块自动内联打包。
"""
import sys as _sys, types as _types

_SRC = {}
_SRC['xiaomi_auth'] = '"""\nxiaomi_auth.py - Xiaomi Watch Authentication & Encryption\n\nImplements:\n1. SP 800-108 HMAC-SHA256 counter-mode KDF for key derivation\n2. AES-128-CCM (V1) encryption/decryption\n3. AES-128-CTR (V2) encryption/decryption\n4. Auth handshake message construction\n\nReverse-engineered from Gadgetbridge XiaomiAuthService.java.\n"""\n\nimport hmac\nimport hashlib\nimport struct\nimport os\nfrom typing import Tuple, Optional\n\ntry:\n    from Crypto.Cipher import AES\n    from Crypto.Util import Counter as AESCounter\nexcept ImportError:\n    from Cryptodome.Cipher import AES\n    from Cryptodome.Util import Counter as AESCounter\n\n\nclass XiaomiAuth:\n    """\n    Handles key derivation and encryption/decryption for Xiaomi watch protocol.\n    """\n\n    def __init__(self, secret_key_hex: str):\n        """\n        Initialize with the 16-byte secret key (hex string, with or without 0x prefix).\n        """\n        key_hex = secret_key_hex.strip()\n        if key_hex.startswith(\'0x\') or key_hex.startswith(\'0X\'):\n            key_hex = key_hex[2:]\n        self.secret_key = bytes.fromhex(key_hex)\n        if len(self.secret_key) != 16:\n            raise ValueError(f"Secret key must be 16 bytes, got {len(self.secret_key)}")\n\n        # Derived after handshake\n        self.decryption_key: Optional[bytes] = None\n        self.encryption_key: Optional[bytes] = None\n        self.decryption_nonce: Optional[bytes] = None\n        self.encryption_nonce: Optional[bytes] = None\n        self._encryption_counter = 0\n\n    # ============================================================\n    # Key Derivation (SP 800-108 KDF Counter Mode)\n    # ============================================================\n\n    @staticmethod\n    def _hmac_sha256(key: bytes, msg: bytes) -> bytes:\n        return hmac.new(key, msg, hashlib.sha256).digest()\n\n    def derive_keys(self, phone_nonce: bytes, watch_nonce: bytes):\n        """\n        Derive 64 bytes of key material from nonces + secret key.\n        \n        Layout (64 bytes):\n          [0:16]  decryptionKey  (phone decrypts watch messages)\n          [16:32] encryptionKey  (phone encrypts messages to watch)\n          [32:36] decryptionNonce (4 bytes)\n          [36:40] encryptionNonce (4 bytes)\n        """\n        label = b"miwear-auth"\n\n        # Step 1: Derive intermediate KDF key\n        kdf_key = self._hmac_sha256(phone_nonce + watch_nonce, self.secret_key)\n\n        # Step 2: Counter-mode expansion to 64 bytes\n        output = b""\n        tmp = b""\n        counter = 1\n        while len(output) < 64:\n            tmp = self._hmac_sha256(kdf_key, tmp + label + bytes([counter]))\n            output += tmp\n            counter += 1\n\n        key_material = output[:64]\n\n        self.decryption_key = key_material[0:16]\n        self.encryption_key = key_material[16:32]\n        self.decryption_nonce = key_material[32:36]\n        self.encryption_nonce = key_material[36:40]\n        self._encryption_counter = 0\n\n        return key_material\n\n    @property\n    def keys_derived(self) -> bool:\n        return self.encryption_key is not None\n\n    # ============================================================\n    # HMAC Verification\n    # ============================================================\n\n    def verify_watch_hmac(self, watch_nonce: bytes, watch_hmac: bytes) -> bool:\n        """Verify the watch\'s HMAC from its nonce response."""\n        if not self.keys_derived:\n            raise RuntimeError("Keys not derived yet")\n        expected = self._hmac_sha256(self.decryption_key, watch_nonce + self._phone_nonce)\n        return hmac.compare_digest(expected, watch_hmac)\n\n    def compute_app_confirmation(self, phone_nonce: bytes, watch_nonce: bytes) -> bytes:\n        """Compute HMAC for the app confirmation message."""\n        if not self.keys_derived:\n            raise RuntimeError("Keys not derived yet")\n        return self._hmac_sha256(self.encryption_key, phone_nonce + watch_nonce)\n\n    # ============================================================\n    # V1 Encryption: AES-128-CCM\n    # ============================================================\n\n    def encrypt_v1(self, plaintext: bytes, counter: Optional[int] = None) -> bytes:\n        """\n        AES-128-CCM encryption (V1 protocol).\n        \n        Nonce (12B LE): encryptionNonce(4) || 0x00000000(4) || uint32_LE(counter)(4)\n        Returns ciphertext + 4-byte MAC tag.\n        """\n        if not self.keys_derived:\n            raise RuntimeError("Keys not derived yet")\n\n        if counter is None:\n            counter = self._encryption_counter\n            self._encryption_counter += 1\n\n        nonce = self.encryption_nonce + b\'\\x00\\x00\\x00\\x00\' + struct.pack(\'<I\', counter)\n\n        cipher = AES.new(self.encryption_key, AES.MODE_CCM, nonce=nonce, mac_len=4)\n        ciphertext, mac = cipher.encrypt_and_digest(plaintext)\n        return ciphertext + mac\n\n    def decrypt_v1(self, ciphertext_with_mac: bytes, counter: int = 0) -> bytes:\n        """\n        AES-128-CCM decryption (V1 protocol).\n        \n        Gadgetbridge hardcodes counter=0 for decryption nonce.\n        """\n        if not self.keys_derived:\n            raise RuntimeError("Keys not derived yet")\n\n        nonce = self.decryption_nonce + b\'\\x00\\x00\\x00\\x00\' + struct.pack(\'<I\', counter)\n\n        ciphertext = ciphertext_with_mac[:-4]\n        mac = ciphertext_with_mac[-4:]\n\n        cipher = AES.new(self.decryption_key, AES.MODE_CCM, nonce=nonce, mac_len=4)\n        return cipher.decrypt_and_verify(ciphertext, mac)\n\n    # ============================================================\n    # V2 Encryption: AES-128-CTR\n    # ============================================================\n\n    def encrypt_v2(self, plaintext: bytes) -> bytes:\n        """\n        AES-128-CTR encryption (V2 protocol).\n        Key and IV are identical (encryption_key used as both).\n        """\n        if not self.keys_derived:\n            raise RuntimeError("Keys not derived yet")\n\n        # AES-CTR: key = IV = encryption_key\n        ctr = AESCounter.new(128, initial_value=int.from_bytes(self.encryption_key, \'big\'))\n        cipher = AES.new(self.encryption_key, AES.MODE_CTR, counter=ctr)\n        return cipher.encrypt(plaintext)\n\n    def decrypt_v2(self, ciphertext: bytes) -> bytes:\n        """\n        AES-128-CTR decryption (V2 protocol).\n        Key and IV are identical (decryption_key used as both).\n        """\n        if not self.keys_derived:\n            raise RuntimeError("Keys not derived yet")\n\n        ctr = AESCounter.new(128, initial_value=int.from_bytes(self.decryption_key, \'big\'))\n        cipher = AES.new(self.decryption_key, AES.MODE_CTR, counter=ctr)\n        return cipher.decrypt(ciphertext)\n\n    # ============================================================\n    # Auth Handshake Messages (Protobuf-free construction)\n    # ============================================================\n\n    def build_nonce_payload(self) -> Tuple[bytes, bytes]:\n        """\n        Build phone nonce message.\n        Returns (nonce, raw_payload_bytes).\n        \n        Note: In the real protocol, this is wrapped in a protobuf Command.\n        For our direct SPP approach, we send raw bytes on channel 1.\n        """\n        nonce = os.urandom(16)\n        self._phone_nonce = nonce\n        # Simple payload: just the nonce (protobuf wrapping handled by eph_push.py)\n        return nonce, nonce\n\n    # ============================================================\n    # Self-test\n    # ============================================================\n\n    @staticmethod\n    def self_test():\n        """Test encryption/decryption round-trip."""\n        print("[SELF-TEST] Testing key derivation...")\n        auth = XiaomiAuth("0123456789abcdef0123456789abcdef")\n\n        phone_nonce = os.urandom(16)\n        watch_nonce = os.urandom(16)\n        auth.derive_keys(phone_nonce, watch_nonce)\n\n        assert auth.keys_derived, "Key derivation failed"\n        print(f"  enc_key: {auth.encryption_key.hex()}")\n        print(f"  dec_key: {auth.decryption_key.hex()}")\n        print(f"  enc_nonce: {auth.encryption_nonce.hex()}")\n        print(f"  dec_nonce: {auth.decryption_nonce.hex()}")\n\n        # V1 test\n        print("[SELF-TEST] Testing V1 AES-CCM...")\n        plaintext = b"Hello Xiaomi Watch!"\n        encrypted = auth.encrypt_v1(plaintext, counter=0)\n        # For self-test, encrypt and decrypt use same auth object,\n        # so we need to use encryption_key for decryption too\n        # (in real protocol, watch has its own decryption_key = phone\'s encryption_key)\n        \n        # Simulate: decrypt with same key+nonce as encrypt (self-test only)\n        nonce = auth.encryption_nonce + b\'\\x00\\x00\\x00\\x00\' + struct.pack(\'<I\', 0)\n        cipher = AES.new(auth.encryption_key, AES.MODE_CCM, nonce=nonce, mac_len=4)\n        decrypted = cipher.decrypt_and_verify(encrypted[:-4], encrypted[-4:])\n        assert decrypted == plaintext, f"V1 round-trip failed: {decrypted} != {plaintext}"\n        print(f"  V1 OK: {decrypted}")\n\n        # V2 test\n        print("[SELF-TEST] Testing V2 AES-CTR...")\n        # V2 uses same key for key and IV\n        ctr = AESCounter.new(128, initial_value=int.from_bytes(auth.encryption_key, \'big\'))\n        cipher_enc = AES.new(auth.encryption_key, AES.MODE_CTR, counter=ctr)\n        encrypted_v2 = cipher_enc.encrypt(plaintext)\n\n        ctr2 = AESCounter.new(128, initial_value=int.from_bytes(auth.encryption_key, \'big\'))\n        cipher_dec = AES.new(auth.encryption_key, AES.MODE_CTR, counter=ctr2)\n        decrypted_v2 = cipher_dec.decrypt(encrypted_v2)\n        assert decrypted_v2 == plaintext, f"V2 round-trip failed"\n        print(f"  V2 OK: {decrypted_v2}")\n\n        print("[SELF-TEST] All tests passed!")\n\n\nif __name__ == "__main__":\n    XiaomiAuth.self_test()\n'
_SRC['xiaomi_spp'] = '"""\nxiaomi_spp.py - Xiaomi Watch SPP Protocol (V1 + V2)\n\nImplements both V1 (BA DC FE) and V2 (A5 A5) frame formats as reverse-engineered\nfrom Gadgetbridge source and captured Bluetooth HCI logs.\n\nV1: Simple framed protocol with channel multiplexing\nV2: Go-back-N ARQ with session config, sliding window, CRC16/ARC\n"""\n\nimport struct\nfrom dataclasses import dataclass, field\nfrom enum import IntEnum\nfrom typing import Optional, List, Tuple\n\n\n# ============================================================\n# CRC-16/ARC (polynomial 0x8005, init 0, reflect in/out)\n# ============================================================\n\n_CRC16_TABLE: Optional[List[int]] = None\n\ndef _build_crc16_table() -> List[int]:\n    table = []\n    for i in range(256):\n        crc = i\n        for _ in range(8):\n            if crc & 1:\n                crc = (crc >> 1) ^ 0xA001\n            else:\n                crc >>= 1\n        table.append(crc)\n    return table\n\ndef crc16_arc(data: bytes) -> int:\n    """CRC-16/ARC: poly=0x8005, init=0, refin=True, refout=True, xorout=0"""\n    global _CRC16_TABLE\n    if _CRC16_TABLE is None:\n        _CRC16_TABLE = _build_crc16_table()\n    crc = 0\n    for b in data:\n        crc = _CRC16_TABLE[(crc ^ b) & 0xFF] ^ (crc >> 8)\n    return crc & 0xFFFF\n\n\n# ============================================================\n# V1 Frame Format: BA DC FE\n# ============================================================\n\nclass V1Channel(IntEnum):\n    VERSION    = 0\n    PROTO_RX   = 1   # watch -> phone\n    PROTO_TX   = 2   # phone -> watch\n    FITNESS    = 3\n    VOICE      = 4\n    MASS_DATA  = 5\n    OTA        = 7\n\nclass V1OpCode(IntEnum):\n    READ = 0x00\n    SEND = 0x02\n\nclass V1DataType(IntEnum):\n    PLAIN    = 0x00\n    ENCRYPTED = 0x01\n    AUTH     = 0x02\n\n@dataclass\nclass V1Frame:\n    channel: int\n    needs_response: bool = False\n    op_code: int = V1OpCode.SEND\n    frame_serial: int = 0\n    data_type: int = V1DataType.PLAIN\n    payload: bytes = b""\n\n    def encode(self) -> bytes:\n        """Encode V1 frame to wire format."""\n        flags = 0\n        if self.needs_response:\n            flags |= 0x40  # bit6\n\n        inner_payload = bytes([self.op_code, self.frame_serial & 0xFF, self.data_type]) + self.payload\n        payload_len = len(inner_payload)\n\n        frame = bytearray()\n        frame.extend(b\'\\xBA\\xDC\\xFE\')                    # preamble\n        frame.append(self.channel & 0x0F)                # channel (lower nibble)\n        frame.append(flags)                               # flags\n        frame.extend(struct.pack(\'<H\', payload_len))      # payload length\n        frame.extend(inner_payload)                       # payload\n        frame.append(0xEF)                                # epilogue\n        return bytes(frame)\n\n    @classmethod\n    def decode(cls, data: bytes) -> Optional[\'V1Frame\']:\n        """Decode V1 frame from wire format."""\n        if len(data) < 11 or data[:3] != b\'\\xBA\\xDC\\xFE\' or data[-1] != 0xEF:\n            return None\n\n        channel = data[3] & 0x0F\n        flags = data[4]\n        payload_len = struct.unpack(\'<H\', data[5:7])[0]\n        needs_response = bool(flags & 0x40)\n\n        inner = data[7:7 + payload_len]\n        if len(inner) < 3:\n            return None\n\n        op_code = inner[0]\n        frame_serial = inner[1]\n        data_type = inner[2]\n        payload = inner[3:]\n\n        return cls(\n            channel=channel,\n            needs_response=needs_response,\n            op_code=op_code,\n            frame_serial=frame_serial,\n            data_type=data_type,\n            payload=payload,\n        )\n\n\n# ============================================================\n# V2 Frame Format: A5 A5\n# ============================================================\n\nclass V2PacketType(IntEnum):\n    NACK           = 0\n    ACK            = 1\n    SESSION_CONFIG = 2\n    DATA           = 3\n\nclass V2RawChannel(IntEnum):\n    PROTOBUF = 1   # encrypted after auth\n    DATA     = 2   # plaintext\n    ACTIVITY = 5   # encrypted\n\nclass V2OpCode(IntEnum):\n    SEND_PLAINTEXT = 1\n    SEND_ENCRYPTED = 2\n\nclass V2SessionOpCode(IntEnum):\n    START_REQUEST  = 1\n    START_RESPONSE = 2\n    STOP_REQUEST   = 3\n    STOP_RESPONSE  = 4\n\nclass V2SessionTLVKey(IntEnum):\n    VERSION       = 1\n    MAX_PACKET    = 2\n    TX_WINDOW     = 3\n    SEND_TIMEOUT  = 4\n\n@dataclass\nclass V2Frame:\n    packet_type: int\n    seq_num: int = 0\n    payload: bytes = b""\n\n    def encode(self) -> bytes:\n        """Encode V2 frame to wire format."""\n        crc = crc16_arc(self.payload)\n        frame = bytearray()\n        frame.extend(b\'\\xA5\\xA5\')\n        frame.append(self.packet_type & 0x0F)\n        frame.append(self.seq_num & 0xFF)\n        frame.extend(struct.pack(\'<H\', len(self.payload)))\n        frame.extend(struct.pack(\'<H\', crc))\n        frame.extend(self.payload)\n        return bytes(frame)\n\n    @classmethod\n    def decode(cls, data: bytes) -> Optional[\'V2Frame\']:\n        """Decode V2 frame from wire format. Returns (frame, consumed_bytes)."""\n        if len(data) < 8 or data[:2] != b\'\\xA5\\xA5\':\n            return None\n\n        packet_type = data[2] & 0x0F\n        seq_num = data[3]\n        payload_len = struct.unpack(\'<H\', data[4:6])[0]\n        crc = struct.unpack(\'<H\', data[6:8])[0]\n\n        if len(data) < 8 + payload_len:\n            return None\n\n        payload = data[8:8 + payload_len]\n        actual_crc = crc16_arc(payload)\n        if crc != actual_crc:\n            return None  # CRC mismatch\n\n        return cls(packet_type=packet_type, seq_num=seq_num, payload=payload)\n\n    @property\n    def total_len(self) -> int:\n        return 8 + len(self.payload)\n\n\ndef make_v2_ack(seq_num: int) -> V2Frame:\n    """Create ACK frame."""\n    return V2Frame(packet_type=V2PacketType.ACK, seq_num=seq_num)\n\n\ndef make_v2_nack(seq_num: int) -> V2Frame:\n    """Create NACK frame."""\n    return V2Frame(packet_type=V2PacketType.NACK, seq_num=seq_num)\n\n\ndef make_session_config(\n    op_code: int,\n    version: bytes = b\'\\x01\\x00\\x00\',\n    max_packet: int = 0xFC00,\n    tx_window: int = 0x0020,\n    send_timeout: int = 0x2710,\n) -> V2Frame:\n    """Build a SessionConfig frame with TLV pairs."""\n    payload = bytearray([op_code])\n\n    # Version TLV\n    payload.append(V2SessionTLVKey.VERSION)\n    payload.extend(struct.pack(\'<H\', len(version)))\n    payload.extend(version)\n\n    # MaxPacketSize TLV\n    payload.append(V2SessionTLVKey.MAX_PACKET)\n    payload.extend(struct.pack(\'<H\', 2))\n    payload.extend(struct.pack(\'<H\', max_packet))\n\n    # TxWin TLV\n    payload.append(V2SessionTLVKey.TX_WINDOW)\n    payload.extend(struct.pack(\'<H\', 2))\n    payload.extend(struct.pack(\'<H\', tx_window))\n\n    # SendTimeout TLV\n    payload.append(V2SessionTLVKey.SEND_TIMEOUT)\n    payload.extend(struct.pack(\'<H\', 2))\n    payload.extend(struct.pack(\'<H\', send_timeout))\n\n    return V2Frame(packet_type=V2PacketType.SESSION_CONFIG, seq_num=0, payload=bytes(payload))\n\n\ndef make_v2_data_frame(\n    raw_channel: int,\n    op_code: int,\n    data: bytes,\n    seq_num: int = 0,\n) -> V2Frame:\n    """Build a V2 Data frame."""\n    payload = bytes([raw_channel & 0x0F, op_code]) + data\n    return V2Frame(packet_type=V2PacketType.DATA, seq_num=seq_num, payload=payload)\n\n\ndef parse_v2_data_frame(payload: bytes) -> Optional[Tuple[int, int, bytes]]:\n    """Parse V2 Data frame payload. Returns (raw_channel, op_code, data)."""\n    if len(payload) < 2:\n        return None\n    raw_channel = payload[0] & 0x0F\n    op_code = payload[1]\n    data = payload[2:]\n    return (raw_channel, op_code, data)\n\n\ndef parse_session_config(payload: bytes) -> dict:\n    """Parse SessionConfig payload into dict of TLV values."""\n    if len(payload) < 1:\n        return {}\n    result = {\'op_code\': payload[0]}\n    offset = 1\n    while offset + 3 <= len(payload):\n        key = payload[offset]\n        value_size = struct.unpack(\'<H\', payload[offset+1:offset+3])[0]\n        offset += 3\n        if offset + value_size > len(payload):\n            break\n        value = payload[offset:offset + value_size]\n        if key == V2SessionTLVKey.VERSION:\n            result[\'version\'] = value\n        elif key == V2SessionTLVKey.MAX_PACKET:\n            result[\'max_packet\'] = struct.unpack(\'<H\', value)[0] if len(value) >= 2 else None\n        elif key == V2SessionTLVKey.TX_WINDOW:\n            result[\'tx_window\'] = struct.unpack(\'<H\', value)[0] if len(value) >= 2 else None\n        elif key == V2SessionTLVKey.SEND_TIMEOUT:\n            result[\'send_timeout\'] = struct.unpack(\'<H\', value)[0] if len(value) >= 2 else None\n        offset += value_size\n    return result\n\n\n# ============================================================\n# Frame Parser (stream-oriented, handles partial reads)\n# ============================================================\n\nclass FrameParser:\n    """Stream parser that extracts V1/V2 frames from raw byte stream."""\n\n    def __init__(self):\n        self._buf = bytearray()\n        self._protocol_version = None  # None=auto, 1=V1, 2=V2\n\n    def feed(self, data: bytes):\n        """Add bytes to the parse buffer."""\n        self._buf.extend(data)\n\n    def set_version(self, version: int):\n        """Force protocol version (1 or 2)."""\n        self._protocol_version = version\n\n    def try_extract(self) -> List:\n        """Try to extract all complete frames. Returns list of V1Frame or V2Frame."""\n        frames = []\n        while True:\n            frame = self._try_extract_one()\n            if frame is None:\n                break\n            frames.append(frame)\n        return frames\n\n    def _try_extract_one(self):\n        if len(self._buf) < 3:\n            return None\n\n        # Try V2 first (A5 A5)\n        if self._buf[0] == 0xA5 and self._buf[1] == 0xA5:\n            if len(self._buf) < 8:\n                return None\n            payload_len = struct.unpack(\'<H\', self._buf[4:6])[0]\n            total = 8 + payload_len\n            if len(self._buf) < total:\n                return None\n            frame_data = bytes(self._buf[:total])\n            del self._buf[:total]\n            return V2Frame.decode(frame_data)\n\n        # Try V1 (BA DC FE)\n        if self._buf[0] == 0xBA and self._buf[1] == 0xDC and self._buf[2] == 0xFE:\n            if len(self._buf) < 11:\n                return None\n            payload_len = struct.unpack(\'<H\', self._buf[5:7])[0]\n            total = 7 + payload_len + 1  # header + payload + epilogue\n            if len(self._buf) < total:\n                return None\n            if self._buf[total - 1] != 0xEF:\n                # Skip bad byte\n                del self._buf[:1]\n                return None\n            frame_data = bytes(self._buf[:total])\n            del self._buf[:total]\n            return V1Frame.decode(frame_data)\n\n        # Unknown byte, skip\n        del self._buf[:1]\n        return None\n'
_SRC['rfcomm_client'] = '#!/usr/bin/env python3\n"""\nRFCOMM Client for Xiaomi Watch Communication\n\nImplements proper credit-based flow control for Bluetooth RFCOMM:\n  - Per-DLCI credit tracking (tx_credits for sending, rx_credits for receiving)\n  - Credit grant/drain with threading.Event for efficient blocking\n  - Integration with OS-level RFCOMM socket (kernel handles L2CAP credits,\n    we manage application-level flow control on top)\n  - Compatible with V2Protocol (eph_push.py) and xiaomi_spp.py frame layer\n\nCredit model (Bluetooth Core Spec Vol 3, Part A, §5.4 / RFCOMM TS 07.10):\n  - tx_credits: number of UIH frames we may send before peer grants more.\n    Initial value is 0; the peer grants credits via RFCOMM MSC or PN frames.\n    On OS sockets (Linux BlueZ / Windows BT stack) the kernel consumes and\n    refills L2CAP-level credits transparently, so we default to a generous\n    initial window and rely on application-level pacing for large transfers.\n  - rx_credits: number of UIH frames we are willing to receive. We grant\n    these to the peer proactively so it is not starved.\n"""\n\nimport socket\nimport struct\nimport threading\nimport time\nfrom typing import Optional, Callable, List\n\n\nclass RFCOMMClient:\n    """\n    Bluetooth Classic RFCOMM client with credit-based flow control.\n    """\n\n    # --- Protocol constants ---------------------------------------------------\n    # Default initial credit window.  Real RFCOMM negotiates this via PN/DLCI,\n    # but on OS sockets the kernel hides that negotiation.  7 is the RFCOMM\n    # default initial credit count (ETSI TS 101 478 §5.4).\n    INITIAL_CREDITS = 7\n    MAX_FRAME_SIZE = 990          # RFCOMM default MTU (before negotiation)\n    CREDIT_LOW_WATERMARK = 2     # replenish rx credits below this\n    MAX_CREDITS = 64             # upper bound to avoid runaway counters\n    SEND_CREDIT_WAIT_S = 5.0     # max seconds to wait for tx credits\n\n    def __init__(self, address: str, channel: int = 5):\n        self.address = address\n        self.channel = channel\n        self.sock: Optional[socket.socket] = None\n        self.connected = False\n\n        # --- Credit-based flow control ---\n        # tx_credits: how many frames WE may send (granted by peer).\n        # On OS sockets the kernel handles L2CAP credits; we start with\n        # INITIAL_CREDITS and let _recv_loop top them up when data arrives,\n        # which is a reasonable heuristic for stream sockets.\n        self.tx_credits = 0  # starts at 0, granted on connect/peer activity\n        # rx_credits: how many frames the PEER may send to us (we grant).\n        self.rx_credits = 0\n\n        self._credit_lock = threading.Lock()\n        self._tx_credit_event = threading.Event()  # signalled when tx_credits > 0\n\n        # --- Receive plumbing ---\n        self._recv_thread: Optional[threading.Thread] = None\n        self._recv_callback: Optional[Callable[[bytes], None]] = None\n        self._running = False\n        self._recv_buffer = bytearray()\n        self._recv_lock = threading.Lock()\n\n        # --- Diagnostics ---\n        self._tx_frames_sent = 0\n        self._rx_frames_recv = 0\n\n    # --------------------------------------------------------------------- #\n    # Connection lifecycle                                                   #\n    # --------------------------------------------------------------------- #\n\n    def connect(self) -> bool:\n        """Connect to the watch\'s RFCOMM channel and initialise credits."""\n        try:\n            self.sock = socket.socket(\n                socket.AF_BLUETOOTH,\n                socket.SOCK_STREAM,\n                socket.BTPROTO_RFCOMM,\n            )\n            self.sock.settimeout(10.0)\n            self.sock.connect((self.address, self.channel))\n            self.connected = True\n\n            # Grant initial rx credits so the peer (watch) is allowed to send.\n            # This is critical: without an initial credit grant the watch\'s\n            # RFCOMM layer will not transmit anything.\n            self._grant_rx_credits(self.INITIAL_CREDITS)\n\n            # Optimistic tx credit assumption: the OS socket buffers data and\n            # the peer typically grants credits during SABM handshake.  We seed\n            # tx_credits so the first SessionConfig frame is not blocked.\n            with self._credit_lock:\n                self.tx_credits = self.INITIAL_CREDITS\n                self._tx_credit_event.set()\n\n            print(f"[RFCOMM] Connected to {self.address} channel {self.channel}")\n            print(f"[RFCOMM] Initial tx_credits={self.tx_credits}, "\n                  f"rx_credits={self.rx_credits}")\n\n            # Background receive loop handles credit replenishment + callbacks.\n            self.start_recv_loop(self._on_data_received)\n            return True\n        except Exception as e:\n            print(f"[RFCOMM] Connection failed: {e}")\n            self.connected = False\n            return False\n\n    def disconnect(self):\n        """Tear down the connection cleanly."""\n        self._running = False\n        if self._recv_thread and self._recv_thread.is_alive():\n            self._recv_thread.join(timeout=2.0)\n        if self.sock:\n            try:\n                self.sock.shutdown(socket.SHUT_RDWR)\n            except OSError:\n                pass\n            try:\n                self.sock.close()\n            except OSError:\n                pass\n        self.connected = False\n        self._tx_credit_event.set()  # unblock any waiters so they can exit\n        print(f"[RFCOMM] Disconnected "\n              f"(tx={self._tx_frames_sent}, rx={self._rx_frames_recv})")\n\n    # --------------------------------------------------------------------- #\n    # Credit management                                                      #\n    # --------------------------------------------------------------------- #\n\n    def _grant_rx_credits(self, count: int):\n        """\n        Grant `count` receive credits to the peer.\n        On raw RFCOMM (non-OS-socket) this would send an MSC/PN credit-grant\n        frame.  On OS sockets the kernel manages L2CAP credits, so we only\n        track the counter at application level for pacing decisions.\n        """\n        with self._credit_lock:\n            self.rx_credits = min(self.rx_credits + count, self.MAX_CREDITS)\n        print(f"[RFCOMM] Granted {count} rx credits → total rx_credits={self.rx_credits}")\n\n    def _consume_tx_credit(self) -> bool:\n        """Consume one tx credit.  Returns False if none available."""\n        with self._credit_lock:\n            if self.tx_credits <= 0:\n                return False\n            self.tx_credits -= 1\n            if self.tx_credits == 0:\n                self._tx_credit_event.clear()\n            return True\n\n    def _replenish_tx_credits(self, count: int = 1):\n        """\n        Called when peer activity implies it is willing to receive more.\n        On OS sockets receiving data from the peer is a strong signal that\n        the link is alive and the peer\'s RFCOMM layer has credits for us.\n        """\n        with self._credit_lock:\n            old = self.tx_credits\n            self.tx_credits = min(self.tx_credits + count, self.MAX_CREDITS)\n            if old == 0 and self.tx_credits > 0:\n                self._tx_credit_event.set()\n\n    def _auto_replenish_rx_credits(self):\n        """Top up rx credits when they fall below the low-watermark."""\n        with self._credit_lock:\n            deficit = self.INITIAL_CREDITS - self.rx_credits\n        if deficit > 0 and self.rx_credits < self.CREDIT_LOW_WATERMARK:\n            self._grant_rx_credits(deficit)\n\n    # --------------------------------------------------------------------- #\n    # Send                                                                   #\n    # --------------------------------------------------------------------- #\n\n    def send(self, data: bytes) -> bool:\n        """\n        Send data over the OS RFCOMM socket.\n\n        On Windows/Linux OS sockets the kernel RFCOMM layer handles framing\n        and credit-based flow control transparently.  Application-level credit\n        throttling here would double-count and starve large transfers, so we\n        just sendall() the whole buffer and let the kernel pace it.\n        """\n        if not self.connected or not self.sock:\n            return False\n        try:\n            self.sock.settimeout(30.0)\n            self.sock.sendall(data)\n            self._tx_frames_sent += 1\n            return True\n        except Exception as e:\n            print(f"[RFCOMM] Send error ({len(data)}B): {e}")\n            return False\n\n    # --------------------------------------------------------------------- #\n    # Receive                                                                #\n    # --------------------------------------------------------------------- #\n\n    def recv(self, timeout: float = 5.0) -> Optional[bytes]:\n        """Blocking receive with timeout.  Returns None on timeout/error."""\n        if not self.connected or not self.sock:\n            return None\n        try:\n            self.sock.settimeout(timeout)\n            data = self.sock.recv(4096)\n            if not data:\n                return None\n            self._rx_frames_recv += 1\n            return data\n        except socket.timeout:\n            return None\n        except OSError:\n            return None\n        except Exception as e:\n            print(f"[RFCOMM] Recv error: {e}")\n            return None\n\n    def recv_buffered(self, timeout: float = 5.0) -> Optional[bytes]:\n        """\n        Pull data from the internal receive buffer (populated by the\n        background recv loop).  Use this when you need data that was\n        already received and parsed by the callback chain.\n        """\n        deadline = time.monotonic() + timeout\n        while time.monotonic() < deadline:\n            with self._recv_lock:\n                if self._recv_buffer:\n                    data = bytes(self._recv_buffer)\n                    self._recv_buffer.clear()\n                    return data\n            time.sleep(0.05)\n        return None\n\n    # --------------------------------------------------------------------- #\n    # Background receive loop                                                #\n    # --------------------------------------------------------------------- #\n\n    def start_recv_loop(self, callback: Callable[[bytes], None]):\n        """Start the background receive thread (idempotent).\n\n        If a receive thread is already running (e.g. started by connect()),\n        just swap the callback instead of spawning a second thread — two\n        threads racing on sock.recv() would split frames between callbacks\n        and silently drop data.\n        """\n        self._recv_callback = callback\n        if self._recv_thread and self._recv_thread.is_alive():\n            return\n        self._running = True\n        self._recv_thread = threading.Thread(\n            target=self._recv_loop, daemon=False, name="rfcomm-rx"\n        )\n        self._recv_thread.start()\n\n    def _recv_loop(self):\n        """\n        Background receive loop.\n\n        On every received chunk:\n          1. Replenish tx credits (peer is alive and willing to receive).\n          2. Consume one rx credit (we accepted a frame from the peer).\n          3. Auto-top-up rx credits if below watermark.\n          4. Forward to callback.\n        """\n        while self._running and self.connected:\n            data = self.recv(timeout=1.0)\n            if data is None:\n                continue\n\n            # Credit bookkeeping\n            self._replenish_tx_credits(1)\n\n            with self._credit_lock:\n                if self.rx_credits > 0:\n                    self.rx_credits -= 1\n            self._auto_replenish_rx_credits()\n\n            # Buffer a copy for recv_buffered()\n            with self._recv_lock:\n                self._recv_buffer.extend(data)\n\n            # Forward to protocol callback\n            if self._recv_callback:\n                try:\n                    self._recv_callback(data)\n                except Exception as e:\n                    print(f"[RFCOMM] Callback error: {e}")\n\n    def _on_data_received(self, data: bytes):\n        """\n        Default data callback.  Subclasses or the V2Protocol layer can\n        replace this via start_recv_loop() to get frame-level notifications.\n        """\n        pass  # buffering and credit management handled in _recv_loop\n\n    # --------------------------------------------------------------------- #\n    # Utility                                                                #\n    # --------------------------------------------------------------------- #\n\n    def wait_for_data(self, expected_prefix: bytes,\n                      timeout: float = 10.0) -> Optional[bytes]:\n        """Wait for data with a specific prefix byte sequence."""\n        deadline = time.monotonic() + timeout\n        while time.monotonic() < deadline:\n            data = self.recv(timeout=min(1.0, deadline - time.monotonic()))\n            if data and data.startswith(expected_prefix):\n                return data\n        return None\n\n    @property\n    def credits(self) -> int:\n        """Read-only view of current tx credits (for diagnostics)."""\n        return self.tx_credits\n\n    @property\n    def max_frame_size(self) -> int:\n        return self.MAX_FRAME_SIZE\n\n    def get_stats(self) -> dict:\n        """Return diagnostic counters."""\n        return {\n            "tx_frames_sent": self._tx_frames_sent,\n            "rx_frames_recv": self._rx_frames_recv,\n            "tx_credits": self.tx_credits,\n            "rx_credits": self.rx_credits,\n            "connected": self.connected,\n        }\n'
_SRC['rinex_nav'] = '"""RINEX 3.04 mixed NAV parser -> per-satellite broadcast ephemeris (Keplerian for GPS/GAL/BDS, XYZ for GLO)."""\nimport re, datetime\n\ndef _f(s):\n    s = s.strip().replace(\'D\', \'E\').replace(\'d\', \'e\')\n    if not s:\n        return 0.0\n    return float(s)\n\n_NUM = re.compile(r\'[-+]?\\d*\\.?\\d+(?:[EeDd][-+]?\\d+)?\')\ndef _row4(row):\n    nums = _NUM.findall(row.replace(\'D\', \'E\').replace(\'d\', \'e\'))\n    vals = [float(x) for x in nums]\n    while len(vals) < 4:\n        vals.append(0.0)\n    return vals[:4]\n\ndef _read_rinex(path):\n    """读 RINEX 文本; .gz 自动解压 (zlib 第一 member, 容忍尾部被服务器追加的 HTML)。"""\n    if str(path).endswith(\'.gz\'):\n        import zlib\n        raw = open(path, \'rb\').read()\n        d = zlib.decompressobj(16 + zlib.MAX_WBITS)\n        try:\n            txt = d.decompress(raw)\n        except zlib.error:\n            txt = d.decompress(raw)  # 第一 member 已解出, 尾部垃圾忽略\n        return txt.decode(\'latin1\')\n    return open(path, encoding=\'latin1\').read()\n\ndef parse_rinex_nav(path):\n    lines = _read_rinex(path).splitlines()\n    # find END OF HEADER\n    start = 0\n    for i, ln in enumerate(lines):\n        if \'END OF HEADER\' in ln:\n            start = i + 1\n            break\n    recs = {}   # sat -> list of dict\n    i = start\n    while i < len(lines):\n        ln = lines[i]\n        if len(ln) < 4:\n            i += 1; continue\n        m = re.match(r\'^([GRECJSI])(\\d{2})\\s+(\\d{4})\\s+(\\d{1,2})\\s+(\\d{1,2})\\s+(\\d{1,2})\\s+(\\d{1,2})\\s+(\\d{1,2})\', ln)\n        if not m:\n            i += 1; continue\n        sys, prn = m.group(1), int(m.group(2))\n        yr, mo, dy, hh, mm, ss = map(int, m.groups()[2:8])\n        epoch = datetime.datetime(yr, mo, dy, hh, mm, ss)\n        # clock: af0 af1 af2 from rest of line 1 (cols 23+)\n        rest = ln[23:]\n        clk = [_f(rest[j*19:(j+1)*19]) for j in range(3)]\n        sat = f\'{sys}{prn:02d}\'\n        if sys == \'R\':\n            # GLONASS: 4 lines total, 3 more lines of 4 values\n            vals = []\n            for k in range(1, 4):\n                row = lines[i+k] if i+k < len(lines) else \'\'\n                vals += _row4(row)\n            d = dict(epoch=epoch, af0=clk[0], af1=clk[1], af2=clk[2],\n                     X=vals[0], Xdot=vals[1], Xacc=vals[2], health=vals[3],\n                     Y=vals[4], Ydot=vals[5], Yacc=vals[6], freq=vals[7],\n                     Z=vals[8], Zdot=vals[9], Zacc=vals[10], age=vals[11])\n            i += 4\n        else:\n            # GPS/GAL/BDS: 8 lines total, 7 more lines of 4 values\n            vals = []\n            for k in range(1, 8):\n                row = lines[i+k] if i+k < len(lines) else \'\'\n                vals += _row4(row)\n            d = dict(epoch=epoch, af0=clk[0], af1=clk[1], af2=clk[2],\n                     IODE=vals[0], Crs=vals[1], deltaN=vals[2], M0=vals[3],\n                     Cuc=vals[4], e=vals[5], Cus=vals[6], sqrtA=vals[7],\n                     toe=vals[8], Cic=vals[9], Omega0=vals[10], Cis=vals[11],\n                     i0=vals[12], Crc=vals[13], omega=vals[14], OmegaDot=vals[15],\n                     IDOT=vals[16], L2codes=vals[17], week=vals[18], L2Pflag=vals[19],\n                     SVacc=vals[20], SVhealth=vals[21], TGD=vals[22], IODC=vals[23],\n                     transTime=vals[24], fit=vals[25] if len(vals) > 25 else 0)\n            i += 8\n        recs.setdefault(sat, []).append(d)\n    return recs\n\nif __name__ == \'__main__\':\n    import sys\n    p = sys.argv[1] if len(sys.argv) > 1 else r\'gnss_data\\BRDC00IGS_R_2026318.rnx\'\n    r = parse_rinex_nav(p)\n    print(\'satellites:\', len(r))\n    for sys in \'GREC\':\n        sats = sorted(s for s in r if s[0] == sys)\n        print(f\'  {sys}: {len(sats)} sats, e.g. {sats[:5]}\')\n    g = r.get(\'G01\', [])\n    print(\'G01 records:\', len(g))\n    if g:\n        d = g[0]\n        print(\'G01 first epoch\', d[\'epoch\'], \'sqrtA\', d[\'sqrtA\'], \'e\', d[\'e\'], \'i0\', d[\'i0\'], \'toe\', d[\'toe\'])'
_SRC['framing_gen'] = '#!/usr/bin/env python3\n"""framing_gen.py - chan2 framing 生成器 (正确版, 对抓包 33/33 逐字节匹配).\n\n真实协议 (Claude Opus + Gemini 破解, verify_crc32.py 验证):\n  payload = data_type(BE16,2B) + md5(16B) + size(LE32,4B) + epo(size B)\n  crc32   = zlib.crc32(payload) 小端 LE32 (4B)\n  stream  = payload + crc32\n  分片: stream 按 (chunk_size-4)=16380 字节切片, 每片前加 4 字节头:\n        struct.pack(\'<HH\', total_chunks, chunk_idx_1based)\n  => GPS(dt1) 头 03 00 01 00 (total=3,idx=1); BDS/GAL(dt3/5) 头 02 00 01 00.\n  手表收完算 CRC32, 不通过就静默丢弃文件 -> 不 commit, 不推进下一星座.\n"""\nimport struct, hashlib, zlib\n\nCHUNK_SIZE = 16384\n\ndef gen_bodies(epo, data_type, chunk_size=CHUNK_SIZE, **_kw):\n    """epo: 裸 EPO 字节 (不含 md5/size 头). 返回 chan2 body 列表 (含4字节头)."""\n    md5 = hashlib.md5(epo).digest()\n    payload = struct.pack(\'>H\', data_type) + md5 + struct.pack(\'<I\', len(epo)) + epo\n    crc = struct.pack(\'<I\', zlib.crc32(payload) & 0xffffffff)\n    stream = payload + crc\n    max_data = chunk_size - 4\n    slices = [stream[i:i + max_data] for i in range(0, len(stream), max_data)]\n    total = len(slices)\n    return [struct.pack(\'<HH\', total, idx + 1) + sl for idx, sl in enumerate(slices)]\n\ndef reconstruct(bodies):\n    """手表侧重建 stream (验证用): 去掉每块4字节头, 拼接."""\n    return b\'\'.join(b[4:] for b in bodies)\n\ndef parse_stream(stream):\n    dt = struct.unpack(\'>H\', stream[:2])[0]\n    md5 = stream[2:18]; size = struct.unpack(\'<I\', stream[18:22])[0]\n    epo = stream[22:22+size]; crc = stream[22+size:22+size+4]\n    calc = struct.pack(\'<I\', zlib.crc32(stream[:22+size]) & 0xffffffff)\n    return dt, md5, size, epo, crc == calc\n\nif __name__ == \'__main__\':\n    import sys, os\n    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n    from push_eph import bodies_from_capture_by_md5, EPO_DIR, CONSTELLATIONS\n    for dt in (1,3,5):\n        fname, sub, _ = CONSTELLATIONS[dt]\n        epo = open(os.path.join(EPO_DIR, fname), \'rb\').read()\n        md5 = hashlib.md5(epo).digest()\n        cap = bodies_from_capture_by_md5(md5.hex())\n        gen = gen_bodies(epo, dt)\n        exact = (gen == cap)\n        print(f"type{dt}: gen_chunks={len(gen)} lens={[len(b) for b in gen]} ==capture:{exact}")\n'
_SRC['analyze_capture'] = '#!/usr/bin/env python3\n"""\nanalyze_capture.py — 用 authkey 解密抓包，验证 key 正确性 + 还原星历命令结构。\n\n思路: frames.jsonl 里认证握手(n=2-9)的 phone/watch nonce 是明文。\n用 authkey + 这两个 nonce 派生密钥，若 watch hmac 校验通过 => key 正确。\n然后解密所有加密业务帧(chan=1/2 dtype=2)，还原星历 prepare/confirm 命令。\n"""\nimport json, sys, os, struct, hmac, hashlib\nfrom xiaomi_auth import XiaomiAuth\n\nAUTHKEY = os.environ.get("WATCH_AUTHKEY", "") or ""\nFRAMES = os.environ.get("FRAMES_JSONL", "") or "frames.jsonl"\n\ndef load():\n    return [json.loads(l) for l in open(FRAMES, encoding="utf-8")]\n\n# ---- minimal protobuf wire decoder ----\ndef pb_decode(data):\n    """Yield (field_number, wire_type, value_bytes_or_int)."""\n    i = 0; out = []\n    while i < len(data):\n        # read varint tag\n        tag = 0; shift = 0\n        while True:\n            b = data[i]; i += 1\n            tag |= (b & 0x7f) << shift; shift += 7\n            if not (b & 0x80): break\n        fn, wt = tag >> 3, tag & 7\n        if wt == 0:\n            v = 0; shift = 0\n            while True:\n                b = data[i]; i += 1\n                v |= (b & 0x7f) << shift; shift += 7\n                if not (b & 0x80): break\n            out.append((fn, wt, v))\n        elif wt == 2:\n            ln = 0; shift = 0\n            while True:\n                b = data[i]; i += 1\n                ln |= (b & 0x7f) << shift; shift += 7\n                if not (b & 0x80): break\n            out.append((fn, wt, data[i:i+ln])); i += ln\n        elif wt == 5:\n            out.append((fn, wt, data[i:i+4])); i += 4\n        elif wt == 1:\n            out.append((fn, wt, data[i:i+8])); i += 8\n        else:\n            raise ValueError(f"bad wire type {wt} at {i}")\n    return out\n\ndef pb_show(data, indent=0):\n    try:\n        fields = pb_decode(data)\n    except Exception as e:\n        print("  "*indent + f"<raw {len(data)}B: {data.hex()}>")\n        return\n    for fn, wt, v in fields:\n        if wt == 2:\n            # try nested\n            printable = all(32 <= c < 127 for c in v) and len(v) > 0\n            if printable:\n                print("  "*indent + f"f{fn} str: {v.decode()!r}")\n            else:\n                print("  "*indent + f"f{fn} bytes({len(v)}): {v.hex()}")\n        else:\n            print("  "*indent + f"f{fn} varint/fixed: {v if wt==0 else v.hex()}")\n\ndef main():\n    rows = load()\n    # group by session\n    sessions = {}\n    for r in rows:\n        sessions.setdefault(r.get("session","?"), []).append(r)\n    print(f"total frames={len(rows)}, sessions={len(sessions)}")\n\n    auth = XiaomiAuth(AUTHKEY)\n    matched = []\n    for sess, frames in sessions.items():\n        frames.sort(key=lambda r: r["n"])\n        # find auth handshake: type=3 chan=1 dt=1, subtype 26 (nonce)\n        phone_nonce = watch_nonce = watch_hmac = None\n        for r in frames:\n            if r["type"] != 3 or r["chan"] != 1 or r["dtype"] != 1:\n                continue\n            p = bytes.fromhex(r["payload"])\n            body = p[2:]  # strip chan,dtype\n            try:\n                fields = pb_decode(body)\n            except Exception:\n                continue\n            d = {fn: v for fn, wt, v in fields}\n            subtype = d.get(2)\n            authmsg = d.get(3)\n            if not isinstance(authmsg, bytes): continue\n            try:\n                af = {fn: v for fn, wt, v in pb_decode(authmsg)}\n            except Exception:\n                continue\n            if subtype == 26 and 30 in af:  # AppVerify\n                av = {fn: v for fn, wt, v in pb_decode(af[30])}\n                phone_nonce = av.get(1)\n            elif subtype == 26 and 31 in af:  # DeviceVerify\n                dv = {fn: v for fn, wt, v in pb_decode(af[31])}\n                watch_nonce = dv.get(1); watch_hmac = dv.get(2)\n        if phone_nonce and watch_nonce and watch_hmac:\n            auth.derive_keys(phone_nonce, watch_nonce)\n            expect = hmac.new(auth.decryption_key, watch_nonce + phone_nonce, hashlib.sha256).digest()\n            ok = hmac.compare_digest(expect, watch_hmac)\n            print(f"\\n[session {sess}] phone_nonce={phone_nonce.hex()} watch_nonce={watch_nonce.hex()}")\n            print(f"  watch_hmac match: {ok}")\n            if ok:\n                matched.append((sess, frames, phone_nonce, watch_nonce))\n\n    if not matched:\n        print("\\n[X] 没有任何 session 的 watch hmac 校验通过 => authkey 与抓包不匹配")\n        print("    (可能抓包用的是旧 key, 或 key 抄错)")\n        return\n\n    # decrypt business frames of matched session(s)\n    for sess, frames, pn, wn in matched:\n        auth.derive_keys(pn, wn)\n        print(f"\\n=== 解密 session {sess} 的加密业务帧 (chan=1/2 dt=2) ===")\n        for r in frames:\n            if r["type"] != 3 or r["dtype"] != 2: continue\n            p = bytes.fromhex(r["payload"])\n            chan = p[0]; body = p[2:]\n            # body: [2B counter][ciphertext]  (try CCM with counter)\n            if len(body) < 3: continue\n            ctr_le = struct.unpack(\'<H\', body[:2])[0]\n            ct = body[2:]\n            print(f"\\n n={r[\'n\']} dir={r[\'dir\']} ch={chan} len={r[\'len\']} ctr=0x{ctr_le:04x} ct={len(ct)}B")\n            # try AES-CCM decrypt with counter (mac_len=4)\n            for ctr in (ctr_le, 0):\n                try:\n                    nonce = auth.decryption_nonce + b\'\\x00\\x00\\x00\\x00\' + struct.pack(\'<I\', ctr)\n                    from Crypto.Cipher import AES\n                    c = AES.new(auth.decryption_key, AES.MODE_CCM, nonce=nonce, mac_len=4)\n                    pt = c.decrypt_and_verify(ct[:-4], ct[-4:])\n                    print(f"  [CCM ctr={ctr} OK] plaintext {len(pt)}B:")\n                    pb_show(pt, indent=2)\n                    break\n                except Exception:\n                    continue\n            else:\n                print(f"  [CCM failed] raw ct: {ct[:40].hex()}")\n\nif __name__ == "__main__":\n    main()\n'
_SRC['xiaomi_session'] = '#!/usr/bin/env python3\n"""\nxiaomi_session.py - Live Xiaomi Watch V2 session: RFCOMM -> SessionConfig -> Auth handshake.\n\nUsage:\n  python xiaomi_session.py <MAC> --authkey <HEX>\n"""\nimport sys, os, time, struct, hmac, hashlib, argparse, threading, queue\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\nfrom rfcomm_client import RFCOMMClient\nfrom xiaomi_auth import XiaomiAuth\nfrom xiaomi_spp import (V2Frame, V2PacketType, V2SessionOpCode,\n    make_session_config, make_v2_data_frame, make_v2_ack,\n    parse_session_config, parse_v2_data_frame, FrameParser)\nfrom analyze_capture import pb_decode\n\n# ---------- minimal protobuf encoder ----------\ndef _varint(n):\n    out=bytearray()\n    while True:\n        b=n&0x7f; n>>=7\n        out.append(b|(0x80 if n else 0))\n        if not n: return bytes(out)\ndef pb_varint(field,val): return _varint((field<<3)|0)+_varint(val)\ndef pb_bytes(field,data): return _varint((field<<3)|2)+_varint(len(data))+data\ndef pb_float(field,f): return _varint((field<<3)|5)+struct.pack(\'<f\',f)\n\ndef build_nonce_cmd(phone_nonce, device_id=None):\n    av=pb_bytes(1,phone_nonce)\n    if device_id: av+=pb_bytes(2,device_id.encode())\n    acct=pb_bytes(30,av)\n    return pb_varint(1,1)+pb_varint(2,26)+pb_bytes(3,acct)\n\ndef build_confirm_cmd(auth, phone_nonce, watch_nonce,\n                      phone_name=\'2602BRT18C\', api=36.0, unk3=28778238, region=\'CN\'):\n    companion=(pb_varint(1,0)+pb_float(2,api)+pb_bytes(3,phone_name.encode())\n               +pb_varint(4,unk3)+pb_bytes(5,region.encode()))\n    enc_dev=auth.encrypt_v1(companion,counter=0)\n    enc_nonces=hmac.new(auth.encryption_key,phone_nonce+watch_nonce,hashlib.sha256).digest()\n    ac=pb_bytes(1,enc_nonces)+pb_bytes(2,enc_dev)\n    acct=pb_bytes(32,ac)\n    return pb_varint(1,1)+pb_varint(2,27)+pb_bytes(3,acct)\n\ndef decode_account(data):\n    """data = protobuf Command body. Return dict of Account subfields."""\n    cmd={fn:(wt,v) for fn,wt,v in pb_decode(data)}\n    acct=cmd.get(3)\n    if not acct or acct[0]!=2: return None,cmd\n    af={fn:(wt,v) for fn,wt,v in pb_decode(acct[1])}\n    return af,cmd\n\nclass XiaomiSession:\n    def __init__(self, address, authkey, channel=5, verbose=True):\n        self.address=address; self.channel=channel; self.verbose=verbose\n        self.auth=XiaomiAuth(authkey)\n        self.client=RFCOMMClient(address,channel)\n        self.parser=FrameParser(); self.parser.set_version(2)\n        self._seq=0\n        self._inbox=queue.Queue()   # received DATA frames (ch,op,data,seq)\n        self._cfg=queue.Queue()\n        self._acks=queue.Queue()\n        self._lock=threading.Lock()\n\n    def log(self,*a):\n        if self.verbose: print(*a,flush=True)\n\n    def connect(self):\n        if not self.client.connect():\n            self.log("[X] RFCOMM connect failed"); return False\n        self.log(f"[OK] connected tx={self.client.tx_credits} rx={self.client.rx_credits}")\n        self.client.start_recv_loop(self._on_data)\n        return True\n\n    def _on_data(self,data):\n        self.log(f"  [raw recv {len(data)}B] {data.hex()}")\n        self.parser.feed(data)\n        for f in self.parser.try_extract():\n            if f is None: continue\n            self.log(f"  [frame] type={f.packet_type} seq={f.seq_num} plen={len(f.payload)}")\n            if f.packet_type==V2PacketType.ACK:\n                self._acks.put(f.seq_num)\n            elif f.packet_type==V2PacketType.SESSION_CONFIG:\n                self._cfg.put(f)\n            elif f.packet_type==V2PacketType.DATA:\n                parsed=parse_v2_data_frame(f.payload)\n                if parsed:\n                    ch,op,d=parsed\n                    self._inbox.put((ch,op,d,f.seq_num))\n                    # ACK the watch\'s data frame\n                    self.client.send(make_v2_ack(f.seq_num).encode())\n\n    def _next_seq(self):\n        with self._lock:\n            s=self._seq; self._seq=(self._seq+1)&0xFF; return s\n\n    def send_data(self,ch,op,data):\n        seq=self._next_seq()\n        frame=make_v2_data_frame(ch,op,data,seq_num=seq)\n        wire=frame.encode()\n        self.log(f"  -> DATA ch={ch} op={op} seq={seq} len={len(data)}")\n        return self.client.send(wire)\n\n    def session_config(self,timeout=10.0):\n        f=make_session_config(V2SessionOpCode.START_REQUEST)\n        f.seq_num=0  # SessionConfig does NOT consume a DATA seq; DATA starts at 0\n        self.log(f"  -> SessionConfig START_REQUEST seq={f.seq_num}")\n        self.client.send(f.encode())\n        try:\n            resp=self._cfg.get(timeout=timeout)\n            cfg=parse_session_config(resp.payload)\n            self.log(f"[OK] SessionConfig response: {cfg}")\n            return cfg\n        except queue.Empty:\n            self.log("[X] SessionConfig timeout"); return None\n\n    def wait_data(self,ch=None,timeout=10.0):\n        end=time.time()+timeout\n        while time.time()<end:\n            try:\n                item=self._inbox.get(timeout=max(0.05,end-time.time()))\n            except queue.Empty:\n                break\n            c,op,d,seq=item\n            if ch is None or c==ch:\n                return (c,op,d,seq)\n            else:\n                self.log(f"  (skip DATA ch={c} op={op})")\n        return None\n\n    def authenticate(self,device_id=None):\n        phone_nonce=os.urandom(16)\n        self.log(f"[AUTH] phone_nonce={phone_nonce.hex()}")\n        # 1. CMD_NONCE\n        self.send_data(1,1,build_nonce_cmd(phone_nonce,device_id))\n        # 2. wait DeviceVerify\n        item=self.wait_data(ch=1,timeout=20.0)\n        if not item:\n            self.log("[X] no DeviceVerify response"); return False\n        c,op,d,seq=item\n        af,cmd=decode_account(d)\n        self.log(f"  <- DATA ch={c} op={op} len={len(d)} account_fields={list(af.keys()) if af else None}")\n        if not af or 31 not in af:\n            # maybe watch replied with status (f8) instead -> deviceId required?\n            self.log(f"[X] no DeviceVerify(31). raw={d.hex()}")\n            return False\n        dv={fn:v for fn,wt,v in pb_decode(af[31][1])}\n        watch_nonce=dv.get(1); watch_hmac=dv.get(2)\n        self.log(f"[AUTH] watch_nonce={watch_nonce.hex()}")\n        # 3. derive + verify\n        self.auth.derive_keys(phone_nonce,watch_nonce)\n        exp=hmac.new(self.auth.decryption_key,watch_nonce+phone_nonce,hashlib.sha256).digest()\n        if not hmac.compare_digest(exp,watch_hmac):\n            self.log("[X] watch hmac MISMATCH (authkey wrong?)"); return False\n        self.log("[OK] watch hmac verified -> authkey correct, keys derived")\n        # 4. CMD_AUTH\n        self.send_data(1,1,build_confirm_cmd(self.auth,phone_nonce,watch_nonce))\n        # 5. wait DeviceConfirm\n        item=self.wait_data(ch=1,timeout=10.0)\n        if not item:\n            self.log("[X] no DeviceConfirm response"); return False\n        c,op,d,seq=item\n        af,cmd=decode_account(d)\n        self.log(f"  <- DATA ch={c} op={op} account_fields={list(af.keys()) if af else None}")\n        if af and 33 in af:\n            dc={fn:v for fn,wt,v in pb_decode(af[33][1])}\n            ok=dc.get(1)\n            self.log(f"[AUTH] DeviceConfirm: {dc}")\n            if ok==1:\n                self.log("[SUCCESS] AUTH HANDSHAKE COMPLETE - watch accepted us!")\n                return True\n            else:\n                self.log(f"[X] DeviceConfirm status={ok} (rejected)"); return False\n        self.log(f"[X] no DeviceConfirm(33). raw={d.hex()}")\n        return False\n\n    def stop_session(self):\n        try:\n            f=make_session_config(V2SessionOpCode.STOP_REQUEST)\n            f.seq_num=0\n            self.client.send(f.encode())\n            time.sleep(0.3)\n        except Exception:\n            pass\n\n    def close(self):\n        try:\n            self.stop_session()\n            self.client.disconnect()\n        except Exception: pass\n\ndef main():\n    ap=argparse.ArgumentParser()\n    ap.add_argument(\'address\')\n    ap.add_argument(\'--authkey\',default=os.environ.get(\'WATCH_AUTHKEY\',\'\'))\n    ap.add_argument(\'--channel\',type=int,default=5)\n    ap.add_argument(\'--device-id\',default=None)\n    args=ap.parse_args()\n    s=XiaomiSession(args.address,args.authkey,args.channel)\n    try:\n        if not s.connect(): sys.exit(1)\n        cfg=s.session_config()\n        if cfg is None: sys.exit(2)\n        ok=s.authenticate(device_id=args.device_id)\n        sys.exit(0 if ok else 3)\n    finally:\n        s.close()\n\nif __name__==\'__main__\':\n    main()'
_SRC['push_eph'] = '#!/usr/bin/env python3\n"""\npush_eph.py - Push A-GNSS ephemeris (EPO) to REDMI Watch 5 over RFCOMM V2, no Mi Fitness.\n\nFlow (reverse-engineered from Mi Fitness btsnoop capture, see EPH_PUSH_PROTOCOL.md):\n  RFCOMM ch5 -> SessionConfig -> auth handshake -> [watch type16 sub1 announce]\n  -> type22 sub0 prepare(md5,size) -> watch ack(chunkSize) -> chan2 plaintext dump chunks\n  -> type16 sub2 (set GNSS time + lon/lat).\n\nUsage:\n  python push_eph.py <MAC>                 # push all 3 constellations\n  python push_eph.py <MAC> --only gps      # GPS+GLONASS only\n  python push_eph.py <MAC> --force-prepare # don\'t wait for watch announce\n"""\nimport sys, os, time, struct, json, hashlib, argparse, queue\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\nfrom xiaomi_session import XiaomiSession, _varint, pb_varint, pb_bytes\nfrom analyze_capture import pb_decode, load as load_frames\nfrom xiaomi_spp import make_v2_data_frame\nfrom framing_gen import gen_bodies\n\nEPO_DIR = os.environ.get("EPO_DIR", "")\n# data_type -> (epo file, framing subtype, announce constellation type)\nCONSTELLATIONS = {\n    1: ("EPO_GR_3_1.DAT", 0x03, 1),  # GPS+GLONASS\n    3: ("EPO_BDS_3.DAT",  0x02, 2),  # BeiDou\n    5: ("EPO_GAL_3.DAT",  0x02, 3),  # Galileo\n}\nANNOUNCE_TO_DATA = {1: 1, 2: 3, 3: 5}\nDEFAULT_LON = float(os.environ.get(\'EPO_LON\', \'0\') or 0)\nDEFAULT_LAT = float(os.environ.get(\'EPO_LAT\', \'0\') or 0)\n\n\ndef pb_double(field, val):\n    return _varint((field << 3) | 1) + struct.pack(\'<d\', val)\n\n\ndef build_prepare(data_type, md5, size):\n    inner = pb_varint(1, data_type) + pb_bytes(2, md5) + pb_varint(3, size)\n    f24 = pb_bytes(1, inner)\n    return pb_varint(1, 22) + pb_varint(2, 0) + pb_bytes(24, f24)\n\n\ndef parse_ack(pt):\n    """Return (errno, chunk_size, md5) from a type22 sub0 ack plaintext."""\n    cmd = {fn: (wt, v) for fn, wt, v in pb_decode(pt)}\n    f24 = cmd.get(24)\n    if not f24 or f24[0] != 2:\n        return None\n    outer = {fn: v for fn, wt, v in pb_decode(f24[1])}\n    inner_b = outer.get(2)\n    if inner_b is None:\n        return None\n    inner = {fn: v for fn, wt, v in pb_decode(inner_b)}\n    return inner.get(2), inner.get(5), inner.get(1)\n\n\ndef build_gnss_set(ts, lon, lat):\n    inner = pb_varint(1, ts) + pb_double(2, lon) + pb_double(3, lat)\n    f18 = pb_bytes(3, inner)\n    return pb_varint(1, 16) + pb_varint(2, 2) + pb_bytes(18, f18)\n\n\ndef load_framing_table():\n    """md5hex -> [8-byte framing per chunk], extracted from capture chan2 frames."""\n    table = {}\n    sessions = {}\n    for r in load_frames():\n        sessions.setdefault(r.get(\'session\', \'?\'), []).append(r)\n    for sess, fr in sessions.items():\n        fr.sort(key=lambda r: r[\'n\'])\n        cur_md5 = None\n        for r in fr:\n            if r.get(\'type\') != 3:\n                continue\n            p = bytes.fromhex(r[\'payload\']); chan = p[0]; op = p[1]; body = p[2:]\n            if chan == 1 and op == 2 and r[\'dir\'] == 0:\n                # prepare? decrypt needs keys; instead detect via chan2 grouping below\n                pass\n            if chan == 2 and r.get(\'dtype\') == 1 and r[\'dir\'] == 0:\n                framing = body[:8]\n                # md5 first2 bytes appear in chunk1 framing p[6:8]; group by subtype+seq reset\n                if framing[2] == 1:  # new transfer starts\n                    cur_md5 = framing[6:8].hex()  # partial key; refine below\n                    table.setdefault(cur_md5, [])\n                if cur_md5 is not None:\n                    table[cur_md5].append(framing)\n    return table\n\n\ndef bodies_from_capture_by_md5(md5hex):\n    """Walk capture: find prepare with this md5 (decrypt), collect following chan2 FULL bodies\n    (framing+data, i.e. payload[2:]). Replaying these verbatim reproduces Mi Fitness exactly."""\n    from xiaomi_auth import XiaomiAuth\n    import hmac\n    AUTHKEY = os.environ.get("WATCH_AUTHKEY", "")\n    sessions = {}\n    for r in load_frames():\n        sessions.setdefault(r.get(\'session\', \'?\'), []).append(r)\n    for sess, fr in sessions.items():\n        fr.sort(key=lambda r: r[\'n\'])\n        # derive keys from auth handshake\n        pn = wn = wh = None\n        for r in fr:\n            if r.get(\'type\') != 3 or r.get(\'chan\') != 1 or r.get(\'dtype\') != 1:\n                continue\n            body = bytes.fromhex(r[\'payload\'])[2:]\n            try:\n                d = {fn: v for fn, wt, v in pb_decode(body)}\n            except Exception:\n                continue\n            if d.get(2) != 26 or not isinstance(d.get(3), bytes):\n                continue\n            try:\n                af = {fn: v for fn, wt, v in pb_decode(d[3])}\n            except Exception:\n                continue\n            if 30 in af:\n                pn = {fn: v for fn, wt, v in pb_decode(af[30])}.get(1)\n            elif 31 in af:\n                dv = {fn: v for fn, wt, v in pb_decode(af[31])}\n                wn = dv.get(1); wh = dv.get(2)\n        if not (pn and wn and wh):\n            continue\n        auth = XiaomiAuth(AUTHKEY); auth.derive_keys(pn, wn)\n        if not hmac.compare_digest(hmac.new(auth.decryption_key, wn + pn, hashlib.sha256).digest(), wh):\n            continue\n        # walk, track current prepare md5, collect chan2 framings\n        cur = None; collected = []\n        for r in fr:\n            if r.get(\'type\') != 3:\n                continue\n            p = bytes.fromhex(r[\'payload\']); chan = p[0]; op = p[1]; body = p[2:]\n            if chan == 1 and op == 2 and r[\'dir\'] == 0:\n                from Crypto.Cipher import AES\n                from Crypto.Util import Counter\n                ctr = Counter.new(128, initial_value=int.from_bytes(auth.encryption_key, \'big\'))\n                pt = AES.new(auth.encryption_key, AES.MODE_CTR, counter=ctr).decrypt(body)\n                try:\n                    cmd = {fn: v for fn, wt, v in pb_decode(pt)}\n                except Exception:\n                    continue\n                if cmd.get(1) == 22 and cmd.get(2) == 0 and isinstance(cmd.get(24), bytes):\n                    outer = {fn: v for fn, wt, v in pb_decode(cmd[24])}\n                    if 1 in outer:\n                        inner = {fn: v for fn, wt, v in pb_decode(outer[1])}\n                        m = inner.get(2)\n                        if isinstance(m, bytes):\n                            if cur == md5hex and collected:\n                                return collected\n                            cur = m.hex(); collected = []\n            elif chan == 2 and r.get(\'dtype\') == 1 and r[\'dir\'] == 0 and cur == md5hex:\n                collected.append(body)\n        if cur == md5hex and collected:\n            return collected\n    return None\n\n\ndef framing_from_capture_by_md5(md5hex):\n    bodies = bodies_from_capture_by_md5(md5hex)\n    return [b[:6] for b in bodies] if bodies else None\n\n\nclass EphPusher:\n    def __init__(self, session, lon=DEFAULT_LON, lat=DEFAULT_LAT, verbose=True):\n        self.s = session\n        self.lon = lon; self.lat = lat; self.verbose = verbose\n        self._announces = queue.Queue()  # cached type16 sub1 constellation types\n\n    def log(self, *a):\n        if self.verbose:\n            print(*a, flush=True)\n\n    def send_cmd(self, plaintext):\n        """Encrypt a Command protobuf and send on chan1 op2."""\n        ct = self.s.auth.encrypt_v2(plaintext)\n        return self.s.send_data(1, 2, ct)\n\n    def wait_cmd(self, type_, subtype, timeout=15.0):\n        """Wait for a specific decrypted Command from watch; skip others."""\n        end = time.time() + timeout\n        while time.time() < end:\n            try:\n                item = self.s._inbox.get(timeout=max(0.05, end - time.time()))\n            except queue.Empty:\n                break\n            ch, op, d, seq = item\n            if ch != 1 or op != 2:\n                self.log(f"  (skip ch={ch} op={op} len={len(d)})")\n                continue\n            pt = self.s.auth.decrypt_v2(d)\n            try:\n                cmd = {fn: v for fn, wt, v in pb_decode(pt)}\n            except Exception:\n                self.log(f"  (undecodable cmd {pt[:20].hex()})")\n                continue\n            t, st = cmd.get(1), cmd.get(2)\n            if t == type_ and st == subtype:\n                return cmd, pt\n            self.log(f"  (other cmd type={t} sub={st})")\n        return None, None\n\n    def wait_announce(self, timeout=20.0):\n        """Wait for watch type16 sub1 announcement; return constellation type."""\n        try:\n            ct = self._announces.get_nowait()\n            self.log(f"[GNSS] watch announce (cached): type={ct}")\n            return ct\n        except queue.Empty:\n            pass\n        cmd, pt = self.wait_cmd(16, 1, timeout)\n        if not cmd:\n            return None\n        ctype = self._parse_announce(cmd)\n        self.log(f"[GNSS] watch announce: type={ctype}")\n        return ctype\n\n    def drain_watch_cmds(self, timeout=3.0):\n        """Decrypt + log any pending watch commands (for diagnostics)."""\n        end = time.time() + timeout\n        while time.time() < end:\n            try:\n                item = self.s._inbox.get(timeout=max(0.05, end - time.time()))\n            except queue.Empty:\n                break\n            ch, op, d, seq = item\n            if ch == 1 and op == 2:\n                pt = self.s.auth.decrypt_v2(d)\n                try:\n                    cmd = {fn: v for fn, wt, v in pb_decode(pt)}\n                    self.log(f"  [watch cmd seq={seq}] type={cmd.get(1)} sub={cmd.get(2)} pt={pt.hex()}")\n                    if cmd.get(1) == 16 and cmd.get(2) == 1:\n                        ct = self._parse_announce(cmd)\n                        if ct is not None:\n                            self._announces.put(ct)\n                except Exception:\n                    self.log(f"  [watch seq={seq}] raw={pt[:30].hex()}")\n            else:\n                self.log(f"  [watch ch={ch} op={op} seq={seq}] {d[:30].hex()}")\n\n    def _parse_announce(self, cmd):\n        f18 = cmd.get(18)\n        if isinstance(f18, bytes):\n            outer = {fn: v for fn, wt, v in pb_decode(f18)}\n            if 2 in outer:\n                inner = {fn: v for fn, wt, v in pb_decode(outer[2])}\n                return inner.get(1)\n        return None\n\n    def push_one(self, data_type, replay=False, epo=None, label=None):\n        fname, fsubtype, _ = CONSTELLATIONS[data_type]\n        if epo is None:\n            epo = open(os.path.join(EPO_DIR, fname), \'rb\').read()\n        if label:\n            fname = label\n        md5 = hashlib.md5(epo).digest()\n        size = len(epo)\n        dump = md5 + struct.pack(\'<I\', size) + epo\n        self.log(f"\\n[ PUSH {fname} ] type={data_type} size={size} md5={md5.hex()} dump={len(dump)}B")\n\n        # 1. prepare\n        self.send_cmd(build_prepare(data_type, md5, size))\n        self.log("  -> prepare sent")\n        # 2. ack\n        cmd, pt = self.wait_cmd(22, 0, timeout=20.0)\n        if not cmd:\n            self.log("  [X] no prepare ack"); return False\n        errno, chunk_size, ack_md5 = parse_ack(pt)\n        self.log(f"  <- ack errno={errno} chunkSize={chunk_size} md5={ack_md5.hex() if isinstance(ack_md5,bytes) else ack_md5}")\n        if errno != 0:\n            self.log(f"  [X] prepare rejected errno={errno}"); return False\n        if not chunk_size:\n            chunk_size = 16384\n        # 3. chunks: generate framing from dump (works for ANY EPO), or replay capture\n        bodies = None\n        if replay:\n            bodies = bodies_from_capture_by_md5(md5.hex())\n            if bodies:\n                self.log(f"  replaying {len(bodies)} capture bodies: {[len(b) for b in bodies]}B")\n        if not bodies:\n            bodies = gen_bodies(epo, data_type, chunk_size=chunk_size)\n            self.log(f"  generated {len(bodies)} bodies: {[len(b) for b in bodies]}B")\n        for i, body in enumerate(bodies):\n            self.s.send_data(2, 1, body)\n            self.log(f"  -> chunk {i+1}/{len(bodies)} framing={body[:6].hex()} body={len(body)}B")\n            time.sleep(0.05)\n        # 4. set GNSS time + position\n        self.send_cmd(build_gnss_set(int(time.time()), self.lon, self.lat))\n        self.log("  -> type16 sub2 (time+lon/lat) sent")\n        self.drain_watch_cmds(timeout=4.0)\n        self.log(f"[ OK ] {fname} pushed")\n        return True\n\n\ndef main():\n    ap = argparse.ArgumentParser()\n    ap.add_argument(\'address\')\n    ap.add_argument(\'--authkey\', default=os.environ.get(\'WATCH_AUTHKEY\',\'\'))\n    ap.add_argument(\'--channel\', type=int, default=5)\n    ap.add_argument(\'--only\', choices=[\'gps\', \'bds\', \'gal\'], default=None)\n    ap.add_argument(\'--force-prepare\', action=\'store_true\', help=\'(deprecated, now default)\')\n    ap.add_argument(\'--replay\', action=\'store_true\', help=\'replay capture bodies instead of generating framing\')\n    ap.add_argument(\'--lon\', type=float, default=DEFAULT_LON)\n    ap.add_argument(\'--lat\', type=float, default=DEFAULT_LAT)\n    args = ap.parse_args()\n\n    s = XiaomiSession(args.address, args.authkey, args.channel)\n    pusher = EphPusher(s, args.lon, args.lat)\n    try:\n        if not s.connect():\n            sys.exit(1)\n        if s.session_config() is None:\n            sys.exit(2)\n        if not s.authenticate():\n            sys.exit(3)\n        pusher.log("[AUTH OK] starting ephemeris push")\n\n        if args.only:\n            dt = {\'gps\': 1, \'bds\': 3, \'gal\': 5}[args.only]\n            ok = pusher.push_one(dt, replay=args.replay)\n            sys.exit(0 if ok else 4)\n\n        # Default: push all 3 constellations in fixed order (proven reliable;\n        # watch accepts prepare for each without needing announcements).\n        pushed = []\n        for dt in (1, 3, 5):\n            if pusher.push_one(dt, replay=args.replay):\n                pushed.append(dt)\n            pusher.drain_watch_cmds(timeout=2.0)\n        pusher.log(f"\\n[DONE] pushed constellations data_types={pushed}")\n        sys.exit(0 if len(pushed) == 3 else 4)\n    finally:\n        s.close()\n\n\nif __name__ == \'__main__\':\n    main()'
_SRC['brdc2epo'] = '"""brdc2epo: generate Airoha AG3335 EPO from broadcast RINEX navigation.\n\nFormat cracked (2026-11-29, Gemini XOR-mask insight + empirical verification):\n  72-byte record = 18 LE u32 words W[0..17].\n  W[0] = (SVID<<24) | GPS_Hour  (hours since 1980-01-06 00:00 UTC)\n  W[2..13] ^= 0x070E31C6  (fixed XOR mask)\n  W[17] = W[0]^W[1]^...^W[16]\n  Major elements (unmasked):\n    W[9]=M0 s32*pi*2^-31 ; W[10]=e u32*2^-33 ; W[11]=sqrtA u32*2^-19\n    W[12]=Omega0 s32*pi*2^-31 ; W[13]=i0 s32*pi*2^-31 ; W[14]=omega s32*pi*2^-31 (NO mask)\n    W[2]hi16=toc/16 ; W[5]hi16=toe/16\n  Correction terms (Crs/Crc/Cuc/Cus/Cic/Cis/deltaN/OmegaDot/IDOT/af0/af1/TGD/IODE)\n  live in W[1],W[2]lo,W[3],W[4],W[5]lo,W[6],W[7],W[8] — proprietary packing not fully\n  mapped (predicted values defeat cross-satellite fitting). For a valid, watch-acceptable\n  file we copy these from an official EPO template (by PRN); major elements come fresh\n  from broadcast. GLO slots (XYZ format) are copied from the template.\n\nUsage:\n  python brdc2epo.py --brdc gnss_data/BRDC00IGS_R_2026306.rnx --template <official EPO_GR_3_1.DAT> \\\n      --start 2026-11-02T00:00 --out epo_gr_new.dat\n"""\nimport struct, math, datetime, argparse\nimport rinex_nav\n\nMASK = 0x070E31C6\nPI = math.pi\nGPS_EPOCH = datetime.datetime(1980, 1, 6)\nMU = 3.986005e14\nSLOTS = 56          # GPS 1-32 (slots 0-31) + GLO 65-88 (slots 32-55)\nEPOCHS = 12\nSTEP_H = 6\n\ndef gps_hour(dt): return int((dt - GPS_EPOCH).total_seconds() // 3600)\ndef u32(v): return int(round(v)) & 0xffffffff\ndef enc_ang(x): return u32(x * (2**31) / PI)\ndef enc_sqrtA(x): return u32(x * (2**19))\ndef enc_e(x): return u32(x * (2**33))\n\ndef decode_words(rec):\n    w = list(struct.unpack(\'<18I\', rec))\n    return [w[k] ^ MASK if 2 <= k <= 13 else w[k] for k in range(18)]\n\ndef encode_words(w):\n    w = list(w)\n    for k in range(2, 14): w[k] ^= MASK\n    x = 0\n    for v in w[:17]: x ^= v\n    w[17] = x\n    return struct.pack(\'<18I\', *w)\n\ndef mean_motion(b):\n    A = b[\'sqrtA\'] ** 2\n    return math.sqrt(MU / A**3) + b[\'deltaN\']\n\ndef w1hi_counter(gh0):\n    """W1hi = per-FILE epoch counter (constant across all records).\n    Verified vs official: Nov2 gh410448->44, Nov3 gh410472->48, Nov29 gh411096->172.\n    Formula = (gh//6 + 5*GPS_week + 50493) & 0xffff  (week=gh//168)."""\n    return (gh0 // 6 + 5 * (gh0 // 168) + 50493) & 0xffff\n\ndef set_time_fields(w, week_sec, w1hi):\n    """W2hi=W5hi = epoch week-seconds/16 (per-epoch, varies).\n    W1hi = per-file 6h-epoch counter (CONSTANT, +4/day) — NOT week-seconds!\n    All must agree with W0 GPS_Hour else chip silently rejects (is_expired)."""\n    t16 = (int(week_sec) // 16) & 0xffff\n    w[1] = (w[1] & 0xffff) | ((w1hi & 0xffff) << 16)\n    w[2] = (w[2] & 0xffff) | (t16 << 16)\n    w[5] = (w[5] & 0xffff) | (t16 << 16)\n\ndef build_gps_record(prn, gh, b, M0, template_words, week_sec, w1hi):\n    """Fresh major elements from broadcast b; corrections copied from template_words (unmasked)."""\n    w = list(template_words) if template_words else [0]*18\n    w[0] = u32((prn << 24) | (gh & 0xffffff))\n    w[9] = enc_ang(M0)\n    w[10] = enc_e(b[\'e\'])\n    w[11] = enc_sqrtA(b[\'sqrtA\'])\n    w[12] = enc_ang(b[\'Omega0\'])\n    w[13] = enc_ang(b[\'i0\'])\n    w[14] = enc_ang(b[\'omega\'])\n    # time fields: W1hi=per-file epoch counter, W2hi/W5hi=week-seconds (consistent with W0)\n    set_time_fields(w, week_sec, w1hi)\n    # fresh clock drift af1 = W2 low12 (s12 * 2^-43), exact broadcast match verified\n    af1 = int(round(b[\'af1\'] * (2**43))) & 0xfff\n    w[2] = (w[2] & ~0xfff) | af1\n    # fresh OmegaDot = W8 low24 (s24 * pi * 2^-43)\n    od = int(round(b[\'OmegaDot\'] / (PI * 2**-43))) & 0xffffff\n    w[8] = (w[8] & ~0xffffff) | od\n    w[15] = 0x2000001c\n    w[16] = 0x00040015\n    return w\n\ndef generate(brdc_path, template_path, start_dt, out_path):\n    bcast = rinex_nav.parse_rinex_nav(brdc_path)\n    tmpl = open(template_path, \'rb\').read()\n    # template epoch0 words per slot\n    tmpl_words = [decode_words(tmpl[s*72:(s+1)*72]) for s in range(SLOTS)]\n    gh0 = gps_hour(start_dt)\n    w1hi = w1hi_counter(gh0)\n    out = bytearray()\n    used = 0\n    for ep in range(EPOCHS):\n        gh = gh0 + ep * STEP_H\n        dt = start_dt + datetime.timedelta(hours=ep*STEP_H)\n        week_sec = int((dt - GPS_EPOCH).total_seconds()) % 604800\n        for slot in range(SLOTS):\n            if slot < 32:\n                prn = slot + 1\n                g = bcast.get(f\'G{prn:02d}\')\n                tw = tmpl_words[slot]\n                # active in template? sqrtA reasonable\n                active = 5000 < (tw[11] * 2**-19) < 5300\n                if g and active:\n                    # pick broadcast record whose toe is nearest this epoch (minimize propagation)\n                    gps_sec = (dt - GPS_EPOCH).total_seconds()\n                    tow = gps_sec % 604800\n                    def tk_of(rec):\n                        tk = tow - rec[\'toe\']\n                        if tk > 302400: tk -= 604800\n                        elif tk < -302400: tk += 604800\n                        return tk\n                    b = min(g, key=lambda r: abs(tk_of(r)))\n                    tk = tk_of(b)\n                    M0 = b[\'M0\'] + mean_motion(b) * tk\n                    w = build_gps_record(prn, gh, b, M0, tw, week_sec, w1hi)\n                    used += 1\n                else:\n                    w = list(tw)\n                    w[0] = u32((prn << 24) | (gh & 0xffffff))\n                    set_time_fields(w, week_sec, w1hi)\n            else:\n                # GLO slot: copy template, update time word\n                prn = slot + 33   # 65..88\n                w = list(tmpl_words[slot])\n                w[0] = u32((prn << 24) | (gh & 0xffffff))\n                set_time_fields(w, week_sec, w1hi)\n            out += encode_words(w)\n    open(out_path, \'wb\').write(out)\n    print(f\'wrote {out_path}: {len(out)} bytes, {EPOCHS} epochs x {SLOTS} slots, GPS records refreshed={used}\')\n    # self-check XOR\n    ok = 0\n    for i in range(len(out)//72):\n        w = list(struct.unpack_from(\'<18I\', out, i*72))\n        x = 0\n        for v in w[:17]: x ^= v\n        if x == w[17]: ok += 1\n    print(f\'XOR self-check: {ok}/{len(out)//72}\')\n\nif __name__ == \'__main__\':\n    ap = argparse.ArgumentParser()\n    ap.add_argument(\'--brdc\', default=r\'gnss_data\\BRDC00IGS_R_2026306.rnx\')\n    ap.add_argument(\'--template\', default=os.environ.get(\'EPO_TEMPLATE\',\'\'))\n    ap.add_argument(\'--start\', default=\'2026-11-02T00:00\')\n    ap.add_argument(\'--out\', default=\'epo_gr_new.dat\')\n    a = ap.parse_args()\n    start = datetime.datetime.fromisoformat(a.start)\n    generate(a.brdc, a.template, start, a.out)'
_SRC['generate_multi'] = '"""Generate fresh GAL/BDS EPO (same 72-byte format + XOR mask as GPS) and push all 3.\nGAL EPO SVID 102-136 <-> broadcast E{SVID-100}; BDS SVID 207-242 <-> C{SVID-200}.\nTime fields (verified vs official):\n  GR : W1hi = per-file 6h-epoch counter (gh0//6-2828)&0xffff (+4/day); W2hi=W5hi=week_sec//16.\n  GAL: W1hi = SAME counter as GR; W2hi=W5hi=(week_sec+96)//16 (GST +96s offset).\n  BDS: W1hi = day_counter<<8 (high byte +1/day); W2hi/W5hi = BDT week-seconds (template-shifted).\n"""\nimport struct, math, datetime, sys, os\nimport rinex_nav\nfrom brdc2epo import (MASK, PI, GPS_EPOCH, MU, gps_hour, u32, enc_ang, enc_sqrtA,\n                      enc_e, decode_words, encode_words, mean_motion, build_gps_record,\n                      set_time_fields, w1hi_counter)\n\nEPOT = os.environ.get(\'EPO_DIR\',\'\')\nSTEP_H = 6; EPOCHS = 12\n\ndef tk_of(rec, tow):\n    tk = tow - rec[\'toe\']\n    if tk > 302400: tk -= 604800\n    elif tk < -302400: tk += 604800\n    return tk\n\ndef gen_constellation(brdc_path, template_path, out_path, start_dt, prefix, svid_off, mode):\n    bcast = rinex_nav.parse_rinex_nav(brdc_path)\n    tmpl = open(template_path, \'rb\').read()\n    nrec = len(tmpl)//72\n    nslot = (nrec - 1)//EPOCHS\n    svids = [struct.unpack_from(\'<I\', tmpl, (1+s)*72)[0] >> 24 for s in range(nslot)]\n    tmpl_words = [decode_words(tmpl[(1+s)*72:(2+s)*72]) for s in range(nslot)]\n    header = tmpl[0:72]\n    gh0 = gps_hour(start_dt)\n    tmpl_gh0 = decode_words(tmpl[72:144])[0] & 0xffffff\n    day_delta = (gh0 - tmpl_gh0)//24\n    w1hi_gr = w1hi_counter(gh0)\n    # BDS W1hi = day counter << 8 ; shift template high byte by day_delta\n    bds_w1hi = ((tmpl_words[0][1] >> 16) + day_delta*256) & 0xffff\n    out = bytearray(header)\n    used = 0\n    for ep in range(EPOCHS):\n        gh = gh0 + ep*STEP_H\n        dt = start_dt + datetime.timedelta(hours=ep*STEP_H)\n        gps_sec = (dt - GPS_EPOCH).total_seconds()\n        tow = gps_sec % 604800\n        week_sec = int(gps_sec) % 604800\n        for s in range(nslot):\n            svid = svids[s]; tw = tmpl_words[s]\n            prn_b = svid - svid_off\n            g = bcast.get(f\'{prefix}{prn_b:02d}\')\n            active = (tw[11]*2**-19) > 1000\n            if mode == \'gal\':\n                ws = week_sec + 96; w1hi = w1hi_gr\n            elif mode == \'bds\':\n                ws = week_sec; w1hi = bds_w1hi\n            else:\n                ws = week_sec; w1hi = w1hi_gr\n            if g and active:\n                b = min(g, key=lambda r: abs(tk_of(r, tow)))\n                tk = tk_of(b, tow)\n                M0 = b[\'M0\'] + mean_motion(b)*tk\n                w = build_gps_record(svid, gh, b, M0, tw, ws, w1hi)\n                used += 1\n            else:\n                w = list(tw); w[0] = u32((svid<<24)|(gh&0xffffff))\n                set_time_fields(w, ws, w1hi)\n            if mode == \'bds\':\n                # BDS W2hi/W5hi use BDT week-seconds: shift template per-epoch value by week delta\n                tw_ep = decode_words(tmpl[(1+ep*nslot+s)*72:(2+ep*nslot+s)*72])\n                w[2] = (w[2] & 0xffff) | (tw_ep[2] & 0xffff0000)\n                w[5] = (w[5] & 0xffff) | (tw_ep[5] & 0xffff0000)\n            out += encode_words(w)\n    open(out_path,\'wb\').write(out)\n    ok = 0\n    for i in range(len(out)//72):\n        w = list(struct.unpack_from(\'<18I\', out, i*72))\n        x = 0\n        for v in w[:17]: x ^= v\n        if x == w[17]: ok += 1\n    print(f\'{out_path}: {len(out)}B {nrec}rec nslot={nslot} refreshed={used} XOR={ok}/{len(out)//72} mode={mode} w1hi={w1hi_gr if mode!="bds" else bds_w1hi}\')\n    return out_path\n\nif __name__ == \'__main__\':\n    brdc = sys.argv[1] if len(sys.argv)>1 else r\'gnss_data\\BRDM00DLR_S_2026331.rnx\'\n    start = datetime.datetime.fromisoformat(sys.argv[2]) if len(sys.argv)>2 else datetime.datetime(2026,11,29,6,0)\n    gen_constellation(brdc, EPOT+r\'\\EPO_GAL_3.DAT\', \'epo_gal_fresh.dat\', start, \'E\', 100, \'gal\')\n    gen_constellation(brdc, EPOT+r\'\\EPO_BDS_3.DAT\', \'epo_bds_fresh.dat\', start, \'C\', 200, \'bds\')\n'
_SRC['astrobox_authkey'] = '#!/usr/bin/env python3\n"""\nastrobox_authkey.py — 从 AstroBox 本地存储提取手表 authkey（明文）。\n\nAstroBox (Tauri/WebView2) 把已绑定设备存在前端 localStorage 的 leveldb 里，\n键名 CONNECTED_DEVICE，值是设备 JSON 数组，含明文 authkey：\n  %LOCALAPPDATA%/moe.astralsight.astrobox/EBWebView/Default/Local Storage/leveldb/*.ldb|*.log\n\n用法:\n  python astrobox_authkey.py                 # 列出所有设备 + authkey\n  python astrobox_authkey.py --mac <MAC>              # 取指定设备 authkey\n  python astrobox_authkey.py --json          # 输出完整设备 JSON\n"""\nimport argparse\nimport glob\nimport json\nimport os\nimport re\nimport sys\n\n\ndef astrobox_leveldb_dirs():\n    local = os.environ.get("LOCALAPPDATA", "")\n    appdata = os.environ.get("APPDATA", "")\n    cands = []\n    for base in (local, appdata):\n        if not base:\n            continue\n        for ident in ("moe.astralsight.astrobox", "AstroBox"):\n            p = os.path.join(base, ident, "EBWebView", "Default", "Local Storage", "leveldb")\n            if os.path.isdir(p):\n                cands.append(p)\n    return cands\n\n\ndef _extract_json_arrays(blob):\n    """从 leveldb 原始字节里找所有 \'[{\' 开头的 JSON 数组，括号配平提取。"""\n    out = []\n    for m in re.finditer(rb\'\\[\\{\', blob):\n        start = m.start()\n        depth = 0\n        in_str = False\n        esc = False\n        for i in range(start, min(len(blob), start + 200000)):\n            c = blob[i]\n            if in_str:\n                if esc:\n                    esc = False\n                elif c == 0x5C:  # backslash\n                    esc = True\n                elif c == 0x22:  # quote\n                    in_str = False\n                continue\n            if c == 0x22:\n                in_str = True\n            elif c == 0x5B:  # [\n                depth += 1\n            elif c == 0x5D:  # ]\n                depth -= 1\n                if depth == 0:\n                    raw = blob[start:i + 1]\n                    try:\n                        out.append(json.loads(raw.decode("utf-8")))\n                    except Exception:\n                        pass\n                    break\n    return out\n\n\n_ADDR = re.compile(rb\'"addr"\\s*:\\s*"([0-9A-Fa-f:]{17})"\')\n_KEY = re.compile(rb\'"authkey"\\s*:\\s*"([0-9a-fA-F]{32})"\')\n_NAME = re.compile(rb\'"name"\\s*:\\s*"([^"]{0,60})"\')\n_MODEL = re.compile(rb\'"model"\\s*:\\s*"([^"]{0,40})"\')\n_CTYPE = re.compile(rb\'"connectType"\\s*:\\s*"([^"]{0,10})"\')\n_SAR = re.compile(rb\'"sarVersion"\\s*:\\s*(\\d+)\')\n\n\ndef read_devices():\n    """leveldb .ldb 含 Snappy/块结构，JSON 可能被二进制截断；\n    用正则按 addr→authkey 顺序配对提取（最稳）。"""\n    devices = {}\n    for d in astrobox_leveldb_dirs():\n        files = sorted(glob.glob(os.path.join(d, "*.ldb")) + glob.glob(os.path.join(d, "*.log")))\n        for f in files:\n            try:\n                blob = open(f, "rb").read()\n            except Exception:\n                continue\n            if b"authkey" not in blob:\n                continue\n            addrs = list(_ADDR.finditer(blob))\n            keys = list(_KEY.finditer(blob))\n            for am in addrs:\n                # 找该 addr 之后最近的 authkey\n                nxt = [k for k in keys if k.start() > am.start()]\n                if not nxt:\n                    continue\n                km = nxt[0]\n                addr = am.group(1).decode().upper()\n                authkey = km.group(1).decode().lower()\n                win = blob[am.start():km.end() + 200]\n                def grab(rx):\n                    m = rx.search(win)\n                    return m.group(1).decode("utf-8", "replace").strip() if m else None\n                dev = {\n                    "addr": addr,\n                    "authkey": authkey,\n                    "name": grab(_NAME),\n                    "model": grab(_MODEL),\n                    "connectType": grab(_CTYPE),\n                }\n                sm = _SAR.search(win)\n                if sm:\n                    dev["sarVersion"] = int(sm.group(1))\n                devices[addr] = dev\n    return list(devices.values())\n\n\ndef get_authkey(mac=None):\n    devs = read_devices()\n    if mac:\n        mac = mac.upper()\n        for d in devs:\n            if d["addr"].upper() == mac:\n                return d.get("authkey")\n        return None\n    return devs\n\n\ndef main():\n    ap = argparse.ArgumentParser()\n    ap.add_argument("--mac", help="取指定 MAC 的 authkey")\n    ap.add_argument("--json", action="store_true", help="输出完整设备 JSON")\n    args = ap.parse_args()\n\n    devs = read_devices()\n    if not devs:\n        print("[!] 未在 AstroBox localStorage 找到设备 authkey。")\n        print("    搜索路径:", astrobox_leveldb_dirs())\n        sys.exit(1)\n\n    if args.mac:\n        key = get_authkey(args.mac)\n        if key:\n            print(key)\n        else:\n            print(f"[!] 未找到 MAC {args.mac}")\n            sys.exit(1)\n        return\n\n    if args.json:\n        print(json.dumps(devs, ensure_ascii=False, indent=2))\n        return\n\n    for d in devs:\n        print(f"addr      : {d.get(\'addr\')}")\n        print(f"name      : {d.get(\'name\', \'\').strip()}")\n        print(f"kind      : {d.get(\'kind\')}")\n        print(f"authkey   : {d.get(\'authkey\')}")\n        print(f"connect   : {d.get(\'connectType\')}  sarVersion={d.get(\'sarVersion\')}")\n        print(f"model     : {d.get(\'model\')}")\n        print(f"connected : {d.get(\'connected\')}")\n        print("-" * 50)\n\n\nif __name__ == "__main__":\n    main()\n'
_SRC['geo_lookup'] = '#!/usr/bin/env python3\n"""\ngeo_lookup.py — IP 自动定位 + 可选手动地区选择\n================================================================\n用于给 type16 sub2 (GnssSetTimeLocation) 提供经纬度。定位不准会导致\n手表首次定位(TTFF)变慢, 所以默认走 IP 自动检测, 同时保留手动覆盖。\n\n优先级:\n  1) 命令行 --lon/--lat 或 --region lon,lat\n  2) --region <预设名>            (见 REGIONS)\n  3) 环境变量 EPO_LON / EPO_LAT\n  4) IP 自动检测 (多源兜底)\n  5) 兜底 DEFAULT_LON/DEFAULT_LAT (0,0) — 会提示用户手动指定\n\nIP 源 (按顺序, 第一个成功的胜出):\n  https://sxsznb.cn/ip        自建, 输出中文字段, 统一格式\n  https://ipinfo.io/json      免 key, IPv4/IPv6 都支持\n  https://ipwho.is/           备选\n\n注意: 调用方 IP 可能是服务器/代理出口, 与手表实际所在地不一定一致,\n      所以提供 --region 手动覆盖。\n"""\nimport os, json, urllib.request, urllib.error\n\nDEFAULT_LON = float(os.environ.get(\'EPO_LON\', \'0\') or 0)\nDEFAULT_LAT = float(os.environ.get(\'EPO_LAT\', \'0\') or 0)\n\n# 常用地区预设: name -> (lon, lat, 中文名)\nREGIONS = {\n    \'chengdu\':    (104.0667, 30.6667, \'四川成都\'),\n    \'sichuan\':    (104.0667, 30.6667, \'四川成都\'),\n    \'beijing\':    (116.4074, 39.9042, \'北京\'),\n    \'shanghai\':   (121.4737, 31.2304, \'上海\'),\n    \'guangzhou\':  (113.2644, 23.1291, \'广东广州\'),\n    \'shenzhen\':   (114.0579, 22.5431, \'广东深圳\'),\n    \'hangzhou\':   (120.1551, 30.2741, \'浙江杭州\'),\n    \'nanjing\':    (118.7969, 32.0603, \'江苏南京\'),\n    \'wuhan\':      (114.3055, 30.5928, \'湖北武汉\'),\n    \'xian\':       (108.9398, 34.3416, \'陕西西安\'),\n    \'chongqing\':  (106.5516, 29.5630, \'重庆\'),\n    \'tianjin\':    (117.1901, 39.1256, \'天津\'),\n    \'qingdao\':    (120.3826, 36.0671, \'山东青岛\'),\n    \'zhengzhou\':  (113.6254, 34.7466, \'河南郑州\'),\n    \'changsha\':   (112.9388, 28.2282, \'湖南长沙\'),\n    \'hefei\':      (117.2272, 31.8206, \'安徽合肥\'),\n    \'jinan\':      (117.1205, 36.6512, \'山东济南\'),\n    \'shenyang\':   (123.4315, 41.8057, \'辽宁沈阳\'),\n    \'harbin\':     (126.5350, 45.8038, \'黑龙江哈尔滨\'),\n    \'kunming\':    (102.8329, 24.8801, \'云南昆明\'),\n    \'guiyang\':    (106.6302, 26.6477, \'贵州贵阳\'),\n    \'lhasa\':      (91.1409, 29.6456, \'西藏拉萨\'),\n    \'urumqi\':     (87.6168, 43.8256, \'新疆乌鲁木齐\'),\n    \'xining\':     (101.7782, 36.6171, \'青海西宁\'),\n    \'yinchuan\':   (106.2309, 38.4872, \'宁夏银川\'),\n    \'hohhot\':     (111.7519, 40.8414, \'内蒙古呼和浩特\'),\n    \'taiyuan\':    (112.5489, 37.8706, \'山西太原\'),\n    \'shijiazhuang\': (114.5149, 38.0428, \'河北石家庄\'),\n    \'fuzhou\':     (119.2965, 26.0745, \'福建福州\'),\n    \'nanchang\':   (115.8581, 28.6820, \'江西南昌\'),\n    \'nanning\':    (108.3665, 22.8170, \'广西南宁\'),\n    \'haikou\':     (110.1999, 20.0442, \'海南海口\'),\n    \'suzhou\':     (120.5853, 31.2989, \'江苏苏州\'),\n    \'ningbo\':     (121.5497, 29.8683, \'浙江宁波\'),\n    \'wenzhou\':    (120.6994, 27.9944, \'浙江温州\'),\n    \'dongguan\':   (113.7518, 23.0207, \'广东东莞\'),\n    \'foshan\':     (113.1220, 23.0288, \'广东佛山\'),\n}\n\n# 自建 API 优先 (统一中文格式), 其次 ipinfo.io / ipwho.is\nIP_SOURCES = [\n    \'https://sxsznb.cn/ip\',\n    \'https://ipinfo.io/json\',\n    \'https://ipwho.is/\',\n]\n\n\ndef _fetch_json(url, timeout=15):\n    req = urllib.request.Request(url, headers={\n        \'User-Agent\': \'Mozilla/5.0 (Windows NT 10.0; Win64; x64)\',\n        \'Accept\': \'application/json\',\n    })\n    with urllib.request.urlopen(req, timeout=timeout) as r:\n        return json.loads(r.read().decode(\'utf-8\', \'replace\'))\n\n\ndef _norm_from_self(d):\n    """自建 API 字段: lat/lon 或 loc=\'lat,lon\'"""\n    try:\n        lat = d.get(\'lat\'); lon = d.get(\'lon\')\n        if lat is None or lon is None:\n            loc = d.get(\'loc\') or \'\'\n            if \',\' in loc:\n                a, b = loc.split(\',\', 1)\n                lat, lon = float(a), float(b)\n        if lat is None or lon is None:\n            return None\n        return float(lon), float(lat), (d.get(\'country\') or \'\') + \' \' + (d.get(\'region\') or \'\') + \' \' + (d.get(\'city\') or \'\')\n    except Exception:\n        return None\n\n\ndef _norm_from_ipinfo(d):\n    try:\n        loc = (d.get(\'loc\') or \'\').split(\',\')\n        if len(loc) != 2:\n            return None\n        city = d.get(\'city\') or \'\'\n        reg = d.get(\'region\') or \'\'\n        return float(loc[1]), float(loc[0]), (d.get(\'country\') or \'\') + \' \' + reg + \' \' + city\n    except Exception:\n        return None\n\n\ndef _norm_from_ipwho(d):\n    try:\n        lat = d.get(\'latitude\'); lon = d.get(\'longitude\')\n        if lat is None or lon is None:\n            return None\n        return float(lon), float(lat), (d.get(\'country\') or \'\') + \' \' + (d.get(\'region\') or \'\') + \' \' + (d.get(\'city\') or \'\')\n    except Exception:\n        return None\n\n\ndef detect_by_ip(verbose=False):\n    """返回 (lon, lat, label) 或 None。逐个源尝试。"""\n    for url in IP_SOURCES:\n        try:\n            d = _fetch_json(url)\n            norm = None\n            if url.endswith(\'sxsznb.cn/ip\'):\n                norm = _norm_from_self(d)\n            elif \'ipinfo\' in url:\n                norm = _norm_from_ipinfo(d)\n            else:\n                norm = _norm_from_ipwho(d)\n            if norm:\n                lon, lat, label = norm\n                if verbose:\n                    print(\'  [geo] %s -> %.4f, %.4f (%s)\' % (url, lon, lat, label.strip()))\n                return lon, lat, label.strip()\n        except Exception as e:\n            if verbose:\n                print(\'  [geo] %s failed: %s\' % (url, str(e)[:60]))\n    return None\n\n\ndef parse_region(text):\n    """\'chengdu\' -> 预设; \'104.06,30.66\' -> 坐标; None -> None"""\n    if not text:\n        return None\n    t = str(text).strip()\n    if \',\' in t:\n        parts = t.split(\',\')\n        try:\n            lon = float(parts[0]); lat = float(parts[1])\n            return lon, lat, \'手动坐标 %.4f,%.4f\' % (lon, lat)\n        except Exception:\n            return None\n    key = t.lower().replace(\' \', \'\').replace(\'_\', \'\').replace(\'-\', \'\')\n    if key in REGIONS:\n        lon, lat, name = REGIONS[key]\n        return lon, lat, name\n    for k, v in REGIONS.items():\n        if key == k.replace(\'-\', \'\'):\n            return v[0], v[1], v[2]\n    return None\n\n\ndef resolve(lon=None, lat=None, region=None, verbose=False):\n    """\n    返回 (lon, lat, label)。\n    lon/lat 显式给就用; region 给预设或 \'lon,lat\'; 都没有则 IP 自动检测。\n    """\n    if lon is not None and lat is not None and (lon != 0 or lat != 0):\n        return float(lon), float(lat), \'手动指定\'\n    r = parse_region(region)\n    if r:\n        return r\n    env_lon = os.environ.get(\'EPO_LON\'); env_lat = os.environ.get(\'EPO_LAT\')\n    if env_lon and env_lat:\n        try:\n            return float(env_lon), float(env_lat), \'环境变量\'\n        except Exception:\n            pass\n    auto = detect_by_ip(verbose=verbose)\n    if auto:\n        return auto\n    if DEFAULT_LON or DEFAULT_LAT:\n        return DEFAULT_LON, DEFAULT_LAT, \'默认兜底\'\n    return 0.0, 0.0, \'未知(请用 --region 指定)\'\n\n\ndef list_regions():\n    lines = [\'可用地区预设 (--region <名字> 或 --region <lon,lat>):\']\n    for k in sorted(REGIONS):\n        lon, lat, name = REGIONS[k]\n        lines.append(\'  %-14s %8.4f,%8.4f  %s\' % (k, lon, lat, name))\n    return \'\\n\'.join(lines)\n'


def _load(_n):
    _m = _types.ModuleType(_n)
    _m.__file__ = _n + '.py'
    _sys.modules[_n] = _m
    exec(compile(_SRC[_n], _n + '.py', 'exec'), _m.__dict__)


for _n in ['xiaomi_auth', 'xiaomi_spp', 'rfcomm_client', 'rinex_nav', 'framing_gen', 'analyze_capture', 'xiaomi_session', 'push_eph', 'brdc2epo', 'generate_multi', 'astrobox_authkey', 'geo_lookup']:
    _load(_n)

# ====================== 主程序 (brdc2epo_push) ======================
"""brdc2epo_push: 一键从公开广播星历生成 Airoha EPO 并推送到 REDMI Watch 5 eSIM。
完全甩开小米 Mi Fitness。真表已验证 100% 有效 (2026-11-29)。

流程:
  公开 RINEX 广播星历 (IGS BRDC) -> brdc2epo 生成 GPS+GLO / GAL / BDS 三份 EPO
  -> 认证连接 -> 等手表「星历同步」公告 (type16 sub1) -> 按公告逐星座推送 (CRC32 分块)。
  三星座全 commit 手表才显示有效。

用法:
  python brdc2epo_push.py                          # 自动选最新广播 + 自动从 AstroBox 取 authkey + 推送
  python brdc2epo_push.py --brdc <file.rnx>        # 指定广播文件
  python brdc2epo_push.py --start 2026-11-29T06:00 # 指定 EPO 起始时刻
  python brdc2epo_push.py --gen-only               # 只生成不推送
  python brdc2epo_push.py --use-files              # 跳过生成, 推现有 epo_*_fresh.dat
  python brdc2epo_push.py --daemon                 # 常驻: 自动重连 + 抓手表自动同步公告, 免点击
  python brdc2epo_push.py --address MAC1,MAC2      # 多表批量

大规模要点:
  - authkey 自动从 AstroBox localStorage 提取 (astrobox_authkey.py), 免手填。
  - 广播文件自动选 gnss_data/ 里 DOY 最新的 .rnx。
  - --daemon 常驻监听: 手表 resume/周期自动同步时自动推, 断线自动重连 (AstroBox 占用时退避重试)。

关键修复 (根因): chan2 流末尾必须带 zlib.crc32(payload) 的 4 字节 LE 校验,
  payload = data_type(BE16)+md5(16)+size(LE32)+epo; 分块头 [total LE16, idx LE16]。
  漏 CRC32 -> 手表静默丢弃 -> 不 commit -> 重复公告 GPS -> "更新失败"。见 framing_gen.py。

广播星历下载 (公开, 无需账号): IGS CDDIS / 武汉大学 MGEX,
  BRDC00IGS_R_YYYYDOY0000_01D_MN.rnx.gz 或 BRDM00DLR_S_YYYYDOY0000_01D_MN.rnx.gz。
  解压注意: 部分服务器在 gzip 尾部追加 HTML, 用 zlib 第一 member。
"""
import sys, os, re, glob, datetime, argparse, time
# 控制台可能是 GBK / OEM 代码页: 强制 stdout 用 utf-8 且不把不可编码字符抛异常。
# 否则第一条含中文日志就会 UnicodeEncodeError 让整个进程当场退出
# (表现: 窗口一闪就没了, 没有任何报错)。日志文件始终用 utf-8。
try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass
import geo_lookup
import brdc2epo
import generate_multi
from push_eph import XiaomiSession, EphPusher, ANNOUNCE_TO_DATA
from xiaomi_session import pb_varint, pb_bytes

WATCH = os.environ.get('WATCH_MAC', '') or ''
AUTHKEY = os.environ.get('WATCH_AUTHKEY', '') or ''
EPOT = os.environ.get('EPO_DIR', '')
TEMPLATE = EPOT + r'\EPO_GR_3_1.DAT'
GNSS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'gnss_data')
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BRDC_URL = 'https://sxsznb.github.io/gnss/brdc/latest.rnx'   # 用户托管最新广播 (本地生成兜底)
CLOUD_URL = 'https://download.sxsznb.cn/api/Ephemeris'        # 云端预生成 EPO (默认优先, 直接拉成品)
# 协议 URL 里 cloud= 只允许这些域名 (防投毒: 别人构造 astrobox-eph:// 链接换下载源)
ALLOWED_CLOUD_HOSTS = {'download.sxsznb.cn', 'sxsznb.cn'}
LABEL = {1: 'GPS_GLO', 3: 'BDS', 5: 'GAL'}
CLOUD_FILES = {1: 'epo_gr_fresh.dat', 3: 'epo_bds_fresh.dat', 5: 'epo_gal_fresh.dat'}
# AstroBox 薄启动器经自定义协议 astrobox-eph:// 唤起本工具; stop 经此旗标通知守护退出。
STOP_FLAG = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'eph_daemon.stop')
LOG_FILE = os.path.join(SCRIPT_DIR, 'eph_push.log')


def log(msg):
    line = time.strftime('[%H:%M:%S] ') + str(msg)
    print(line, flush=True)
    try:
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(time.strftime('%Y-%m-%d ') + line + '\n')
    except OSError:
        pass


def check_cloud_url(url):
    """校验云端 EPO 基址: 必须 https + 域名在白名单。返回合法 URL 或 None。

    安全: astrobox-eph:// 协议可被恶意网页构造, 若不限制 cloud, 攻击者可让脚本
    从任意服务器拉 EPO 再推进手表。拒绝 http(明文可劫持)、file://、以及
    userinfo 混淆 (https://good.cn@evil.com) 与后缀伪装 (good.cn.evil.com)。
    """
    from urllib.parse import urlparse
    try:
        u = urlparse(url)
        host = (u.hostname or '').lower()
        scheme = (u.scheme or '').lower()
    except Exception:
        return None
    if scheme != 'https':
        log('cloud 必须是 https, 已忽略: %r' % scheme)
        return None
    if not host or host not in ALLOWED_CLOUD_HOSTS:
        log('cloud 域名不在白名单, 已忽略: %r' % host)
        return None
    if u.username or u.password:
        log('cloud URL 含 userinfo, 已忽略')
        return None
    return url


def parse_eph_url(url):
    """astrobox-eph://<mode>?addr=<MAC>&cloud=<URL>  ->  (mode, addr, cloud)。
    mode: daemon(常驻守护) / push(单次) / stop(停守护)。cloud 可选(云端 EPO 基址)。

    安全: 协议 URL 可能被网页/恶意链接构造, 因此:
      - cloud 只接受白名单域名 (自己的域名), 否则忽略并用默认;
      - addr 必须是合法蓝牙 MAC, 否则忽略用默认。"""
    from urllib.parse import urlparse, parse_qs, unquote
    m = re.match(r'astrobox-eph://([a-zA-Z]+)', url or '')
    mode = m.group(1).lower() if m else 'push'
    if mode not in ('daemon', 'push', 'stop'):
        mode = 'push'
    q = parse_qs(urlparse(url or '').query)

    addr = (q.get('addr', [''])[0]).strip().upper()
    if not re.fullmatch(r'[0-9A-F]{2}(:[0-9A-F]{2}){5}', addr):
        addr = WATCH

    cloud = unquote(q.get('cloud', [''])[0]).strip()
    if not cloud:
        cloud = None
    else:
        cloud = check_cloud_url(cloud)
    return mode, addr, cloud


def brdc_date(path):
    m = re.search(r'_(\d{4})(\d{3})', os.path.basename(path))
    if m:
        year, doy = int(m.group(1)), int(m.group(2))
        return datetime.datetime(year, 1, 1) + datetime.timedelta(days=doy - 1)
    return None


def find_latest_brdc(directory=GNSS_DIR):
    """选 DOY 最新的 .rnx / .rnx.gz (优先 DLR/IGS 混合 MGEX)。"""
    cands = []
    for pat in ('*.rnx', '*.rnx.gz'):
        for f in glob.glob(os.path.join(directory, pat)):
            d = brdc_date(f)
            if d:
                cands.append((d, f))
    if not cands:
        return None
    cands.sort(key=lambda x: x[0], reverse=True)
    return cands[0][1]


def resolve_brdc(explicit=None):
    """显式文件 > 本地最新 .rnx/.gz > 下载用户托管 latest.rnx 兜底。"""
    b = explicit or find_latest_brdc()
    if b:
        return b
    try:
        os.makedirs(GNSS_DIR, exist_ok=True)
        dst = os.path.join(GNSS_DIR, 'latest.rnx')
        log(f'本地无广播, 下载托管最新: {BRDC_URL}')
        blob = _http_get(BRDC_URL, retries=3)
        with open(dst, 'wb') as f:
            f.write(blob)
        log(f'  latest.rnx {len(blob)}B')
        return dst
    except Exception as e:
        log(f'下载广播失败: {e}')
        return None


def resolve_address(explicit=None):
    """Return watch MAC: explicit arg > WATCH_MAC env > AstroBox 已连接设备."""
    if explicit:
        return explicit
    e = os.environ.get('WATCH_MAC', '').strip().upper()
    if e:
        return e
    try:
        import astrobox_authkey
        devs = astrobox_authkey.read_devices()
        for d in devs:
            if d.get('connected') or True:
                a = (d.get('addr') or '').upper()
                if a:
                    return a
    except Exception:
        pass
    return ''


def resolve_authkey(address, explicit=None):
    if explicit:
        return explicit
    try:
        import astrobox_authkey
        k = astrobox_authkey.get_authkey(address)
        if k:
            log(f'authkey 从 AstroBox 自动提取 {address} -> {k[:8]}...')
            return k
    except Exception as e:
        log(f'authkey AstroBox 提取失败: {e}')
    log('authkey 用内置默认 key')
    return AUTHKEY


def generate_all(brdc, start, outdir=SCRIPT_DIR):
    gr = os.path.join(outdir, 'epo_gr_fresh.dat')
    gal = os.path.join(outdir, 'epo_gal_fresh.dat')
    bds = os.path.join(outdir, 'epo_bds_fresh.dat')
    log(f'[1/2] 生成 EPO (start={start}):')
    brdc2epo.generate(brdc, TEMPLATE, start, gr)
    generate_multi.gen_constellation(brdc, EPOT + r'\EPO_GAL_3.DAT', gal, start, 'E', 100, 'gal')
    generate_multi.gen_constellation(brdc, EPOT + r'\EPO_BDS_3.DAT', bds, start, 'C', 200, 'bds')
    return {1: gr, 3: bds, 5: gal}


CLOUD_API_NAMES = {1: 'gps', 3: 'bds', 5: 'gal'}   # sxsznb /api/Ephemeris/{gps,bds,gal}


def _http_get(url, retries=5, timeout=60):
    """GET 带 429/5xx 退避重试 (尊重 Retry-After)。云端 API 有限流。"""
    import urllib.request, urllib.error
    delay = 2.0
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'brdc2epo-push/1.0'})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and i < retries - 1:
                ra = e.headers.get('Retry-After')
                wait = float(ra) if (ra and ra.isdigit()) else delay
                log(f'  HTTP {e.code} 限流, {wait:.0f}s 后重试 ({i + 1}/{retries})')
                time.sleep(wait); delay = min(delay * 2, 30)
                continue
            raise
        except Exception as e:
            if i < retries - 1:
                log(f'  下载异常 {e}, {delay:.0f}s 后重试'); time.sleep(delay); delay = min(delay * 2, 30)
                continue
            raise
    raise RuntimeError(f'下载失败 (重试耗尽): {url}')


def fetch_cloud(base, outdir=SCRIPT_DIR):
    """从云端下载最新 EPO。支持两种 base:
      ① API 风格 (含 'Ephemeris'): {base}/gps {base}/bds {base}/gal 各返回原始 EPO 字节。
         例 https://download.sxsznb.cn/api/Ephemeris
      ② 文件风格: {base}/epo_gr_fresh.dat 等 (+可选 manifest.json 校验 md5)。
    下载后统一存为 SCRIPT_DIR/epo_*_fresh.dat, 做 XOR 自检, 返回 {1:gr,3:bds,5:gal}。"""
    import urllib.request, hashlib, struct
    api_style = 'ephemeris' in base.lower()
    base = base.rstrip('/')
    log(f'[1/2] 云端下载 EPO: {base} ({"API" if api_style else "文件"}风格)')
    manifest = None
    if not api_style:
        try:
            import json
            with urllib.request.urlopen(base + '/manifest.json', timeout=30) as r:
                manifest = json.loads(r.read().decode('utf-8'))
        except Exception as e:
            log(f'  无 manifest.json ({e})')
    files = {}
    for dt, fname in CLOUD_FILES.items():
        url = base + '/' + (CLOUD_API_NAMES[dt] if api_style else fname)
        dst = os.path.join(outdir, fname)
        blob = _http_get(url, retries=5)
        got = hashlib.md5(blob).hexdigest()
        if manifest and fname in manifest:
            want = manifest[fname].get('md5') if isinstance(manifest[fname], dict) else manifest[fname]
            if want and want.lower() != got.lower():
                raise RuntimeError(f'{fname} md5 不符: 期望 {want} 实得 {got}')
        # XOR 自检 (18×u32, W17=W0^..^W16)
        n = len(blob) // 72
        ok = 0
        for k in range(n):
            w = struct.unpack('<18I', blob[k * 72:k * 72 + 72])
            x = 0
            for v in w[:17]:
                x ^= v
            if x == w[17]:
                ok += 1
        if n == 0 or ok != n:
            raise RuntimeError(f'{fname} XOR 自检失败 {ok}/{n} (云端文件损坏?)')
        with open(dst, 'wb') as f:
            f.write(blob)
        log(f'  {CLOUD_API_NAMES[dt]}: {len(blob)}B {n}rec XOR={ok}/{n} md5={got[:12]}')
        files[dt] = dst
        time.sleep(1.0)   # 轻微间隔, 避免触发云端限流
    return files


ASTROBOX_EXE = r'C:\Program Files\AstroBox\AstroBox-ng.exe'
ASTROBOX_NAMES = ['AstroBox-ng.exe', 'AstroBox.exe']


def kill_astrobox():
    """kill AstroBox 主进程让出 SPP 通道 (外部 Python 是独立进程, 不受影响)。"""
    import subprocess
    for name in ASTROBOX_NAMES:
        try:
            r = subprocess.run(['taskkill', '/F', '/IM', name],
                               capture_output=True, timeout=15)
            if r.returncode == 0:
                log(f'已 kill {name}')
        except Exception:
            pass
    time.sleep(3.0)   # 等 OS 释放 RFCOMM 端口


def restart_astrobox():
    """推送完重启 AstroBox ( detached, 不随本进程退出)。"""
    import subprocess
    if not os.path.exists(ASTROBOX_EXE):
        log(f'AstroBox exe 不存在, 跳过重启: {ASTROBOX_EXE}')
        return
    try:
        os.startfile(ASTROBOX_EXE)   # GUI 程序用 startfile 可靠拉起 (独立于本进程)
        log('已重启 AstroBox')
    except Exception as e:
        log(f'重启 AstroBox 失败: {e}')


def reset_bt_device(address):
    """复位 Windows 蓝牙设备节点: kill 掉 AstroBox 后手表 SPP 服务常卡死,
    表现为 RFCOMM connect 在所有通道都 10060 超时 (不是通道被占)。
    禁用再启用 PnP 节点可让链路立刻恢复。仅在连不上时尝试一次。"""
    import subprocess
    mac = address.replace(':', '').upper()
    try:
        ps = ("Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | "
              "Where-Object { $_.InstanceId -like '*DEV_%s*' } | "
              "Select-Object -ExpandProperty InstanceId" % mac)
        r = subprocess.run(['powershell', '-NoProfile', '-Command', ps],
                           capture_output=True, text=True, timeout=40)
        iid = (r.stdout or '').strip().splitlines()[0] if r.stdout.strip() else ''
        if not iid:
            log('BT 复位: 未找到设备节点 (跳过)')
            return False
        for act in ('Disable', 'Enable'):
            subprocess.run(['powershell', '-NoProfile', '-Command',
                            "Disable-PnpDevice" if act == 'Disable' else "Enable-PnpDevice",
                            "-InstanceId", iid, "-Confirm:$false"],
                           capture_output=True, text=True, timeout=40)
            time.sleep(4)
        log('BT 复位: 已重启蓝牙设备节点')
        return True
    except Exception as e:
        log('BT 复位失败: %s' % e)
        return False

def _connect_once(address, key, channel, tries, backoff):
    for i in range(tries):
        s = XiaomiSession(address, key, channel)
        try:
            if s.connect() and s.session_config() is not None and s.authenticate():
                return s
            log(f'连接/认证失败 (尝试 {i + 1}/{tries})')
        except Exception as e:
            log(f'连接异常 (尝试 {i + 1}/{tries}): {e}')
        try: s.close()
        except Exception: pass
        if i < tries - 1:
            time.sleep(backoff)
    return None


def connect_with_retry(address, key, channel, tries=6, backoff=5.0):
    s = _connect_once(address, key, channel, tries, backoff)
    if s is not None:
        return s
    # 全失败: 很可能是 kill AstroBox 后手表 SPP 卡死 (所有通道都超时),
    # 复位蓝牙设备节点再试一轮。
    if reset_bt_device(address):
        time.sleep(6)
        return _connect_once(address, key, channel, tries, backoff)
    return None


def push_window(p, data, listen):
    """一个监听窗口: 收公告 -> 推对应星座。返回 pushed 列表。"""
    pushed = []
    t_end = time.time() + listen
    while time.time() < t_end:
        ct = p.wait_announce(timeout=5.0)
        if ct is None:
            continue
        dt = ANNOUNCE_TO_DATA.get(ct)
        if dt is None:
            log(f'  unknown announce {ct}'); continue
        log(f'  announce={ct} -> push {LABEL[dt]}')
        if p.push_one(dt, epo=data[dt], label='brdc_' + LABEL[dt]):
            pushed.append(LABEL[dt])
        time.sleep(0.3)
    return pushed


def run_once(a, data):
    manage = getattr(a, 'manage_astrobox', False)
    if manage:
        kill_astrobox()
    s = connect_with_retry(a.address, a.authkey, a.channel,
                           tries=(20 if manage else 6), backoff=(1.5 if manage else 5.0))
    if not s:
        log('CONNECT FAIL (AstroBox 占用? 关掉 AstroBox 或等它让出通道)')
        if manage:
            restart_astrobox()
        return 1
    try:
        p = EphPusher(s, a.lon, a.lat)
        pushed = []
        if getattr(a, 'force', False):
            log('[2/2] 已连接, 强制推送三星座 (force-prepare + CRC32)')
            for dt in (1, 3, 5):
                if p.push_one(dt, epo=data[dt], label='brdc_' + LABEL[dt]):
                    pushed.append(LABEL[dt])
                time.sleep(0.5)
        else:
            # 混合: 先等手表自动公告 (stale 时会公告, announce 驱动 commit);
            # 短窗口没公告 (星历已新鲜) 则强制推三星座保证送达。
            log(f'[2/2] 已连接 {a.address}，监听手表自动同步公告')
            pushed = push_window(p, data, min(a.listen, 20))
            if not pushed:
                log('  无自动公告 -> 强制推送三星座')
                for dt in (1, 3, 5):
                    if p.push_one(dt, epo=data[dt], label='brdc_' + LABEL[dt]):
                        pushed.append(LABEL[dt])
                    time.sleep(0.5)
        log(f'PUSHED: {pushed}')
        return 0 if len(pushed) >= 3 else (0 if pushed else 4)
    finally:
        try: s.close()
        except Exception: pass
        if manage:
            time.sleep(1.0)
            restart_astrobox()


def daemon(a, brdc):
    """常驻: 断线重连 + 抓手表自动同步公告。每天用最新广播重生成 EPO (start=今天)。"""
    log('=== DAEMON 模式: 常驻监听手表自动同步, 断线自动重连 ===')
    manage = getattr(a, 'manage_astrobox', False)
    if manage:
        kill_astrobox()
    cur_day = None
    data = None
    try: os.remove(STOP_FLAG)
    except OSError: pass
    while True:
        if os.path.exists(STOP_FLAG):
            log('收到 stop 旗标, 守护退出 (归还 AstroBox)')
            if manage:
                restart_astrobox()
            break
        today = datetime.date.today()
        if today != cur_day or data is None:
            try:
                if getattr(a, 'cloud', None):
                    files = fetch_cloud(a.cloud)
                else:
                    b = resolve_brdc(brdc)
                    if not b:
                        log('无广播文件, 60s 后重试'); time.sleep(60); continue
                    start = datetime.datetime.now().replace(hour=6, minute=0, second=0, microsecond=0)
                    files = generate_all(b, start)
                data = {dt: open(f, 'rb').read() for dt, f in files.items()}
                cur_day = today
                log(f'已就绪今日 EPO (cloud={getattr(a, "cloud", None) or "本地生成"})')
            except Exception as e:
                log(f'EPO 就绪失败: {e}, 60s 后重试'); time.sleep(60); continue
        s = connect_with_retry(a.address, a.authkey, a.channel, tries=80, backoff=1.5)
        if not s:
            log('连不上 (AstroBox 占用?), 30s 后重试'); time.sleep(30); continue
        try:
            p = EphPusher(s, a.lon, a.lat)
            log('已连接, 监听手表同步公告 (主动探测 + 手表 resume / 周期自动同步)...')
            # 长监听: 收公告就推; 空闲时主动发 GNSS 请求试触发完整公告 (一键)
            idle = 0
            while True:
                if os.path.exists(STOP_FLAG):
                    log('收到 stop 旗标, 断开归还 AstroBox'); break
                ct = p.wait_announce(timeout=10.0)
                if ct is None:
                    if not s.client.connected:
                        log('连接断开, 重连'); break
                    idle += 1
                    if idle % 3 == 0:   # ~30s 主动探一次, 试触发手表完整公告
                        try:
                            probe = (pb_varint(1, 16) + pb_varint(2, 1)
                                     + pb_bytes(18, pb_bytes(2, pb_varint(1, 1)
                                                + pb_bytes(2, b'airoha_elpo') + pb_varint(3, 3))))
                            p.send_cmd(probe)
                        except Exception:
                            pass
                    continue
                idle = 0
                dt = ANNOUNCE_TO_DATA.get(ct)
                if dt is None:
                    continue
                log(f'  announce={ct} -> push {LABEL[dt]}')
                if p.push_one(dt, epo=data[dt], label='brdc_' + LABEL[dt]):
                    log(f'  {LABEL[dt]} 推送成功')
                time.sleep(0.3)
        except Exception as e:
            log(f'会话异常: {e}, 重连')
        finally:
            try: s.close()
            except Exception: pass
        time.sleep(5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--brdc', help='RINEX 广播星历文件 (.rnx, 已解压)。缺省自动选 gnss_data 最新')
    ap.add_argument('--start', default=None, help='EPO 起始时刻 ISO (默认=今天 06:00)')
    ap.add_argument('--address', default=WATCH, help='手表 MAC, 多表用逗号分隔')
    ap.add_argument('--authkey', default=None, help='手表 authkey (32hex)。缺省自动从 AstroBox 提取')
    ap.add_argument('--channel', type=int, default=5)
    ap.add_argument('--lon', type=float, default=float(os.environ.get('EPO_LON', '0') or 0))
    ap.add_argument('--lat', type=float, default=float(os.environ.get('EPO_LAT', '0') or 0))
    ap.add_argument('--region', default=None,
                    help='地区预设名(如 chengdu) 或 "lon,lat"。缺省用 IP 自动检测')
    ap.add_argument('--list-regions', action='store_true', help='列出所有地区预设后退出')
    ap.add_argument('--gen-only', action='store_true', help='只生成 EPO 不推送')
    ap.add_argument('--use-files', action='store_true', help='跳过生成, 推现有 epo_*_fresh.dat')
    ap.add_argument('--listen', type=int, default=120, help='等待手表点同步的秒数')
    ap.add_argument('--daemon', action='store_true', help='常驻监听模式 (自动重连 + 抓自动同步)')
    ap.add_argument('--cloud', help='云端 EPO 基址 (如 https://host/epo/), 下载预生成 EPO 而非本地生成')
    ap.add_argument('--url', help='AstroBox 协议唤起: astrobox-eph://<daemon|push|stop>?addr=MAC&cloud=URL')
    ap.add_argument('--kill-astrobox', action='store_true',
                    help='推送前 kill AstroBox 让出通道, 推完重启 (插件市场版用, 无需补丁)')
    ap.add_argument('--force', action='store_true', help='强制推三星座 (不等手表公告)')
    a = ap.parse_args()
    a.manage_astrobox = a.kill_astrobox

    if a.list_regions:
        print(geo_lookup.list_regions())
        return

    # 经纬度: 手动 > 地区预设 > 环境变量 > IP 自动检测
    if (a.lon or a.lat) and (a.lon != 0 or a.lat != 0):
        a.lon, a.lat, geo_label = float(a.lon), float(a.lat), '手动指定'
    else:
        a.lon, a.lat, geo_label = geo_lookup.resolve(
            lon=a.lon, lat=a.lat, region=a.region, verbose=True)
    log(f'定位: {geo_label} -> lon={a.lon:.4f} lat={a.lat:.4f}')
    if a.lon == 0 and a.lat == 0:
        log('警告: 未取到经纬度, 手表首次定位会变慢; 可用 --region chengdu 手动指定')

    # 协议唤起的 URL 经环境变量传递 (避免 & 等字符在命令行被截断)
    if not a.url and os.environ.get('EPH_URL'):
        a.url = os.environ['EPH_URL']
    if a.url:
        # 协议唤起时 Python 可能是 AstroBox 的子进程/job, kill AstroBox 会连带杀掉。
        # 先把自己重新拉起为完全独立进程 (breakaway job + 新控制台), 原进程退出。
        if os.environ.get('EPH_DETACHED') != '1':
            import subprocess
            env = dict(os.environ, EPH_DETACHED='1', EPH_URL=a.url,
                       PYTHONIOENCODING='utf-8')
            # 无窗口: CREATE_NO_WINDOW|BREAKAWAY_JOB。GUI 唤起时弹黑框很吓人,
            # 用户看到的应该是 AstroBox 里的进度, 细节进 eph_push.log。
            flags = 0x08000000 | 0x01000000  # CREATE_NO_WINDOW|BREAKAWAY_JOB
            try:
                subprocess.Popen([sys.executable, os.path.abspath(__file__)],
                                 env=env, creationflags=flags, close_fds=True)
            except Exception:
                subprocess.Popen([sys.executable, os.path.abspath(__file__)],
                                 env=env, close_fds=True)
            os._exit(0)
        try: os.system('title 星历推送 Ephemeris Sync')
        except Exception: pass
        mode, addr, cloud = parse_eph_url(a.url)
        log(f'AstroBox 唤起: mode={mode} addr={addr} cloud={cloud}')
        if mode == 'stop':
            open(STOP_FLAG, 'w').write('stop')
            log('已置 stop 旗标, 守护将退出'); os._exit(0)
        a.address = addr
        if cloud:
            a.cloud = cloud
        a.manage_astrobox = True   # 插件唤起: kill AstroBox 抢通道, 推完重启
        if mode == 'daemon':
            a.daemon = True

    a.address = resolve_address(a.address.split(',')[0] if a.address else None)
    if not a.address:
        log('未找到手表 MAC: 请连一次 AstroBox, 或用 --address 指定'); sys.exit(1)
    a.authkey = resolve_authkey(a.address.split(',')[0], a.authkey)

    # 数据源优先级: --brdc/--use-files 显式指定 > 云端预生成 EPO (download.sxsznb.cn) > 本地广播自生成
    # 默认走云端: 直接拉成品 EPO, 不需要广播文件, 也不必本地算。
    brdc = None
    if a.cloud:
        pass
    elif a.use_files:
        pass
    else:
        a.cloud = CLOUD_URL
        log(f'默认数据源: 云端预生成 EPO {a.cloud}')

    if not a.use_files and not a.cloud:
        brdc = resolve_brdc(a.brdc)
        if not brdc:
            log(f'云端不可用且无本地广播, 尝试下载托管广播 {BRDC_URL}'); brdc = resolve_brdc(a.brdc)
        if not brdc:
            log('需要 --brdc <file.rnx> 或 --cloud <EPO基址>'); sys.exit(1)
        log(f'广播文件: {brdc}')

    if a.daemon:
        daemon(a, brdc); return

    if a.cloud:
        ok_cloud = check_cloud_url(a.cloud)
        if not ok_cloud:
            log('--cloud 未通过白名单校验, 改用默认云端地址')
            ok_cloud = CLOUD_URL
        a.cloud = ok_cloud
        files = fetch_cloud(a.cloud)
    elif a.use_files:
        files = {dt: os.path.join(SCRIPT_DIR, n) for dt, n in CLOUD_FILES.items()}
    else:
        start = datetime.datetime.fromisoformat(a.start) if a.start else (
            datetime.datetime.now().replace(hour=6, minute=0, second=0, microsecond=0))
        files = generate_all(brdc, start)
    if a.gen_only:
        log('gen-only 完成。'); return

    data = {dt: open(f, 'rb').read() for dt, f in files.items()}
    addresses = [x.strip() for x in a.address.split(',') if x.strip()]
    rc = 0
    for addr in addresses:
        a.address = addr
        if len(addresses) > 1:
            a.authkey = resolve_authkey(addr, None)
            log(f'=== 多表: {addr} ===')
        rc |= run_once(a, data)
    sys.stdout.flush(); sys.stderr.flush()
    if getattr(a, 'url', None):
        # 插件唤起: 保留控制台窗口让用户看到结果 (否则一闪而过不知道在运行)
        print('\n' + '=' * 46)
        print('  完成。' + ('AstroBox 已重启。' if getattr(a, 'manage_astrobox', False) else ''))
        print('  手表星历页应显示「有效 / 2天23小时」。')
        print('=' * 46)
        try:
            input('按回车关闭此窗口...')
        except EOFError:
            time.sleep(10)
    os._exit(rc)


if __name__ == '__main__':
    main()