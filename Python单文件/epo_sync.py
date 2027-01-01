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
  python epo_sync.py --weather                # 推送实况 + 7日 + 23小时天气
  python epo_sync.py --no-debug               # 不以 DEBUG 模式运行 (关闭详细日志与上传)
  python epo_sync.py --url "astrobox-eph://push?addr=MAC&cloud=URL"   # AstroBox 插件唤起

依赖: Python 3.10+ 标准库 + pycryptodome (Crypto)。Windows 蓝牙 RFCOMM。
由 brdc2epo_push.py 及其依赖模块自动内联打包。
"""
import sys as _sys, types as _types

_SRC = {}
_SRC['xiaomi_auth'] = '"""\nxiaomi_auth.py - Xiaomi Watch Authentication & Encryption\n\nImplements:\n1. SP 800-108 HMAC-SHA256 counter-mode KDF for key derivation\n2. AES-128-CCM (V1) encryption/decryption\n3. AES-128-CTR (V2) encryption/decryption\n4. Auth handshake message construction\n\nReverse-engineered from Gadgetbridge XiaomiAuthService.java.\n"""\n\nimport hmac\nimport hashlib\nimport struct\nimport os\nfrom typing import Tuple, Optional\n\ntry:\n    from Crypto.Cipher import AES\n    from Crypto.Util import Counter as AESCounter\nexcept ImportError:\n    from Cryptodome.Cipher import AES\n    from Cryptodome.Util import Counter as AESCounter\n\n\nclass XiaomiAuth:\n    """\n    Handles key derivation and encryption/decryption for Xiaomi watch protocol.\n    """\n\n    def __init__(self, secret_key_hex: str):\n        """\n        Initialize with the 16-byte secret key (hex string, with or without 0x prefix).\n        """\n        key_hex = secret_key_hex.strip()\n        if key_hex.startswith(\'0x\') or key_hex.startswith(\'0X\'):\n            key_hex = key_hex[2:]\n        self.secret_key = bytes.fromhex(key_hex)\n        if len(self.secret_key) != 16:\n            raise ValueError(f"Secret key must be 16 bytes, got {len(self.secret_key)}")\n\n        # Derived after handshake\n        self.decryption_key: Optional[bytes] = None\n        self.encryption_key: Optional[bytes] = None\n        self.decryption_nonce: Optional[bytes] = None\n        self.encryption_nonce: Optional[bytes] = None\n        self._encryption_counter = 0\n\n    # ============================================================\n    # Key Derivation (SP 800-108 KDF Counter Mode)\n    # ============================================================\n\n    @staticmethod\n    def _hmac_sha256(key: bytes, msg: bytes) -> bytes:\n        return hmac.new(key, msg, hashlib.sha256).digest()\n\n    def derive_keys(self, phone_nonce: bytes, watch_nonce: bytes):\n        """\n        Derive 64 bytes of key material from nonces + secret key.\n        \n        Layout (64 bytes):\n          [0:16]  decryptionKey  (phone decrypts watch messages)\n          [16:32] encryptionKey  (phone encrypts messages to watch)\n          [32:36] decryptionNonce (4 bytes)\n          [36:40] encryptionNonce (4 bytes)\n        """\n        label = b"miwear-auth"\n\n        # Step 1: Derive intermediate KDF key\n        kdf_key = self._hmac_sha256(phone_nonce + watch_nonce, self.secret_key)\n\n        # Step 2: Counter-mode expansion to 64 bytes\n        output = b""\n        tmp = b""\n        counter = 1\n        while len(output) < 64:\n            tmp = self._hmac_sha256(kdf_key, tmp + label + bytes([counter]))\n            output += tmp\n            counter += 1\n\n        key_material = output[:64]\n\n        self.decryption_key = key_material[0:16]\n        self.encryption_key = key_material[16:32]\n        self.decryption_nonce = key_material[32:36]\n        self.encryption_nonce = key_material[36:40]\n        self._encryption_counter = 0\n\n        return key_material\n\n    @property\n    def keys_derived(self) -> bool:\n        return self.encryption_key is not None\n\n    # ============================================================\n    # HMAC Verification\n    # ============================================================\n\n    def verify_watch_hmac(self, watch_nonce: bytes, watch_hmac: bytes) -> bool:\n        """Verify the watch\'s HMAC from its nonce response."""\n        if not self.keys_derived:\n            raise RuntimeError("Keys not derived yet")\n        expected = self._hmac_sha256(self.decryption_key, watch_nonce + self._phone_nonce)\n        return hmac.compare_digest(expected, watch_hmac)\n\n    def compute_app_confirmation(self, phone_nonce: bytes, watch_nonce: bytes) -> bytes:\n        """Compute HMAC for the app confirmation message."""\n        if not self.keys_derived:\n            raise RuntimeError("Keys not derived yet")\n        return self._hmac_sha256(self.encryption_key, phone_nonce + watch_nonce)\n\n    # ============================================================\n    # V1 Encryption: AES-128-CCM\n    # ============================================================\n\n    def encrypt_v1(self, plaintext: bytes, counter: Optional[int] = None) -> bytes:\n        """\n        AES-128-CCM encryption (V1 protocol).\n        \n        Nonce (12B LE): encryptionNonce(4) || 0x00000000(4) || uint32_LE(counter)(4)\n        Returns ciphertext + 4-byte MAC tag.\n        """\n        if not self.keys_derived:\n            raise RuntimeError("Keys not derived yet")\n\n        if counter is None:\n            counter = self._encryption_counter\n            self._encryption_counter += 1\n\n        nonce = self.encryption_nonce + b\'\\x00\\x00\\x00\\x00\' + struct.pack(\'<I\', counter)\n\n        cipher = AES.new(self.encryption_key, AES.MODE_CCM, nonce=nonce, mac_len=4)\n        ciphertext, mac = cipher.encrypt_and_digest(plaintext)\n        return ciphertext + mac\n\n    def decrypt_v1(self, ciphertext_with_mac: bytes, counter: int = 0) -> bytes:\n        """\n        AES-128-CCM decryption (V1 protocol).\n        \n        Gadgetbridge hardcodes counter=0 for decryption nonce.\n        """\n        if not self.keys_derived:\n            raise RuntimeError("Keys not derived yet")\n\n        nonce = self.decryption_nonce + b\'\\x00\\x00\\x00\\x00\' + struct.pack(\'<I\', counter)\n\n        ciphertext = ciphertext_with_mac[:-4]\n        mac = ciphertext_with_mac[-4:]\n\n        cipher = AES.new(self.decryption_key, AES.MODE_CCM, nonce=nonce, mac_len=4)\n        return cipher.decrypt_and_verify(ciphertext, mac)\n\n    # ============================================================\n    # V2 Encryption: AES-128-CTR\n    # ============================================================\n\n    def encrypt_v2(self, plaintext: bytes) -> bytes:\n        """\n        AES-128-CTR encryption (V2 protocol).\n        Key and IV are identical (encryption_key used as both).\n        """\n        if not self.keys_derived:\n            raise RuntimeError("Keys not derived yet")\n\n        # AES-CTR: key = IV = encryption_key\n        ctr = AESCounter.new(128, initial_value=int.from_bytes(self.encryption_key, \'big\'))\n        cipher = AES.new(self.encryption_key, AES.MODE_CTR, counter=ctr)\n        return cipher.encrypt(plaintext)\n\n    def decrypt_v2(self, ciphertext: bytes) -> bytes:\n        """\n        AES-128-CTR decryption (V2 protocol).\n        Key and IV are identical (decryption_key used as both).\n        """\n        if not self.keys_derived:\n            raise RuntimeError("Keys not derived yet")\n\n        ctr = AESCounter.new(128, initial_value=int.from_bytes(self.decryption_key, \'big\'))\n        cipher = AES.new(self.decryption_key, AES.MODE_CTR, counter=ctr)\n        return cipher.decrypt(ciphertext)\n\n    # ============================================================\n    # Auth Handshake Messages (Protobuf-free construction)\n    # ============================================================\n\n    def build_nonce_payload(self) -> Tuple[bytes, bytes]:\n        """\n        Build phone nonce message.\n        Returns (nonce, raw_payload_bytes).\n        \n        Note: In the real protocol, this is wrapped in a protobuf Command.\n        For our direct SPP approach, we send raw bytes on channel 1.\n        """\n        nonce = os.urandom(16)\n        self._phone_nonce = nonce\n        # Simple payload: just the nonce (protobuf wrapping handled by eph_push.py)\n        return nonce, nonce\n\n    # ============================================================\n    # Self-test\n    # ============================================================\n\n    @staticmethod\n    def self_test():\n        """Test encryption/decryption round-trip."""\n        print("[SELF-TEST] Testing key derivation...")\n        auth = XiaomiAuth("0123456789abcdef0123456789abcdef")\n\n        phone_nonce = os.urandom(16)\n        watch_nonce = os.urandom(16)\n        auth.derive_keys(phone_nonce, watch_nonce)\n\n        assert auth.keys_derived, "Key derivation failed"\n        print(f"  enc_key: {auth.encryption_key.hex()}")\n        print(f"  dec_key: {auth.decryption_key.hex()}")\n        print(f"  enc_nonce: {auth.encryption_nonce.hex()}")\n        print(f"  dec_nonce: {auth.decryption_nonce.hex()}")\n\n        # V1 test\n        print("[SELF-TEST] Testing V1 AES-CCM...")\n        plaintext = b"Hello Xiaomi Watch!"\n        encrypted = auth.encrypt_v1(plaintext, counter=0)\n        # For self-test, encrypt and decrypt use same auth object,\n        # so we need to use encryption_key for decryption too\n        # (in real protocol, watch has its own decryption_key = phone\'s encryption_key)\n        \n        # Simulate: decrypt with same key+nonce as encrypt (self-test only)\n        nonce = auth.encryption_nonce + b\'\\x00\\x00\\x00\\x00\' + struct.pack(\'<I\', 0)\n        cipher = AES.new(auth.encryption_key, AES.MODE_CCM, nonce=nonce, mac_len=4)\n        decrypted = cipher.decrypt_and_verify(encrypted[:-4], encrypted[-4:])\n        assert decrypted == plaintext, f"V1 round-trip failed: {decrypted} != {plaintext}"\n        print(f"  V1 OK: {decrypted}")\n\n        # V2 test\n        print("[SELF-TEST] Testing V2 AES-CTR...")\n        # V2 uses same key for key and IV\n        ctr = AESCounter.new(128, initial_value=int.from_bytes(auth.encryption_key, \'big\'))\n        cipher_enc = AES.new(auth.encryption_key, AES.MODE_CTR, counter=ctr)\n        encrypted_v2 = cipher_enc.encrypt(plaintext)\n\n        ctr2 = AESCounter.new(128, initial_value=int.from_bytes(auth.encryption_key, \'big\'))\n        cipher_dec = AES.new(auth.encryption_key, AES.MODE_CTR, counter=ctr2)\n        decrypted_v2 = cipher_dec.decrypt(encrypted_v2)\n        assert decrypted_v2 == plaintext, f"V2 round-trip failed"\n        print(f"  V2 OK: {decrypted_v2}")\n\n        print("[SELF-TEST] All tests passed!")\n\n\nif __name__ == "__main__":\n    XiaomiAuth.self_test()\n'
_SRC['xiaomi_spp'] = '"""\nxiaomi_spp.py - Xiaomi Watch SPP Protocol (V1 + V2)\n\nImplements both V1 (BA DC FE) and V2 (A5 A5) frame formats as reverse-engineered\nfrom Gadgetbridge source and captured Bluetooth HCI logs.\n\nV1: Simple framed protocol with channel multiplexing\nV2: Go-back-N ARQ with session config, sliding window, CRC16/ARC\n"""\n\nimport struct\nfrom dataclasses import dataclass, field\nfrom enum import IntEnum\nfrom typing import Optional, List, Tuple\n\n\n# ============================================================\n# CRC-16/ARC (polynomial 0x8005, init 0, reflect in/out)\n# ============================================================\n\n_CRC16_TABLE: Optional[List[int]] = None\n\ndef _build_crc16_table() -> List[int]:\n    table = []\n    for i in range(256):\n        crc = i\n        for _ in range(8):\n            if crc & 1:\n                crc = (crc >> 1) ^ 0xA001\n            else:\n                crc >>= 1\n        table.append(crc)\n    return table\n\ndef crc16_arc(data: bytes) -> int:\n    """CRC-16/ARC: poly=0x8005, init=0, refin=True, refout=True, xorout=0"""\n    global _CRC16_TABLE\n    if _CRC16_TABLE is None:\n        _CRC16_TABLE = _build_crc16_table()\n    crc = 0\n    for b in data:\n        crc = _CRC16_TABLE[(crc ^ b) & 0xFF] ^ (crc >> 8)\n    return crc & 0xFFFF\n\n\n# ============================================================\n# V1 Frame Format: BA DC FE\n# ============================================================\n\nclass V1Channel(IntEnum):\n    VERSION    = 0\n    PROTO_RX   = 1   # watch -> phone\n    PROTO_TX   = 2   # phone -> watch\n    FITNESS    = 3\n    VOICE      = 4\n    MASS_DATA  = 5\n    OTA        = 7\n\nclass V1OpCode(IntEnum):\n    READ = 0x00\n    SEND = 0x02\n\nclass V1DataType(IntEnum):\n    PLAIN    = 0x00\n    ENCRYPTED = 0x01\n    AUTH     = 0x02\n\n@dataclass\nclass V1Frame:\n    channel: int\n    needs_response: bool = False\n    op_code: int = V1OpCode.SEND\n    frame_serial: int = 0\n    data_type: int = V1DataType.PLAIN\n    payload: bytes = b""\n\n    def encode(self) -> bytes:\n        """Encode V1 frame to wire format."""\n        flags = 0\n        if self.needs_response:\n            flags |= 0x40  # bit6\n\n        inner_payload = bytes([self.op_code, self.frame_serial & 0xFF, self.data_type]) + self.payload\n        payload_len = len(inner_payload)\n\n        frame = bytearray()\n        frame.extend(b\'\\xBA\\xDC\\xFE\')                    # preamble\n        frame.append(self.channel & 0x0F)                # channel (lower nibble)\n        frame.append(flags)                               # flags\n        frame.extend(struct.pack(\'<H\', payload_len))      # payload length\n        frame.extend(inner_payload)                       # payload\n        frame.append(0xEF)                                # epilogue\n        return bytes(frame)\n\n    @classmethod\n    def decode(cls, data: bytes) -> Optional[\'V1Frame\']:\n        """Decode V1 frame from wire format."""\n        if len(data) < 11 or data[:3] != b\'\\xBA\\xDC\\xFE\' or data[-1] != 0xEF:\n            return None\n\n        channel = data[3] & 0x0F\n        flags = data[4]\n        payload_len = struct.unpack(\'<H\', data[5:7])[0]\n        needs_response = bool(flags & 0x40)\n\n        inner = data[7:7 + payload_len]\n        if len(inner) < 3:\n            return None\n\n        op_code = inner[0]\n        frame_serial = inner[1]\n        data_type = inner[2]\n        payload = inner[3:]\n\n        return cls(\n            channel=channel,\n            needs_response=needs_response,\n            op_code=op_code,\n            frame_serial=frame_serial,\n            data_type=data_type,\n            payload=payload,\n        )\n\n\n# ============================================================\n# V2 Frame Format: A5 A5\n# ============================================================\n\nclass V2PacketType(IntEnum):\n    NACK           = 0\n    ACK            = 1\n    SESSION_CONFIG = 2\n    DATA           = 3\n\nclass V2RawChannel(IntEnum):\n    PROTOBUF = 1   # encrypted after auth\n    DATA     = 2   # plaintext\n    ACTIVITY = 5   # encrypted\n\nclass V2OpCode(IntEnum):\n    SEND_PLAINTEXT = 1\n    SEND_ENCRYPTED = 2\n\nclass V2SessionOpCode(IntEnum):\n    START_REQUEST  = 1\n    START_RESPONSE = 2\n    STOP_REQUEST   = 3\n    STOP_RESPONSE  = 4\n\nclass V2SessionTLVKey(IntEnum):\n    VERSION       = 1\n    MAX_PACKET    = 2\n    TX_WINDOW     = 3\n    SEND_TIMEOUT  = 4\n\n@dataclass\nclass V2Frame:\n    packet_type: int\n    seq_num: int = 0\n    payload: bytes = b""\n\n    def encode(self) -> bytes:\n        """Encode V2 frame to wire format."""\n        crc = crc16_arc(self.payload)\n        frame = bytearray()\n        frame.extend(b\'\\xA5\\xA5\')\n        frame.append(self.packet_type & 0x0F)\n        frame.append(self.seq_num & 0xFF)\n        frame.extend(struct.pack(\'<H\', len(self.payload)))\n        frame.extend(struct.pack(\'<H\', crc))\n        frame.extend(self.payload)\n        return bytes(frame)\n\n    @classmethod\n    def decode(cls, data: bytes) -> Optional[\'V2Frame\']:\n        """Decode V2 frame from wire format. Returns (frame, consumed_bytes)."""\n        if len(data) < 8 or data[:2] != b\'\\xA5\\xA5\':\n            return None\n\n        packet_type = data[2] & 0x0F\n        seq_num = data[3]\n        payload_len = struct.unpack(\'<H\', data[4:6])[0]\n        crc = struct.unpack(\'<H\', data[6:8])[0]\n\n        if len(data) < 8 + payload_len:\n            return None\n\n        payload = data[8:8 + payload_len]\n        actual_crc = crc16_arc(payload)\n        if crc != actual_crc:\n            return None  # CRC mismatch\n\n        return cls(packet_type=packet_type, seq_num=seq_num, payload=payload)\n\n    @property\n    def total_len(self) -> int:\n        return 8 + len(self.payload)\n\n\ndef make_v2_ack(seq_num: int) -> V2Frame:\n    """Create ACK frame."""\n    return V2Frame(packet_type=V2PacketType.ACK, seq_num=seq_num)\n\n\ndef make_v2_nack(seq_num: int) -> V2Frame:\n    """Create NACK frame."""\n    return V2Frame(packet_type=V2PacketType.NACK, seq_num=seq_num)\n\n\ndef make_session_config(\n    op_code: int,\n    version: bytes = b\'\\x01\\x00\\x00\',\n    max_packet: int = 0xFC00,\n    tx_window: int = 0x0020,\n    send_timeout: int = 0x2710,\n) -> V2Frame:\n    """Build a SessionConfig frame with TLV pairs."""\n    payload = bytearray([op_code])\n\n    # Version TLV\n    payload.append(V2SessionTLVKey.VERSION)\n    payload.extend(struct.pack(\'<H\', len(version)))\n    payload.extend(version)\n\n    # MaxPacketSize TLV\n    payload.append(V2SessionTLVKey.MAX_PACKET)\n    payload.extend(struct.pack(\'<H\', 2))\n    payload.extend(struct.pack(\'<H\', max_packet))\n\n    # TxWin TLV\n    payload.append(V2SessionTLVKey.TX_WINDOW)\n    payload.extend(struct.pack(\'<H\', 2))\n    payload.extend(struct.pack(\'<H\', tx_window))\n\n    # SendTimeout TLV\n    payload.append(V2SessionTLVKey.SEND_TIMEOUT)\n    payload.extend(struct.pack(\'<H\', 2))\n    payload.extend(struct.pack(\'<H\', send_timeout))\n\n    return V2Frame(packet_type=V2PacketType.SESSION_CONFIG, seq_num=0, payload=bytes(payload))\n\n\ndef make_v2_data_frame(\n    raw_channel: int,\n    op_code: int,\n    data: bytes,\n    seq_num: int = 0,\n) -> V2Frame:\n    """Build a V2 Data frame."""\n    payload = bytes([raw_channel & 0x0F, op_code]) + data\n    return V2Frame(packet_type=V2PacketType.DATA, seq_num=seq_num, payload=payload)\n\n\ndef parse_v2_data_frame(payload: bytes) -> Optional[Tuple[int, int, bytes]]:\n    """Parse V2 Data frame payload. Returns (raw_channel, op_code, data)."""\n    if len(payload) < 2:\n        return None\n    raw_channel = payload[0] & 0x0F\n    op_code = payload[1]\n    data = payload[2:]\n    return (raw_channel, op_code, data)\n\n\ndef parse_session_config(payload: bytes) -> dict:\n    """Parse SessionConfig payload into dict of TLV values."""\n    if len(payload) < 1:\n        return {}\n    result = {\'op_code\': payload[0]}\n    offset = 1\n    while offset + 3 <= len(payload):\n        key = payload[offset]\n        value_size = struct.unpack(\'<H\', payload[offset+1:offset+3])[0]\n        offset += 3\n        if offset + value_size > len(payload):\n            break\n        value = payload[offset:offset + value_size]\n        if key == V2SessionTLVKey.VERSION:\n            result[\'version\'] = value\n        elif key == V2SessionTLVKey.MAX_PACKET:\n            result[\'max_packet\'] = struct.unpack(\'<H\', value)[0] if len(value) >= 2 else None\n        elif key == V2SessionTLVKey.TX_WINDOW:\n            result[\'tx_window\'] = struct.unpack(\'<H\', value)[0] if len(value) >= 2 else None\n        elif key == V2SessionTLVKey.SEND_TIMEOUT:\n            result[\'send_timeout\'] = struct.unpack(\'<H\', value)[0] if len(value) >= 2 else None\n        offset += value_size\n    return result\n\n\n# ============================================================\n# Frame Parser (stream-oriented, handles partial reads)\n# ============================================================\n\nclass FrameParser:\n    """Stream parser that extracts V1/V2 frames from raw byte stream."""\n\n    def __init__(self):\n        self._buf = bytearray()\n        self._protocol_version = None  # None=auto, 1=V1, 2=V2\n\n    def feed(self, data: bytes):\n        """Add bytes to the parse buffer."""\n        self._buf.extend(data)\n\n    def set_version(self, version: int):\n        """Force protocol version (1 or 2)."""\n        self._protocol_version = version\n\n    def try_extract(self) -> List:\n        """Try to extract all complete frames. Returns list of V1Frame or V2Frame."""\n        frames = []\n        while True:\n            frame = self._try_extract_one()\n            if frame is None:\n                break\n            frames.append(frame)\n        return frames\n\n    def _try_extract_one(self):\n        if len(self._buf) < 3:\n            return None\n\n        # Try V2 first (A5 A5)\n        if self._buf[0] == 0xA5 and self._buf[1] == 0xA5:\n            if len(self._buf) < 8:\n                return None\n            payload_len = struct.unpack(\'<H\', self._buf[4:6])[0]\n            total = 8 + payload_len\n            if len(self._buf) < total:\n                return None\n            frame_data = bytes(self._buf[:total])\n            del self._buf[:total]\n            return V2Frame.decode(frame_data)\n\n        # Try V1 (BA DC FE)\n        if self._buf[0] == 0xBA and self._buf[1] == 0xDC and self._buf[2] == 0xFE:\n            if len(self._buf) < 11:\n                return None\n            payload_len = struct.unpack(\'<H\', self._buf[5:7])[0]\n            total = 7 + payload_len + 1  # header + payload + epilogue\n            if len(self._buf) < total:\n                return None\n            if self._buf[total - 1] != 0xEF:\n                # Skip bad byte\n                del self._buf[:1]\n                return None\n            frame_data = bytes(self._buf[:total])\n            del self._buf[:total]\n            return V1Frame.decode(frame_data)\n\n        # Unknown byte, skip\n        del self._buf[:1]\n        return None\n'
_SRC['rfcomm_client'] = '#!/usr/bin/env python3\n"""\nRFCOMM Client for Xiaomi Watch Communication\n\nImplements proper credit-based flow control for Bluetooth RFCOMM:\n  - Per-DLCI credit tracking (tx_credits for sending, rx_credits for receiving)\n  - Credit grant/drain with threading.Event for efficient blocking\n  - Integration with OS-level RFCOMM socket (kernel handles L2CAP credits,\n    we manage application-level flow control on top)\n  - Compatible with V2Protocol (eph_push.py) and xiaomi_spp.py frame layer\n\nCredit model (Bluetooth Core Spec Vol 3, Part A, §5.4 / RFCOMM TS 07.10):\n  - tx_credits: number of UIH frames we may send before peer grants more.\n    Initial value is 0; the peer grants credits via RFCOMM MSC or PN frames.\n    On OS sockets (Linux BlueZ / Windows BT stack) the kernel consumes and\n    refills L2CAP-level credits transparently, so we default to a generous\n    initial window and rely on application-level pacing for large transfers.\n  - rx_credits: number of UIH frames we are willing to receive. We grant\n    these to the peer proactively so it is not starved.\n"""\n\nimport socket\nimport struct\nimport threading\nimport time\nfrom typing import Optional, Callable, List\n\n\nclass RFCOMMClient:\n    """\n    Bluetooth Classic RFCOMM client with credit-based flow control.\n    """\n\n    # --- Protocol constants ---------------------------------------------------\n    # Default initial credit window.  Real RFCOMM negotiates this via PN/DLCI,\n    # but on OS sockets the kernel hides that negotiation.  7 is the RFCOMM\n    # default initial credit count (ETSI TS 101 478 §5.4).\n    INITIAL_CREDITS = 7\n    MAX_FRAME_SIZE = 990          # RFCOMM default MTU (before negotiation)\n    CREDIT_LOW_WATERMARK = 2     # replenish rx credits below this\n    MAX_CREDITS = 64             # upper bound to avoid runaway counters\n    SEND_CREDIT_WAIT_S = 5.0     # max seconds to wait for tx credits\n\n    def __init__(self, address: str, channel: int = 5):\n        self.address = address\n        self.channel = channel\n        self.sock: Optional[socket.socket] = None\n        self.connected = False\n\n        # --- Credit-based flow control ---\n        # tx_credits: how many frames WE may send (granted by peer).\n        # On OS sockets the kernel handles L2CAP credits; we start with\n        # INITIAL_CREDITS and let _recv_loop top them up when data arrives,\n        # which is a reasonable heuristic for stream sockets.\n        self.tx_credits = 0  # starts at 0, granted on connect/peer activity\n        # rx_credits: how many frames the PEER may send to us (we grant).\n        self.rx_credits = 0\n\n        self._credit_lock = threading.Lock()\n        self._tx_credit_event = threading.Event()  # signalled when tx_credits > 0\n\n        # --- Receive plumbing ---\n        self._recv_thread: Optional[threading.Thread] = None\n        self._recv_callback: Optional[Callable[[bytes], None]] = None\n        self._running = False\n        self._recv_buffer = bytearray()\n        self._recv_lock = threading.Lock()\n\n        # --- Diagnostics ---\n        self._tx_frames_sent = 0\n        self._rx_frames_recv = 0\n\n    # --------------------------------------------------------------------- #\n    # Connection lifecycle                                                   #\n    # --------------------------------------------------------------------- #\n\n    def connect(self) -> bool:\n        """Connect to the watch\'s RFCOMM channel and initialise credits."""\n        try:\n            self.sock = socket.socket(\n                socket.AF_BLUETOOTH,\n                socket.SOCK_STREAM,\n                socket.BTPROTO_RFCOMM,\n            )\n            self.sock.settimeout(10.0)\n            self.sock.connect((self.address, self.channel))\n            self.connected = True\n\n            # Grant initial rx credits so the peer (watch) is allowed to send.\n            # This is critical: without an initial credit grant the watch\'s\n            # RFCOMM layer will not transmit anything.\n            self._grant_rx_credits(self.INITIAL_CREDITS)\n\n            # Optimistic tx credit assumption: the OS socket buffers data and\n            # the peer typically grants credits during SABM handshake.  We seed\n            # tx_credits so the first SessionConfig frame is not blocked.\n            with self._credit_lock:\n                self.tx_credits = self.INITIAL_CREDITS\n                self._tx_credit_event.set()\n\n            print(f"[RFCOMM] Connected to {self.address} channel {self.channel}")\n            print(f"[RFCOMM] Initial tx_credits={self.tx_credits}, "\n                  f"rx_credits={self.rx_credits}")\n\n            # Background receive loop handles credit replenishment + callbacks.\n            self.start_recv_loop(self._on_data_received)\n            return True\n        except Exception as e:\n            print(f"[RFCOMM] Connection failed: {e}")\n            self.connected = False\n            return False\n\n    def disconnect(self):\n        """Tear down the connection cleanly."""\n        self._running = False\n        if self._recv_thread and self._recv_thread.is_alive():\n            self._recv_thread.join(timeout=2.0)\n        if self.sock:\n            try:\n                self.sock.shutdown(socket.SHUT_RDWR)\n            except OSError:\n                pass\n            try:\n                self.sock.close()\n            except OSError:\n                pass\n        self.connected = False\n        self._tx_credit_event.set()  # unblock any waiters so they can exit\n        print(f"[RFCOMM] Disconnected "\n              f"(tx={self._tx_frames_sent}, rx={self._rx_frames_recv})")\n\n    # --------------------------------------------------------------------- #\n    # Credit management                                                      #\n    # --------------------------------------------------------------------- #\n\n    def _grant_rx_credits(self, count: int):\n        """\n        Grant `count` receive credits to the peer.\n        On raw RFCOMM (non-OS-socket) this would send an MSC/PN credit-grant\n        frame.  On OS sockets the kernel manages L2CAP credits, so we only\n        track the counter at application level for pacing decisions.\n        """\n        with self._credit_lock:\n            self.rx_credits = min(self.rx_credits + count, self.MAX_CREDITS)\n        print(f"[RFCOMM] Granted {count} rx credits → total rx_credits={self.rx_credits}")\n\n    def _consume_tx_credit(self) -> bool:\n        """Consume one tx credit.  Returns False if none available."""\n        with self._credit_lock:\n            if self.tx_credits <= 0:\n                return False\n            self.tx_credits -= 1\n            if self.tx_credits == 0:\n                self._tx_credit_event.clear()\n            return True\n\n    def _replenish_tx_credits(self, count: int = 1):\n        """\n        Called when peer activity implies it is willing to receive more.\n        On OS sockets receiving data from the peer is a strong signal that\n        the link is alive and the peer\'s RFCOMM layer has credits for us.\n        """\n        with self._credit_lock:\n            old = self.tx_credits\n            self.tx_credits = min(self.tx_credits + count, self.MAX_CREDITS)\n            if old == 0 and self.tx_credits > 0:\n                self._tx_credit_event.set()\n\n    def _auto_replenish_rx_credits(self):\n        """Top up rx credits when they fall below the low-watermark."""\n        with self._credit_lock:\n            deficit = self.INITIAL_CREDITS - self.rx_credits\n        if deficit > 0 and self.rx_credits < self.CREDIT_LOW_WATERMARK:\n            self._grant_rx_credits(deficit)\n\n    # --------------------------------------------------------------------- #\n    # Send                                                                   #\n    # --------------------------------------------------------------------- #\n\n    def send(self, data: bytes) -> bool:\n        """\n        Send data over the OS RFCOMM socket.\n\n        On Windows/Linux OS sockets the kernel RFCOMM layer handles framing\n        and credit-based flow control transparently.  Application-level credit\n        throttling here would double-count and starve large transfers, so we\n        just sendall() the whole buffer and let the kernel pace it.\n        """\n        if not self.connected or not self.sock:\n            return False\n        try:\n            self.sock.settimeout(30.0)\n            self.sock.sendall(data)\n            self._tx_frames_sent += 1\n            return True\n        except Exception as e:\n            print(f"[RFCOMM] Send error ({len(data)}B): {e}")\n            return False\n\n    # --------------------------------------------------------------------- #\n    # Receive                                                                #\n    # --------------------------------------------------------------------- #\n\n    def recv(self, timeout: float = 5.0) -> Optional[bytes]:\n        """Blocking receive with timeout.  Returns None on timeout/error."""\n        if not self.connected or not self.sock:\n            return None\n        try:\n            self.sock.settimeout(timeout)\n            data = self.sock.recv(4096)\n            if not data:\n                return None\n            self._rx_frames_recv += 1\n            return data\n        except socket.timeout:\n            return None\n        except OSError:\n            return None\n        except Exception as e:\n            print(f"[RFCOMM] Recv error: {e}")\n            return None\n\n    def recv_buffered(self, timeout: float = 5.0) -> Optional[bytes]:\n        """\n        Pull data from the internal receive buffer (populated by the\n        background recv loop).  Use this when you need data that was\n        already received and parsed by the callback chain.\n        """\n        deadline = time.monotonic() + timeout\n        while time.monotonic() < deadline:\n            with self._recv_lock:\n                if self._recv_buffer:\n                    data = bytes(self._recv_buffer)\n                    self._recv_buffer.clear()\n                    return data\n            time.sleep(0.05)\n        return None\n\n    # --------------------------------------------------------------------- #\n    # Background receive loop                                                #\n    # --------------------------------------------------------------------- #\n\n    def start_recv_loop(self, callback: Callable[[bytes], None]):\n        """Start the background receive thread (idempotent).\n\n        If a receive thread is already running (e.g. started by connect()),\n        just swap the callback instead of spawning a second thread — two\n        threads racing on sock.recv() would split frames between callbacks\n        and silently drop data.\n        """\n        self._recv_callback = callback\n        if self._recv_thread and self._recv_thread.is_alive():\n            return\n        self._running = True\n        self._recv_thread = threading.Thread(\n            target=self._recv_loop, daemon=False, name="rfcomm-rx"\n        )\n        self._recv_thread.start()\n\n    def _recv_loop(self):\n        """\n        Background receive loop.\n\n        On every received chunk:\n          1. Replenish tx credits (peer is alive and willing to receive).\n          2. Consume one rx credit (we accepted a frame from the peer).\n          3. Auto-top-up rx credits if below watermark.\n          4. Forward to callback.\n        """\n        while self._running and self.connected:\n            data = self.recv(timeout=1.0)\n            if data is None:\n                continue\n\n            # Credit bookkeeping\n            self._replenish_tx_credits(1)\n\n            with self._credit_lock:\n                if self.rx_credits > 0:\n                    self.rx_credits -= 1\n            self._auto_replenish_rx_credits()\n\n            # Buffer a copy for recv_buffered()\n            with self._recv_lock:\n                self._recv_buffer.extend(data)\n\n            # Forward to protocol callback\n            if self._recv_callback:\n                try:\n                    self._recv_callback(data)\n                except Exception as e:\n                    print(f"[RFCOMM] Callback error: {e}")\n\n    def _on_data_received(self, data: bytes):\n        """\n        Default data callback.  Subclasses or the V2Protocol layer can\n        replace this via start_recv_loop() to get frame-level notifications.\n        """\n        pass  # buffering and credit management handled in _recv_loop\n\n    # --------------------------------------------------------------------- #\n    # Utility                                                                #\n    # --------------------------------------------------------------------- #\n\n    def wait_for_data(self, expected_prefix: bytes,\n                      timeout: float = 10.0) -> Optional[bytes]:\n        """Wait for data with a specific prefix byte sequence."""\n        deadline = time.monotonic() + timeout\n        while time.monotonic() < deadline:\n            data = self.recv(timeout=min(1.0, deadline - time.monotonic()))\n            if data and data.startswith(expected_prefix):\n                return data\n        return None\n\n    @property\n    def credits(self) -> int:\n        """Read-only view of current tx credits (for diagnostics)."""\n        return self.tx_credits\n\n    @property\n    def max_frame_size(self) -> int:\n        return self.MAX_FRAME_SIZE\n\n    def get_stats(self) -> dict:\n        """Return diagnostic counters."""\n        return {\n            "tx_frames_sent": self._tx_frames_sent,\n            "rx_frames_recv": self._rx_frames_recv,\n            "tx_credits": self.tx_credits,\n            "rx_credits": self.rx_credits,\n            "connected": self.connected,\n        }\n'
_SRC['rinex_nav'] = '"""RINEX 3.04 mixed NAV parser -> per-satellite broadcast ephemeris (Keplerian for GPS/GAL/BDS, XYZ for GLO)."""\nimport re, datetime\n\ndef _f(s):\n    s = s.strip().replace(\'D\', \'E\').replace(\'d\', \'e\')\n    if not s:\n        return 0.0\n    return float(s)\n\n_NUM = re.compile(r\'[-+]?\\d*\\.?\\d+(?:[EeDd][-+]?\\d+)?\')\ndef _row4(row):\n    nums = _NUM.findall(row.replace(\'D\', \'E\').replace(\'d\', \'e\'))\n    vals = [float(x) for x in nums]\n    while len(vals) < 4:\n        vals.append(0.0)\n    return vals[:4]\n\ndef _read_rinex(path):\n    """读 RINEX 文本; .gz 自动解压 (zlib 第一 member, 容忍尾部被服务器追加的 HTML)。"""\n    if str(path).endswith(\'.gz\'):\n        import zlib\n        raw = open(path, \'rb\').read()\n        d = zlib.decompressobj(16 + zlib.MAX_WBITS)\n        try:\n            txt = d.decompress(raw)\n        except zlib.error:\n            txt = d.decompress(raw)  # 第一 member 已解出, 尾部垃圾忽略\n        return txt.decode(\'latin1\')\n    return open(path, encoding=\'latin1\').read()\n\ndef parse_rinex_nav(path):\n    lines = _read_rinex(path).splitlines()\n    # find END OF HEADER\n    start = 0\n    for i, ln in enumerate(lines):\n        if \'END OF HEADER\' in ln:\n            start = i + 1\n            break\n    recs = {}   # sat -> list of dict\n    i = start\n    while i < len(lines):\n        ln = lines[i]\n        if len(ln) < 4:\n            i += 1; continue\n        m = re.match(r\'^([GRECJSI])(\\d{2})\\s+(\\d{4})\\s+(\\d{1,2})\\s+(\\d{1,2})\\s+(\\d{1,2})\\s+(\\d{1,2})\\s+(\\d{1,2}(?:\\.\\d+)?)\', ln)\n        if not m:\n            i += 1; continue\n        sys, prn = m.group(1), int(m.group(2))\n        yr, mo, dy, hh, mm = (int(v) for v in m.groups()[2:7])\n        ss = int(float(m.group(8)))\n        epoch = datetime.datetime(yr, mo, dy, hh, mm, ss)\n        # clock: af0 af1 af2 from rest of line 1 (cols 23+)\n        rest = ln[23:]\n        clk = [_f(rest[j*19:(j+1)*19]) for j in range(3)]\n        sat = f\'{sys}{prn:02d}\'\n        if sys == \'R\':\n            # GLONASS: 4 lines total, 3 more lines of 4 values\n            vals = []\n            for k in range(1, 4):\n                row = lines[i+k] if i+k < len(lines) else \'\'\n                vals += _row4(row)\n            d = dict(epoch=epoch, af0=clk[0], af1=clk[1], af2=clk[2],\n                     X=vals[0], Xdot=vals[1], Xacc=vals[2], health=vals[3],\n                     Y=vals[4], Ydot=vals[5], Yacc=vals[6], freq=vals[7],\n                     Z=vals[8], Zdot=vals[9], Zacc=vals[10], age=vals[11])\n            i += 4\n        else:\n            # GPS/GAL/BDS: 8 lines total, 7 more lines of 4 values\n            vals = []\n            for k in range(1, 8):\n                row = lines[i+k] if i+k < len(lines) else \'\'\n                vals += _row4(row)\n            d = dict(epoch=epoch, af0=clk[0], af1=clk[1], af2=clk[2],\n                     IODE=vals[0], Crs=vals[1], deltaN=vals[2], M0=vals[3],\n                     Cuc=vals[4], e=vals[5], Cus=vals[6], sqrtA=vals[7],\n                     toe=vals[8], Cic=vals[9], Omega0=vals[10], Cis=vals[11],\n                     i0=vals[12], Crc=vals[13], omega=vals[14], OmegaDot=vals[15],\n                     IDOT=vals[16], L2codes=vals[17], week=vals[18], L2Pflag=vals[19],\n                     SVacc=vals[20], SVhealth=vals[21], TGD=vals[22], IODC=vals[23],\n                     transTime=vals[24], fit=vals[25] if len(vals) > 25 else 0)\n            i += 8\n        recs.setdefault(sat, []).append(d)\n    return recs\n\nif __name__ == \'__main__\':\n    import sys\n    p = sys.argv[1] if len(sys.argv) > 1 else r\'gnss_data\\BRDC00IGS_R_2026318.rnx\'\n    r = parse_rinex_nav(p)\n    print(\'satellites:\', len(r))\n    for sys in \'GREC\':\n        sats = sorted(s for s in r if s[0] == sys)\n        print(f\'  {sys}: {len(sats)} sats, e.g. {sats[:5]}\')\n    g = r.get(\'G01\', [])\n    print(\'G01 records:\', len(g))\n    if g:\n        d = g[0]\n        print(\'G01 first epoch\', d[\'epoch\'], \'sqrtA\', d[\'sqrtA\'], \'e\', d[\'e\'], \'i0\', d[\'i0\'], \'toe\', d[\'toe\'])'
_SRC['framing_gen'] = '#!/usr/bin/env python3\n"""framing_gen.py - chan2 framing 生成器 (正确版, 对抓包 33/33 逐字节匹配).\n\n真实协议 (Claude Opus + Gemini 破解, verify_crc32.py 验证):\n  payload = data_type(BE16,2B) + md5(16B) + size(LE32,4B) + epo(size B)\n  crc32   = zlib.crc32(payload) 小端 LE32 (4B)\n  stream  = payload + crc32\n  分片: stream 按 (chunk_size-4)=16380 字节切片, 每片前加 4 字节头:\n        struct.pack(\'<HH\', total_chunks, chunk_idx_1based)\n  => GPS(dt1) 头 03 00 01 00 (total=3,idx=1); BDS/GAL(dt3/5) 头 02 00 01 00.\n  手表收完算 CRC32, 不通过就静默丢弃文件 -> 不 commit, 不推进下一星座.\n"""\nimport struct, hashlib, zlib\n\nCHUNK_SIZE = 16384\n\ndef gen_bodies(epo, data_type, chunk_size=CHUNK_SIZE, **_kw):\n    """epo: 裸 EPO 字节 (不含 md5/size 头). 返回 chan2 body 列表 (含4字节头)."""\n    md5 = hashlib.md5(epo).digest()\n    payload = struct.pack(\'>H\', data_type) + md5 + struct.pack(\'<I\', len(epo)) + epo\n    crc = struct.pack(\'<I\', zlib.crc32(payload) & 0xffffffff)\n    stream = payload + crc\n    max_data = chunk_size - 4\n    slices = [stream[i:i + max_data] for i in range(0, len(stream), max_data)]\n    total = len(slices)\n    return [struct.pack(\'<HH\', total, idx + 1) + sl for idx, sl in enumerate(slices)]\n\ndef reconstruct(bodies):\n    """手表侧重建 stream (验证用): 去掉每块4字节头, 拼接."""\n    return b\'\'.join(b[4:] for b in bodies)\n\ndef parse_stream(stream):\n    dt = struct.unpack(\'>H\', stream[:2])[0]\n    md5 = stream[2:18]; size = struct.unpack(\'<I\', stream[18:22])[0]\n    epo = stream[22:22+size]; crc = stream[22+size:22+size+4]\n    calc = struct.pack(\'<I\', zlib.crc32(stream[:22+size]) & 0xffffffff)\n    return dt, md5, size, epo, crc == calc\n\nif __name__ == \'__main__\':\n    import sys, os\n    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n    from push_eph import bodies_from_capture_by_md5, EPO_DIR, CONSTELLATIONS\n    for dt in (1,3,5):\n        fname, sub, _ = CONSTELLATIONS[dt]\n        epo = open(os.path.join(EPO_DIR, fname), \'rb\').read()\n        md5 = hashlib.md5(epo).digest()\n        cap = bodies_from_capture_by_md5(md5.hex())\n        gen = gen_bodies(epo, dt)\n        exact = (gen == cap)\n        print(f"type{dt}: gen_chunks={len(gen)} lens={[len(b) for b in gen]} ==capture:{exact}")\n'
_SRC['analyze_capture'] = '#!/usr/bin/env python3\n"""\nanalyze_capture.py — 用 authkey 解密抓包，验证 key 正确性 + 还原星历命令结构。\n\n思路: frames.jsonl 里认证握手(n=2-9)的 phone/watch nonce 是明文。\n用 authkey + 这两个 nonce 派生密钥，若 watch hmac 校验通过 => key 正确。\n然后解密所有加密业务帧(chan=1/2 dtype=2)，还原星历 prepare/confirm 命令。\n"""\nimport json, sys, os, struct, hmac, hashlib\nfrom xiaomi_auth import XiaomiAuth\n\nAUTHKEY = os.environ.get("WATCH_AUTHKEY", "") or ""\nFRAMES = os.environ.get("FRAMES_JSONL", "") or "frames.jsonl"\n\ndef load():\n    return [json.loads(l) for l in open(FRAMES, encoding="utf-8")]\n\n# ---- minimal protobuf wire decoder ----\ndef pb_decode(data):\n    """Yield (field_number, wire_type, value_bytes_or_int)."""\n    i = 0; out = []\n    while i < len(data):\n        # read varint tag\n        tag = 0; shift = 0\n        while True:\n            b = data[i]; i += 1\n            tag |= (b & 0x7f) << shift; shift += 7\n            if not (b & 0x80): break\n        fn, wt = tag >> 3, tag & 7\n        if wt == 0:\n            v = 0; shift = 0\n            while True:\n                b = data[i]; i += 1\n                v |= (b & 0x7f) << shift; shift += 7\n                if not (b & 0x80): break\n            out.append((fn, wt, v))\n        elif wt == 2:\n            ln = 0; shift = 0\n            while True:\n                b = data[i]; i += 1\n                ln |= (b & 0x7f) << shift; shift += 7\n                if not (b & 0x80): break\n            out.append((fn, wt, data[i:i+ln])); i += ln\n        elif wt == 5:\n            out.append((fn, wt, data[i:i+4])); i += 4\n        elif wt == 1:\n            out.append((fn, wt, data[i:i+8])); i += 8\n        else:\n            raise ValueError(f"bad wire type {wt} at {i}")\n    return out\n\ndef pb_show(data, indent=0):\n    try:\n        fields = pb_decode(data)\n    except Exception as e:\n        print("  "*indent + f"<raw {len(data)}B: {data.hex()}>")\n        return\n    for fn, wt, v in fields:\n        if wt == 2:\n            # try nested\n            printable = all(32 <= c < 127 for c in v) and len(v) > 0\n            if printable:\n                print("  "*indent + f"f{fn} str: {v.decode()!r}")\n            else:\n                print("  "*indent + f"f{fn} bytes({len(v)}): {v.hex()}")\n        else:\n            print("  "*indent + f"f{fn} varint/fixed: {v if wt==0 else v.hex()}")\n\ndef main():\n    rows = load()\n    # group by session\n    sessions = {}\n    for r in rows:\n        sessions.setdefault(r.get("session","?"), []).append(r)\n    print(f"total frames={len(rows)}, sessions={len(sessions)}")\n\n    auth = XiaomiAuth(AUTHKEY)\n    matched = []\n    for sess, frames in sessions.items():\n        frames.sort(key=lambda r: r["n"])\n        # find auth handshake: type=3 chan=1 dt=1, subtype 26 (nonce)\n        phone_nonce = watch_nonce = watch_hmac = None\n        for r in frames:\n            if r["type"] != 3 or r["chan"] != 1 or r["dtype"] != 1:\n                continue\n            p = bytes.fromhex(r["payload"])\n            body = p[2:]  # strip chan,dtype\n            try:\n                fields = pb_decode(body)\n            except Exception:\n                continue\n            d = {fn: v for fn, wt, v in fields}\n            subtype = d.get(2)\n            authmsg = d.get(3)\n            if not isinstance(authmsg, bytes): continue\n            try:\n                af = {fn: v for fn, wt, v in pb_decode(authmsg)}\n            except Exception:\n                continue\n            if subtype == 26 and 30 in af:  # AppVerify\n                av = {fn: v for fn, wt, v in pb_decode(af[30])}\n                phone_nonce = av.get(1)\n            elif subtype == 26 and 31 in af:  # DeviceVerify\n                dv = {fn: v for fn, wt, v in pb_decode(af[31])}\n                watch_nonce = dv.get(1); watch_hmac = dv.get(2)\n        if phone_nonce and watch_nonce and watch_hmac:\n            auth.derive_keys(phone_nonce, watch_nonce)\n            expect = hmac.new(auth.decryption_key, watch_nonce + phone_nonce, hashlib.sha256).digest()\n            ok = hmac.compare_digest(expect, watch_hmac)\n            print(f"\\n[session {sess}] phone_nonce={phone_nonce.hex()} watch_nonce={watch_nonce.hex()}")\n            print(f"  watch_hmac match: {ok}")\n            if ok:\n                matched.append((sess, frames, phone_nonce, watch_nonce))\n\n    if not matched:\n        print("\\n[X] 没有任何 session 的 watch hmac 校验通过 => authkey 与抓包不匹配")\n        print("    (可能抓包用的是旧 key, 或 key 抄错)")\n        return\n\n    # decrypt business frames of matched session(s)\n    for sess, frames, pn, wn in matched:\n        auth.derive_keys(pn, wn)\n        print(f"\\n=== 解密 session {sess} 的加密业务帧 (chan=1/2 dt=2) ===")\n        for r in frames:\n            if r["type"] != 3 or r["dtype"] != 2: continue\n            p = bytes.fromhex(r["payload"])\n            chan = p[0]; body = p[2:]\n            # body: [2B counter][ciphertext]  (try CCM with counter)\n            if len(body) < 3: continue\n            ctr_le = struct.unpack(\'<H\', body[:2])[0]\n            ct = body[2:]\n            print(f"\\n n={r[\'n\']} dir={r[\'dir\']} ch={chan} len={r[\'len\']} ctr=0x{ctr_le:04x} ct={len(ct)}B")\n            # try AES-CCM decrypt with counter (mac_len=4)\n            for ctr in (ctr_le, 0):\n                try:\n                    nonce = auth.decryption_nonce + b\'\\x00\\x00\\x00\\x00\' + struct.pack(\'<I\', ctr)\n                    from Crypto.Cipher import AES\n                    c = AES.new(auth.decryption_key, AES.MODE_CCM, nonce=nonce, mac_len=4)\n                    pt = c.decrypt_and_verify(ct[:-4], ct[-4:])\n                    print(f"  [CCM ctr={ctr} OK] plaintext {len(pt)}B:")\n                    pb_show(pt, indent=2)\n                    break\n                except Exception:\n                    continue\n            else:\n                print(f"  [CCM failed] raw ct: {ct[:40].hex()}")\n\nif __name__ == "__main__":\n    main()\n'
_SRC['xiaomi_session'] = '#!/usr/bin/env python3\n"""\nxiaomi_session.py - Live Xiaomi Watch V2 session: RFCOMM -> SessionConfig -> Auth handshake.\n\nUsage:\n  python xiaomi_session.py <MAC> --authkey <HEX>\n"""\nimport sys, os, time, struct, hmac, hashlib, argparse, threading, queue\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\nfrom rfcomm_client import RFCOMMClient\nfrom xiaomi_auth import XiaomiAuth\nfrom xiaomi_spp import (V2Frame, V2PacketType, V2SessionOpCode,\n    make_session_config, make_v2_data_frame, make_v2_ack,\n    parse_session_config, parse_v2_data_frame, FrameParser)\nfrom analyze_capture import pb_decode\n\n# ---------- minimal protobuf encoder ----------\ndef _varint(n):\n    out=bytearray()\n    while True:\n        b=n&0x7f; n>>=7\n        out.append(b|(0x80 if n else 0))\n        if not n: return bytes(out)\ndef pb_varint(field,val): return _varint((field<<3)|0)+_varint(val)\ndef pb_bytes(field,data): return _varint((field<<3)|2)+_varint(len(data))+data\ndef pb_float(field,f): return _varint((field<<3)|5)+struct.pack(\'<f\',f)\n\ndef build_nonce_cmd(phone_nonce, device_id=None):\n    av=pb_bytes(1,phone_nonce)\n    if device_id: av+=pb_bytes(2,device_id.encode())\n    acct=pb_bytes(30,av)\n    return pb_varint(1,1)+pb_varint(2,26)+pb_bytes(3,acct)\n\ndef build_confirm_cmd(auth, phone_nonce, watch_nonce,\n                      phone_name=\'2602BRT18C\', api=36.0, unk3=28778238, region=\'CN\'):\n    companion=(pb_varint(1,0)+pb_float(2,api)+pb_bytes(3,phone_name.encode())\n               +pb_varint(4,unk3)+pb_bytes(5,region.encode()))\n    enc_dev=auth.encrypt_v1(companion,counter=0)\n    enc_nonces=hmac.new(auth.encryption_key,phone_nonce+watch_nonce,hashlib.sha256).digest()\n    ac=pb_bytes(1,enc_nonces)+pb_bytes(2,enc_dev)\n    acct=pb_bytes(32,ac)\n    return pb_varint(1,1)+pb_varint(2,27)+pb_bytes(3,acct)\n\ndef decode_account(data):\n    """data = protobuf Command body. Return dict of Account subfields."""\n    cmd={fn:(wt,v) for fn,wt,v in pb_decode(data)}\n    acct=cmd.get(3)\n    if not acct or acct[0]!=2: return None,cmd\n    af={fn:(wt,v) for fn,wt,v in pb_decode(acct[1])}\n    return af,cmd\n\nclass XiaomiSession:\n    def __init__(self, address, authkey, channel=5, verbose=True):\n        self.address=address; self.channel=channel; self.verbose=verbose\n        self.auth=XiaomiAuth(authkey)\n        self.client=RFCOMMClient(address,channel)\n        self.parser=FrameParser(); self.parser.set_version(2)\n        self._seq=0\n        self._inbox=queue.Queue()   # received DATA frames (ch,op,data,seq)\n        self._cfg=queue.Queue()\n        self._acks=queue.Queue()\n        self._lock=threading.Lock()\n\n    def log(self,*a):\n        if self.verbose: print(*a,flush=True)\n\n    def connect(self):\n        if not self.client.connect():\n            self.log("[X] RFCOMM connect failed"); return False\n        self.log(f"[OK] connected tx={self.client.tx_credits} rx={self.client.rx_credits}")\n        self.client.start_recv_loop(self._on_data)\n        return True\n\n    def _on_data(self,data):\n        self.log(f"  [raw recv {len(data)}B] {data.hex()}")\n        self.parser.feed(data)\n        for f in self.parser.try_extract():\n            if f is None: continue\n            self.log(f"  [frame] type={f.packet_type} seq={f.seq_num} plen={len(f.payload)}")\n            if f.packet_type==V2PacketType.ACK:\n                self._acks.put(f.seq_num)\n            elif f.packet_type==V2PacketType.SESSION_CONFIG:\n                self._cfg.put(f)\n            elif f.packet_type==V2PacketType.DATA:\n                parsed=parse_v2_data_frame(f.payload)\n                if parsed:\n                    ch,op,d=parsed\n                    self._inbox.put((ch,op,d,f.seq_num))\n                    # ACK the watch\'s data frame\n                    self.client.send(make_v2_ack(f.seq_num).encode())\n\n    def _next_seq(self):\n        with self._lock:\n            s=self._seq; self._seq=(self._seq+1)&0xFF; return s\n\n    def send_data(self,ch,op,data):\n        seq=self._next_seq()\n        frame=make_v2_data_frame(ch,op,data,seq_num=seq)\n        wire=frame.encode()\n        self.log(f"  -> DATA ch={ch} op={op} seq={seq} len={len(data)}")\n        return self.client.send(wire)\n\n    def session_config(self,timeout=10.0):\n        f=make_session_config(V2SessionOpCode.START_REQUEST)\n        f.seq_num=0  # SessionConfig does NOT consume a DATA seq; DATA starts at 0\n        self.log(f"  -> SessionConfig START_REQUEST seq={f.seq_num}")\n        self.client.send(f.encode())\n        try:\n            resp=self._cfg.get(timeout=timeout)\n            cfg=parse_session_config(resp.payload)\n            self.log(f"[OK] SessionConfig response: {cfg}")\n            return cfg\n        except queue.Empty:\n            self.log("[X] SessionConfig timeout"); return None\n\n    def wait_data(self,ch=None,timeout=10.0):\n        end=time.time()+timeout\n        while time.time()<end:\n            try:\n                item=self._inbox.get(timeout=max(0.05,end-time.time()))\n            except queue.Empty:\n                break\n            c,op,d,seq=item\n            if ch is None or c==ch:\n                return (c,op,d,seq)\n            else:\n                self.log(f"  (skip DATA ch={c} op={op})")\n        return None\n\n    def authenticate(self,device_id=None):\n        phone_nonce=os.urandom(16)\n        self.log(f"[AUTH] phone_nonce={phone_nonce.hex()}")\n        # 1. CMD_NONCE\n        self.send_data(1,1,build_nonce_cmd(phone_nonce,device_id))\n        # 2. wait DeviceVerify\n        item=self.wait_data(ch=1,timeout=20.0)\n        if not item:\n            self.log("[X] no DeviceVerify response"); return False\n        c,op,d,seq=item\n        af,cmd=decode_account(d)\n        self.log(f"  <- DATA ch={c} op={op} len={len(d)} account_fields={list(af.keys()) if af else None}")\n        if not af or 31 not in af:\n            # maybe watch replied with status (f8) instead -> deviceId required?\n            self.log(f"[X] no DeviceVerify(31). raw={d.hex()}")\n            return False\n        dv={fn:v for fn,wt,v in pb_decode(af[31][1])}\n        watch_nonce=dv.get(1); watch_hmac=dv.get(2)\n        self.log(f"[AUTH] watch_nonce={watch_nonce.hex()}")\n        # 3. derive + verify\n        self.auth.derive_keys(phone_nonce,watch_nonce)\n        exp=hmac.new(self.auth.decryption_key,watch_nonce+phone_nonce,hashlib.sha256).digest()\n        if not hmac.compare_digest(exp,watch_hmac):\n            self.log("[X] watch hmac MISMATCH (authkey wrong?)"); return False\n        self.log("[OK] watch hmac verified -> authkey correct, keys derived")\n        # 4. CMD_AUTH\n        self.send_data(1,1,build_confirm_cmd(self.auth,phone_nonce,watch_nonce))\n        # 5. wait DeviceConfirm\n        item=self.wait_data(ch=1,timeout=10.0)\n        if not item:\n            self.log("[X] no DeviceConfirm response"); return False\n        c,op,d,seq=item\n        af,cmd=decode_account(d)\n        self.log(f"  <- DATA ch={c} op={op} account_fields={list(af.keys()) if af else None}")\n        if af and 33 in af:\n            dc={fn:v for fn,wt,v in pb_decode(af[33][1])}\n            ok=dc.get(1)\n            self.log(f"[AUTH] DeviceConfirm: {dc}")\n            if ok==1:\n                self.log("[SUCCESS] AUTH HANDSHAKE COMPLETE - watch accepted us!")\n                return True\n            else:\n                self.log(f"[X] DeviceConfirm status={ok} (rejected)"); return False\n        self.log(f"[X] no DeviceConfirm(33). raw={d.hex()}")\n        return False\n\n    def stop_session(self):\n        try:\n            f=make_session_config(V2SessionOpCode.STOP_REQUEST)\n            f.seq_num=0\n            self.client.send(f.encode())\n            time.sleep(0.3)\n        except Exception:\n            pass\n\n    def close(self):\n        try:\n            self.stop_session()\n            self.client.disconnect()\n        except Exception: pass\n\ndef main():\n    ap=argparse.ArgumentParser()\n    ap.add_argument(\'address\')\n    ap.add_argument(\'--authkey\',default=os.environ.get(\'WATCH_AUTHKEY\',\'\'))\n    ap.add_argument(\'--channel\',type=int,default=5)\n    ap.add_argument(\'--device-id\',default=None)\n    args=ap.parse_args()\n    s=XiaomiSession(args.address,args.authkey,args.channel)\n    try:\n        if not s.connect(): sys.exit(1)\n        cfg=s.session_config()\n        if cfg is None: sys.exit(2)\n        ok=s.authenticate(device_id=args.device_id)\n        sys.exit(0 if ok else 3)\n    finally:\n        s.close()\n\nif __name__==\'__main__\':\n    main()'
_SRC['push_eph'] = '#!/usr/bin/env python3\n"""\npush_eph.py - Push A-GNSS ephemeris (EPO) to REDMI Watch 5 over RFCOMM V2, no Mi Fitness.\n\nFlow (reverse-engineered from Mi Fitness btsnoop capture, see EPH_PUSH_PROTOCOL.md):\n  RFCOMM ch5 -> SessionConfig -> auth handshake -> [watch type16 sub1 announce]\n  -> type22 sub0 prepare(md5,size) -> watch ack(chunkSize) -> chan2 plaintext dump chunks\n  -> type16 sub2 (set GNSS time + lon/lat).\n\nUsage:\n  python push_eph.py <MAC>                 # push all 3 constellations\n  python push_eph.py <MAC> --only gps      # GPS+GLONASS only\n  python push_eph.py <MAC> --force-prepare # don\'t wait for watch announce\n"""\nimport sys, os, time, struct, json, hashlib, argparse, queue\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\nfrom xiaomi_session import XiaomiSession, _varint, pb_varint, pb_bytes\nfrom analyze_capture import pb_decode, load as load_frames\nfrom xiaomi_spp import make_v2_data_frame\nfrom framing_gen import gen_bodies\n\nEPO_DIR = os.environ.get("EPO_DIR", "")\n# data_type -> (epo file, framing subtype, announce constellation type)\nCONSTELLATIONS = {\n    1: ("EPO_GR_3_1.DAT", 0x03, 1),  # GPS+GLONASS\n    3: ("EPO_BDS_3.DAT",  0x02, 2),  # BeiDou\n    5: ("EPO_GAL_3.DAT",  0x02, 3),  # Galileo\n}\nANNOUNCE_TO_DATA = {1: 1, 2: 3, 3: 5}\nDEFAULT_LON = float(os.environ.get(\'EPO_LON\', \'0\') or 0)\nDEFAULT_LAT = float(os.environ.get(\'EPO_LAT\', \'0\') or 0)\n\n\ndef pb_double(field, val):\n    return _varint((field << 3) | 1) + struct.pack(\'<d\', val)\n\n\ndef build_prepare(data_type, md5, size):\n    inner = pb_varint(1, data_type) + pb_bytes(2, md5) + pb_varint(3, size)\n    f24 = pb_bytes(1, inner)\n    return pb_varint(1, 22) + pb_varint(2, 0) + pb_bytes(24, f24)\n\n\ndef parse_ack(pt):\n    """Return (errno, chunk_size, md5) from a type22 sub0 ack plaintext."""\n    cmd = {fn: (wt, v) for fn, wt, v in pb_decode(pt)}\n    f24 = cmd.get(24)\n    if not f24 or f24[0] != 2:\n        return None\n    outer = {fn: v for fn, wt, v in pb_decode(f24[1])}\n    inner_b = outer.get(2)\n    if inner_b is None:\n        return None\n    inner = {fn: v for fn, wt, v in pb_decode(inner_b)}\n    return inner.get(2), inner.get(5), inner.get(1)\n\n\ndef build_gnss_set(ts, lon, lat):\n    inner = pb_varint(1, ts) + pb_double(2, lon) + pb_double(3, lat)\n    f18 = pb_bytes(3, inner)\n    return pb_varint(1, 16) + pb_varint(2, 2) + pb_bytes(18, f18)\n\n\ndef load_framing_table():\n    """md5hex -> [8-byte framing per chunk], extracted from capture chan2 frames."""\n    table = {}\n    sessions = {}\n    for r in load_frames():\n        sessions.setdefault(r.get(\'session\', \'?\'), []).append(r)\n    for sess, fr in sessions.items():\n        fr.sort(key=lambda r: r[\'n\'])\n        cur_md5 = None\n        for r in fr:\n            if r.get(\'type\') != 3:\n                continue\n            p = bytes.fromhex(r[\'payload\']); chan = p[0]; op = p[1]; body = p[2:]\n            if chan == 1 and op == 2 and r[\'dir\'] == 0:\n                # prepare? decrypt needs keys; instead detect via chan2 grouping below\n                pass\n            if chan == 2 and r.get(\'dtype\') == 1 and r[\'dir\'] == 0:\n                framing = body[:8]\n                # md5 first2 bytes appear in chunk1 framing p[6:8]; group by subtype+seq reset\n                if framing[2] == 1:  # new transfer starts\n                    cur_md5 = framing[6:8].hex()  # partial key; refine below\n                    table.setdefault(cur_md5, [])\n                if cur_md5 is not None:\n                    table[cur_md5].append(framing)\n    return table\n\n\ndef bodies_from_capture_by_md5(md5hex):\n    """Walk capture: find prepare with this md5 (decrypt), collect following chan2 FULL bodies\n    (framing+data, i.e. payload[2:]). Replaying these verbatim reproduces Mi Fitness exactly."""\n    from xiaomi_auth import XiaomiAuth\n    import hmac\n    AUTHKEY = os.environ.get("WATCH_AUTHKEY", "")\n    sessions = {}\n    for r in load_frames():\n        sessions.setdefault(r.get(\'session\', \'?\'), []).append(r)\n    for sess, fr in sessions.items():\n        fr.sort(key=lambda r: r[\'n\'])\n        # derive keys from auth handshake\n        pn = wn = wh = None\n        for r in fr:\n            if r.get(\'type\') != 3 or r.get(\'chan\') != 1 or r.get(\'dtype\') != 1:\n                continue\n            body = bytes.fromhex(r[\'payload\'])[2:]\n            try:\n                d = {fn: v for fn, wt, v in pb_decode(body)}\n            except Exception:\n                continue\n            if d.get(2) != 26 or not isinstance(d.get(3), bytes):\n                continue\n            try:\n                af = {fn: v for fn, wt, v in pb_decode(d[3])}\n            except Exception:\n                continue\n            if 30 in af:\n                pn = {fn: v for fn, wt, v in pb_decode(af[30])}.get(1)\n            elif 31 in af:\n                dv = {fn: v for fn, wt, v in pb_decode(af[31])}\n                wn = dv.get(1); wh = dv.get(2)\n        if not (pn and wn and wh):\n            continue\n        auth = XiaomiAuth(AUTHKEY); auth.derive_keys(pn, wn)\n        if not hmac.compare_digest(hmac.new(auth.decryption_key, wn + pn, hashlib.sha256).digest(), wh):\n            continue\n        # walk, track current prepare md5, collect chan2 framings\n        cur = None; collected = []\n        for r in fr:\n            if r.get(\'type\') != 3:\n                continue\n            p = bytes.fromhex(r[\'payload\']); chan = p[0]; op = p[1]; body = p[2:]\n            if chan == 1 and op == 2 and r[\'dir\'] == 0:\n                from Crypto.Cipher import AES\n                from Crypto.Util import Counter\n                ctr = Counter.new(128, initial_value=int.from_bytes(auth.encryption_key, \'big\'))\n                pt = AES.new(auth.encryption_key, AES.MODE_CTR, counter=ctr).decrypt(body)\n                try:\n                    cmd = {fn: v for fn, wt, v in pb_decode(pt)}\n                except Exception:\n                    continue\n                if cmd.get(1) == 22 and cmd.get(2) == 0 and isinstance(cmd.get(24), bytes):\n                    outer = {fn: v for fn, wt, v in pb_decode(cmd[24])}\n                    if 1 in outer:\n                        inner = {fn: v for fn, wt, v in pb_decode(outer[1])}\n                        m = inner.get(2)\n                        if isinstance(m, bytes):\n                            if cur == md5hex and collected:\n                                return collected\n                            cur = m.hex(); collected = []\n            elif chan == 2 and r.get(\'dtype\') == 1 and r[\'dir\'] == 0 and cur == md5hex:\n                collected.append(body)\n        if cur == md5hex and collected:\n            return collected\n    return None\n\n\ndef framing_from_capture_by_md5(md5hex):\n    bodies = bodies_from_capture_by_md5(md5hex)\n    return [b[:6] for b in bodies] if bodies else None\n\n\nclass EphPusher:\n    def __init__(self, session, lon=DEFAULT_LON, lat=DEFAULT_LAT, verbose=True):\n        self.s = session\n        self.lon = lon; self.lat = lat; self.verbose = verbose\n        self._announces = queue.Queue()  # cached type16 sub1 constellation types\n        self._gnss_sent = False\n\n    def log(self, *a):\n        if self.verbose:\n            print(*a, flush=True)\n\n    def send_cmd(self, plaintext):\n        """Encrypt a Command protobuf and send on chan1 op2."""\n        ct = self.s.auth.encrypt_v2(plaintext)\n        return self.s.send_data(1, 2, ct)\n\n    def send_gnss_set(self, force=False):\n        """Send type16 sub2 (UTC time + lon/lat) once per session (matches Mi Fitness order)."""\n        if self._gnss_sent and not force:\n            return\n        self.send_cmd(build_gnss_set(int(time.time()), self.lon, self.lat))\n        self._gnss_sent = True\n        self.log(f"  -> type16 sub2 (time+lon/lat={self.lon:.4f},{self.lat:.4f}) sent")\n\n    def wait_cmd(self, type_, subtype, timeout=15.0):\n        """Wait for a specific decrypted Command from watch; skip others."""\n        end = time.time() + timeout\n        while time.time() < end:\n            try:\n                item = self.s._inbox.get(timeout=max(0.05, end - time.time()))\n            except queue.Empty:\n                break\n            ch, op, d, seq = item\n            if ch != 1 or op != 2:\n                self.log(f"  (skip ch={ch} op={op} len={len(d)})")\n                continue\n            pt = self.s.auth.decrypt_v2(d)\n            try:\n                cmd = {fn: v for fn, wt, v in pb_decode(pt)}\n            except Exception:\n                self.log(f"  (undecodable cmd {pt[:20].hex()})")\n                continue\n            t, st = cmd.get(1), cmd.get(2)\n            if t == type_ and st == subtype:\n                return cmd, pt\n            if t == 16 and st == 1 and not (type_ == 16 and subtype == 1):\n                ct = self._parse_announce(cmd)\n                if ct is not None:\n                    self._announces.put(ct)\n                    self.log(f"  [GNSS] cached announce type={ct} while waiting ({type_},{subtype})")\n                    continue\n            self.log(f"  (other cmd type={t} sub={st})")\n        return None, None\n\n    def wait_announce(self, timeout=20.0):\n        """Wait for watch type16 sub1 announcement; return constellation type."""\n        try:\n            ct = self._announces.get_nowait()\n            self.log(f"[GNSS] watch announce (cached): type={ct}")\n            return ct\n        except queue.Empty:\n            pass\n        cmd, pt = self.wait_cmd(16, 1, timeout)\n        if not cmd:\n            return None\n        ctype = self._parse_announce(cmd)\n        self.log(f"[GNSS] watch announce: type={ctype}")\n        return ctype\n\n    def drain_watch_cmds(self, timeout=1.0, stop_on_announce=False):\n        """Decrypt + log any pending watch commands; cache type16 sub1 announces."""\n        if timeout <= 0:\n            return\n        end = time.time() + timeout\n        while time.time() < end:\n            try:\n                item = self.s._inbox.get(timeout=max(0.05, end - time.time()))\n            except queue.Empty:\n                break\n            ch, op, d, seq = item\n            if ch == 1 and op == 2:\n                pt = self.s.auth.decrypt_v2(d)\n                try:\n                    cmd = {fn: v for fn, wt, v in pb_decode(pt)}\n                    self.log(f"  [watch cmd seq={seq}] type={cmd.get(1)} sub={cmd.get(2)} pt={pt.hex()}")\n                    if cmd.get(1) == 16 and cmd.get(2) == 1:\n                        ct = self._parse_announce(cmd)\n                        if ct is not None:\n                            self._announces.put(ct)\n                            if stop_on_announce:\n                                return\n                except Exception:\n                    self.log(f"  [watch seq={seq}] raw={pt[:30].hex()}")\n            else:\n                self.log(f"  [watch ch={ch} op={op} seq={seq}] {d[:30].hex()}")\n\n    def _parse_announce(self, cmd):\n        f18 = cmd.get(18)\n        if isinstance(f18, bytes):\n            outer = {fn: v for fn, wt, v in pb_decode(f18)}\n            if 2 in outer:\n                inner = {fn: v for fn, wt, v in pb_decode(outer[2])}\n                return inner.get(1)\n        return None\n\n    def push_one(self, data_type, replay=False, epo=None, label=None, gnss_mode=\'once\', post_wait=0.5):\n        fname, fsubtype, _ = CONSTELLATIONS[data_type]\n        if epo is None:\n            epo = open(os.path.join(EPO_DIR, fname), \'rb\').read()\n        if label:\n            fname = label\n        md5 = hashlib.md5(epo).digest()\n        size = len(epo)\n        dump = md5 + struct.pack(\'<I\', size) + epo\n        self.log(f"\\n[ PUSH {fname} ] type={data_type} size={size} md5={md5.hex()} dump={len(dump)}B")\n\n        # 0. set GNSS time + position once before first transfer (matches Mi Fitness h51 order)\n        if gnss_mode == \'once\':\n            self.send_gnss_set()\n\n        # 1. prepare\n        self.send_cmd(build_prepare(data_type, md5, size))\n        self.log("  -> prepare sent")\n        # 2. ack\n        cmd, pt = self.wait_cmd(22, 0, timeout=12.0)\n        if not cmd:\n            self.log("  [X] no prepare ack"); return False\n        errno, chunk_size, ack_md5 = parse_ack(pt)\n        self.log(f"  <- ack errno={errno} chunkSize={chunk_size} md5={ack_md5.hex() if isinstance(ack_md5,bytes) else ack_md5}")\n        if errno != 0:\n            self.log(f"  [X] prepare rejected errno={errno}"); return False\n        if not chunk_size:\n            chunk_size = 16384\n        # 3. chunks: generate framing from dump (works for ANY EPO), or replay capture\n        bodies = None\n        if replay:\n            bodies = bodies_from_capture_by_md5(md5.hex())\n            if bodies:\n                self.log(f"  replaying {len(bodies)} capture bodies: {[len(b) for b in bodies]}B")\n        if not bodies:\n            bodies = gen_bodies(epo, data_type, chunk_size=chunk_size)\n            self.log(f"  generated {len(bodies)} bodies: {[len(b) for b in bodies]}B")\n        for i, body in enumerate(bodies):\n            self.s.send_data(2, 1, body)\n            self.log(f"  -> chunk {i+1}/{len(bodies)} framing={body[:6].hex()} body={len(body)}B")\n            time.sleep(0.02)\n        if gnss_mode == \'always\':\n            self.send_gnss_set(force=True)\n        # Short non-blocking/announce-aware settle (never burn 12s per constellation)\n        self.drain_watch_cmds(timeout=post_wait, stop_on_announce=True)\n        self.log(f"[ OK ] {fname} pushed")\n        return True\n\n\ndef main():\n    ap = argparse.ArgumentParser()\n    ap.add_argument(\'address\')\n    ap.add_argument(\'--authkey\', default=os.environ.get(\'WATCH_AUTHKEY\',\'\'))\n    ap.add_argument(\'--channel\', type=int, default=5)\n    ap.add_argument(\'--only\', choices=[\'gps\', \'bds\', \'gal\'], default=None)\n    ap.add_argument(\'--force-prepare\', action=\'store_true\', help=\'(deprecated, now default)\')\n    ap.add_argument(\'--replay\', action=\'store_true\', help=\'replay capture bodies instead of generating framing\')\n    ap.add_argument(\'--lon\', type=float, default=DEFAULT_LON)\n    ap.add_argument(\'--lat\', type=float, default=DEFAULT_LAT)\n    args = ap.parse_args()\n\n    s = XiaomiSession(args.address, args.authkey, args.channel)\n    pusher = EphPusher(s, args.lon, args.lat)\n    try:\n        if not s.connect():\n            sys.exit(1)\n        if s.session_config() is None:\n            sys.exit(2)\n        if not s.authenticate():\n            sys.exit(3)\n        pusher.log("[AUTH OK] starting ephemeris push")\n\n        if args.only:\n            dt = {\'gps\': 1, \'bds\': 3, \'gal\': 5}[args.only]\n            ok = pusher.push_one(dt, replay=args.replay)\n            sys.exit(0 if ok else 4)\n\n        # Default: push all 3 constellations in fixed order (proven reliable;\n        # watch accepts prepare for each without needing announcements).\n        pushed = []\n        for idx, dt in enumerate((1, 3, 5)):\n            if pusher.push_one(dt, replay=args.replay):\n                pushed.append(dt)\n            if idx < 2:\n                time.sleep(0.25)\n        pusher.drain_watch_cmds(timeout=2.5)\n        pusher.log(f"\\n[DONE] pushed constellations data_types={pushed}")\n        sys.exit(0 if len(pushed) == 3 else 4)\n    finally:\n        s.close()\n\n\nif __name__ == \'__main__\':\n    main()'
_SRC['brdc2epo'] = '"""brdc2epo: generate Airoha AG3335 EPO from broadcast RINEX navigation.\n\nVerified directly against AG3335M firmware (gnss_demo.bin) & Dec 2026 official EPOs:\n  72-byte record = 18 LE u32 words W[0..17].\n  W[0] = (SVID<<24) | GPS_Hour  (hours since 1980-01-06 00:00 UTC)\n  Dynamic XOR mask on W[2..13] (sub_080d72e0):\n    b15 = W[15] & 0xff\n    mask = 0 if b15 == 0 else ((b15 << 22) | (((~b15 & 0xff) ^ svid) << 12) | ((~b15 & 0xff) << 1))\n  W[17] = XOR(W[0..16]) AFTER applying mask to W[2..13].\n  W[1..8], W[15], W[16] pack exact ICD parameters for GPS/GLO (AidEPO_G), GAL (AidEPO_E), BDS (AidEPO_C).\n\nPython 3.6+ compatible.\n"""\nimport argparse\nimport datetime\nimport math\nimport struct\nimport rinex_nav\n\nPI = math.pi\nGPS_EPOCH = datetime.datetime(1980, 1, 6)\nOMEGA_E = 7.2921151467e-5\nMU_GPS = 3.986005e14\nMU_GAL = 3.986004418e14\nMU_BDS = 3.986004418e14\nMU_GLO = 3.9860044e14\nMU = MU_GPS\n\nSLOTS = 56          # GPS 1-32 (slots 0-31) + GLO 65-88 (slots 32-55)\nEPOCHS = 12\nSTEP_H = 6\n\n_S31_MAX = (1 << 30) - 1\n\n\ndef gps_hour(dt):\n    return int((dt - GPS_EPOCH).total_seconds() // 3600)\n\n\ndef u32(v):\n    return int(round(v)) & 0xffffffff\n\n\ndef wrap_pi(x):\n    return (x + PI) % (2.0 * PI) - PI\n\n\ndef clamp_s(v, bits):\n    lo = -(1 << (bits - 1))\n    hi = (1 << (bits - 1)) - 1\n    iv = int(round(v))\n    if iv < lo:\n        iv = lo\n    elif iv > hi:\n        iv = hi\n    return iv & ((1 << bits) - 1)\n\n\ndef clamp_u(v, bits):\n    hi = (1 << bits) - 1\n    iv = int(round(v))\n    if iv < 0:\n        iv = 0\n    elif iv > hi:\n        iv = hi\n    return iv\n\n\ndef enc_ang(x):\n    return clamp_s(wrap_pi(x) / (2.0**-31 * PI), 32)\n\n\ndef enc_sqrtA(x):\n    return clamp_u(x * (2**19), 32)\n\n\ndef enc_e(x):\n    if not (0.0 <= x < 0.5):\n        raise ValueError(\'eccentricity out of range (need 0<=e<0.5): %r\' % (x,))\n    return clamp_u(x * (2**33), 32)\n\n\ndef epo_mask(w0, w15):\n    """Exact Airoha dynamic per-SVID XOR mask for W[2..13] (gnss_demo.bin 0x080d72e0)."""\n    b15 = w15 & 0xff\n    if b15 == 0:\n        return 0\n    svid = (w0 >> 24) & 0xff\n    inv = (~b15) & 0xff\n    return ((b15 << 22) | ((inv ^ svid) << 12) | (inv << 1)) & 0xffffffff\n\n\ndef decode_words(rec):\n    w = list(struct.unpack(\'<18I\', rec))\n    m = epo_mask(w[0], w[15])\n    return [w[k] ^ m if 2 <= k <= 13 else w[k] for k in range(18)]\n\n\ndef encode_words(w):\n    w = [x & 0xffffffff for x in w]\n    m = epo_mask(w[0], w[15])\n    for k in range(2, 14):\n        w[k] ^= m\n    x = 0\n    for v in w[:17]:\n        x ^= v\n    w[17] = x\n    return struct.pack(\'<18I\', *w)\n\n\ndef mean_motion(b, mu=MU_GPS):\n    a = b[\'sqrtA\'] ** 2\n    return math.sqrt(mu / (a**3)) + b[\'deltaN\']\n\n\ndef tk_of(toe_sec, tow):\n    tk = tow - toe_sec\n    if tk > 302400.0:\n        tk -= 604800.0\n    elif tk < -302400.0:\n        tk += 604800.0\n    return tk\n\n\ndef w1hi_counter(gh0):\n    """6-bit non-zero sequential batch ID placed at W1[23:18] (shifted left 2 into W1[31:16])."""\n    batch6 = 1 + ((gh0 // 6) % 63)\n    return (batch6 << 2) & 0xffff\n\n\ndef bds_iod_counter(gh0):\n    """8-bit non-zero batch ID placed at W1[31:24] for AidEPO_C."""\n    return 1 + ((gh0 // 6) % 255)\n\n\ndef is_healthy_kepler(b):\n    if b.get(\'SVhealth\', 0) != 0:\n        return False\n    e = b.get(\'e\', -1.0)\n    sqa = b.get(\'sqrtA\', 0.0)\n    return (0.0 <= e < 0.5) and (sqa > 1000.0)\n\n\ndef propagate_kepler(b, tow, mu=MU_GPS, is_bds=False):\n    """Propagate Keplerian orbital elements & clock from b[\'toe\'] to target week seconds."""\n    target_tow = (tow - 14.0) % 604800.0 if is_bds else tow\n    tk = tk_of(b[\'toe\'], target_tow)\n    a = b[\'sqrtA\'] ** 2\n    n = math.sqrt(mu / (a**3)) + b[\'deltaN\']\n    m0 = wrap_pi(b[\'M0\'] + n * tk)\n    # AidEPO_C evaluates Omega_k in GPST while BDS broadcast Omega0 is referenced to BDT (BDT = GPST - 14s).\n    om0 = wrap_pi(b[\'Omega0\'] + b[\'OmegaDot\'] * tk + (OMEGA_E * 14.0 if is_bds else 0.0))\n    i0 = b[\'i0\'] + b[\'IDOT\'] * tk\n    af0 = b[\'af0\'] + b[\'af1\'] * tk + b[\'af2\'] * tk * tk\n    af1 = b[\'af1\'] + 2.0 * b[\'af2\'] * tk\n    out = dict(b)\n    out[\'M0\'] = m0\n    out[\'Omega0\'] = om0\n    out[\'i0\'] = i0\n    out[\'af0\'] = af0\n    out[\'af1\'] = af1\n    return out\n\n\ndef _rk4_glo(b, dt_s):\n    x, y, z = b[\'X\'] * 1e3, b[\'Y\'] * 1e3, b[\'Z\'] * 1e3\n    vx, vy, vz = b[\'Xdot\'] * 1e3, b[\'Ydot\'] * 1e3, b[\'Zdot\'] * 1e3\n    ax_ls, ay_ls, az_ls = b[\'Xacc\'] * 1e3, b[\'Yacc\'] * 1e3, b[\'Zacc\'] * 1e3\n    we = 7.292115e-5\n    ae = 6378136.0\n    j20 = 1.0826257e-3\n\n    def deriv(st):\n        px, py, pz, ux, uy, uz = st\n        r2 = px * px + py * py + pz * pz\n        r1 = math.sqrt(r2)\n        r3 = r2 * r1\n        r5 = r3 * r2\n        c = 1.5 * j20 * MU_GLO * ae * ae / r5\n        g = -MU_GLO / r3\n        f = 5.0 * pz * pz / r2\n        ax = g * px + c * px * (1.0 - f) + we * we * px + 2.0 * we * uy + ax_ls\n        ay = g * py + c * py * (1.0 - f) + we * we * py - 2.0 * we * ux + ay_ls\n        az = g * pz + c * pz * (3.0 - f) + az_ls\n        return (ux, uy, uz, ax, ay, az)\n\n    s = [x, y, z, vx, vy, vz]\n    if abs(dt_s) < 1e-6:\n        return s\n    steps = max(1, int(math.ceil(abs(dt_s) / 30.0)))\n    h = dt_s / steps\n    for _ in range(steps):\n        k1 = deriv(s)\n        k2 = deriv([s[i] + 0.5 * h * k1[i] for i in range(6)])\n        k3 = deriv([s[i] + 0.5 * h * k2[i] for i in range(6)])\n        k4 = deriv([s[i] + h * k3[i] for i in range(6)])\n        s = [s[i] + h * (k1[i] + 2.0 * k2[i] + 2.0 * k3[i] + k4[i]) / 6.0 for i in range(6)]\n    return s\n\n\ndef _glo_state_to_kep(b, gpst_dt, week_sec):\n    we = 7.292115e-5\n    x, y, z, vx, vy, vz = _rk4_glo(b, 0.0)\n    vix = vx - we * y\n    viy = vy + we * x\n    viz = vz\n    r = math.sqrt(x * x + y * y + z * z)\n    v2 = vix * vix + viy * viy + viz * viz\n    rv = x * vix + y * viy + z * viz\n    hx = y * viz - z * viy\n    hy = z * vix - x * viz\n    hz = x * viy - y * vix\n    h = math.sqrt(hx * hx + hy * hy + hz * hz)\n    c1 = v2 - MU_GLO / r\n    ex = (c1 * x - rv * vix) / MU_GLO\n    ey = (c1 * y - rv * viy) / MU_GLO\n    ez = (c1 * z - rv * viz) / MU_GLO\n    e = math.sqrt(ex * ex + ey * ey + ez * ez)\n    if e >= 0.45:\n        raise ValueError(\'GLO eccentricity out of range: %r\' % (e,))\n    energy = v2 / 2.0 - MU_GLO / r\n    a = -MU_GLO / (2.0 * energy)\n    sqrt_a = math.sqrt(a)\n    i0 = math.acos(max(-1.0, min(1.0, hz / h)))\n    nx, ny = -hy, hx\n    nmag = math.sqrt(nx * nx + ny * ny)\n    om_ecef = math.atan2(ny, nx) if nmag > 1e-12 else 0.0\n    om0 = wrap_pi(om_ecef + OMEGA_E * week_sec)\n    if nmag > 1e-12 and e > 1e-12:\n        w = math.acos(max(-1.0, min(1.0, (nx * ex + ny * ey) / (nmag * e))))\n        if ez < 0:\n            w = 2.0 * PI - w\n        w = wrap_pi(w)\n    else:\n        w = 0.0\n    if e > 1e-12:\n        nu = math.acos(max(-1.0, min(1.0, (ex * x + ey * y + ez * z) / (e * r))))\n        if rv < 0:\n            nu = 2.0 * PI - nu\n    else:\n        nu = 0.0\n    ea = 2.0 * math.atan2(math.sqrt(1.0 - e) * math.sin(nu / 2.0), math.sqrt(1.0 + e) * math.cos(nu / 2.0))\n    m0 = wrap_pi(ea - e * math.sin(ea))\n    ae = 6378136.0\n    j2 = 1.0826257e-3\n    n_orb = math.sqrt(MU_GLO / (a**3))\n    od = -1.5 * n_orb * j2 * ((ae / a) ** 2) * math.cos(i0) / ((1.0 - e * e) ** 2)\n    return dict(sqrtA=sqrt_a, e=e, i0=i0, Omega0=om0, omega=w, M0=m0,\n                OmegaDot=od, IDOT=0.0, deltaN=0.0, Crs=0.0, Crc=0.0,\n                Cuc=0.0, Cus=0.0, Cic=0.0, Cis=0.0, af0=b[\'af0\'], af1=b[\'af1\'])\n\n\ndef fit_glo_mean(recs):\n    """Fit mean Keplerian parameters from recent healthy GLONASS PZ-90 epochs."""\n    good = [r for r in recs if r.get(\'health\', 0) == 0 and (r[\'X\']**2 + r[\'Y\']**2 + r[\'Z\']**2) > 1.0]\n    if not good:\n        return None\n    good.sort(key=lambda r: r[\'epoch\'])\n    latest = good[-1][\'epoch\']\n    # Two full GLONASS orbits (~22.5h) cancels J2 short-period variation\n    win = [r for r in good if (latest - r[\'epoch\']).total_seconds() <= 23.0 * 3600]\n    if not win:\n        win = good\n    t_ref_gpst = win[-1][\'epoch\'] + datetime.timedelta(seconds=18)\n    ts, oms, exs, eys, sqas, i0s, ks = [], [], [], [], [], [], []\n    for b in win:\n        gpst_dt = b[\'epoch\'] + datetime.timedelta(seconds=18)\n        ws_b = (gpst_dt - GPS_EPOCH).total_seconds() % 604800.0\n        try:\n            k = _glo_state_to_kep(b, gpst_dt, ws_b)\n        except Exception:\n            continue\n        ts.append((gpst_dt - t_ref_gpst).total_seconds())\n        sqas.append(k[\'sqrtA\'])\n        i0s.append(k[\'i0\'])\n        exs.append(k[\'e\'] * math.cos(k[\'omega\']))\n        eys.append(k[\'e\'] * math.sin(k[\'omega\']))\n        oms.append(k[\'Omega0\'])\n        ks.append(k)\n    if not ks:\n        return None\n    sqa_m = sum(sqas) / len(sqas)\n    i0_m = sum(i0s) / len(i0s)\n    ex_m = sum(exs) / len(exs)\n    ey_m = sum(eys) / len(eys)\n    e_m = math.hypot(ex_m, ey_m)\n    if e_m >= 0.45:\n        return None\n    w_m = math.atan2(ey_m, ex_m)\n    m_vals = []\n    for k in ks:\n        ek = k[\'M0\']\n        for _ in range(6):\n            ek = k[\'M0\'] + k[\'e\'] * math.sin(ek)\n        nu_k = math.atan2(math.sqrt(max(0.0, 1.0 - k[\'e\']**2)) * math.sin(ek), math.cos(ek) - k[\'e\'])\n        nu_m = wrap_pi(nu_k + k[\'omega\'] - w_m)\n        ea_m = 2.0 * math.atan2(math.sqrt(max(1e-9, 1.0 - e_m)) * math.sin(nu_m / 2.0),\n                                math.sqrt(1.0 + e_m) * math.cos(nu_m / 2.0))\n        m_vals.append(wrap_pi(ea_m - e_m * math.sin(ea_m)))\n    n_init = math.sqrt(MU_GPS / (sqa_m ** 6))\n    span_h = (ts[-1] - ts[0]) / 3600.0 if len(ts) >= 2 else 0.0\n    if len(ts) >= 10 and span_h >= 8.0:\n        ms_u = [m_vals[0]]\n        om_u = [oms[0]]\n        for j in range(1, len(ts)):\n            dtj = ts[j] - ts[j - 1]\n            dm_exp = n_init * dtj\n            ms_u.append(ms_u[-1] + wrap_pi(m_vals[j] - m_vals[j - 1] - dm_exp) + dm_exp)\n            om_u.append(om_u[-1] + wrap_pi(oms[j] - oms[j - 1]))\n\n        def linreg(xs, ys):\n            n_ = len(xs)\n            mx = sum(xs) / n_\n            my = sum(ys) / n_\n            sxx = sum((x - mx) ** 2 for x in xs)\n            if sxx < 1e-9:\n                return my, None\n            sl = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx\n            return my - sl * mx, sl\n\n        m0_ref, n_eff = linreg(ts, ms_u)\n        om0_ref, od_eff = linreg(ts, om_u)\n        if n_eff is None or n_eff <= 0:\n            n_eff = math.sqrt(MU_GPS / (sqa_m**6))\n            od_eff = ks[-1][\'OmegaDot\']\n        else:\n            sqa_m = (MU_GPS / (n_eff**2)) ** (1.0 / 6.0)\n    else:\n        m0_ref = m_vals[-1]\n        om0_ref = oms[-1]\n        od_eff = ks[-1][\'OmegaDot\']\n    b_last = win[-1]\n    return dict(t_ref=t_ref_gpst, sqrtA=sqa_m, e=e_m, i0=i0_m, Omega0=om0_ref,\n                omega=w_m, M0=m0_ref, OmegaDot=od_eff, IDOT=0.0, deltaN=0.0,\n                Crs=0.0, Crc=0.0, Cuc=0.0, Cus=0.0, Cic=0.0, Cis=0.0,\n                af0=b_last[\'af0\'], af1=b_last[\'af1\'])\n\n\ndef propagate_glo_fit(fit, target_dt):\n    tk = (target_dt - fit[\'t_ref\']).total_seconds()\n    n_eff = math.sqrt(MU_GPS / (fit[\'sqrtA\']**6))\n    out = dict(fit)\n    out[\'M0\'] = wrap_pi(fit[\'M0\'] + n_eff * tk)\n    out[\'Omega0\'] = wrap_pi(fit[\'Omega0\'] + fit[\'OmegaDot\'] * tk)\n    out[\'af0\'] = fit[\'af0\'] + fit[\'af1\'] * tk\n    return out\n\n\ndef set_time_fields(w, week_sec, w1hi):\n    t16 = (int(week_sec) // 16) & 0xffff\n    w[1] = (w[1] & 0xffff) | ((w1hi & 0xffff) << 16)\n    w[2] = (w[2] & 0xffff) | (t16 << 16)\n    w[5] = (w[5] & 0xffff) | (t16 << 16)\n\n\ndef _pack_16_16(hi_val, lo_val):\n    return ((hi_val & 0xffff) << 16) | (lo_val & 0xffff)\n\n\ndef _build_gr_or_gal_common(svid, gh, ep_idx, k, week_sec, w1hi, is_gal=False, w16_val=0x00020015):\n    t16 = (int(week_sec) // 16) & 0xffff\n    w = [0] * 18\n    w[0] = u32((svid << 24) | (gh & 0xffffff))\n    w[1] = ((w1hi & 0xffff) << 16) | clamp_s(k[\'IDOT\'] / (2.0**-43 * PI), 14)\n    w2_lo = 0 if is_gal else clamp_s(k[\'af1\'] / 2.0**-43, 16)\n    w[2] = (t16 << 16) | w2_lo\n    w[3] = _pack_16_16(clamp_s(k[\'Crs\'] / 2.0**-5, 16), clamp_s(k[\'deltaN\'] / (2.0**-43 * PI), 16))\n    w[4] = _pack_16_16(clamp_s(k[\'Cuc\'] / 2.0**-29, 16), clamp_s(k[\'Cus\'] / 2.0**-29, 16))\n    w[5] = (t16 << 16) | clamp_s(k[\'Cic\'] / 2.0**-29, 16)\n    w[6] = _pack_16_16(clamp_s(k[\'Cis\'] / 2.0**-29, 16), clamp_s(k[\'Crc\'] / 2.0**-5, 16))\n    if is_gal:\n        w[7] = 0x80000000 | clamp_s(k[\'af0\'] / 2.0**-34, 31)\n        w[15] = (clamp_s(k[\'af1\'] / 2.0**-46, 21) << 8) | 0x1c\n    else:\n        w[7] = 0x80000000 | clamp_s(k[\'af0\'] / 2.0**-31, 22)\n        w[15] = 0x0000001c\n    w[8] = ((ep_idx & 0xff) << 24) | clamp_s(k[\'OmegaDot\'] / (2.0**-43 * PI), 24)\n    w[9] = enc_ang(k[\'M0\'])\n    w[10] = enc_e(k[\'e\'])\n    w[11] = enc_sqrtA(k[\'sqrtA\'])\n    w[12] = enc_ang(k[\'Omega0\'])\n    w[13] = enc_ang(k[\'i0\'])\n    w[14] = enc_ang(k[\'omega\'])\n    w[16] = w16_val\n    return w\n\n\ndef build_empty_gr_gal(svid, gh, ep_idx, w1hi):\n    w = [0] * 18\n    w[0] = u32((svid << 24) | (gh & 0xffffff))\n    w[1] = (w1hi & 0xffff) << 16\n    w[8] = (ep_idx & 0xff) << 24\n    w[15] = 0x4000001c\n    w[16] = 0xffff0015\n    return w\n\n\ndef build_gr_record(svid, gh, ep_idx, k, week_sec, w1hi, w16_val=0x00020015):\n    return _build_gr_or_gal_common(svid, gh, ep_idx, k, week_sec, w1hi, is_gal=False, w16_val=w16_val)\n\n\ndef build_gal_record(svid, gh, ep_idx, k, week_sec, w1hi):\n    return _build_gr_or_gal_common(svid, gh, ep_idx, k, week_sec, w1hi, is_gal=True, w16_val=0x00020015)\n\n\ndef build_bds_record(svid, gh, ep_idx, k, week_sec, bds_iod):\n    t8 = (int(week_sec) // 8) & 0x1ffff\n    dn16 = clamp_s(k[\'deltaN\'] / (2.0**-43 * PI), 16)\n    cuc18 = clamp_s(k[\'Cuc\'] / 2.0**-31, 18)\n    cus18 = clamp_s(k[\'Cus\'] / 2.0**-31, 18)\n    af0_24 = clamp_s(k[\'af0\'] / 2.0**-33, 24)\n    af1_22 = clamp_s(k[\'af1\'] / 2.0**-50, 22)\n    crs18 = clamp_s(k[\'Crs\'] / 2.0**-6, 18)\n    cic18 = clamp_s(k[\'Cic\'] / 2.0**-31, 18)\n    cis18 = clamp_s(k[\'Cis\'] / 2.0**-31, 18)\n    crc18 = clamp_s(k[\'Crc\'] / 2.0**-6, 18)\n    idot14 = clamp_s(k[\'IDOT\'] / (2.0**-43 * PI), 14)\n\n    w = [0] * 18\n    w[0] = u32((svid << 24) | (gh & 0xffffff))\n    w[1] = ((bds_iod & 0xff) << 24) | (dn16 << 4) | ((cuc18 >> 14) & 0xf)\n    w[2] = ((cuc18 & 0x3fff) << 18) | cus18\n    w[3] = (af0_24 << 8) | ((af1_22 >> 14) & 0xff)\n    w[4] = ((af1_22 & 0x3fff) << 18) | crs18\n    w[5] = (cic18 << 4) | ((cis18 >> 14) & 0xf)\n    w[6] = ((cis18 & 0x3fff) << 18) | crc18\n    w[7] = 0x80000000 | (t8 << 14) | idot14\n    w[8] = ((ep_idx & 0xff) << 24) | clamp_s(k[\'OmegaDot\'] / (2.0**-43 * PI), 24)\n    w[9] = enc_ang(k[\'M0\'])\n    w[10] = enc_e(k[\'e\'])\n    w[11] = enc_sqrtA(k[\'sqrtA\'])\n    w[12] = enc_ang(k[\'Omega0\'])\n    w[13] = enc_ang(k[\'i0\'])\n    w[14] = enc_ang(k[\'omega\'])\n    w[15] = 0x00015c1c\n    w[16] = t8 << 14\n    return w\n\n\ndef build_empty_bds(svid, gh, ep_idx, bds_iod):\n    w = [0] * 18\n    w[0] = u32((svid << 24) | (gh & 0xffffff))\n    w[1] = (bds_iod & 0xff) << 24\n    w[5] = 0x00400000\n    w[8] = (ep_idx & 0xff) << 24\n    w[15] = 0xffff5c1c\n    return w\n\n\ndef build_gps_record(prn, gh, b, M0, template_words, week_sec, w1hi, ep_idx=0):\n    """Legacy-compatible wrapper constructing a full GPS AidEPO_G record."""\n    k = dict(b, M0=M0)\n    return build_gr_record(prn, gh, ep_idx, k, week_sec, w1hi)\n\n\ndef _parse_iso(s):\n    s = s.strip().replace(\' \', \'T\')[:19]\n    if len(s) == 16:\n        s += \':00\'\n    return datetime.datetime.strptime(s, \'%Y-%m-%dT%H:%M:%S\')\n\n\ndef generate(brdc_path, template_path, start_dt, out_path):\n    bcast = rinex_nav.parse_rinex_nav(brdc_path)\n    tmpl = open(template_path, \'rb\').read()\n    tmpl_words = [decode_words(tmpl[s * 72:(s + 1) * 72]) for s in range(SLOTS)]\n    glo_fits = {}\n    for s in range(32, SLOTS):\n        prn = s + 1  # slot 32 -> R01..R24\n        recs = bcast.get(\'R%02d\' % (prn - 32,))\n        if recs:\n            glo_fits[s] = fit_glo_mean(recs)\n\n    gh0 = gps_hour(start_dt)\n    w1hi = w1hi_counter(gh0)\n    out = bytearray()\n    used_g = 0\n    used_r = 0\n    for ep in range(EPOCHS):\n        gh = gh0 + ep * STEP_H\n        dt = start_dt + datetime.timedelta(hours=ep * STEP_H)\n        gps_sec = (dt - GPS_EPOCH).total_seconds()\n        tow = gps_sec % 604800.0\n        week_sec = int(gps_sec) % 604800\n        for slot in range(SLOTS):\n            if slot < 32:\n                prn = slot + 1\n                g = [r for r in bcast.get(\'G%02d\' % prn, []) if is_healthy_kepler(r)]\n                if g:\n                    b = min(g, key=lambda r: abs(tk_of(r[\'toe\'], tow)))\n                    k = propagate_kepler(b, tow, MU_GPS, is_bds=False)\n                    w = build_gr_record(prn, gh, ep, k, week_sec, w1hi, 0x00020015)\n                    used_g += 1\n                else:\n                    w = build_empty_gr_gal(prn, gh, ep, w1hi)\n            else:\n                svid = slot + 33  # 65..88\n                fit = glo_fits.get(slot)\n                if fit:\n                    k = propagate_glo_fit(fit, dt)\n                    tw16 = tmpl_words[slot][16] & 0xffff\n                    w16 = 0x00020000 | (tw16 if tw16 else 0x0015)\n                    w = build_gr_record(svid, gh, ep, k, week_sec, w1hi, w16)\n                    used_r += 1\n                else:\n                    w = build_empty_gr_gal(svid, gh, ep, w1hi)\n            out += encode_words(w)\n\n    with open(out_path, \'wb\') as f:\n        f.write(out)\n    ok = 0\n    for i in range(len(out) // 72):\n        w = struct.unpack_from(\'<18I\', out, i * 72)\n        x = 0\n        for v in w[:17]:\n            x ^= v\n        if x == w[17]:\n            ok += 1\n    print(\'wrote %s: %d bytes, %d epochs x %d slots, GPS=%d GLO=%d XOR=%d/%d\'\n          % (out_path, len(out), EPOCHS, SLOTS, used_g, used_r, ok, len(out) // 72))\n    return out_path\n\n\nif __name__ == \'__main__\':\n    ap = argparse.ArgumentParser()\n    ap.add_argument(\'--brdc\', required=True)\n    ap.add_argument(\'--template\', required=True)\n    ap.add_argument(\'--start\', default=\'2026-12-30T00:00:00\')\n    ap.add_argument(\'--out\', default=\'epo_gr_new.dat\')\n    a = ap.parse_args()\n    generate(a.brdc, a.template, _parse_iso(a.start), a.out)\n'
_SRC['generate_multi'] = '"""generate_multi: generate fresh Galileo and BeiDou Airoha EPO files from RINEX NAV.\n\nVerified directly against AG3335M firmware (gnss_demo.bin AidEPO_E / AidEPO_C) & Dec 2026 captures:\n  - GAL: header svid=0xfe + 12 epochs x 28 slots (24264B); W2hi=W5hi=week_sec//16 (NO +96s offset);\n         af0 (31b * 2^-34) in W7[30:0], af1 (21b * 2^-46) in W15[28:8], W1hi=batch6<<2.\n  - BDS: header svid=0xff (with W1/W4 slot bitmask, W5=gen hour) + 12 epochs x 32 slots (27720B);\n         AidEPO_C 16/18/22/24-bit packing in W1..W7, W7[30:14]=W16[30:14]=week_sec//8, W1hi=bds_iod<<8,\n         Om0 includes +OMEGA_E*14 rad to convert BDT reference to GPST reference evaluated by firmware.\n\nPython 3.6+ compatible.\n"""\nimport datetime\nimport struct\nimport sys\nimport rinex_nav\nfrom brdc2epo import (\n    GPS_EPOCH, MU_GAL, MU_BDS, gps_hour, encode_words, decode_words,\n    tk_of, w1hi_counter, bds_iod_counter, is_healthy_kepler, propagate_kepler,\n    build_gal_record, build_bds_record, build_empty_gr_gal, build_empty_bds, _parse_iso,\n)\n\nSTEP_H = 6\nEPOCHS = 12\n\n\ndef _make_header(tmpl_hdr_rec, mode, gh_gen):\n    """Build 72-byte 0xfe (GAL) or 0xff (BDS) header from template, updating W5 generation hour & W17 XOR."""\n    w = decode_words(tmpl_hdr_rec)\n    if mode == \'bds\':\n        w[5] = gh_gen & 0xffffff\n    return encode_words(w)\n\n\ndef gen_constellation(brdc_path, template_path, out_path, start_dt, prefix, svid_off, mode):\n    bcast = rinex_nav.parse_rinex_nav(brdc_path)\n    tmpl = open(template_path, \'rb\').read()\n    nrec = len(tmpl) // 72\n    nslot = (nrec - 1) // EPOCHS\n    svids = [struct.unpack_from(\'<I\', tmpl, (1 + s) * 72)[0] >> 24 for s in range(nslot)]\n\n    gh0 = gps_hour(start_dt)\n    now_gh = gps_hour(datetime.datetime.utcnow())\n    gh_gen = now_gh if gh0 <= now_gh < gh0 + EPOCHS * STEP_H else gh0\n    header = _make_header(tmpl[0:72], mode, gh_gen)\n\n    w1hi_gal = w1hi_counter(gh0)\n    bds_iod = bds_iod_counter(gh0)\n    mu = MU_BDS if mode == \'bds\' else MU_GAL\n    is_bds = (mode == \'bds\')\n\n    out = bytearray(header)\n    used = 0\n    for ep in range(EPOCHS):\n        gh = gh0 + ep * STEP_H\n        dt = start_dt + datetime.timedelta(hours=ep * STEP_H)\n        gps_sec = (dt - GPS_EPOCH).total_seconds()\n        tow = gps_sec % 604800.0\n        week_sec = int(gps_sec) % 604800\n        tow_cmp = (tow - 14.0) % 604800.0 if is_bds else tow\n\n        for s in range(nslot):\n            svid = svids[s]\n            prn_b = svid - svid_off\n            recs = [r for r in bcast.get(\'%s%02d\' % (prefix, prn_b), []) if is_healthy_kepler(r)]\n            if recs:\n                b = min(recs, key=lambda r: abs(tk_of(r[\'toe\'], tow_cmp)))\n                k = propagate_kepler(b, tow, mu, is_bds=is_bds)\n                if is_bds:\n                    w = build_bds_record(svid, gh, ep, k, week_sec, bds_iod)\n                else:\n                    w = build_gal_record(svid, gh, ep, k, week_sec, w1hi_gal)\n                used += 1\n            else:\n                if is_bds:\n                    w = build_empty_bds(svid, gh, ep, bds_iod)\n                else:\n                    w = build_empty_gr_gal(svid, gh, ep, w1hi_gal)\n            out += encode_words(w)\n\n    with open(out_path, \'wb\') as f:\n        f.write(out)\n\n    ok = 0\n    total = len(out) // 72\n    for i in range(total):\n        w = struct.unpack_from(\'<18I\', out, i * 72)\n        x = 0\n        for v in w[:17]:\n            x ^= v\n        if x == w[17]:\n            ok += 1\n    print(\'%s: %dB %drec nslot=%d refreshed=%d XOR=%d/%d mode=%s\'\n          % (out_path, len(out), total, nslot, used, ok, total, mode))\n    return out_path\n\n\nif __name__ == \'__main__\':\n    brdc = sys.argv[1]\n    start = _parse_iso(sys.argv[2])\n    tmpl_gal = sys.argv[3]\n    tmpl_bds = sys.argv[4]\n    gen_constellation(brdc, tmpl_gal, \'epo_gal_fresh.dat\', start, \'E\', 100, \'gal\')\n    gen_constellation(brdc, tmpl_bds, \'epo_bds_fresh.dat\', start, \'C\', 200, \'bds\')\n'
_SRC['astrobox_authkey'] = '#!/usr/bin/env python3\n"""\nastrobox_authkey.py — 从 AstroBox 本地存储提取手表 authkey（明文）。\n\nAstroBox (Tauri/WebView2) 把已绑定设备存在前端 localStorage 的 leveldb 里，\n键名 CONNECTED_DEVICE，值是设备 JSON 数组，含明文 authkey：\n  %LOCALAPPDATA%/moe.astralsight.astrobox/EBWebView/Default/Local Storage/leveldb/*.ldb|*.log\n\n用法:\n  python astrobox_authkey.py                 # 列出所有设备 + authkey\n  python astrobox_authkey.py --mac <MAC>              # 取指定设备 authkey\n  python astrobox_authkey.py --json          # 输出完整设备 JSON\n"""\nimport argparse\nimport glob\nimport json\nimport os\nimport re\nimport sys\n\n\ndef astrobox_leveldb_dirs():\n    local = os.environ.get("LOCALAPPDATA", "")\n    appdata = os.environ.get("APPDATA", "")\n    cands = []\n    for base in (local, appdata):\n        if not base:\n            continue\n        for ident in ("moe.astralsight.astrobox", "AstroBox"):\n            p = os.path.join(base, ident, "EBWebView", "Default", "Local Storage", "leveldb")\n            if os.path.isdir(p):\n                cands.append(p)\n    return cands\n\n\ndef _extract_json_arrays(blob):\n    """从 leveldb 原始字节里找所有 \'[{\' 开头的 JSON 数组，括号配平提取。"""\n    out = []\n    for m in re.finditer(rb\'\\[\\{\', blob):\n        start = m.start()\n        depth = 0\n        in_str = False\n        esc = False\n        for i in range(start, min(len(blob), start + 200000)):\n            c = blob[i]\n            if in_str:\n                if esc:\n                    esc = False\n                elif c == 0x5C:  # backslash\n                    esc = True\n                elif c == 0x22:  # quote\n                    in_str = False\n                continue\n            if c == 0x22:\n                in_str = True\n            elif c == 0x5B:  # [\n                depth += 1\n            elif c == 0x5D:  # ]\n                depth -= 1\n                if depth == 0:\n                    raw = blob[start:i + 1]\n                    try:\n                        out.append(json.loads(raw.decode("utf-8")))\n                    except Exception:\n                        pass\n                    break\n    return out\n\n\n_ADDR = re.compile(rb\'"addr"\\s*:\\s*"([0-9A-Fa-f:]{17})"\')\n_KEY = re.compile(rb\'"authkey"\\s*:\\s*"([0-9a-fA-F]{32})"\')\n_NAME = re.compile(rb\'"name"\\s*:\\s*"([^"]{0,60})"\')\n_MODEL = re.compile(rb\'"model"\\s*:\\s*"([^"]{0,40})"\')\n_CTYPE = re.compile(rb\'"connectType"\\s*:\\s*"([^"]{0,10})"\')\n_SAR = re.compile(rb\'"sarVersion"\\s*:\\s*(\\d+)\')\n\n\ndef read_devices():\n    """leveldb .ldb 含 Snappy/块结构，JSON 可能被二进制截断；\n    用正则按 addr→authkey 顺序配对提取（最稳）。"""\n    devices = {}\n    for d in astrobox_leveldb_dirs():\n        files = sorted(glob.glob(os.path.join(d, "*.ldb")) + glob.glob(os.path.join(d, "*.log")))\n        for f in files:\n            try:\n                blob = open(f, "rb").read()\n            except Exception:\n                continue\n            if b"authkey" not in blob:\n                continue\n            addrs = list(_ADDR.finditer(blob))\n            keys = list(_KEY.finditer(blob))\n            for am in addrs:\n                # 找该 addr 之后最近的 authkey\n                nxt = [k for k in keys if k.start() > am.start()]\n                if not nxt:\n                    continue\n                km = nxt[0]\n                addr = am.group(1).decode().upper()\n                authkey = km.group(1).decode().lower()\n                win = blob[am.start():km.end() + 200]\n                def grab(rx):\n                    m = rx.search(win)\n                    return m.group(1).decode("utf-8", "replace").strip() if m else None\n                dev = {\n                    "addr": addr,\n                    "authkey": authkey,\n                    "name": grab(_NAME),\n                    "model": grab(_MODEL),\n                    "connectType": grab(_CTYPE),\n                }\n                sm = _SAR.search(win)\n                if sm:\n                    dev["sarVersion"] = int(sm.group(1))\n                devices[addr] = dev\n    return list(devices.values())\n\n\ndef get_authkey(mac=None):\n    devs = read_devices()\n    if mac:\n        mac = mac.upper()\n        for d in devs:\n            if d["addr"].upper() == mac:\n                return d.get("authkey")\n        return None\n    return devs\n\n\ndef main():\n    ap = argparse.ArgumentParser()\n    ap.add_argument("--mac", help="取指定 MAC 的 authkey")\n    ap.add_argument("--json", action="store_true", help="输出完整设备 JSON")\n    args = ap.parse_args()\n\n    devs = read_devices()\n    if not devs:\n        print("[!] 未在 AstroBox localStorage 找到设备 authkey。")\n        print("    搜索路径:", astrobox_leveldb_dirs())\n        sys.exit(1)\n\n    if args.mac:\n        key = get_authkey(args.mac)\n        if key:\n            print(key)\n        else:\n            print(f"[!] 未找到 MAC {args.mac}")\n            sys.exit(1)\n        return\n\n    if args.json:\n        print(json.dumps(devs, ensure_ascii=False, indent=2))\n        return\n\n    for d in devs:\n        print(f"addr      : {d.get(\'addr\')}")\n        print(f"name      : {d.get(\'name\', \'\').strip()}")\n        print(f"kind      : {d.get(\'kind\')}")\n        print(f"authkey   : {d.get(\'authkey\')}")\n        print(f"connect   : {d.get(\'connectType\')}  sarVersion={d.get(\'sarVersion\')}")\n        print(f"model     : {d.get(\'model\')}")\n        print(f"connected : {d.get(\'connected\')}")\n        print("-" * 50)\n\n\nif __name__ == "__main__":\n    main()\n'
_SRC['geo_lookup'] = '#!/usr/bin/env python3\n"""\ngeo_lookup.py — Windows 硬件定位 / IP 自动定位 + 可选手动地区选择\n================================================================\n用于给 type16 sub2 (GnssSetTimeLocation) 提供经纬度。定位不准会导致\n手表首次定位(TTFF)变慢。\n\n优先级:\n  1) 命令行 --lon/--lat 或 --region lon,lat\n  2) --region <预设名>            (见 REGIONS)\n  3) 环境变量 EPO_LON / EPO_LAT\n  4) Windows WinRT Geolocator (绕过代理/VPN 真实出口偏差)\n  5) IP 自动检测 (若本地为东八区但 IP 在海外, 视作代理出口并跳过)\n  6) 本地最近一次成功定位缓存 (~/.epo_location.json)\n  7) 兜底 DEFAULT_LON/DEFAULT_LAT (0,0) — 会提示用户手动指定\n\nIP 源 (按顺序, 第一个成功的胜出):\n  https://sxsznb.cn/ip        自建, 输出中文字段, 统一格式\n  https://ipinfo.io/json      免 key, IPv4/IPv6 都支持\n  https://ipwho.is/           备选\n"""\nimport os, sys, json, time, datetime, subprocess, urllib.request, urllib.error\n\nDEFAULT_LON = float(os.environ.get(\'EPO_LON\', \'0\') or 0)\nDEFAULT_LAT = float(os.environ.get(\'EPO_LAT\', \'0\') or 0)\nCACHE_FILE = os.path.join(os.path.expanduser(\'~\'), \'.epo_location.json\')\n\n# 常用地区预设: name -> (lon, lat, 中文名)\nREGIONS = {\n    \'chengdu\':    (104.0667, 30.6667, \'四川成都\'),\n    \'sichuan\':    (104.0667, 30.6667, \'四川成都\'),\n    \'beijing\':    (116.4074, 39.9042, \'北京\'),\n    \'shanghai\':   (121.4737, 31.2304, \'上海\'),\n    \'guangzhou\':  (113.2644, 23.1291, \'广东广州\'),\n    \'shenzhen\':   (114.0579, 22.5431, \'广东深圳\'),\n    \'hangzhou\':   (120.1551, 30.2741, \'浙江杭州\'),\n    \'nanjing\':    (118.7969, 32.0603, \'江苏南京\'),\n    \'wuhan\':      (114.3055, 30.5928, \'湖北武汉\'),\n    \'xian\':       (108.9398, 34.3416, \'陕西西安\'),\n    \'chongqing\':  (106.5516, 29.5630, \'重庆\'),\n    \'tianjin\':    (117.1901, 39.1256, \'天津\'),\n    \'qingdao\':    (120.3826, 36.0671, \'山东青岛\'),\n    \'zhengzhou\':  (113.6254, 34.7466, \'河南郑州\'),\n    \'changsha\':   (112.9388, 28.2282, \'湖南长沙\'),\n    \'hefei\':      (117.2272, 31.8206, \'安徽合肥\'),\n    \'jinan\':      (117.1205, 36.6512, \'山东济南\'),\n    \'shenyang\':   (123.4315, 41.8057, \'辽宁沈阳\'),\n    \'harbin\':     (126.5350, 45.8038, \'黑龙江哈尔滨\'),\n    \'kunming\':    (102.8329, 24.8801, \'云南昆明\'),\n    \'guiyang\':    (106.6302, 26.6477, \'贵州贵阳\'),\n    \'lhasa\':      (91.1409, 29.6456, \'西藏拉萨\'),\n    \'urumqi\':     (87.6168, 43.8256, \'新疆乌鲁木齐\'),\n    \'xining\':     (101.7782, 36.6171, \'青海西宁\'),\n    \'yinchuan\':   (106.2309, 38.4872, \'宁夏银川\'),\n    \'hohhot\':     (111.7519, 40.8414, \'内蒙古呼和浩特\'),\n    \'taiyuan\':    (112.5489, 37.8706, \'山西太原\'),\n    \'shijiazhuang\': (114.5149, 38.0428, \'河北石家庄\'),\n    \'fuzhou\':     (119.2965, 26.0745, \'福建福州\'),\n    \'nanchang\':   (115.8581, 28.6820, \'江西南昌\'),\n    \'nanning\':    (108.3665, 22.8170, \'广西南宁\'),\n    \'haikou\':     (110.1999, 20.0442, \'海南海口\'),\n    \'suzhou\':     (120.5853, 31.2989, \'江苏苏州\'),\n    \'ningbo\':     (121.5497, 29.8683, \'浙江宁波\'),\n    \'wenzhou\':    (120.6994, 27.9944, \'浙江温州\'),\n    \'dongguan\':   (113.7518, 23.0207, \'广东东莞\'),\n    \'foshan\':     (113.1220, 23.0288, \'广东佛山\'),\n}\n\n# 自建 API 优先 (统一中文格式), 其次 ipinfo.io / ipwho.is\nIP_SOURCES = [\n    \'https://sxsznb.cn/ip\',\n    \'https://ipinfo.io/json\',\n    \'https://ipwho.is/\',\n]\n\n\ndef _fetch_json(url, timeout=4.5):\n    req = urllib.request.Request(url, headers={\n        \'User-Agent\': \'Mozilla/5.0 (Windows NT 10.0; Win64; x64)\',\n        \'Accept\': \'application/json\',\n    })\n    with urllib.request.urlopen(req, timeout=timeout) as r:\n        return json.loads(r.read().decode(\'utf-8\', \'replace\'))\n\n\ndef _is_china_tz():\n    try:\n        off = datetime.datetime.now(datetime.timezone.utc).astimezone().utcoffset()\n        return off is not None and abs(off.total_seconds() - 28800) < 60\n    except Exception:\n        return False\n\n\ndef _is_china_country(country):\n    c = (country or \'\').strip().lower()\n    if not c:\n        return False\n    return c in (\'cn\', \'chn\', \'china\', \'中国\') or \'china\' in c or \'中国\' in c\n\n\ndef _save_cache(lon, lat, label):\n    try:\n        with open(CACHE_FILE, \'w\', encoding=\'utf-8\') as f:\n            json.dump({\'lon\': float(lon), \'lat\': float(lat), \'label\': label, \'ts\': time.time()}, f)\n    except Exception:\n        pass\n\n\ndef _load_cache():\n    try:\n        if not os.path.exists(CACHE_FILE):\n            return None\n        d = json.loads(open(CACHE_FILE, \'r\', encoding=\'utf-8\').read())\n        lon, lat = float(d[\'lon\']), float(d[\'lat\'])\n        if (lon != 0 or lat != 0) and -180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0:\n            lbl = (d.get(\'label\') or \'上次定位\').strip()\n            return lon, lat, f\'缓存({lbl})\'\n    except Exception:\n        pass\n    return None\n\n\n_PS_GEOLOC = r\'\'\'\nAdd-Type -AssemblyName System.Runtime.WindowsRuntime\n$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {\n    $_.Name -eq \'AsTask\' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq \'IAsyncOperation`1\'\n})[0]\nfunction Await($WinRtTask, $ResultType) {\n    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)\n    $netTask = $asTask.Invoke($null, @($WinRtTask))\n    $netTask.Wait(3500) | Out-Null\n    if (-not $netTask.IsCompleted) { throw "timeout" }\n    $netTask.Result\n}\n$null = [Windows.Devices.Geolocation.Geolocator, Windows.Devices.Geolocation, ContentType=WindowsRuntime]\n$null = [Windows.Devices.Geolocation.Geoposition, Windows.Devices.Geolocation, ContentType=WindowsRuntime]\n$loc = New-Object Windows.Devices.Geolocation.Geolocator\n$loc.DesiredAccuracyInMeters = 1000\n$pos = Await ($loc.GetGeopositionAsync()) ([Windows.Devices.Geolocation.Geoposition])\nWrite-Output ("OK {0} {1} {2} {3}" -f $pos.Coordinate.Point.Position.Latitude, $pos.Coordinate.Point.Position.Longitude, [int]$pos.Coordinate.Accuracy, $pos.Coordinate.PositionSource)\n\'\'\'\n\n\ndef detect_by_windows(verbose=False):\n    """通过 Windows WinRT Geolocator 获取本机实际位置 (WiFi/系统定位, 不受 VPN/代理 IP 影响)。"""\n    if sys.platform != \'win32\':\n        return None\n    try:\n        flags = 0x08000000  # CREATE_NO_WINDOW\n        r = subprocess.run(\n            [\'powershell\', \'-NoProfile\', \'-ExecutionPolicy\', \'Bypass\', \'-WindowStyle\', \'Hidden\', \'-Command\', _PS_GEOLOC],\n            capture_output=True, text=True, encoding=\'utf-8\', errors=\'replace\',\n            timeout=6.0, creationflags=flags\n        )\n        for line in (r.stdout or \'\').splitlines():\n            line = line.strip()\n            if line.startswith(\'OK \'):\n                parts = line.split()\n                lat, lon = float(parts[1]), float(parts[2])\n                acc = parts[3] if len(parts) > 3 else \'?\'\n                src = parts[4] if len(parts) > 4 else \'WinRT\'\n                if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0 and (lon != 0.0 or lat != 0.0):\n                    label = f\'Windows定位({src},±{acc}m)\'\n                    if verbose:\n                        print(f\'  [geo] {label} -> {lon:.4f}, {lat:.4f}\')\n                    _save_cache(lon, lat, label)\n                    return lon, lat, label\n        if verbose and r.stderr:\n            print(\'  [geo] WinRT failed: %s\' % r.stderr.strip().splitlines()[-1][:80])\n    except Exception as e:\n        if verbose:\n            print(\'  [geo] WinRT failed: %s\' % str(e)[:60])\n    return None\n\n\ndef _norm_from_self(d):\n    """自建 API 字段: lat/lon 或 loc=\'lat,lon\'"""\n    try:\n        lat = d.get(\'lat\'); lon = d.get(\'lon\')\n        if lat is None or lon is None:\n            loc = d.get(\'loc\') or \'\'\n            if \',\' in loc:\n                a, b = loc.split(\',\', 1)\n                lat, lon = float(a), float(b)\n        if lat is None or lon is None:\n            return None\n        country = d.get(\'country\') or \'\'\n        label = country + \' \' + (d.get(\'region\') or \'\') + \' \' + (d.get(\'city\') or \'\')\n        return float(lon), float(lat), country, label.strip()\n    except Exception:\n        return None\n\n\ndef _norm_from_ipinfo(d):\n    try:\n        loc = (d.get(\'loc\') or \'\').split(\',\')\n        if len(loc) != 2:\n            return None\n        country = d.get(\'country\') or \'\'\n        city = d.get(\'city\') or \'\'\n        reg = d.get(\'region\') or \'\'\n        return float(loc[1]), float(loc[0]), country, (country + \' \' + reg + \' \' + city).strip()\n    except Exception:\n        return None\n\n\ndef _norm_from_ipwho(d):\n    try:\n        lat = d.get(\'latitude\'); lon = d.get(\'longitude\')\n        if lat is None or lon is None:\n            return None\n        country = d.get(\'country_code\') or d.get(\'country\') or \'\'\n        label = (d.get(\'country\') or \'\') + \' \' + (d.get(\'region\') or \'\') + \' \' + (d.get(\'city\') or \'\')\n        return float(lon), float(lat), country, label.strip()\n    except Exception:\n        return None\n\n\ndef detect_by_ip(verbose=False, reject_foreign_if_cn_tz=True):\n    """返回 (lon, lat, label) 或 None。逐个源尝试。"""\n    cn_tz = _is_china_tz()\n    for url in IP_SOURCES:\n        try:\n            d = _fetch_json(url)\n            if url.endswith(\'sxsznb.cn/ip\'):\n                norm = _norm_from_self(d)\n            elif \'ipinfo\' in url:\n                norm = _norm_from_ipinfo(d)\n            else:\n                norm = _norm_from_ipwho(d)\n            if norm:\n                lon, lat, country, label = norm\n                if reject_foreign_if_cn_tz and cn_tz and country and not _is_china_country(country):\n                    if verbose:\n                        print(\'  [geo] %s -> %.4f, %.4f (%s) 与东八区时区不符(疑似代理/VPN), 已跳过\'\n                              % (url, lon, lat, label))\n                    return None\n                if verbose:\n                    print(\'  [geo] %s -> %.4f, %.4f (%s)\' % (url, lon, lat, label))\n                _save_cache(lon, lat, label)\n                return lon, lat, label\n        except Exception as e:\n            if verbose:\n                print(\'  [geo] %s failed: %s\' % (url, str(e)[:60]))\n    return None\n\n\ndef parse_region(text):\n    """\'chengdu\' -> 预设; \'104.06,30.66\' -> 坐标; None -> None"""\n    if not text:\n        return None\n    t = str(text).strip()\n    if \',\' in t:\n        parts = t.split(\',\')\n        try:\n            lon = float(parts[0]); lat = float(parts[1])\n            return lon, lat, \'手动坐标 %.4f,%.4f\' % (lon, lat)\n        except Exception:\n            return None\n    key = t.lower().replace(\' \', \'\').replace(\'_\', \'\').replace(\'-\', \'\')\n    if key in REGIONS:\n        lon, lat, name = REGIONS[key]\n        return lon, lat, name\n    for k, v in REGIONS.items():\n        if key == k.replace(\'-\', \'\'):\n            return v[0], v[1], v[2]\n    return None\n\n\ndef resolve(lon=None, lat=None, region=None, verbose=False):\n    """\n    返回 (lon, lat, label)。\n    优先级: 手动 > 地区预设 > 环境变量 > Windows系统定位 > 同区IP检测 > 本地缓存 > 兜底\n    """\n    if lon is not None and lat is not None and (lon != 0 or lat != 0):\n        return float(lon), float(lat), \'手动指定\'\n    r = parse_region(region)\n    if r:\n        _save_cache(r[0], r[1], r[2])\n        return r\n    env_lon = os.environ.get(\'EPO_LON\'); env_lat = os.environ.get(\'EPO_LAT\')\n    if env_lon and env_lat:\n        try:\n            return float(env_lon), float(env_lat), \'环境变量\'\n        except Exception:\n            pass\n    win = detect_by_windows(verbose=verbose)\n    if win:\n        return win\n    auto = detect_by_ip(verbose=verbose, reject_foreign_if_cn_tz=True)\n    if auto:\n        return auto\n    cached = _load_cache()\n    if cached:\n        return cached\n    if DEFAULT_LON or DEFAULT_LAT:\n        return DEFAULT_LON, DEFAULT_LAT, \'默认兜底\'\n    return 0.0, 0.0, \'未知(请用 --region 指定)\'\n\n\ndef list_regions():\n    lines = [\'可用地区预设 (--region <名字> 或 --region <lon,lat>):\']\n    for k in sorted(REGIONS):\n        lon, lat, name = REGIONS[k]\n        lines.append(\'  %-14s %8.4f,%8.4f  %s\' % (k, lon, lat, name))\n    return \'\\n\'.join(lines)\n'
_SRC['weather_push'] = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""\nweather_push.py — REDMI Watch 5 / 小米 Vela 手表原生系统天气推送 (WearPacket type=10)\n================================================================================\n走蓝牙 RFCOMM channel 5 (Xiaomi Vela V2 A5A5 加密协议), 不依赖小米运动健康。\n数据格式与状态码均对齐手表固件 (vela_ap) 与真机抓包:\n  - type=10 sub=5: 查询/返回手表城市列表\n  - type=10 sub=6: 添加/绑定城市 (ADD_CITY_KEY, 返回 f100=0)\n  - type=10 sub=0: 当前实况天气 (LATEST_WEATHER + 气压 persist.sea_level_pressure)\n  - type=10 sub=1: 未来 7 日天气预报 (DAILY_FORECAST + 日出日落 + 每日 AQI)\n  - type=10 sub=2: 未来 23 小时逐小时天气预报 (HOURLY_FORECAST)\n\n数据源:\n  1) Xiaomi wtr-v3 公开气象接口 (weathercn 原生天气码/日出日落/AQI/23小时)\n  2) Open-Meteo (Global 零密钥兜底, WMO -> 固件天气码映射)\n"""\nimport datetime\nimport json\nimport os\nimport struct\nimport time\nimport urllib.parse\nimport urllib.request\n\nfrom analyze_capture import pb_decode\nfrom xiaomi_session import pb_bytes, pb_float, pb_varint\n\n_XIAOMI_APPKEY = \'weather20151024\'\n_XIAOMI_SIGN = \'zUFJoAR2ZVrDy1vF3D07\'\n\n# WMO weather code -> Xiaomi WeatherCN/固件天气码 (对齐 vela_ap tbb 映射表)\n_WMO_TO_MI = {\n    0: 0,    # 晴\n    1: 0,    # 大部晴朗 -> 晴\n    2: 1,    # 多云\n    3: 2,    # 阴\n    45: 18,  # 雾\n    48: 32,  # 冻雾 -> 浓雾\n    51: 7,   # 毛毛雨 -> 小雨\n    53: 7,\n    55: 8,   # 中雨\n    56: 19,  # 冻毛毛雨 -> 冻雨\n    57: 19,\n    61: 7,   # 小雨\n    63: 8,   # 中雨\n    65: 9,   # 大雨\n    66: 19,  # 冻雨\n    67: 19,\n    71: 14,  # 小雪\n    73: 15,  # 中雪\n    75: 16,  # 大雪\n    77: 13,  # 米雪 -> 阵雪\n    80: 3,   # 阵雨\n    81: 8,   # 中阵雨\n    82: 10,  # 暴雨\n    85: 13,  # 阵雪\n    86: 16,  # 大雪\n    95: 4,   # 雷阵雨\n    96: 5,   # 雷阵雨伴冰雹 -> 冰雹\n    99: 5,\n}\n\n\ndef pb_sint(field, val):\n    """Protobuf ZigZag-encoded sint32 field."""\n    v = int(val)\n    zz = ((v << 1) ^ (-1 if v < 0 else 0)) & 0xffffffff\n    return pb_varint(field, zz)\n\n\ndef pb_str(field, s):\n    return pb_bytes(field, str(s).encode(\'utf-8\'))\n\n\ndef aqi_label(aqi_val):\n    v = int(aqi_val)\n    if v <= 50:\n        return \'优\'\n    if v <= 100:\n        return \'良\'\n    if v <= 150:\n        return \'轻度污染\'\n    if v <= 200:\n        return \'中度污染\'\n    if v <= 300:\n        return \'重度污染\'\n    return \'严重污染\'\n\n\ndef kmh_to_beaufort(kmh):\n    try:\n        v = float(kmh)\n    except Exception:\n        return 1\n    thresholds = (1.0, 6.0, 12.0, 20.0, 29.0, 39.0, 50.0, 62.0, 75.0, 89.0, 103.0, 118.0)\n    for idx, th in enumerate(thresholds):\n        if v < th:\n            return idx\n    return 12\n\n\ndef spf_label(uv_idx):\n    v = int(uv_idx)\n    if v <= 1:\n        return \'SPF0\'\n    if v <= 4:\n        return \'SPF15\'\n    if v <= 7:\n        return \'SPF30\'\n    return \'SPF50\'\n\n\ndef _http_get_json(url, timeout=8.0):\n    req = urllib.request.Request(url, headers={\'User-Agent\': \'Mozilla/5.0\'})\n    last_err = None\n    # 1) Direct first (bypasses broken socks5:// system/env proxy that stdlib urllib cannot speak)\n    try:\n        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))\n        with opener.open(req, timeout=timeout) as r:\n            return json.loads(r.read().decode(\'utf-8\'))\n    except Exception as e:\n        last_err = e\n    # 2) Default opener (supports standard HTTP proxies if direct is blocked)\n    try:\n        with urllib.request.urlopen(req, timeout=timeout) as r:\n            return json.loads(r.read().decode(\'utf-8\'))\n    except Exception as e:\n        last_err = e\n    # 3) curl.exe fallback (natively supports SOCKS5 proxies)\n    try:\n        import subprocess\n        cr = subprocess.run(\n            [\'curl.exe\', \'-fsSL\', \'--connect-timeout\', \'4\',\n             \'--max-time\', str(int(max(4, timeout))), \'-A\', \'Mozilla/5.0\', url],\n            capture_output=True, timeout=timeout + 3, creationflags=0x08000000\n        )\n        if cr.returncode == 0 and cr.stdout:\n            return json.loads(cr.stdout.decode(\'utf-8\'))\n    except Exception as e:\n        last_err = e\n    raise last_err\n\n\ndef _tz_iso_now(tz_shift_sec=28800):\n    tz = datetime.timezone(datetime.timedelta(seconds=int(tz_shift_sec)))\n    return datetime.datetime.now(tz).replace(microsecond=0).isoformat()\n\n\ndef _parse_affil_city(affiliation, fallback_name):\n    parts = [x.strip() for x in (affiliation or \'\').split(\',\') if x.strip()]\n    # affiliation examples:\n    #   "泸州市, 四川, 中国" -> 3 parts -> prefecture city is parts[0] ("泸州")\n    #   "四川, 中国"        -> 2 parts -> name itself is the city ("成都")\n    raw = parts[0] if len(parts) >= 3 else fallback_name\n    if raw.endswith(\'市\') and len(raw) > 2:\n        raw = raw[:-1]\n    if raw in (\'中国\', \'China\', \'\'):\n        return fallback_name\n    return raw\n\n\ndef resolve_city(lon, lat, city_query=None):\n    """通过坐标或城市名解析城市标识: (locationKey, city_prefecture, district_name, affiliation, tz_shift)."""\n    if city_query:\n        q = urllib.parse.quote(str(city_query).strip())\n        u = (f\'https://weatherapi.market.xiaomi.com/wtr-v3/location/city/search\'\n             f\'?name={q}&locale=zh_cn&appKey={_XIAOMI_APPKEY}&sign={_XIAOMI_SIGN}\')\n        try:\n            arr = _http_get_json(u, timeout=6.0)\n            if isinstance(arr, list) and arr:\n                it = arr[0]\n                name = it.get(\'name\') or str(city_query).strip()\n                aff = it.get(\'affiliation\', \'\')\n                city = _parse_affil_city(aff, name)\n                lkey = it.get(\'locationKey\') or it.get(\'key\') or f\'weathercn:{name}\'\n                tzs = int(it.get(\'timeZoneShift\', 28800))\n                lat_c = float(it.get(\'latitude\', lat or 0))\n                lon_c = float(it.get(\'longitude\', lon or 0))\n                return {\'location_key\': lkey, \'city\': city, \'district\': name,\n                        \'affiliation\': aff, \'tz_shift\': tzs, \'lat\': lat_c, \'lon\': lon_c}\n        except Exception:\n            pass\n\n    if lon or lat:\n        u = (f\'https://weatherapi.market.xiaomi.com/wtr-v3/location/city/geo\'\n             f\'?latitude={lat:.5f}&longitude={lon:.5f}&locale=zh_cn\'\n             f\'&appKey={_XIAOMI_APPKEY}&sign={_XIAOMI_SIGN}\')\n        try:\n            arr = _http_get_json(u, timeout=6.0)\n            if isinstance(arr, list) and arr:\n                it = arr[0]\n                name = it.get(\'name\') or \'本地\'\n                aff = it.get(\'affiliation\', \'\')\n                city = _parse_affil_city(aff, name)\n                lkey = it.get(\'locationKey\') or it.get(\'key\')\n                tzs = int(it.get(\'timeZoneShift\', 28800))\n                if lkey:\n                    return {\'location_key\': lkey, \'city\': city, \'district\': name,\n                            \'affiliation\': aff, \'tz_shift\': tzs, \'lat\': float(lat), \'lon\': float(lon)}\n        except Exception:\n            pass\n\n    return {\'location_key\': \'weathercn:101010100\', \'city\': \'北京\', \'district\': \'北京\',\n            \'affiliation\': \'北京, 中国\', \'tz_shift\': 28800, \'fallback\': True,\n            \'lat\': float(lat or 39.9042), \'lon\': float(lon or 116.4074)}\n\n\ndef fetch_weather_xiaomi(city_info):\n    """调用 Xiaomi wtr-v3 公开接口拉取实况 + 7日 + 23小时 + AQI。"""\n    lk = urllib.parse.quote(city_info[\'location_key\'])\n    lat = city_info.get(\'lat\', 0.0)\n    lon = city_info.get(\'lon\', 0.0)\n    is_global = \'false\' if str(city_info[\'location_key\']).startswith(\'weathercn:\') else \'true\'\n    u = (f\'https://weatherapi.market.xiaomi.com/wtr-v3/weather/all\'\n         f\'?latitude={lat:.5f}&longitude={lon:.5f}&isLocated=true&locationKey={lk}\'\n         f\'&days=7&appKey={_XIAOMI_APPKEY}&sign={_XIAOMI_SIGN}&isGlobal={is_global}&locale=zh_cn\')\n    raw = _http_get_json(u, timeout=8.0)\n    cur = raw.get(\'current\') or {}\n    if not cur or \'temperature\' not in cur:\n        raise ValueError(\'xiaomi weather empty\')\n\n    pub_time = cur.get(\'pubTime\') or _tz_iso_now(city_info.get(\'tz_shift\', 28800))\n    temp_c = int(round(float((cur.get(\'temperature\') or {}).get(\'value\', 0))))\n    hum_pct = int(round(float((cur.get(\'humidity\') or {}).get(\'value\', 50))))\n    wcode = int(cur.get(\'weather\', 0))\n    uv = int(round(float(cur.get(\'uvIndex\', 0) or 0)))\n\n    wind = cur.get(\'wind\') or {}\n    wdir_s = str((wind.get(\'direction\') or {}).get(\'value\') or \'0.0\')\n    wspeed = (wind.get(\'speed\') or {}).get(\'value\') or \'0\'\n    wlevel = max(1, kmh_to_beaufort(wspeed)) if float(wspeed or 0) > 0 else 0\n\n    press_val = (cur.get(\'pressure\') or {}).get(\'value\')\n    pressure_pa = float(press_val) * 100.0 if press_val not in (None, \'\') else 101325.0\n\n    aqi_obj = raw.get(\'aqi\') or {}\n    aqi_val = int(round(float(aqi_obj.get(\'aqi\') or 50)))\n\n    # 7-day daily\n    fd = raw.get(\'forecastDaily\') or {}\n    d_w = (fd.get(\'weather\') or {}).get(\'value\') or []\n    d_t = (fd.get(\'temperature\') or {}).get(\'value\') or []\n    d_a = (fd.get(\'aqi\') or {}).get(\'value\') or []\n    d_s = (fd.get(\'sunRiseSet\') or {}).get(\'value\') or []\n    daily = []\n    for i in range(min(7, len(d_w), len(d_t))):\n        da = int(d_a[i]) if i < len(d_a) else aqi_val\n        sr = d_s[i].get(\'from\', \'\') if i < len(d_s) else \'\'\n        ss = d_s[i].get(\'to\', \'\') if i < len(d_s) else \'\'\n        daily.append({\n            \'aqi\': da,\n            \'aqi_str\': aqi_label(da),\n            \'w_from\': int(d_w[i][\'from\']),\n            \'w_to\': int(d_w[i][\'to\']),\n            \'t_max\': int(round(float(d_t[i][\'from\']))),\n            \'t_min\': int(round(float(d_t[i][\'to\']))),\n            \'sunrise\': sr,\n            \'sunset\': ss,\n        })\n\n    # 23-hour hourly\n    fh = raw.get(\'forecastHourly\') or {}\n    h_w = (fh.get(\'weather\') or {}).get(\'value\') or []\n    h_t = (fh.get(\'temperature\') or {}).get(\'value\') or []\n    h_a = (fh.get(\'aqi\') or {}).get(\'value\') or []\n    h_wind = (fh.get(\'wind\') or {}).get(\'value\') or []\n    hourly = []\n    for i in range(min(23, len(h_w), len(h_t))):\n        ha = int(h_a[i]) if i < len(h_a) else aqi_val\n        hw = h_wind[i] if i < len(h_wind) else {}\n        hw_dir = str(hw.get(\'direction\') or wdir_s)\n        hw_spd = hw.get(\'speed\') or 0\n        hw_lvl = max(1, kmh_to_beaufort(hw_spd)) if float(hw_spd or 0) > 0 else 0\n        hourly.append({\n            \'aqi\': ha,\n            \'aqi_str\': aqi_label(ha),\n            \'weather\': int(h_w[i]),\n            \'temp\': int(round(float(h_t[i]))),\n            \'wind_dir\': hw_dir,\n            \'wind_lvl\': hw_lvl,\n        })\n\n    return {\n        \'source\': \'xiaomi-wtr\',\n        \'location_key\': city_info[\'location_key\'],\n        \'city\': city_info[\'city\'],\n        \'district\': city_info[\'district\'],\n        \'pub_time\': pub_time,\n        \'weather\': wcode,\n        \'temp\': temp_c,\n        \'humidity\': hum_pct,\n        \'wind_dir\': wdir_s,\n        \'wind_lvl\': wlevel,\n        \'uv\': uv,\n        \'spf_str\': spf_label(uv),\n        \'aqi\': aqi_val,\n        \'aqi_str\': aqi_label(aqi_val),\n        \'pressure_pa\': pressure_pa,\n        \'daily\': daily,\n        \'hourly\': hourly,\n    }\n\n\ndef fetch_weather_openmeteo(city_info):\n    """Open-Meteo 全球免费兜底数据源 (无需 API Key)。"""\n    from concurrent.futures import ThreadPoolExecutor\n    lat, lon = city_info[\'lat\'], city_info[\'lon\']\n    u_fc = (f\'https://api.open-meteo.com/v1/forecast?latitude={lat:.4f}&longitude={lon:.4f}\'\n            f\'&current=temperature_2m,relative_humidity_2m,weather_code,pressure_msl,wind_speed_10m,wind_direction_10m\'\n            f\'&hourly=temperature_2m,weather_code,wind_speed_10m,wind_direction_10m,uv_index\'\n            f\'&daily=weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset,uv_index_max\'\n            f\'&timezone=auto&forecast_days=7\')\n    u_aq = (f\'https://air-quality-api.open-meteo.com/v1/air-quality?latitude={lat:.4f}&longitude={lon:.4f}\'\n            f\'&current=us_aqi&hourly=us_aqi&timezone=auto&forecast_days=7\')\n    with ThreadPoolExecutor(max_workers=2) as ex:\n        f_fc = ex.submit(_http_get_json, u_fc, 8.0)\n        f_aq = ex.submit(_http_get_json, u_aq, 8.0)\n        fc = f_fc.result()\n        try:\n            aq = f_aq.result()\n        except Exception:\n            aq = {}\n\n    utc_off = int(fc.get(\'utc_offset_seconds\', city_info.get(\'tz_shift\', 28800)))\n    tz = datetime.timezone(datetime.timedelta(seconds=utc_off))\n    tz_suf = datetime.datetime.now(tz).strftime(\'%z\')\n    tz_iso_off = tz_suf[:3] + \':\' + tz_suf[3:]\n    pub_time = datetime.datetime.now(tz).replace(microsecond=0).isoformat()\n\n    cur = fc[\'current\']\n    temp_c = int(round(float(cur[\'temperature_2m\'])))\n    hum_pct = int(round(float(cur[\'relative_humidity_2m\'])))\n    wcode = _WMO_TO_MI.get(int(cur.get(\'weather_code\', 0)), 1)\n    wdir_s = f"{float(cur.get(\'wind_direction_10m\', 0.0)):.1f}"\n    ws = float(cur.get(\'wind_speed_10m\', 0.0))\n    wlevel = max(1, kmh_to_beaufort(ws)) if ws > 0 else 0\n    pressure_pa = float(cur.get(\'pressure_msl\', 1013.25)) * 100.0\n    uv = int(round(float(((fc.get(\'daily\') or {}).get(\'uv_index_max\') or [0])[0] or 0)))\n\n    aqi_cur = int(round(float((aq.get(\'current\') or {}).get(\'us_aqi\') or 50)))\n\n    d = fc[\'daily\']\n    daily = []\n    for i in range(min(7, len(d[\'time\']))):\n        wc = _WMO_TO_MI.get(int(d[\'weather_code\'][i]), 1)\n        sr = d[\'sunrise\'][i]\n        ss = d[\'sunset\'][i]\n        if len(sr) == 16:\n            sr += \':00\' + tz_iso_off\n        if len(ss) == 16:\n            ss += \':00\' + tz_iso_off\n        daily.append({\n            \'aqi\': aqi_cur,\n            \'aqi_str\': aqi_label(aqi_cur),\n            \'w_from\': wc,\n            \'w_to\': wc,\n            \'t_max\': int(round(float(d[\'temperature_2m_max\'][i]))),\n            \'t_min\': int(round(float(d[\'temperature_2m_min\'][i]))),\n            \'sunrise\': sr,\n            \'sunset\': ss,\n        })\n\n    h = fc[\'hourly\']\n    h_times = h.get(\'time\') or []\n    cur_hour_prefix = cur.get(\'time\', \'\')[:13]\n    start_idx = 1\n    if cur_hour_prefix:\n        for idx, ht in enumerate(h_times):\n            if ht[:13] >= cur_hour_prefix:\n                start_idx = idx + 1\n                break\n    aq_h = (aq.get(\'hourly\') or {}).get(\'us_aqi\') or []\n    hourly = []\n    for idx in range(start_idx, min(len(h_times), start_idx + 23)):\n        ha = int(round(float(aq_h[idx]))) if idx < len(aq_h) and aq_h[idx] is not None else aqi_cur\n        ws_h = float(h[\'wind_speed_10m\'][idx])\n        hourly.append({\n            \'aqi\': ha,\n            \'aqi_str\': aqi_label(ha),\n            \'weather\': _WMO_TO_MI.get(int(h[\'weather_code\'][idx]), 1),\n            \'temp\': int(round(float(h[\'temperature_2m\'][idx]))),\n            \'wind_dir\': f"{float(h[\'wind_direction_10m\'][idx]):.2f}",\n            \'wind_lvl\': max(1, kmh_to_beaufort(ws_h)) if ws_h > 0 else 0,\n        })\n\n    return {\n        \'source\': \'open-meteo\',\n        \'location_key\': city_info[\'location_key\'],\n        \'city\': city_info[\'city\'],\n        \'district\': city_info[\'district\'],\n        \'pub_time\': pub_time,\n        \'weather\': wcode,\n        \'temp\': temp_c,\n        \'humidity\': hum_pct,\n        \'wind_dir\': wdir_s,\n        \'wind_lvl\': wlevel,\n        \'uv\': uv,\n        \'spf_str\': spf_label(uv),\n        \'aqi\': aqi_cur,\n        \'aqi_str\': aqi_label(aqi_cur),\n        \'pressure_pa\': pressure_pa,\n        \'daily\': daily,\n        \'hourly\': hourly,\n    }\n\n\ndef fetch_weather(city_info):\n    try:\n        return fetch_weather_xiaomi(city_info)\n    except Exception:\n        return fetch_weather_openmeteo(city_info)\n\n\n# ====================== Protobuf Wire Encoders (WearPacket type=10) ======================\n\ndef _build_weather_id(wd):\n    return (pb_str(1, wd[\'pub_time\'])\n            + pb_str(2, wd[\'city\'])\n            + pb_str(3, wd[\'district\'])\n            + pb_str(4, wd[\'location_key\'])\n            + pb_varint(5, 1))\n\n\ndef build_get_cities_cmd():\n    """type=10 sub=5: 查询手表已配置城市列表。"""\n    return pb_varint(1, 10) + pb_varint(2, 5)\n\n\ndef parse_city_list_cmd(pt):\n    """解析手表返回的 type=10 sub=5 城市列表 [(locationKey, cityName), ...]。"""\n    out = []\n    top = {fn: v for fn, wt, v in pb_decode(pt)}\n    f12 = top.get(12)\n    if not isinstance(f12, bytes):\n        return out\n    w12 = {fn: v for fn, wt, v in pb_decode(f12)}\n    f4 = w12.get(4)\n    if not isinstance(f4, bytes) or not f4:\n        return out\n    for fn, wt, v in pb_decode(f4):\n        if fn == 1 and wt == 2:\n            sub = {sfn: sv for sfn, _, sv in pb_decode(v)}\n            lk = sub.get(1, b\'\').decode(\'utf-8\', \'replace\') if isinstance(sub.get(1), bytes) else \'\'\n            nm = sub.get(2, b\'\').decode(\'utf-8\', \'replace\') if isinstance(sub.get(2), bytes) else \'\'\n            if lk:\n                out.append((lk, nm))\n    return out\n\n\ndef build_add_city_cmd(location_key, city_name):\n    """type=10 sub=6: ADD_CITY_KEY。"""\n    city = pb_str(1, location_key) + pb_str(2, city_name)\n    f4 = pb_bytes(1, city)\n    f12 = pb_bytes(4, f4)\n    return pb_varint(1, 10) + pb_varint(2, 6) + pb_bytes(12, f12)\n\n\ndef build_update_cities_cmd(cities):\n    """type=10 sub=8: UPDATE_CITY_KEYS — 覆盖设置手表城市列表 [(locationKey, cityName), ...]。"""\n    items = bytearray()\n    for lk, nm in cities[:10]:\n        items.extend(pb_bytes(1, pb_str(1, lk) + pb_str(2, nm)))\n    f12 = pb_bytes(4, bytes(items))\n    return pb_varint(1, 10) + pb_varint(2, 8) + pb_bytes(12, f12)\n\n\ndef load_plugin_weather_city():\n    """读取 AstroBox 插件保存的手动地区配置 (weather_city.json), 未设则返回 (None, None)。"""\n    appdata = os.environ.get(\'APPDATA\', \'\')\n    cands = []\n    if appdata:\n        cands.append(os.path.join(\n            appdata, \'moe.astralsight.astrobox\', \'plugins\',\n            \'Xiaomi Watch Ephemeris Sync\', \'weather_city.json\'\n        ))\n    for p in cands:\n        if not os.path.isfile(p):\n            continue\n        try:\n            with open(p, \'r\', encoding=\'utf-8\') as f:\n                d = json.load(f)\n            if not isinstance(d, dict) or d.get(\'mode\') != \'manual\':\n                continue\n            if d.get(\'location_key\') and d.get(\'district\'):\n                adm1 = d.get(\'adm1\', \'\')\n                city = d.get(\'city\') or d.get(\'district\')\n                aff = f"{city}, {adm1}, 中国" if adm1 else city\n                return {\n                    \'location_key\': str(d[\'location_key\']),\n                    \'city\': str(city),\n                    \'district\': str(d[\'district\']),\n                    \'affiliation\': aff,\n                    \'tz_shift\': int(d.get(\'tz_shift\', 28800)),\n                    \'lat\': float(d.get(\'lat\', 0.0) or 0.0),\n                    \'lon\': float(d.get(\'lon\', 0.0) or 0.0),\n                }, None\n            if d.get(\'city_query\'):\n                return None, str(d[\'city_query\']).strip()\n        except Exception:\n            pass\n    return None, None\n\n\ndef build_latest_cmd(wd):\n    """type=10 sub=0: LATEST_WEATHER。"""\n    wid = _build_weather_id(wd)\n    temp = pb_str(1, \'℃\') + pb_sint(2, wd[\'temp\'])\n    hum = pb_str(1, \'%\') + pb_sint(2, wd[\'humidity\'])\n    wind = pb_str(1, wd[\'wind_dir\']) + pb_sint(2, wd[\'wind_lvl\'])\n    uv = pb_str(1, wd[\'spf_str\']) + pb_sint(2, wd[\'uv\'])\n    aqi = pb_str(1, wd[\'aqi_str\']) + pb_sint(2, wd[\'aqi\'])\n    latest = (pb_bytes(1, wid)\n              + pb_sint(2, wd[\'weather\'])\n              + pb_bytes(3, temp)\n              + pb_bytes(4, hum)\n              + pb_bytes(5, wind)\n              + pb_bytes(6, uv)\n              + pb_bytes(7, aqi)\n              + pb_bytes(8, b\'\')\n              + pb_float(9, float(wd[\'pressure_pa\'])))\n    f12 = pb_bytes(1, latest)\n    return pb_varint(1, 10) + pb_varint(2, 0) + pb_bytes(12, f12)\n\n\ndef build_daily_cmd(wd):\n    """type=10 sub=1: DAILY_FORECAST (7 日)。"""\n    wid = _build_weather_id(wd)\n    items = bytearray()\n    for d in wd[\'daily\']:\n        aqi = pb_str(1, d[\'aqi_str\']) + pb_sint(2, d[\'aqi\'])\n        w = pb_sint(1, d[\'w_from\']) + pb_sint(2, d[\'w_to\'])\n        t = pb_sint(1, d[\'t_max\']) + pb_sint(2, d[\'t_min\'])\n        sun = pb_str(1, d[\'sunrise\']) + pb_str(2, d[\'sunset\'])\n        item = (pb_bytes(1, aqi)\n                + pb_bytes(2, w)\n                + pb_bytes(3, t)\n                + pb_str(4, \'℃\')\n                + pb_bytes(5, sun))\n        items.extend(pb_bytes(1, item))\n    forecast = pb_bytes(1, wid) + pb_bytes(2, bytes(items))\n    f12 = pb_bytes(2, forecast)\n    return pb_varint(1, 10) + pb_varint(2, 1) + pb_bytes(12, f12)\n\n\ndef build_hourly_cmd(wd):\n    """type=10 sub=2: HOURLY_FORECAST (23 小时)。"""\n    wid = _build_weather_id(wd)\n    items = bytearray()\n    for h in wd[\'hourly\']:\n        aqi = pb_str(1, h[\'aqi_str\']) + pb_sint(2, h[\'aqi\'])\n        w = pb_sint(1, 0) + pb_sint(2, h[\'weather\'])\n        t = pb_sint(1, 0) + pb_sint(2, h[\'temp\'])\n        wind = pb_str(1, h[\'wind_dir\']) + pb_sint(2, h[\'wind_lvl\'])\n        item = (pb_bytes(1, aqi)\n                + pb_bytes(2, w)\n                + pb_bytes(3, t)\n                + pb_bytes(6, wind))\n        items.extend(pb_bytes(1, item))\n    forecast = pb_bytes(1, wid) + pb_bytes(2, bytes(items))\n    f12 = pb_bytes(2, forecast)\n    return pb_varint(1, 10) + pb_varint(2, 2) + pb_bytes(12, f12)\n\n\ndef push_weather(pusher, city_info, log_fn=print, city_forced=False):\n    """在已建立认证的 EphPusher/XiaomiSession 上查询城市并推送实况/日/时天气。"""\n    # 1. 查询手表当前城市列表 (type=10 sub=5)\n    pusher.send_cmd(build_get_cities_cmd())\n    cmd, pt = pusher.wait_cmd(10, 5, timeout=3.0)\n    watch_cities = parse_city_list_cmd(pt) if pt else []\n    log_fn(f\'  手表已有城市: {watch_cities or "无"}\')\n\n    # 2. 若用户未手动指定城市, 且手表已绑定当前同城某区县 (例如手表已设 weathercn:101271003 泸县,\n    #    而坐标偏移落在同市江阳区), 沿用手表主城市并为其刷最新天气, 避免列表多出重复区县\n    target = dict(city_info)\n    if not city_forced and watch_cities:\n        wk, wn = watch_cities[0]\n        if wk and wk != target[\'location_key\']:\n            c_short = target[\'city\'][:2]\n            if target.get(\'fallback\') or (wn and (wn == target[\'district\'] or (c_short and c_short in target.get(\'affiliation\', \'\')))):\n                w_resolved = resolve_city(target[\'lon\'], target[\'lat\'], city_query=wn)\n                if w_resolved and w_resolved.get(\'location_key\') == wk:\n                    if target.get(\'fallback\') or target[\'city\'] == w_resolved[\'city\'] or target[\'city\'] in w_resolved.get(\'affiliation\', \'\'):\n                        log_fn(f\'  沿用手表已有城市: {wn} ({wk})\')\n                        target = w_resolved\n\n    # 3. 拉取实时 + 7日 + 23小时天气\n    wd = fetch_weather(target)\n    log_fn(f\'  气象源={wd["source"]} {wd["city"]}·{wd["district"]}({wd["location_key"]}) \'\n           f\'{wd["temp"]}℃ w={wd["weather"]} hum={wd["humidity"]}% \'\n           f\'AQI={wd["aqi"]}({wd["aqi_str"]}) P={wd["pressure_pa"]/100:.1f}hPa \'\n           f\'daily={len(wd["daily"])}d hourly={len(wd["hourly"])}h\')\n\n    # 4. 确保城市已写入手表城市表:\n    #    - 若用户手动指定地区且手表当前首城市不是它, 用 sub=8 (UPDATE_CITY_KEYS) 替换为目标城市;\n    #    - 否则用 sub=6 (ADD_CITY_KEY) 保证存在。\n    if city_forced and (not watch_cities or watch_cities[0][0] != wd[\'location_key\']):\n        pusher.send_cmd(build_update_cities_cmd([(wd[\'location_key\'], wd[\'district\'])]))\n        u_cmd, _ = pusher.wait_cmd(10, 8, timeout=3.0)\n        u_code = u_cmd.get(100) if u_cmd else None\n        log_fn(f\'  UPDATE_CITY_KEYS (sub=8) ack f100={u_code}\')\n        if u_code != 0:\n            pusher.send_cmd(build_add_city_cmd(wd[\'location_key\'], wd[\'district\']))\n            ack_cmd, _ = pusher.wait_cmd(10, 6, timeout=3.0)\n            log_fn(f\'  ADD_CITY_KEY (sub=6) ack f100={ack_cmd.get(100) if ack_cmd else None}\')\n    else:\n        pusher.send_cmd(build_add_city_cmd(wd[\'location_key\'], wd[\'district\']))\n        ack_cmd, _ = pusher.wait_cmd(10, 6, timeout=3.0)\n        ack_code = ack_cmd.get(100) if ack_cmd else None\n        log_fn(f\'  ADD_CITY_KEY (sub=6) ack f100={ack_code}\')\n\n    # 5. 推送实况 + 7日 + 23小时 (sub=0, sub=1, sub=2)\n    pusher.send_cmd(build_latest_cmd(wd))\n    time.sleep(0.12)\n    pusher.send_cmd(build_daily_cmd(wd))\n    time.sleep(0.12)\n    pusher.send_cmd(build_hourly_cmd(wd))\n    time.sleep(0.4)\n    pusher.drain_watch_cmds(timeout=0.6)\n    return wd\n'


def _load(_n):
    _m = _types.ModuleType(_n)
    _m.__file__ = _n + '.py'
    _sys.modules[_n] = _m
    exec(compile(_SRC[_n], _n + '.py', 'exec'), _m.__dict__)


for _n in ['xiaomi_auth', 'xiaomi_spp', 'rfcomm_client', 'rinex_nav', 'framing_gen', 'analyze_capture', 'xiaomi_session', 'push_eph', 'brdc2epo', 'generate_multi', 'astrobox_authkey', 'geo_lookup', 'weather_push']:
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
import sys, os, re, glob, datetime, argparse, time, platform, traceback, json
import threading as _threading
# 控制台可能是 GBK / OEM 代码页: 强制 stdout 用 utf-8 且遇到不可编码字符不抛异常。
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
import weather_push
from push_eph import XiaomiSession, EphPusher, ANNOUNCE_TO_DATA
from xiaomi_session import pb_varint, pb_bytes

APP_VERSION = '4.7.0'
WATCH = os.environ.get('WATCH_MAC', '') or ''
AUTHKEY = os.environ.get('WATCH_AUTHKEY', '') or ''
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_LOCAL_EPOT = os.path.join(SCRIPT_DIR, 'epo_extracted')
EPOT = os.environ.get('EPO_DIR', '').strip() or (_LOCAL_EPOT if os.path.isdir(_LOCAL_EPOT) else SCRIPT_DIR)
TEMPLATE = os.path.join(EPOT, 'EPO_GR_3_1.DAT')
GNSS_DIR = os.path.join(SCRIPT_DIR, 'gnss_data')
BRDC_URL = 'https://sxsznb.github.io/gnss/brdc/latest.rnx'   # 用户托管最新广播 (本地生成兜底)
CLOUD_URL = 'https://download.sxsznb.cn/api/Ephemeris'        # 云端预生成 EPO (默认优先, 直接拉成品)
DEBUG_HEALTH_URL = 'https://sxsznb.cn/api/debug/health'
DEBUG_LOG_URL = 'https://sxsznb.cn/api/debug/log'
DEBUG_MAX_BYTES = 512 * 1024
# 协议 URL 里 cloud= 只允许这些域名 (防投毒: 别人构造 astrobox-eph:// 链接换下载源)
ALLOWED_CLOUD_HOSTS = {'download.sxsznb.cn', 'sxsznb.cn'}
LABEL = {1: 'GPS_GLO', 3: 'BDS', 5: 'GAL'}
CLOUD_FILES = {1: 'epo_gr_fresh.dat', 3: 'epo_bds_fresh.dat', 5: 'epo_gal_fresh.dat'}
# AstroBox 薄启动器经自定义协议 astrobox-eph:// 唤起本工具; stop 经此旗标通知守护退出。
STOP_FLAG = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'eph_daemon.stop')
LOG_FILE = os.path.join(SCRIPT_DIR, 'eph_push.log')
DEBUG_MODE = True
_RUN_LOGS = []
_LOG_LOCK = _threading.Lock()
_LAST_DAEMON_UPLOAD_TS = 0.0


def log(msg):
    line = time.strftime('[%H:%M:%S] ') + str(msg)
    full_line = time.strftime('%Y-%m-%d ') + line
    with _LOG_LOCK:
        _RUN_LOGS.append(full_line)
        if len(_RUN_LOGS) > 4000:
            del _RUN_LOGS[:500]
    # 先写文件 (即使控制台编码有问题, 日志也不丢)
    try:
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(full_line + '\n')
    except OSError:
        pass
    try:
        print(line, flush=True)
    except Exception:
        try:
            print(line.encode('ascii', 'replace').decode('ascii'), flush=True)
        except Exception:
            pass


def dbg(msg):
    if DEBUG_MODE:
        log('[DEBUG] ' + str(msg))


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
    mode: daemon(常驻守护) / push(单次星历) / weather(天气推送) / stop(停守护)。cloud 可选(云端 EPO 基址)。

    容忍两种写法: astrobox-eph://push?addr=...   (标准)
                  astrobox-eph://push/?addr=...  (带路径分隔斜杠)
    斜杠必须吃掉, 否则 urlparse 会把 ? 之后当成 path 的一部分, query 解析为空。

    安全: 协议 URL 可能被网页/恶意链接构造, 因此:
      - cloud 只接受白名单域名 (自己的域名), 否则忽略并用默认;
      - addr 必须是合法蓝牙 MAC, 否则忽略用默认。"""
    from urllib.parse import urlparse, parse_qs, unquote
    raw = (url or '').strip()
    m = re.match(r'astrobox-eph:///?([a-zA-Z]+)', raw)
    mode = m.group(1).lower() if m else 'push'
    if mode not in ('daemon', 'push', 'sync', 'weather', 'stop'):
        mode = 'push'
    raw = re.sub(r'^(astrobox-eph://[a-zA-Z]+)/+(\?|$)', r'\1\2', raw)
    q = parse_qs(urlparse(raw).query)

    addr = (q.get('addr', [''])[0]).strip().upper()
    if not re.fullmatch(r'[0-9A-F]{2}(:[0-9A-F]{2}){5}', addr):
        addr = WATCH

    cloud = unquote(q.get('cloud', [''])[0]).strip()
    if not cloud:
        cloud = None
    else:
        cloud = check_cloud_url(cloud)
    return mode, addr, cloud


