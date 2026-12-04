#!/usr/bin/env python3
"""Watch the root port's DLActive while a Pico command runs.

DLActive is the only trustworthy "GPU released" signal: the endpoint's config
space can return a stale ID while PERST# is asserted.

Usage:
  dl_probe.py hold <seconds>                             # plain hold, no step
  dl_probe.py glitch <post_us> <t_us>:<ccr> ...          # one step list (g)
"""
import os
import struct
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pico_vid  # noqa: E402

RP = '0000:00:01.0'
BDF = '0000:01:00.0'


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
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    card = pico_vid.open_card('/dev/ttyACM0')
    cmd = sys.argv[1]
    card.hold()
    time.sleep(0.5)
    # A hold only resets the card once the endpoint really stops answering;
    # the root port's DLActive is the authority, so wait for DL=0 and report
    # the settle time.  If it never drops, ② is not effective and the caller
    # must not inject.
    t_hold = time.monotonic()
    while time.monotonic() - t_hold < 3.0 and dl() != 0:
        time.sleep(0.002)
    print(f'held: DL={dl()} after {(time.monotonic()-t_hold)*1000:.1f} ms',
          flush=True)

    samples = []
    stop = False
    t0 = time.monotonic()

    def poll():
        while not stop:
            samples.append((time.monotonic() - t0, dl()))
            time.sleep(0.0005)

    th = threading.Thread(target=poll)
    th.start()
    time.sleep(0.05)
    if cmd == 'glitch':
        if len(sys.argv) < 4:
            raise SystemExit(__doc__)
        steps = []
        for tok in sys.argv[3:]:
            t_us, sep, ccr = tok.partition(':')
            try:
                if not sep:
                    raise ValueError
                steps.append((int(t_us), int(ccr)))
            except ValueError:
                raise SystemExit(__doc__)
        echo = card.glitch(steps, post=int(sys.argv[2]))
    elif cmd == 'hold':
        time.sleep(float(sys.argv[2]))
        echo = ['held']
    else:
        raise SystemExit(__doc__)
    stop = True
    th.join()
    print('echo', echo, flush=True)

    last = None
    for t, ok in samples:
        if ok != last:
            print(f'  t={t * 1000:9.1f} ms  DL={ok}', flush=True)
            last = ok
    print(f'final DL={dl()}', flush=True)
    card.release()
    t_rel = time.monotonic()
    while time.monotonic() - t_rel < 3.0 and dl() != 1:
        time.sleep(0.002)
    print(f'released: DL={dl()} after {(time.monotonic()-t_rel)*1000:.1f} ms',
          flush=True)
    card.close()


if __name__ == '__main__':
    main()