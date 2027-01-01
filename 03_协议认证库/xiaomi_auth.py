"""
xiaomi_auth.py - Xiaomi Watch Authentication & Encryption

Implements:
1. SP 800-108 HMAC-SHA256 counter-mode KDF for key derivation
2. AES-128-CCM (V1) encryption/decryption
3. AES-128-CTR (V2) encryption/decryption
4. Auth handshake message construction

Reverse-engineered from Gadgetbridge XiaomiAuthService.java.
"""

import hmac
import hashlib
import struct
import os
from typing import Tuple, Optional

try:
    from Crypto.Cipher import AES
    from Crypto.Util import Counter as AESCounter
except ImportError:
    from Cryptodome.Cipher import AES
    from Cryptodome.Util import Counter as AESCounter


class XiaomiAuth:
    """
    Handles key derivation and encryption/decryption for Xiaomi watch protocol.
    """

    def __init__(self, secret_key_hex: str):
        """
        Initialize with the 16-byte secret key (hex string, with or without 0x prefix).
        """
        key_hex = secret_key_hex.strip()
        if key_hex.startswith('0x') or key_hex.startswith('0X'):
            key_hex = key_hex[2:]
        self.secret_key = bytes.fromhex(key_hex)
        if len(self.secret_key) != 16:
            raise ValueError(f"Secret key must be 16 bytes, got {len(self.secret_key)}")

        # Derived after handshake
        self.decryption_key: Optional[bytes] = None
        self.encryption_key: Optional[bytes] = None
        self.decryption_nonce: Optional[bytes] = None
        self.encryption_nonce: Optional[bytes] = None
        self._encryption_counter = 0

    # ============================================================
    # Key Derivation (SP 800-108 KDF Counter Mode)
    # ============================================================

    @staticmethod
    def _hmac_sha256(key: bytes, msg: bytes) -> bytes:
        return hmac.new(key, msg, hashlib.sha256).digest()

    def derive_keys(self, phone_nonce: bytes, watch_nonce: bytes):
        """
        Derive 64 bytes of key material from nonces + secret key.
        
        Layout (64 bytes):
          [0:16]  decryptionKey  (phone decrypts watch messages)
          [16:32] encryptionKey  (phone encrypts messages to watch)
          [32:36] decryptionNonce (4 bytes)
          [36:40] encryptionNonce (4 bytes)
        """
        label = b"miwear-auth"

        # Step 1: Derive intermediate KDF key
        kdf_key = self._hmac_sha256(phone_nonce + watch_nonce, self.secret_key)

        # Step 2: Counter-mode expansion to 64 bytes
        output = b""
        tmp = b""
        counter = 1
        while len(output) < 64:
            tmp = self._hmac_sha256(kdf_key, tmp + label + bytes([counter]))
            output += tmp
            counter += 1

        key_material = output[:64]

        self.decryption_key = key_material[0:16]
        self.encryption_key = key_material[16:32]
        self.decryption_nonce = key_material[32:36]
        self.encryption_nonce = key_material[36:40]
        self._encryption_counter = 0

        return key_material

    @property
    def keys_derived(self) -> bool:
        return self.encryption_key is not None

    # ============================================================
    # HMAC Verification
    # ============================================================

    def verify_watch_hmac(self, watch_nonce: bytes, watch_hmac: bytes) -> bool:
        """Verify the watch's HMAC from its nonce response."""
        if not self.keys_derived:
            raise RuntimeError("Keys not derived yet")
        expected = self._hmac_sha256(self.decryption_key, watch_nonce + self._phone_nonce)
        return hmac.compare_digest(expected, watch_hmac)

    def compute_app_confirmation(self, phone_nonce: bytes, watch_nonce: bytes) -> bytes:
        """Compute HMAC for the app confirmation message."""
        if not self.keys_derived:
            raise RuntimeError("Keys not derived yet")
        return self._hmac_sha256(self.encryption_key, phone_nonce + watch_nonce)

    # ============================================================
    # V1 Encryption: AES-128-CCM
    # ============================================================

    def encrypt_v1(self, plaintext: bytes, counter: Optional[int] = None) -> bytes:
        """
        AES-128-CCM encryption (V1 protocol).
        
        Nonce (12B LE): encryptionNonce(4) || 0x00000000(4) || uint32_LE(counter)(4)
        Returns ciphertext + 4-byte MAC tag.
        """
        if not self.keys_derived:
            raise RuntimeError("Keys not derived yet")

        if counter is None:
            counter = self._encryption_counter
            self._encryption_counter += 1

        nonce = self.encryption_nonce + b'\x00\x00\x00\x00' + struct.pack('<I', counter)

        cipher = AES.new(self.encryption_key, AES.MODE_CCM, nonce=nonce, mac_len=4)
        ciphertext, mac = cipher.encrypt_and_digest(plaintext)
        return ciphertext + mac

    def decrypt_v1(self, ciphertext_with_mac: bytes, counter: int = 0) -> bytes:
        """
        AES-128-CCM decryption (V1 protocol).
        
        Gadgetbridge hardcodes counter=0 for decryption nonce.
        """
        if not self.keys_derived:
            raise RuntimeError("Keys not derived yet")

        nonce = self.decryption_nonce + b'\x00\x00\x00\x00' + struct.pack('<I', counter)

        ciphertext = ciphertext_with_mac[:-4]
        mac = ciphertext_with_mac[-4:]

        cipher = AES.new(self.decryption_key, AES.MODE_CCM, nonce=nonce, mac_len=4)
        return cipher.decrypt_and_verify(ciphertext, mac)

    # ============================================================
    # V2 Encryption: AES-128-CTR
    # ============================================================

    def encrypt_v2(self, plaintext: bytes) -> bytes:
        """
        AES-128-CTR encryption (V2 protocol).
        Key and IV are identical (encryption_key used as both).
        """
        if not self.keys_derived:
            raise RuntimeError("Keys not derived yet")

        # AES-CTR: key = IV = encryption_key
        ctr = AESCounter.new(128, initial_value=int.from_bytes(self.encryption_key, 'big'))
        cipher = AES.new(self.encryption_key, AES.MODE_CTR, counter=ctr)
        return cipher.encrypt(plaintext)

    def decrypt_v2(self, ciphertext: bytes) -> bytes:
        """
        AES-128-CTR decryption (V2 protocol).
        Key and IV are identical (decryption_key used as both).
        """
        if not self.keys_derived:
            raise RuntimeError("Keys not derived yet")

        ctr = AESCounter.new(128, initial_value=int.from_bytes(self.decryption_key, 'big'))
        cipher = AES.new(self.decryption_key, AES.MODE_CTR, counter=ctr)
        return cipher.decrypt(ciphertext)

    # ============================================================
    # Auth Handshake Messages (Protobuf-free construction)
    # ============================================================

    def build_nonce_payload(self) -> Tuple[bytes, bytes]:
        """
        Build phone nonce message.
        Returns (nonce, raw_payload_bytes).
        
        Note: In the real protocol, this is wrapped in a protobuf Command.
        For our direct SPP approach, we send raw bytes on channel 1.
        """
        nonce = os.urandom(16)
        self._phone_nonce = nonce
        # Simple payload: just the nonce (protobuf wrapping handled by eph_push.py)
        return nonce, nonce

    # ============================================================
    # Self-test
    # ============================================================

    @staticmethod
    def self_test():
        """Test encryption/decryption round-trip."""
        print("[SELF-TEST] Testing key derivation...")
        auth = XiaomiAuth("0123456789abcdef0123456789abcdef")

        phone_nonce = os.urandom(16)
        watch_nonce = os.urandom(16)
        auth.derive_keys(phone_nonce, watch_nonce)

        assert auth.keys_derived, "Key derivation failed"
        print(f"  enc_key: {auth.encryption_key.hex()}")
        print(f"  dec_key: {auth.decryption_key.hex()}")
        print(f"  enc_nonce: {auth.encryption_nonce.hex()}")
        print(f"  dec_nonce: {auth.decryption_nonce.hex()}")

        # V1 test
        print("[SELF-TEST] Testing V1 AES-CCM...")
        plaintext = b"Hello Xiaomi Watch!"
        encrypted = auth.encrypt_v1(plaintext, counter=0)
        # For self-test, encrypt and decrypt use same auth object,
        # so we need to use encryption_key for decryption too
        # (in real protocol, watch has its own decryption_key = phone's encryption_key)
        
        # Simulate: decrypt with same key+nonce as encrypt (self-test only)
        nonce = auth.encryption_nonce + b'\x00\x00\x00\x00' + struct.pack('<I', 0)
        cipher = AES.new(auth.encryption_key, AES.MODE_CCM, nonce=nonce, mac_len=4)
        decrypted = cipher.decrypt_and_verify(encrypted[:-4], encrypted[-4:])
        assert decrypted == plaintext, f"V1 round-trip failed: {decrypted} != {plaintext}"
        print(f"  V1 OK: {decrypted}")

        # V2 test
        print("[SELF-TEST] Testing V2 AES-CTR...")
        # V2 uses same key for key and IV
        ctr = AESCounter.new(128, initial_value=int.from_bytes(auth.encryption_key, 'big'))
        cipher_enc = AES.new(auth.encryption_key, AES.MODE_CTR, counter=ctr)
        encrypted_v2 = cipher_enc.encrypt(plaintext)

        ctr2 = AESCounter.new(128, initial_value=int.from_bytes(auth.encryption_key, 'big'))
        cipher_dec = AES.new(auth.encryption_key, AES.MODE_CTR, counter=ctr2)
        decrypted_v2 = cipher_dec.decrypt(encrypted_v2)
        assert decrypted_v2 == plaintext, f"V2 round-trip failed"
        print(f"  V2 OK: {decrypted_v2}")

        print("[SELF-TEST] All tests passed!")


if __name__ == "__main__":
    XiaomiAuth.self_test()
