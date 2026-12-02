#!/usr/bin/env python3
"""Verify the open-drain ② fix: a 1V8 droop must NOT release PERST#.

With ② wired directly to the slot-side PEX_RST*, DLActive already toggles
every 30-150 ms during a plain hold (GP22 fights the host push-pull driver),
so this check alone cannot tell a droop-induced release from that chatter:
run it next to a hold-only sample and a multimeter reading of 1V8.

After the fix the line is clamped near 0 V, so the root port's DLActive must
stay 0 for the whole 2 s droop.

Usage: open_drain_check.py [pre_us] [hold_us]
Exit 0 when DLActive stays 0 (fix works), 1 otherwise.

PASS alone is not enough: a broken injection path would also keep DLActive 0
and look like success.  Run a multimeter on the 1V8 rail during the same
droop and confirm it reaches the expected setpoint (~1.58 V with the current
100k + diode); only then is PASS meaningful.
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
    pre = int(sys.argv[1]) if len(sys.argv) > 1 else 2_000_000
    hold = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    card = pico_vid.open_card('/dev/ttyACM0')
    card.hold()
    t0 = time.monotonic()
    while time.monotonic() - t0 < 3 and dl() != 0:
        time.sleep(0.002)
    if dl() != 0:
        print('FAIL: hold did not reset the card (DLActive still 1)', flush=True)
        card.release()
        card.close()
        return 1
    print('held: DL=0', flush=True)

    bad = []
    stop = False

    def poll():
        t_start = time.monotonic()
        while not stop:
            if time.monotonic() - t_start > 0.3 and dl() != 0:
                bad.append(round(time.monotonic() - t_start, 3))
            time.sleep(0.01)

    th = threading.Thread(target=poll)
    th.start()
    echo = card.fb_inject(pre, hold)
    stop = True
    th.join()
    print('echo', echo, flush=True)
    print('DL!=0 samples during droop:', bad[:5], 'count', len(bad), flush=True)
    ok = len(bad) == 0
    print('PASS' if ok else 'FAIL', flush=True)
    print('PASS is only valid if the 1V8 rail was confirmed at the setpoint '
          'with a meter during this run', flush=True)
    card.release()
    card.close()
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