def parse_eph_debug_flag(url):
    """解析 astrobox-eph:// URL 中的 debug 参数 (0/1/true/false), 未传返回 None。"""
    from urllib.parse import urlparse, parse_qs
    raw = re.sub(r'^(astrobox-eph://[a-zA-Z]+)/+(\?|$)', r'\1\2', (url or '').strip())
    q = parse_qs(urlparse(raw).query)
    val = (q.get('debug', [''])[0]).strip().lower()
    if val in ('0', 'false', 'no', 'off'):
        return False
    if val in ('1', 'true', 'yes', 'on'):
        return True
    return None


def read_plugin_debug_setting():
    """读取 AstroBox 插件保存的 debug_mode.json ({debug: false/true}), 缺失返回 None。"""
    appdata = os.environ.get('APPDATA', '')
    if not appdata:
        return None
    p = os.path.join(appdata, 'moe.astralsight.astrobox', 'plugins',
                     'Xiaomi Watch Ephemeris Sync', 'debug_mode.json')
    if not os.path.isfile(p):
        return None
    try:
        with open(p, 'r', encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict) and 'debug' in d:
            return bool(d['debug'])
    except Exception:
        pass
    return None


def resolve_debug_mode(args=None, url_debug=None):
    """DEBUG 模式优先级: --no-debug > URL debug 参数 > 环境变量 > 插件开关 > 默认 True。"""
    if args is not None and getattr(args, 'no_debug', False):
        return False
    if url_debug is not None:
        return bool(url_debug)
    if os.environ.get('EPH_NO_DEBUG', '').strip().lower() in ('1', 'true', 'yes', 'on'):
        return False
    if os.environ.get('EPH_DEBUG', '').strip().lower() in ('0', 'false', 'no', 'off'):
        return False
    plug = read_plugin_debug_setting()
    if plug is not None:
        return bool(plug)
    return True


