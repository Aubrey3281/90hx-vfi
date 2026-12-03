#!/usr/bin/env python3
"""Watch the root port's DLActive while a Pico command runs.

DLActive is the only trustworthy "GPU released" signal: the endpoint's config
space can return a stale ID while PERST# is asserted.

Usage:
  dl_probe.py k <pre_us> <post_us>     # injection (k)
  dl_probe.py m <delay_us> <hold_us>   # release-then-droop (m)
  dl_probe.py hold <seconds>           # plain hold, no injection
"""
import glob
import os
import struct
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pico_vid  # noqa: E402

SYSFS = '/sys/bus/pci/devices'


def find_card():
    """BDF of the answering 10de:220d card."""
    for cfg in sorted(glob.glob(os.path.join(SYSFS, '*', 'config'))):
        bdf = cfg.split('/')[-2]
        try:
            with open(cfg, 'rb', buffering=0) as fh:
                head = fh.read(4)
            with open(os.path.join(SYSFS, bdf, 'vendor')) as fh:
                vendor = fh.read().strip()
            with open(os.path.join(SYSFS, bdf, 'device')) as fh:
                device = fh.read().strip()
        except OSError:
            continue
        if head not in (b'', b'\xff\xff\xff\xff') and \
                vendor == '0x10de' and device == '0x220d':
            return bdf
    return None


def root_port(bdf):
    """BDF of the root port above the card (sysfs parent of the endpoint)."""
    real = os.path.realpath(os.path.join(SYSFS, bdf))
    return os.path.basename(os.path.dirname(real))


def capability_offset(data):
    off = data[0x34] & 0xfc
    for _ in range(30):
        if off == 0 or off + 2 > len(data):
            return None
        if data[off] == 0x10:
            return off
        off = data[off + 1] & 0xfc
    return None


def make_dl(rp):
    with open(os.path.join(SYSFS, rp, 'config'), 'rb', buffering=0) as fh:
        data = fh.read(256)
    cap = capability_offset(data)
    if cap is None:
        raise SystemExit(f'{rp}: no PCIe capability; pass a PEG-slot card')

    def dl():
        fd = os.open(os.path.join(SYSFS, rp, 'config'), os.O_RDONLY)
        try:
            w = struct.unpack('<H', os.pread(fd, 2, cap + 0x12))[0]
        finally:
            os.close(fd)
        return (w >> 13) & 1

    return dl


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    bdf = find_card()
    if bdf is None:
        raise SystemExit('no answering 10de:220d card')
    rp = root_port(bdf)
    dl = make_dl(rp)
    print(f'card {bdf} root port {rp}', flush=True)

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
    if cmd == 'k':
        echo = card.fb_inject(int(sys.argv[2]), int(sys.argv[3]))
    elif cmd == 'm':
        echo = card.rst_inj(int(sys.argv[2]), int(sys.argv[3]))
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