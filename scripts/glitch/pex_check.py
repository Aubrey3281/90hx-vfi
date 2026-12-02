#!/usr/bin/env python3
"""Static PEX_DVDD injection check (TP514 via GP5).

Holds the GP5 injection for `hold_ms`, polls the root port's DLActive while it
runs, and prints what to read on the meter.  It does NOT touch PEX_RST: the
card keeps running, so a droop should not disturb the CPU-side link unless the
rail goes too low.

Usage: pex_check.py [hold_ms]
"""
import os
import struct
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pico_vid  # noqa: E402

RP = '0000:00:01.0'


def _cap(cfg):
    fd = os.open(cfg, os.O_RDONLY)
    try:
        data = os.pread(fd, 256, 0)
    finally:
        os.close(fd)
    off = data[0x34] & 0xfc
    for _ in range(30):
        if off == 0 or off + 2 > len(data):
            return None
        if data[off] == 0x10:
            return off
        off = data[off + 1] & 0xfc
    return None


CAP = _cap(f'/sys/bus/pci/devices/{RP}/config')


def dl():
    fd = os.open(f'/sys/bus/pci/devices/{RP}/config', os.O_RDONLY)
    try:
        w = struct.unpack('<H', os.pread(fd, 2, CAP + 0x12))[0]
    finally:
        os.close(fd)
    return (w >> 13) & 1


def main():
    hold_ms = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
    card = pico_vid.open_card('/dev/ttyACM0')
    print(f'before: DL={dl()}; watching for {hold_ms} ms', flush=True)
    bad = []
    stop = False

    def poll():
        while not stop:
            if dl() == 0:
                bad.append(round(time.monotonic(), 3))
            time.sleep(0.01)

    th = threading.Thread(target=poll)
    th.start()
    t0 = time.monotonic()
    echo = card.pex_inj(hold_ms * 1000)
    dt = time.monotonic() - t0
    stop = True
    th.join()
    print('echo', echo, f'({dt:.2f} s)', flush=True)
    print('DL dropped samples:', len(bad), flush=True)
    print('after: DL=', dl(), flush=True)
    print('read the PEX_DVDD rail during the window and compare with the '
          'model: 1k -> 1.70/1.73, 475R+BAT54 -> 1.56, 390R+1N4148 -> 1.59',
          flush=True)
    card.close()


if __name__ == '__main__':
    main()