def build_device_tag(address=''):
    """生成 ASCII 安全的 X-Debug-Device 标识 (<=128 chars, 不含 MAC/敏感私钥/用户名)。"""
    bits = ['REDMI-Watch-5']
    bits.append(f'Win{platform.release() or "?"}')
    bits.append(f'Py{sys.version_info.major}.{sys.version_info.minor}')
    return '|'.join(bits)[:128]


def sanitize_debug_log(text):
    """脱敏(凭据/用户名/MAC/经纬度/城市区县) + 清 NUL + 截断至 <=512 KiB 末尾完整 UTF-8 字节。"""
    if not text:
        return b''
    s = str(text).replace('\x00', ' ')
    # 凭据与认证头
    s = re.sub(r'(--?(?:authkey|secretkey|token|password|passwd|apikey|api[-_]key)\s*[= ]\s*)([^\s&"\']+)', r'\1<REDACTED>', s, flags=re.IGNORECASE)
    s = re.sub(r'([?&](?:authkey|secretkey|token|key|password)=)([^&\s]+)', r'\1<REDACTED>', s, flags=re.IGNORECASE)
    s = re.sub(r'((?:authkey|secretkey|watch_authkey)[^0-9A-Fa-f\r\n]{0,24})([0-9A-Fa-f]{4})[0-9A-Fa-f]{4,60}',
               r'\1\2...<REDACTED>', s, flags=re.IGNORECASE)
    s = re.sub(r'(?<![0-9A-Fa-f])[0-9A-Fa-f]{32}(?![0-9A-Fa-f])', '<HEX32>', s)
    s = re.sub(r'(Authorization\s*:\s*)\S+(?:\s+\S+)?', r'\1<REDACTED>', s, flags=re.IGNORECASE)
    # 本地用户名路径
    s = re.sub(r'([A-Za-z]:\\Users\\)([^\\/:*?"<>|\r\n\s]+)', r'\1<USER>', s)
    s = re.sub(r'(/Users/)([^/\s\r\n]+)', r'\1<USER>', s)
    # 蓝牙 MAC 与设备地址参数
    s = re.sub(r'(?<![0-9A-Fa-f:-])(?:[0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:-])', '<MAC>', s)
    s = re.sub(r'(--?(?:address|addr)\s*[= ]\s*)([^\s&"\']+)', r'\1<MAC>', s, flags=re.IGNORECASE)
    s = re.sub(r'([?&](?:addr|address)=)([^&\s]+)', r'\1<MAC>', s, flags=re.IGNORECASE)
    # 经纬度坐标与地理定位信息
    s = re.sub(r'\b(lon|lat|longitude|latitude)\s*[=:]\s*-?\d{1,3}(?:\.\d+)?', r'\1=<COORD>', s, flags=re.IGNORECASE)
    s = re.sub(r'(?<![\d.])-?\d{1,3}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}(?![\d.])', '<COORD>,<COORD>', s)
    s = re.sub(r'(\[geo\]\s*)[^\r\n]+', r'\1<GEO_REDACTED>', s)
    s = re.sub(r'(定位\s*[:：]\s*)[^\r\n]+', r'\1<GEO_REDACTED>', s)
    # 城市/区县名称与定位关键词
    s = re.sub(r'weathercn:\d+', 'weathercn:<LOC_ID>', s, flags=re.IGNORECASE)
    s = re.sub(r'(使用插件已选地区|天气城市解析|手表已有城市|沿用手表已有城市)\s*[:：]\s*[^\r\n]+', r'\1: <LOC_REDACTED>', s)
    s = re.sub(r'(气象源=\S+\s+)([^\s(]+(?:\([^)]*\))?)', r'\1<LOC_REDACTED>', s)
    s = re.sub(r'(--?(?:region|city)\s*[= ]\s*)([^\s&"\']+)', r'\1<LOC_REDACTED>', s, flags=re.IGNORECASE)
    s = re.sub(r'\b(region|city|district|locationKey)\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s&,;)\r\n]+)',
               r'\1=<LOC_REDACTED>', s, flags=re.IGNORECASE)
    data = s.encode('utf-8', 'replace')
    if len(data) > DEBUG_MAX_BYTES:
        prefix = b'...[truncated]\n'
        tail = data[-(DEBUG_MAX_BYTES - len(prefix)):]
        # 对齐 UTF-8 首字节 (跳过截断在中间的延续字节 10xxxxxx)
        i = 0
        while i < len(tail) and (tail[i] & 0xC0) == 0x80:
            i += 1
        data = prefix + tail[i:]
    return data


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
    generate_multi.gen_constellation(brdc, os.path.join(EPOT, 'EPO_GAL_3.DAT'), gal, start, 'E', 100, 'gal')
    generate_multi.gen_constellation(brdc, os.path.join(EPOT, 'EPO_BDS_3.DAT'), bds, start, 'C', 200, 'bds')
    return {1: gr, 3: bds, 5: gal}


