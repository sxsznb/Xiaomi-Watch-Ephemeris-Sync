#!/usr/bin/env python3
"""
astrobox_authkey.py — 从 AstroBox 本地存储提取手表 authkey（明文）。

AstroBox (Tauri/WebView2) 把已绑定设备存在前端 localStorage 的 leveldb 里，
键名 CONNECTED_DEVICE，值是设备 JSON 数组，含明文 authkey：
  %LOCALAPPDATA%/moe.astralsight.astrobox/EBWebView/Default/Local Storage/leveldb/*.ldb|*.log

用法:
  python astrobox_authkey.py                 # 列出所有设备 + authkey
  python astrobox_authkey.py --mac AA:BB:CC:DD:EE:FF   # 取指定设备 authkey
  python astrobox_authkey.py --json          # 输出完整设备 JSON
"""
import argparse
import glob
import json
import os
import re
import sys


def astrobox_leveldb_dirs():
    local = os.environ.get("LOCALAPPDATA", "")
    appdata = os.environ.get("APPDATA", "")
    cands = []
    for base in (local, appdata):
        if not base:
            continue
        for ident in ("moe.astralsight.astrobox", "AstroBox"):
            p = os.path.join(base, ident, "EBWebView", "Default", "Local Storage", "leveldb")
            if os.path.isdir(p):
                cands.append(p)
    return cands


def _extract_json_arrays(blob):
    """从 leveldb 原始字节里找所有 '[{' 开头的 JSON 数组，括号配平提取。"""
    out = []
    for m in re.finditer(rb'\[\{', blob):
        start = m.start()
        depth = 0
        in_str = False
        esc = False
        for i in range(start, min(len(blob), start + 200000)):
            c = blob[i]
            if in_str:
                if esc:
                    esc = False
                elif c == 0x5C:  # backslash
                    esc = True
                elif c == 0x22:  # quote
                    in_str = False
                continue
            if c == 0x22:
                in_str = True
            elif c == 0x5B:  # [
                depth += 1
            elif c == 0x5D:  # ]
                depth -= 1
                if depth == 0:
                    raw = blob[start:i + 1]
                    try:
                        out.append(json.loads(raw.decode("utf-8")))
                    except Exception:
                        pass
                    break
    return out


_ADDR = re.compile(rb'"addr"\s*:\s*"([0-9A-Fa-f:]{17})"')
_KEY = re.compile(rb'"authkey"\s*:\s*"([0-9a-fA-F]{32})"')
_NAME = re.compile(rb'"name"\s*:\s*"([^"]{0,60})"')
_MODEL = re.compile(rb'"model"\s*:\s*"([^"]{0,40})"')
_CTYPE = re.compile(rb'"connectType"\s*:\s*"([^"]{0,10})"')
_SAR = re.compile(rb'"sarVersion"\s*:\s*(\d+)')


def read_devices():
    """leveldb .ldb 含 Snappy/块结构，JSON 可能被二进制截断；
    用正则按 addr→authkey 顺序配对提取（最稳）。"""
    devices = {}
    for d in astrobox_leveldb_dirs():
        files = sorted(glob.glob(os.path.join(d, "*.ldb")) + glob.glob(os.path.join(d, "*.log")))
        for f in files:
            try:
                blob = open(f, "rb").read()
            except Exception:
                continue
            if b"authkey" not in blob:
                continue
            addrs = list(_ADDR.finditer(blob))
            keys = list(_KEY.finditer(blob))
            for am in addrs:
                # 找该 addr 之后最近的 authkey
                nxt = [k for k in keys if k.start() > am.start()]
                if not nxt:
                    continue
                km = nxt[0]
                addr = am.group(1).decode().upper()
                authkey = km.group(1).decode().lower()
                win = blob[am.start():km.end() + 200]
                def grab(rx):
                    m = rx.search(win)
                    return m.group(1).decode("utf-8", "replace").strip() if m else None
                dev = {
                    "addr": addr,
                    "authkey": authkey,
                    "name": grab(_NAME),
                    "model": grab(_MODEL),
                    "connectType": grab(_CTYPE),
                }
                sm = _SAR.search(win)
                if sm:
                    dev["sarVersion"] = int(sm.group(1))
                devices[addr] = dev
    return list(devices.values())


def get_authkey(mac=None):
    devs = read_devices()
    if mac:
        mac = mac.upper()
        for d in devs:
            if d["addr"].upper() == mac:
                return d.get("authkey")
        return None
    return devs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mac", help="取指定 MAC 的 authkey")
    ap.add_argument("--json", action="store_true", help="输出完整设备 JSON")
    args = ap.parse_args()

    devs = read_devices()
    if not devs:
        print("[!] 未在 AstroBox localStorage 找到设备 authkey。")
        print("    搜索路径:", astrobox_leveldb_dirs())
        sys.exit(1)

    if args.mac:
        key = get_authkey(args.mac)
        if key:
            print(key)
        else:
            print(f"[!] 未找到 MAC {args.mac}")
            sys.exit(1)
        return

    if args.json:
        print(json.dumps(devs, ensure_ascii=False, indent=2))
        return

    for d in devs:
        print(f"addr      : {d.get('addr')}")
        print(f"name      : {d.get('name', '').strip()}")
        print(f"kind      : {d.get('kind')}")
        print(f"authkey   : {d.get('authkey')}")
        print(f"connect   : {d.get('connectType')}  sarVersion={d.get('sarVersion')}")
        print(f"model     : {d.get('model')}")
        print(f"connected : {d.get('connected')}")
        print("-" * 50)


if __name__ == "__main__":
    main()
