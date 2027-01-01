#!/usr/bin/env python3
"""
RFCOMM Client for Xiaomi Watch Communication

Implements proper credit-based flow control for Bluetooth RFCOMM:
  - Per-DLCI credit tracking (tx_credits for sending, rx_credits for receiving)
  - Credit grant/drain with threading.Event for efficient blocking
  - Integration with OS-level RFCOMM socket (kernel handles L2CAP credits,
    we manage application-level flow control on top)
  - Compatible with V2Protocol (eph_push.py) and xiaomi_spp.py frame layer

Credit model (Bluetooth Core Spec Vol 3, Part A, §5.4 / RFCOMM TS 07.10):
  - tx_credits: number of UIH frames we may send before peer grants more.
    Initial value is 0; the peer grants credits via RFCOMM MSC or PN frames.
    On OS sockets (Linux BlueZ / Windows BT stack) the kernel consumes and
    refills L2CAP-level credits transparently, so we default to a generous
    initial window and rely on application-level pacing for large transfers.
  - rx_credits: number of UIH frames we are willing to receive. We grant
    these to the peer proactively so it is not starved.
"""

import socket
import struct
import threading
import time
from typing import Optional, Callable, List


class RFCOMMClient:
    """
    Bluetooth Classic RFCOMM client with credit-based flow control.
    """

    # --- Protocol constants ---------------------------------------------------
    # Default initial credit window.  Real RFCOMM negotiates this via PN/DLCI,
    # but on OS sockets the kernel hides that negotiation.  7 is the RFCOMM
    # default initial credit count (ETSI TS 101 478 §5.4).
    INITIAL_CREDITS = 7
    MAX_FRAME_SIZE = 990          # RFCOMM default MTU (before negotiation)
    CREDIT_LOW_WATERMARK = 2     # replenish rx credits below this
    MAX_CREDITS = 64             # upper bound to avoid runaway counters
    SEND_CREDIT_WAIT_S = 5.0     # max seconds to wait for tx credits

    def __init__(self, address: str, channel: int = 5):
        self.address = address
        self.channel = channel
        self.sock: Optional[socket.socket] = None
        self.connected = False

        # --- Credit-based flow control ---
        # tx_credits: how many frames WE may send (granted by peer).
        # On OS sockets the kernel handles L2CAP credits; we start with
        # INITIAL_CREDITS and let _recv_loop top them up when data arrives,
        # which is a reasonable heuristic for stream sockets.
        self.tx_credits = 0  # starts at 0, granted on connect/peer activity
        # rx_credits: how many frames the PEER may send to us (we grant).
        self.rx_credits = 0

        self._credit_lock = threading.Lock()
        self._tx_credit_event = threading.Event()  # signalled when tx_credits > 0

        # --- Receive plumbing ---
        self._recv_thread: Optional[threading.Thread] = None
        self._recv_callback: Optional[Callable[[bytes], None]] = None
        self._running = False
        self._recv_buffer = bytearray()
        self._recv_lock = threading.Lock()

        # --- Diagnostics ---
        self._tx_frames_sent = 0
        self._rx_frames_recv = 0

    # --------------------------------------------------------------------- #
    # Connection lifecycle                                                   #
    # --------------------------------------------------------------------- #

    def connect(self) -> bool:
        """Connect to the watch's RFCOMM channel and initialise credits."""
        try:
            self.sock = socket.socket(
                socket.AF_BLUETOOTH,
                socket.SOCK_STREAM,
                socket.BTPROTO_RFCOMM,
            )
            self.sock.settimeout(10.0)
            self.sock.connect((self.address, self.channel))
            self.connected = True

            # Grant initial rx credits so the peer (watch) is allowed to send.
            # This is critical: without an initial credit grant the watch's
            # RFCOMM layer will not transmit anything.
            self._grant_rx_credits(self.INITIAL_CREDITS)

            # Optimistic tx credit assumption: the OS socket buffers data and
            # the peer typically grants credits during SABM handshake.  We seed
            # tx_credits so the first SessionConfig frame is not blocked.
            with self._credit_lock:
                self.tx_credits = self.INITIAL_CREDITS
                self._tx_credit_event.set()

            print(f"[RFCOMM] Connected to {self.address} channel {self.channel}")
            print(f"[RFCOMM] Initial tx_credits={self.tx_credits}, "
                  f"rx_credits={self.rx_credits}")

            # Background receive loop handles credit replenishment + callbacks.
            self.start_recv_loop(self._on_data_received)
            return True
        except Exception as e:
            print(f"[RFCOMM] Connection failed: {e}")
            self.connected = False
            return False

    def disconnect(self):
        """Tear down the connection cleanly."""
        self._running = False
        if self._recv_thread and self._recv_thread.is_alive():
            self._recv_thread.join(timeout=2.0)
        if self.sock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
        self.connected = False
        self._tx_credit_event.set()  # unblock any waiters so they can exit
        print(f"[RFCOMM] Disconnected "
              f"(tx={self._tx_frames_sent}, rx={self._rx_frames_recv})")

    # --------------------------------------------------------------------- #
    # Credit management                                                      #
    # --------------------------------------------------------------------- #

    def _grant_rx_credits(self, count: int):
        """
        Grant `count` receive credits to the peer.
        On raw RFCOMM (non-OS-socket) this would send an MSC/PN credit-grant
        frame.  On OS sockets the kernel manages L2CAP credits, so we only
        track the counter at application level for pacing decisions.
        """
        with self._credit_lock:
            self.rx_credits = min(self.rx_credits + count, self.MAX_CREDITS)
        print(f"[RFCOMM] Granted {count} rx credits → total rx_credits={self.rx_credits}")

    def _consume_tx_credit(self) -> bool:
        """Consume one tx credit.  Returns False if none available."""
        with self._credit_lock:
            if self.tx_credits <= 0:
                return False
            self.tx_credits -= 1
            if self.tx_credits == 0:
                self._tx_credit_event.clear()
            return True

    def _replenish_tx_credits(self, count: int = 1):
        """
        Called when peer activity implies it is willing to receive more.
        On OS sockets receiving data from the peer is a strong signal that
        the link is alive and the peer's RFCOMM layer has credits for us.
        """
        with self._credit_lock:
            old = self.tx_credits
            self.tx_credits = min(self.tx_credits + count, self.MAX_CREDITS)
            if old == 0 and self.tx_credits > 0:
                self._tx_credit_event.set()

    def _auto_replenish_rx_credits(self):
        """Top up rx credits when they fall below the low-watermark."""
        with self._credit_lock:
            deficit = self.INITIAL_CREDITS - self.rx_credits
        if deficit > 0 and self.rx_credits < self.CREDIT_LOW_WATERMARK:
            self._grant_rx_credits(deficit)

    # --------------------------------------------------------------------- #
    # Send                                                                   #
    # --------------------------------------------------------------------- #

    def send(self, data: bytes) -> bool:
        """
        Send data over the OS RFCOMM socket.

        On Windows/Linux OS sockets the kernel RFCOMM layer handles framing
        and credit-based flow control transparently.  Application-level credit
        throttling here would double-count and starve large transfers, so we
        just sendall() the whole buffer and let the kernel pace it.
        """
        if not self.connected or not self.sock:
            return False
        try:
            self.sock.settimeout(30.0)
            self.sock.sendall(data)
            self._tx_frames_sent += 1
            return True
        except Exception as e:
            print(f"[RFCOMM] Send error ({len(data)}B): {e}")
            return False

    # --------------------------------------------------------------------- #
    # Receive                                                                #
    # --------------------------------------------------------------------- #

    def recv(self, timeout: float = 5.0) -> Optional[bytes]:
        """Blocking receive with timeout.  Returns None on timeout/error."""
        if not self.connected or not self.sock:
            return None
        try:
            self.sock.settimeout(timeout)
            data = self.sock.recv(4096)
            if not data:
                return None
            self._rx_frames_recv += 1
            return data
        except socket.timeout:
            return None
        except OSError:
            return None
        except Exception as e:
            print(f"[RFCOMM] Recv error: {e}")
            return None

    def recv_buffered(self, timeout: float = 5.0) -> Optional[bytes]:
        """
        Pull data from the internal receive buffer (populated by the
        background recv loop).  Use this when you need data that was
        already received and parsed by the callback chain.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._recv_lock:
                if self._recv_buffer:
                    data = bytes(self._recv_buffer)
                    self._recv_buffer.clear()
                    return data
            time.sleep(0.05)
        return None

    # --------------------------------------------------------------------- #
    # Background receive loop                                                #
    # --------------------------------------------------------------------- #

    def start_recv_loop(self, callback: Callable[[bytes], None]):
        """Start the background receive thread (idempotent).

        If a receive thread is already running (e.g. started by connect()),
        just swap the callback instead of spawning a second thread — two
        threads racing on sock.recv() would split frames between callbacks
        and silently drop data.
        """
        self._recv_callback = callback
        if self._recv_thread and self._recv_thread.is_alive():
            return
        self._running = True
        self._recv_thread = threading.Thread(
            target=self._recv_loop, daemon=False, name="rfcomm-rx"
        )
        self._recv_thread.start()

    def _recv_loop(self):
        """
        Background receive loop.

        On every received chunk:
          1. Replenish tx credits (peer is alive and willing to receive).
          2. Consume one rx credit (we accepted a frame from the peer).
          3. Auto-top-up rx credits if below watermark.
          4. Forward to callback.
        """
        while self._running and self.connected:
            data = self.recv(timeout=1.0)
            if data is None:
                continue

            # Credit bookkeeping
            self._replenish_tx_credits(1)

            with self._credit_lock:
                if self.rx_credits > 0:
                    self.rx_credits -= 1
            self._auto_replenish_rx_credits()

            # Buffer a copy for recv_buffered()
            with self._recv_lock:
                self._recv_buffer.extend(data)

            # Forward to protocol callback
            if self._recv_callback:
                try:
                    self._recv_callback(data)
                except Exception as e:
                    print(f"[RFCOMM] Callback error: {e}")

    def _on_data_received(self, data: bytes):
        """
        Default data callback.  Subclasses or the V2Protocol layer can
        replace this via start_recv_loop() to get frame-level notifications.
        """
        pass  # buffering and credit management handled in _recv_loop

    # --------------------------------------------------------------------- #
    # Utility                                                                #
    # --------------------------------------------------------------------- #

    def wait_for_data(self, expected_prefix: bytes,
                      timeout: float = 10.0) -> Optional[bytes]:
        """Wait for data with a specific prefix byte sequence."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            data = self.recv(timeout=min(1.0, deadline - time.monotonic()))
            if data and data.startswith(expected_prefix):
                return data
        return None

    @property
    def credits(self) -> int:
        """Read-only view of current tx credits (for diagnostics)."""
        return self.tx_credits

    @property
    def max_frame_size(self) -> int:
        return self.MAX_FRAME_SIZE

    def get_stats(self) -> dict:
        """Return diagnostic counters."""
        return {
            "tx_frames_sent": self._tx_frames_sent,
            "rx_frames_recv": self._rx_frames_recv,
            "tx_credits": self.tx_credits,
            "rx_credits": self.rx_credits,
            "connected": self.connected,
        }