CLOUD_API_NAMES = {1: 'gps', 3: 'bds', 5: 'gal'}   # sxsznb /api/Ephemeris/{gps,bds,gal}
CLOUD_ORIGIN_IP = '8.156.42.220'
_GOOD_CLOUD_IP = {}
_CLOUD_IP_LOCK = _threading.Lock()


def _probe_cloud_ip(host, port=443):
    """为 ALLOWED_CLOUD_HOSTS 选最快可用 IP (避开代理 DNS 解析到不可达 CDN 节点导致 160s 超时)."""
    import socket
    with _CLOUD_IP_LOCK:
        cached = _GOOD_CLOUD_IP.get((host, port))
        if cached:
            return cached
        cands = []
        try:
            for item in socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM):
                ip = item[4][0]
                if ip not in cands:
                    cands.append(ip)
        except Exception:
            pass
        # 最多试 1 个 DNS IP (2s 超时), 不通立刻走 TLS 验证直连源站 IP (避免 8 个死节点串行卡 160s)
        cands = cands[:1]
        if CLOUD_ORIGIN_IP not in cands:
            cands.append(CLOUD_ORIGIN_IP)
        for ip in cands:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.settimeout(2.0)
                if s.connect_ex((ip, port)) == 0:
                    _GOOD_CLOUD_IP[(host, port)] = ip
                    return ip
            except Exception:
                pass
            finally:
                try: s.close()
                except Exception: pass
        return cands[-1] if cands else host


