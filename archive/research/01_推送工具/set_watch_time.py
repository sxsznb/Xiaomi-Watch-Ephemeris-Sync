#!/usr/bin/env python3
"""Sync REDMI Watch 5 system clock to PC local time (Xiaomi Command type=2 sub=3 CMD_CLOCK).
Fixes '星历数据有效期：已过期' when watch clock is wrong (EPO is valid but watch time isn't).
Usage: python set_watch_time.py [address] [--authkey HEX]
"""
import sys, time, datetime, argparse
from xiaomi_session import XiaomiSession, pb_varint, pb_bytes, _varint
from push_eph import EphPusher

def pb_sint32(field, val):
    # protobuf sint32 zigzag
    zz = (val << 1) ^ (val >> 31)
    return _varint((field << 3) | 0) + _varint(zz & 0xffffffff)

def build_clock_command(dt, tz_quarter_hours, tz_name, is24=True):
    # Time{hour=1,minute=2,second=3,millisecond=4}
    t = (pb_varint(1, dt.hour) + pb_varint(2, dt.minute)
         + pb_varint(3, dt.second) + pb_varint(4, dt.microsecond // 1000))
    # Date{year=1,month=2,day=3}
    d = pb_varint(1, dt.year) + pb_varint(2, dt.month) + pb_varint(3, dt.day)
    # TimeZone{zoneOffset=1 sint32, dstOffset=2 sint32, name=3 string}
    tz = pb_sint32(1, tz_quarter_hours) + pb_sint32(2, 0) + pb_bytes(3, tz_name.encode())
    # Clock{date=1,time=2,timezone=3,isNot24hour=4}
    clock = (pb_bytes(1, d) + pb_bytes(2, t) + pb_bytes(3, tz)
             + pb_varint(4, 0 if is24 else 1))
    # System{clock=4}
    system = pb_bytes(4, clock)
    # Command{type=1=2, subtype=2=3, system=4}
    return pb_varint(1, 2) + pb_varint(2, 3) + pb_bytes(4, system)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('address', nargs='?', default='AA:BB:CC:DD:EE:FF')
    ap.add_argument('--authkey', default='YOUR_AUTHKEY_HERE')
    ap.add_argument('--channel', type=int, default=5)
    args = ap.parse_args()

    now = datetime.datetime.now()  # PC local time (Asia/Shanghai)
    # UTC+8 -> zoneOffset in quarter-hours = 8*4 = 32
    tz_qh = 32
    tz_name = "Asia/Shanghai"
    print(f"PC local time: {now.isoformat()}  tz={tz_name} (UTC+8, {tz_qh} quarter-hours)")

    s = XiaomiSession(args.address, args.authkey, args.channel)
    try:
        if not s.connect():
            print("[X] connect failed"); sys.exit(1)
        if s.session_config() is None:
            print("[X] session_config failed"); sys.exit(2)
        if not s.authenticate():
            print("[X] auth failed"); sys.exit(3)
        pusher = EphPusher(s)
        cmd = build_clock_command(now, tz_qh, tz_name, is24=True)
        print(f"[SET TIME] Command hex: {cmd.hex()}")
        pusher.send_cmd(cmd)
        time.sleep(1.0)
        pusher.drain_watch_cmds(timeout=3.0)
        print("[OK] clock command sent")
    finally:
        try: s.close()
        except Exception: pass
    import os
    os._exit(0)

if __name__ == '__main__':
    main()