def _https_req_pinned(method, url, ip, body=None, headers=None, timeout=20):
    """带完整 TLS 证书校验的直连 HTTPS 请求 (仅绑定 IP, server_hostname 仍校验真实域名)."""
    import http.client, socket, ssl
    from urllib.parse import urlparse
    u = urlparse(url)
    host = u.hostname
    port = u.port or 443
    path = (u.path or '/') + (('?' + u.query) if u.query else '')
    ctx = ssl.create_default_context()

    class _PinnedHTTPS(http.client.HTTPSConnection):
        def connect(self):
            raw = socket.create_connection((ip, self.port), self.timeout)
            self.sock = ctx.wrap_socket(raw, server_hostname=host)

    req_hdrs = {
        'Host': host if port == 443 else f'{host}:{port}',
        'User-Agent': f'brdc2epo-push/{APP_VERSION}',
        'Connection': 'close',
    }
    if headers:
        req_hdrs.update(headers)
    conn = _PinnedHTTPS(host, port=port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=req_hdrs)
        resp = conn.getresponse()
        rbody = resp.read()
        return resp.status, rbody, {k.lower(): v for k, v in resp.getheaders()}
    finally:
        try: conn.close()
        except Exception: pass


def _https_get_pinned(url, ip, timeout=20):
    import urllib.error
    status, body, hdrs = _https_req_pinned('GET', url, ip, body=None, headers=None, timeout=timeout)
    if status >= 400:
        raise urllib.error.HTTPError(url, status, f'HTTP {status}', hdrs, None)
    return body


def _debug_https_request(method, url, body=None, headers=None, timeout=15):
    """向 sxsznb.cn/api/debug/* 发请求 (绕过失效系统代理 -> Pinned 源站 TLS -> curl.exe 兜底)."""
    import subprocess, urllib.request, urllib.error
    from urllib.parse import urlparse
    hdrs = {'User-Agent': f'epo-sync/{APP_VERSION}'}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=body, method=method, headers=hdrs)
    # 1) 直连 (跳过无效 socks5:// 系统代理)
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as r:
            return r.status, r.read(), {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, e.read(), {k.lower(): v for k, v in e.headers.items()}
    except Exception:
        pass
    # 2) 直连探测 IP / 源站 TLS
    try:
        host = (urlparse(url).hostname or '').lower()
        port = urlparse(url).port or 443
        ip = _probe_cloud_ip(host, port)
        return _https_req_pinned(method, url, ip, body=body, headers=hdrs, timeout=timeout)
    except Exception:
        pass
    # 3) curl.exe 兜底 (支持需走代理的环境)
    tmp_body = None
    try:
        cmd = ['curl.exe', '-sS', '--connect-timeout', '5', '--max-time', str(int(max(6, timeout))),
               '-X', method, '-w', '\n%{http_code}']
        for k, v in hdrs.items():
            cmd.extend(['-H', f'{k}: {v}'])
        if body is not None:
            import tempfile
            fd, tmp_body = tempfile.mkstemp(prefix='epodbg_', suffix='.txt')
            os.close(fd)
            with open(tmp_body, 'wb') as tf:
                tf.write(body)
            cmd.extend(['--data-binary', f'@{tmp_body}'])
        cmd.append(url)
        cr = subprocess.run(cmd, capture_output=True, timeout=timeout + 4, creationflags=0x08000000)
        if cr.returncode == 0 and cr.stdout:
            lines = cr.stdout.rsplit(b'\n', 1)
            if len(lines) == 2 and lines[1].strip().isdigit():
                return int(lines[1].strip()), lines[0], {}
        err_msg = (cr.stderr or b'').decode('utf-8', 'replace').strip()
        raise RuntimeError(err_msg or f'curl exit {cr.returncode}')
    finally:
        if tmp_body:
            try: os.remove(tmp_body)
            except Exception: pass


def check_debug_health(timeout=8):
    """健康检查: GET https://sxsznb.cn/api/debug/health -> (ok, info_dict_or_err)。"""
    try:
        code, body, _ = _debug_https_request('GET', DEBUG_HEALTH_URL, timeout=timeout)
        txt = body.decode('utf-8', 'replace')
        obj = json.loads(txt) if txt.strip() else {}
        if code == 200 and isinstance(obj, dict) and obj.get('ok') is True:
            return True, obj
        return False, f'HTTP {code}: {txt[:120]}'
    except Exception as e:
        return False, str(e)


def _format_run_log_text(address='', mode='', trigger='auto'):
    with _LOG_LOCK:
        lines = list(_RUN_LOGS)
    if not lines and os.path.isfile(LOG_FILE):
        try:
            with open(LOG_FILE, 'r', encoding='utf-8', errors='replace') as f:
                lines = [ln.rstrip('\r\n') for ln in f.readlines()[-400:]]
        except Exception:
            pass
    if not lines:
        return ''
    hdr = (
        f'# source=epo_sync version={APP_VERSION} trigger={trigger} '
        f'device={build_device_tag(address)} mode={mode or "cli"}\n'
        f'# local_time={time.strftime("%Y-%m-%dT%H:%M:%S%z")}\n'
    )
    return hdr + '\n'.join(lines) + '\n'


def upload_debug_log(log_text=None, source='epo_sync', device='', mode='', trigger='auto'):
    """检查健康状态并上传 DEBUG 日志至 POST https://sxsznb.cn/api/debug/log (永不抛出影响主流程)。"""
    try:
        if log_text is None:
            log_text = _format_run_log_text(address=device, mode=mode, trigger=trigger)
        payload = sanitize_debug_log(log_text)
        if not payload or not payload.strip():
            return False, 'empty_log'

        h_ok, h_info = check_debug_health(timeout=8)
        if h_ok:
            dbg(f'健康检查通过: service={h_info.get("service")} max_bytes={h_info.get("max_bytes")}')
        else:
            dbg(f'健康检查异常 ({h_info})，继续尝试上传...')

        dev_hdr = build_device_tag(device) if (not device or ':' in device) else str(device)[:128]
        hdrs = {
            'Content-Type': 'text/plain; charset=utf-8',
            'X-Debug-Source': str(source)[:128],
            'X-Debug-Version': APP_VERSION[:128],
            'X-Debug-Device': dev_hdr,
        }
        backoffs = (2.0, 5.0)
        last_err = ''
        for attempt in range(len(backoffs) + 1):
            try:
                code, body, rhdrs = _debug_https_request(
                    'POST', DEBUG_LOG_URL, body=payload, headers=hdrs, timeout=15)
                txt = body.decode('utf-8', 'replace')
                try:
                    obj = json.loads(txt) if txt.strip() else {}
                except Exception:
                    obj = {}
                if code == 201 and isinstance(obj, dict) and obj.get('ok') is True:
                    log(f'[DEBUG] 调试日志已上传: id={obj.get("id")} bytes={obj.get("bytes")}')
                    return True, obj
                err_code = obj.get('error') or f'http_{code}'
                err_msg = obj.get('message') or txt[:120]
                last_err = f'HTTP {code} ({err_code}): {err_msg}'
                # 4xx (429 除外) 按接口规范不重试
                if 400 <= code < 500 and code != 429:
                    break
                if attempt < len(backoffs):
                    wait = backoffs[attempt]
                    if code == 429:
                        ra = rhdrs.get('retry-after', '')
                        if str(ra).strip().isdigit():
                            wait = min(max(float(ra), wait), 15.0)
                    time.sleep(wait)
                    continue
                break
            except Exception as e:
                last_err = str(e)
                if attempt < len(backoffs):
                    time.sleep(backoffs[attempt])
                    continue
                break
        log(f'[DEBUG] 日志上传失败，可稍后重试 ({last_err})')
        return False, last_err
    except Exception as e:
        log(f'[DEBUG] 日志上传失败，可稍后重试 ({e})')
        return False, str(e)


def _maybe_daemon_upload(address, trigger='daemon'):
    global _LAST_DAEMON_UPLOAD_TS
    if not DEBUG_MODE:
        return
    now = time.time()
    if now - _LAST_DAEMON_UPLOAD_TS < 60.0:
        return
    _LAST_DAEMON_UPLOAD_TS = now
    upload_debug_log(device=address, mode='daemon', trigger=trigger)


def _http_get(url, retries=5, timeout=20):
    """GET 带 429/5xx 退避重试 + CDN 死节点快速切源站。云端 API 有限流。"""
    import urllib.request, urllib.error
    from urllib.parse import urlparse
    u = urlparse(url)
    host = (u.hostname or '').lower()
    use_pinned = (u.scheme or '').lower() == 'https' and host in ALLOWED_CLOUD_HOSTS
    delay = 2.0
    for i in range(retries):
        try:
            if use_pinned:
                ip = _probe_cloud_ip(host, u.port or 443)
                return _https_get_pinned(url, ip, timeout=timeout)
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
            if use_pinned:
                _GOOD_CLOUD_IP.pop((host, u.port or 443), None)
            if i < retries - 1:
                log(f'  下载异常 {e}, {delay:.0f}s 后重试'); time.sleep(delay); delay = min(delay * 2, 30)
                continue
            raise
    raise RuntimeError(f'下载失败 (重试耗尽): {url}')


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _utc_6h_slot(dt=None):
    dt = dt or _utc_now()
    return dt.replace(hour=(dt.hour // 6) * 6, minute=0, second=0, microsecond=0)


def _fetch_one_cloud(dt, base, api_style, manifest, outdir):
    import hashlib, struct
    fname = CLOUD_FILES[dt]
    url = base + '/' + (CLOUD_API_NAMES[dt] if api_style else fname)
    dst = os.path.join(outdir, fname)
    blob = _http_get(url, retries=5, timeout=20)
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
    return dt, dst, len(blob), n, ok, got


def fetch_cloud(base, outdir=SCRIPT_DIR):
    """从云端并行下载最新 EPO。支持两种 base:
      ① API 风格 (含 'Ephemeris'): {base}/gps {base}/bds {base}/gal 各返回原始 EPO 字节。
      ② 文件风格: {base}/epo_gr_fresh.dat 等 (+可选 manifest.json 校验 md5)。
    下载后统一存为 SCRIPT_DIR/epo_*_fresh.dat, 做 XOR 自检, 返回 {1:gr,3:bds,5:gal}。"""
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor
    api_style = 'ephemeris' in base.lower()
    base = base.rstrip('/')
    log(f'[1/2] 云端并行下载 EPO: {base} ({"API" if api_style else "文件"}风格)')
    manifest = None
    if not api_style:
        try:
            import json
            with urllib.request.urlopen(base + '/manifest.json', timeout=15) as r:
                manifest = json.loads(r.read().decode('utf-8'))
        except Exception as e:
            log(f'  无 manifest.json ({e})')
    results = {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = {dt: ex.submit(_fetch_one_cloud, dt, base, api_style, manifest, outdir)
                for dt in (1, 3, 5)}
        for dt in (1, 3, 5):
            _, dst, blen, n, ok, got = futs[dt].result()
            log(f'  {CLOUD_API_NAMES[dt]}: {blen}B {n}rec XOR={ok}/{n} md5={got[:12]}')
            results[dt] = dst
    return results


ASTROBOX_EXE = r'C:\Program Files\AstroBox\AstroBox-ng.exe'
ASTROBOX_NAMES = ['AstroBox-ng.exe', 'AstroBox.exe']


def kill_astrobox():
    """kill AstroBox 主进程让出 SPP 通道 (外部 Python 是独立进程, 不受影响)。"""
    import subprocess
    killed = False
    for name in ASTROBOX_NAMES:
        try:
            r = subprocess.run(['taskkill', '/F', '/IM', name],
                               capture_output=True, timeout=15,
                               creationflags=0x08000000)
            if r.returncode == 0:
                log(f'已 kill {name}')
                killed = True
        except Exception:
            pass
    if killed:
        time.sleep(1.2)   # 给 OS 释放 RFCOMM 句柄


def restart_astrobox():
    """推送完重启 AstroBox ( detached, 不随本进程退出)。"""
    if not os.path.exists(ASTROBOX_EXE):
        log(f'AstroBox exe 不存在, 跳过重启: {ASTROBOX_EXE}')
        return
    try:
        os.startfile(ASTROBOX_EXE)   # GUI 程序用 startfile 可靠拉起 (独立于本进程)
        log('已重启 AstroBox')
    except Exception as e:
        log(f'重启 AstroBox 失败: {e}')


def reset_bt_device(address):
    """复位 Windows 蓝牙设备节点: kill 掉 AstroBox 后手表 SPP 服务偶发卡死,
    禁用再启用 PnP 节点可让链路立刻恢复。仅在连不上时尝试一次。"""
    import subprocess
    mac = address.replace(':', '').upper()
    try:
        ps = ("Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | "
              "Where-Object { $_.InstanceId -like '*DEV_%s*' } | "
              "Select-Object -ExpandProperty InstanceId" % mac)
        r = subprocess.run(['powershell', '-NoProfile', '-Command', ps],
                           capture_output=True, text=True, timeout=40,
                           creationflags=0x08000000)
        iid = (r.stdout or '').strip().splitlines()[0] if r.stdout.strip() else ''
        if not iid:
            log('BT 复位: 未找到设备节点 (跳过)')
            return False
        for act in ('Disable-PnpDevice', 'Enable-PnpDevice'):
            subprocess.run(['powershell', '-NoProfile', '-Command',
                            act, '-InstanceId', iid, '-Confirm:$false'],
                           capture_output=True, text=True, timeout=40,
                           creationflags=0x08000000)
            time.sleep(3)
        log('BT 复位: 已重启蓝牙设备节点')
        return True
    except Exception as e:
        log('BT 复位失败: %s' % e)
        return False


def _connect_once(address, key, channel, tries, backoff):
    for i in range(tries):
        s = XiaomiSession(address, key, channel, verbose=DEBUG_MODE)
        if DEBUG_MODE:
            s.log = lambda *parts: dbg('[SPP] ' + ' '.join(str(x) for x in parts))
        try:
            if s.connect() and s.session_config() is not None and s.authenticate():
                dbg(f'BT 认证连接成功: channel={channel} attempt={i + 1}')
                return s
            log(f'连接/认证失败 (尝试 {i + 1}/{tries})')
        except Exception as e:
            log(f'连接异常 (尝试 {i + 1}/{tries}): {e}')
            if DEBUG_MODE:
                dbg(traceback.format_exc().strip())
        try: s.close()
        except Exception: pass
        if i < tries - 1:
            time.sleep(backoff)
    return None


def connect_with_retry(address, key, channel, tries=6, backoff=5.0):
    s = _connect_once(address, key, channel, tries, backoff)
    if s is not None:
        return s
    if reset_bt_device(address):
        time.sleep(4)
        return _connect_once(address, key, channel, tries, backoff)
    return None


STAR_GAP_S = 0.25      # 三星座之间短暂间隔 (与 Mi Fitness 背靠背推送一致)
CLOSE_WAIT_S = 2.5     # 三星座全部推完后等待手表落盘与确认


def push_all(p, data, only_dts=(1, 3, 5), gap=None, post_wait=0.5):
    """依次推送指定星座列表, 确保全部送达。返回 (pushed_labels, pushed_dts)。"""
    gap = STAR_GAP_S if gap is None else gap
    pushed = []
    pushed_dts = set()
    order = tuple(only_dts)
    for idx, dt in enumerate(order):
        ok = p.push_one(dt, epo=data[dt], label='brdc_' + LABEL[dt],
                        gnss_mode='once', post_wait=post_wait)
        if ok:
            pushed.append(LABEL[dt])
            pushed_dts.add(dt)
        if idx < len(order) - 1:
            time.sleep(gap)
    return pushed, pushed_dts


def push_window(p, data, initial_wait=5.0, next_wait=3.5, max_total=35.0):
    """动态监听窗口: 等首个公告最多 initial_wait 秒; 一旦开始公告则跟推,
    每推完一个星座再等 next_wait 秒看是否有下一公告; 三星座齐或超时即刻结束。"""
    pushed = []
    pushed_dts = set()
    t_hard = time.time() + max_total
    while len(pushed_dts) < 3:
        rem_hard = t_hard - time.time()
        if rem_hard <= 0:
            break
        wait_s = min(rem_hard, next_wait if pushed_dts else initial_wait)
        ct = p.wait_announce(timeout=wait_s)
        if ct is None:
            break
        dt = ANNOUNCE_TO_DATA.get(ct)
        if dt is None:
            log(f'  unknown announce {ct}'); continue
        if dt in pushed_dts:
            log(f'  duplicate announce={ct} ({LABEL[dt]}), skip')
            continue
        log(f'  announce={ct} -> push {LABEL[dt]}')
        if p.push_one(dt, epo=data[dt], label='brdc_' + LABEL[dt],
                      gnss_mode='once', post_wait=0.35):
            pushed.append(LABEL[dt])
            pushed_dts.add(dt)
        if len(pushed_dts) < 3:
            time.sleep(STAR_GAP_S)
    return pushed, pushed_dts


def run_once(a, data, weather_city=None, city_forced=False):
    manage = getattr(a, 'manage_astrobox', False)
    if manage:
        kill_astrobox()
    s = connect_with_retry(a.address, a.authkey, a.channel,
                           tries=(15 if manage else 6), backoff=(1.0 if manage else 5.0))
    if not s:
        log('CONNECT FAIL (AstroBox 占用? 关掉 AstroBox 或等它让出通道)')
        if manage:
            restart_astrobox()
        return 1
    try:
        p = EphPusher(s, a.lon, a.lat, verbose=DEBUG_MODE)
        if DEBUG_MODE:
            p.log = lambda *parts: log(' '.join(str(x) for x in parts))
        if weather_city is not None:
            try:
                log('[天气] 同步推送手表系统天气...')
                weather_push.push_weather(p, weather_city, log_fn=log, city_forced=city_forced)
            except Exception as we:
                log(f'[天气] 推送失败(不影响星历): {we}')
                try:
                    a._had_debug_error = True
                except Exception:
                    pass
                if DEBUG_MODE:
                    dbg(traceback.format_exc().strip())
        if getattr(a, 'force', False):
            log('[2/2] 已连接, 强制推送三星座 (force-prepare + CRC32)')
            pushed, pushed_dts = push_all(p, data)
        else:
            # 混合: 短窗口收手表主动公告 (如全部主动公告 3-4s 内一次完成);
            # 无论公告了 0/1/2 个星座, 立即补齐剩余缺失星座, 确保三星座全部更新!
            log(f'[2/2] 已连接 {a.address}，监听手表自动同步公告')
            pushed, pushed_dts = push_window(
                p, data, initial_wait=min(a.listen, 5.0), next_wait=3.5)
            missing = [dt for dt in (1, 3, 5) if dt not in pushed_dts]
            if missing:
                if not pushed:
                    log('  无自动公告 -> 强制推送三星座')
                else:
                    log(f'  补推未公告星座 -> {[LABEL[dt] for dt in missing]}')
                more, more_dts = push_all(p, data, only_dts=missing)
                pushed.extend(more)
                pushed_dts.update(more_dts)
        log(f'PUSHED: {pushed}')
        if pushed:
            log(f'  等待手表落盘确认 ({CLOSE_WAIT_S:.1f}s)')
            p.drain_watch_cmds(timeout=CLOSE_WAIT_S)
        return 0 if len(pushed_dts) == 3 else 4
    finally:
        try: s.close()
        except Exception: pass
        if manage:
            time.sleep(0.5)
            restart_astrobox()


def run_weather_once(a, city_info, city_forced=False):
    """仅推送实时+7日+23小时系统天气到手表 (不推星历)。"""
    manage = getattr(a, 'manage_astrobox', False)
    if manage:
        kill_astrobox()
    s = connect_with_retry(a.address, a.authkey, a.channel,
                           tries=(15 if manage else 6), backoff=(1.0 if manage else 5.0))
    if not s:
        log('CONNECT FAIL (AstroBox 占用? 关掉 AstroBox 或等它让出通道)')
        if manage:
            restart_astrobox()
        return 1
    try:
        p = EphPusher(s, a.lon, a.lat, verbose=DEBUG_MODE)
        if DEBUG_MODE:
            p.log = lambda *parts: log(' '.join(str(x) for x in parts))
        log(f'[天气] 已连接 {a.address}, 推送实时/7日/23小时天气...')
        p.drain_watch_cmds(timeout=0.5)
        weather_push.push_weather(p, city_info, log_fn=log, city_forced=city_forced)
        log('WEATHER PUSH OK')
        return 0
    except Exception as e:
        log(f'WEATHER PUSH FAIL: {e}')
        if DEBUG_MODE:
            dbg(traceback.format_exc().strip())
        return 2
    finally:
        try: s.close()
        except Exception: pass
        if manage:
            time.sleep(0.5)
            restart_astrobox()


def _sleep_stop(sec):
    end = time.time() + sec
    while time.time() < end:
        if os.path.exists(STOP_FLAG):
            return True
        time.sleep(min(1.0, max(0.05, end - time.time())))
    return os.path.exists(STOP_FLAG)


def daemon(a, brdc):
    """常驻: 断线重连 + 抓手表自动同步公告。每 6 小时随服务端更新刷新 EPO。"""
    log('=== DAEMON 模式: 常驻监听手表自动同步, 断线自动重连 ===')
    manage = getattr(a, 'manage_astrobox', False)
    if manage:
        kill_astrobox()
    cur_slot = None
    data = None
    try: os.remove(STOP_FLAG)
    except OSError: pass
    while True:
        if os.path.exists(STOP_FLAG):
            log('收到 stop 旗标, 守护退出 (归还 AstroBox)')
            if manage:
                restart_astrobox()
            break
        slot = _utc_6h_slot()
        if slot != cur_slot or data is None:
            try:
                if getattr(a, 'cloud', None):
                    files = fetch_cloud(a.cloud)
                else:
                    b = resolve_brdc(brdc)
                    if not b:
                        log('无广播文件, 60s 后重试')
                        if _sleep_stop(60): continue
                        continue
                    files = generate_all(b, slot)
                data = {dt: open(f, 'rb').read() for dt, f in files.items()}
                cur_slot = slot
                log(f'已就绪本时段 EPO slot={slot} UTC (cloud={getattr(a, "cloud", None) or "本地生成"})')
            except Exception as e:
                log(f'EPO 就绪失败: {e}, 60s 后重试')
                if _sleep_stop(60): continue
                continue
        s = connect_with_retry(a.address, a.authkey, a.channel, tries=60, backoff=1.0)
        if not s:
            log('连不上 (AstroBox 占用?), 30s 后重试')
            _maybe_daemon_upload(a.address, trigger='daemon_connect_fail')
            if _sleep_stop(30): continue
            continue
        try:
            p = EphPusher(s, a.lon, a.lat, verbose=DEBUG_MODE)
            if DEBUG_MODE:
                p.log = lambda *parts: log(' '.join(str(x) for x in parts))
            log('已连接, 监听手表同步公告 (主动探测 + 手表 resume / 周期自动同步)...')
            idle = 0
            while True:
                if os.path.exists(STOP_FLAG):
                    log('收到 stop 旗标, 断开归还 AstroBox'); break
                if _utc_6h_slot() != cur_slot:
                    log('进入新 6h 星历时段, 准备刷新 EPO'); break
                ct = p.wait_announce(timeout=10.0)
                if ct is None:
                    if not s.client.connected:
                        log('连接断开, 重连'); break
                    idle += 1
                    if idle % 3 == 0:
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
                if p.push_one(dt, epo=data[dt], label='brdc_' + LABEL[dt],
                              gnss_mode='once', post_wait=0.35):
                    log(f'  {LABEL[dt]} 推送成功')
                time.sleep(STAR_GAP_S)
        except Exception as e:
            log(f'会话异常: {e}, 重连')
            if DEBUG_MODE:
                dbg(traceback.format_exc().strip())
            _maybe_daemon_upload(a.address, trigger='daemon_exception')
        finally:
            try: s.close()
            except Exception: pass
        _sleep_stop(3)


def _mark_plugin_launcher_ready():
    """Write launcher_ready.flag into installed AstroBox plugin folder when present."""
    appdata = os.environ.get('APPDATA', '')
    if not appdata:
        return
    pdir = os.path.join(appdata, 'moe.astralsight.astrobox', 'plugins',
                        'Xiaomi Watch Ephemeris Sync')
    if os.path.isdir(pdir):
        try:
            with open(os.path.join(pdir, 'launcher_ready.flag'), 'w', encoding='utf-8') as f:
                f.write(f'ready {int(time.time())}\n')
        except Exception:
            pass


def main():
    global DEBUG_MODE
    ap = argparse.ArgumentParser()
    ap.add_argument('--brdc', help='RINEX 广播星历文件 (.rnx, 已解压)。缺省自动选 gnss_data 最新')
    ap.add_argument('--start', default=None, help='EPO 起始时刻 ISO (默认=当前 UTC 对齐 6h)')
    ap.add_argument('--address', default=WATCH, help='手表 MAC, 多表用逗号分隔')
    ap.add_argument('--authkey', default=None, help='手表 authkey (32hex)。缺省自动从 AstroBox 提取')
    ap.add_argument('--channel', type=int, default=5)
    ap.add_argument('--lon', type=float, default=float(os.environ.get('EPO_LON', '0') or 0))
    ap.add_argument('--lat', type=float, default=float(os.environ.get('EPO_LAT', '0') or 0))
    ap.add_argument('--region', default=None,
                    help='地区预设名(如 chengdu) 或 "lon,lat"。缺省用 Windows/IP 自动检测')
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
    ap.add_argument('--weather', action='store_true', help='仅推送手表原生天气数据 (实况/7日/23小时)')
    ap.add_argument('--with-weather', action='store_true', help='推送星历同时同步推送手表天气')
    ap.add_argument('--city', default=None, help='天气城市名 (如 成都/泸县; 缺省按经纬度/手表城市自动解析)')
    ap.add_argument('--no-debug', action='store_true',
                    help='不以 DEBUG 模式运行 (关闭详细调试日志并禁止上传到 sxsznb.cn)')
    ap.add_argument('--debug-health', action='store_true',
                    help='检查 DEBUG 日志上传服务健康状态 (GET /api/debug/health) 后退出')
    ap.add_argument('--upload-debug-log', action='store_true',
                    help='检查健康状态并上传本地 eph_push.log 末尾诊断日志后退出')
    a = ap.parse_args()
    a.manage_astrobox = a.kill_astrobox

    if a.list_regions:
        print(geo_lookup.list_regions())
        return

    if a.debug_health:
        ok, info = check_debug_health(timeout=10)
        print(json.dumps({'ok': ok, 'health': info}, ensure_ascii=False))
        sys.exit(0 if ok else 1)

    if a.upload_debug_log:
        if not resolve_debug_mode(a, url_debug=parse_eph_debug_flag(a.url or os.environ.get('EPH_URL', ''))):
            print('DEBUG 模式已关闭 (--no-debug / EPH_NO_DEBUG / 插件开关), 跳过日志上传')
            sys.exit(0)
        if not os.path.isfile(LOG_FILE):
            print('no eph_push.log found')
            sys.exit(1)
        raw_txt = open(LOG_FILE, 'r', encoding='utf-8', errors='replace').read()
        ok, res = upload_debug_log(raw_txt, device=resolve_address(), mode='manual_upload', trigger='manual')
        print(json.dumps({'ok': ok, 'result': res}, ensure_ascii=False))
        sys.exit(0 if ok else 2)

    # 协议唤起的 URL 经环境变量传递 (先 detach 再定位, 避免重复定位耗时和 stop 误联网)
    if not a.url and os.environ.get('EPH_URL'):
        a.url = os.environ['EPH_URL']
    url_debug = None
    run_mode_tag = 'cli'
    if a.url:
        if os.environ.get('EPH_DETACHED') != '1':
            import subprocess
            env = dict(os.environ, EPH_DETACHED='1', EPH_URL=a.url,
                       PYTHONIOENCODING='utf-8')
            if a.no_debug:
                env['EPH_NO_DEBUG'] = '1'
            child_cmd = [sys.executable, os.path.abspath(__file__)] + (['--no-debug'] if a.no_debug else [])
            flags = 0x08000000 | 0x01000000  # CREATE_NO_WINDOW|BREAKAWAY_JOB
            try:
                subprocess.Popen(child_cmd, env=env, creationflags=flags, close_fds=True)
            except Exception:
                subprocess.Popen(child_cmd, env=env, close_fds=True)
            os._exit(0)
        try: os.system('title 星历推送 Ephemeris Sync')
        except Exception: pass
        mode, addr, cloud = parse_eph_url(a.url)
        url_debug = parse_eph_debug_flag(a.url)
        run_mode_tag = f'url:{mode}'
        if mode == 'stop':
            open(STOP_FLAG, 'w').write('stop')
            log('已置 stop 旗标, 守护将退出'); os._exit(0)
        DEBUG_MODE = resolve_debug_mode(a, url_debug=url_debug)
        log(f'AstroBox 唤起: mode={mode} addr={addr} cloud={cloud}')
        _mark_plugin_launcher_ready()
        a.address = addr
        if cloud:
            a.cloud = cloud
        a.manage_astrobox = True   # 插件唤起: kill AstroBox 抢通道, 推完重启
        if mode == 'daemon':
            a.daemon = True
        elif mode == 'sync':
            a.with_weather = True
        elif mode == 'weather':
            a.weather = True
    else:
        DEBUG_MODE = resolve_debug_mode(a, url_debug=None)

    if DEBUG_MODE:
        log('运行模式: DEBUG 模式 (默认开启, 仅异常/失败时自动采集脱敏日志上报; 使用 --no-debug 或插件开关可关闭)')
        dbg(f'version={APP_VERSION} os={platform.platform()} py={sys.version.split()[0]} '
            f'script_mode={run_mode_tag} region={a.region} city={a.city} cloud={a.cloud}')
    else:
        log('运行模式: 不以 DEBUG 模式运行 (详细调试与日志上传已禁用)')

    if not a.gen_only:
        if (a.lon or a.lat) and (a.lon != 0 or a.lat != 0):
            a.lon, a.lat, geo_label = float(a.lon), float(a.lat), '手动指定'
        else:
            a.lon, a.lat, geo_label = geo_lookup.resolve(
                lon=a.lon, lat=a.lat, region=a.region, verbose=DEBUG_MODE)
        log(f'定位: {geo_label} -> lon={a.lon:.4f} lat={a.lat:.4f}')
        if a.lon == 0 and a.lat == 0:
            log('警告: 未取到经纬度, 手表首次定位会变慢; 可用 --region chengdu 手动指定')

        a.address = resolve_address(a.address.split(',')[0] if a.address else None)
        if not a.address:
            log('未找到手表 MAC: 请连一次 AstroBox, 或用 --address 指定')
            if DEBUG_MODE:
                upload_debug_log(device='', mode=run_mode_tag, trigger='no_mac')
            sys.exit(1)
        a.authkey = resolve_authkey(a.address.split(',')[0], a.authkey)

    if a.weather:
        saved_city, saved_query = (None, None) if a.city else weather_push.load_plugin_weather_city()
        if saved_city is not None:
            weather_city = saved_city
            city_forced = True
            log(f'使用插件已选地区: {weather_city["city"]}·{weather_city["district"]} ({weather_city["location_key"]})')
        else:
            q_city = a.city or saved_query
            city_forced = bool(q_city)
            weather_city = weather_push.resolve_city(a.lon, a.lat, city_query=q_city)
            log(f'天气城市解析: {weather_city["city"]}·{weather_city["district"]} ({weather_city["location_key"]})')
        addresses = [x.strip() for x in a.address.split(',') if x.strip()]
        rc = 0
        for addr in addresses:
            a.address = addr
            if len(addresses) > 1:
                a.authkey = resolve_authkey(addr, None)
                log(f'=== 多表天气: {addr} ===')
            rc |= run_weather_once(a, weather_city, city_forced=city_forced)
        if DEBUG_MODE and rc != 0:
            upload_debug_log(device=a.address, mode=run_mode_tag, trigger=f'weather_rc_{rc}')
        sys.stdout.flush(); sys.stderr.flush()
        if getattr(a, 'url', None):
            print('\n' + '=' * 46)
            print('  天气推送完成。' + ('AstroBox 已重启。' if getattr(a, 'manage_astrobox', False) else ''))
            print('  手表「天气」应用应已更新实况与未来预报。')
            print('=' * 46)
            try:
                sys.stdin.fileno()
                if sys.stdin.isatty():
                    input('按回车关闭此窗口...')
                else:
                    time.sleep(2)
            except Exception:
                time.sleep(2)
        os._exit(rc)

    # 数据源优先级: --cloud > --brdc/--gen-only/--use-files > 云端预生成 EPO (download.sxsznb.cn)
    brdc = None
    if a.cloud:
        pass
    elif a.use_files or a.brdc or a.gen_only:
        pass
    else:
        a.cloud = CLOUD_URL
        log(f'默认数据源: 云端预生成 EPO {a.cloud}')

    if not a.use_files and not a.cloud:
        brdc = resolve_brdc(a.brdc)
        if not brdc:
            log(f'云端不可用且无本地广播, 尝试下载托管广播 {BRDC_URL}'); brdc = resolve_brdc(a.brdc)
        if not brdc:
            log('需要 --brdc <file.rnx> 或 --cloud <EPO基址>')
            if DEBUG_MODE:
                upload_debug_log(device=a.address, mode=run_mode_tag, trigger='no_brdc')
            sys.exit(1)
        log(f'广播文件: {brdc}')

    if a.daemon:
        try:
            daemon(a, brdc)
        except Exception:
            if DEBUG_MODE:
                dbg(traceback.format_exc().strip())
                upload_debug_log(device=a.address, mode=run_mode_tag, trigger='daemon_crash')
            raise
        return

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
        start = datetime.datetime.fromisoformat(a.start) if a.start else _utc_6h_slot()
        files = generate_all(brdc, start)
    if a.gen_only:
        log('gen-only 完成。')
        return

    weather_city = None
    city_forced = bool(a.city)
    if a.with_weather:
        saved_city, saved_query = (None, None) if a.city else weather_push.load_plugin_weather_city()
        if saved_city is not None:
            weather_city = saved_city
            city_forced = True
        else:
            q_city = a.city or saved_query
            city_forced = bool(q_city)
            weather_city = weather_push.resolve_city(a.lon, a.lat, city_query=q_city)
    data = {dt: open(f, 'rb').read() for dt, f in files.items()}
    addresses = [x.strip() for x in a.address.split(',') if x.strip()]
    rc = 0
    for addr in addresses:
        a.address = addr
        if len(addresses) > 1:
            a.authkey = resolve_authkey(addr, None)
            log(f'=== 多表: {addr} ===')
        rc |= run_once(a, data, weather_city=weather_city, city_forced=city_forced)
    if DEBUG_MODE and (rc != 0 or getattr(a, '_had_debug_error', False)):
        upload_debug_log(device=a.address, mode=run_mode_tag, trigger=f'push_rc_{rc}')
    sys.stdout.flush(); sys.stderr.flush()
    if getattr(a, 'url', None):
        print('\n' + '=' * 46)
        print('  完成。' + ('AstroBox 已重启。' if getattr(a, 'manage_astrobox', False) else ''))
        print('  手表星历页应显示「有效 / 2天23小时」。')
        if a.with_weather:
            print('  手表「天气」应用实况与未来预报已同步更新。')
        print('=' * 46)
        try:
            sys.stdin.fileno()
            if sys.stdin.isatty():
                input('按回车关闭此窗口...')
            else:
                time.sleep(2)
        except Exception:
            time.sleep(2)
    os._exit(rc)


if __name__ == '__main__':
    try:
        main()
    except SystemExit as _se:
        if _se.code not in (None, 0) and DEBUG_MODE:
            dbg(f'SystemExit code={_se.code}')
            upload_debug_log(trigger=f'sysexit_{_se.code}')
        raise
    except Exception:
        log('未捕获异常:\n' + traceback.format_exc())
        if DEBUG_MODE:
            upload_debug_log(trigger='unhandled_exception')
        sys.exit(1)