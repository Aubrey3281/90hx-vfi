#!/usr/bin/env python3
"""1V8 FB-injection sweep for the 90HX.

Per shot: hold PEX_RST (verified dead), inject (pre_us), release PEX_RST and
keep injecting (post_us) across the fuse sense window, then classify.

The preflight and the per-shot check refuse to inject unless PEX_RST is
actually asserted: a broken ② probe would otherwise lower 1V8 while the GPU
is running.

Exit codes:
  0 goldilocks (dsov=0, crc_h0=5, plm all ones, link up)
  1 dsov=0 but not a clean window (report, do not arm)
  2 blocked: PEX_RST not effective, driver bound, or link unrecoverable
  4 plan exhausted without a hit
"""
import argparse
import json
import os
import struct
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pico_vid            # noqa: E402
import ga102_classify      # noqa: E402

BDF = '0000:01:00.0'  # updated at startup by find_card()
PORT = '/dev/ttyACM0'
LOG = os.path.join(HERE, '..', '..', 'artifacts', '90hx', 'fb_sweep.jsonl')
CFG = f'/sys/bus/pci/devices/{BDF}/config'


def find_card():
    """BDF of the 10de:220d card whose config space answers, or BDF."""
    import glob
    for cfg in sorted(glob.glob('/sys/bus/pci/devices/*/config')):
        bdf = cfg.split('/')[-2]
        try:
            with open(cfg, 'rb', buffering=0) as fh:
                head = fh.read(4)
        except OSError:
            continue
        if head not in (b'', b'\xff\xff\xff\xff'):
            try:
                with open(f'/sys/bus/pci/devices/{bdf}/vendor') as fh:
                    vendor = fh.read().strip()
                with open(f'/sys/bus/pci/devices/{bdf}/device') as fh:
                    device = fh.read().strip()
            except OSError:
                continue
            if vendor == '0x10de' and device == '0x220d':
                return bdf
    return BDF


def log(obj):
    with open(LOG, 'a') as fh:
        fh.write(json.dumps(dict(obj, utc=datetime.now(timezone.utc).isoformat()),
                            ensure_ascii=False) + '\n')


def rescan():
    try:
        with open('/sys/bus/pci/rescan', 'w') as fh:
            fh.write('1')
    except OSError:
        pass


def classify():
    return ga102_classify.classify_bdf(BDF)


def cfg_dead():
    """True when config space reads all-ones (device held in reset)."""
    try:
        with open(CFG, 'rb', buffering=0) as fh:
            return fh.read(4) == b'\xff\xff\xff\xff'
    except OSError:
        return True


def wait_dead(timeout=2.0):
    """Confirm PERST# took effect: two consecutive all-ones reads.

    A single read can race the link teardown and return the stale ID.
    """
    hits = 0
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cfg_dead():
            hits += 1
            if hits >= 2:
                return True
        else:
            hits = 0
        time.sleep(0.05)
    return False


def preflight(card):
    """Require a working reset path before any injection.

    hold -> config must read all-ones; release+rescan -> classify must work.
    """
    try:
        v = classify()
    except BaseException as exc:
        print(f'preflight: card not readable ({type(exc).__name__}: {exc})',
              flush=True)
        return False
    if not v.get('pci_link') or v.get('dsov') is None:
        print('preflight: card not usable before the test', flush=True)
        return False
    card.hold()
    dead = wait_dead()
    card.release()
    rescan()
    back = None
    for _ in range(3):
        time.sleep(2.0)
        try:
            back = classify()
            break
        except BaseException:
            continue
    if back is None:
        print('preflight: card did not come back after release', flush=True)
        return False
    if not dead:
        print('preflight FAIL: PEX_RST low did not reset the card '
              '(② probe not on PEX_RST*); refusing to inject', flush=True)
        return False
    if not back.get('pci_link'):
        print('preflight FAIL: card did not re-enumerate after release',
              flush=True)
        return False
    print('preflight OK: PEX_RST effective', flush=True)
    return True


def recover(card):
    for attempt in range(4):
        try:
            card.release()
        except Exception:
            pass
        time.sleep(0.2)
        rescan()
        time.sleep(1.0)
        try:
            return classify()
        except BaseException as exc:
            print(f'recover {attempt}: {type(exc).__name__}: {str(exc)[:70]}',
                  flush=True)
            try:
                card.pulse()
            except Exception:
                pass
    return None


def build_plan(name):
    shots = []
    if name == 'static':
        for pre in (2000000,):
            shots.append(dict(stage=name, pre=pre, post=0))
    elif name == 'static3':
        for _ in range(3):
            shots.append(dict(stage=name, pre=2000000, post=0, gap=2.0))
    elif name == 'coarse':
        # pre=0: injection starts at release; pre>=200ms: the rail is already
        # lowered before release.
        for pre in (0, 500, 1000, 2000, 5000, 10000, 20000, 50000,
                    200000, 2000000):
            for post in (500, 1000, 1500, 2000, 3000, 5000):
                shots.append(dict(stage=name, pre=pre, post=post))
    elif name == 'postfine':
        # rail already lowered before release; injection ends at release+post.
        for post in range(50, 2001, 50):
            shots.append(dict(stage=name, pre=2000000, post=post))
    elif name == 'prefine':
        # injection starts at release-delay and lasts post=2 ms after release.
        for pre in range(0, 2001, 50):
            shots.append(dict(stage=name, pre=pre, post=2000))
    elif name == 'pilot':
        for pre in (0, 10000, 2000000):
            for post in (500, 2000, 5000):
                shots.append(dict(stage=name, pre=pre, post=post))
    else:
        raise SystemExit(f'unknown plan {name}')
    return shots


def main():
    global BDF, CFG
    BDF = find_card()
    CFG = f'/sys/bus/pci/devices/{BDF}/config'
    print('card', BDF, flush=True)
    ap = argparse.ArgumentParser()
    ap.add_argument('--plan', required=True)
    ap.add_argument('--settle', type=float, default=0.05)
    ap.add_argument('--max-shots', type=int, default=0)
    ap.add_argument('--skip-preflight', action='store_true',
                    help='only for bench tests with no card attached')
    args = ap.parse_args()

    if pico_vid.bound_driver():
        print('BLOCKED: 10de:220d has a driver bound', flush=True)
        return 2
    plan = build_plan(args.plan)
    if args.max_shots:
        plan = plan[:args.max_shots]
    card = pico_vid.open_card(PORT)
    st = card.status()
    print('start', args.plan, json.dumps(st), 'shots', len(plan), flush=True)
    if st.get('mode') != 'normal' or st.get('flash') != 'valid' or \
            st.get('rst') != 'hz':
        print('BLOCKED: Pico not in normal/valid/hz', flush=True)
        return 2
    if not args.skip_preflight and not preflight(card):
        return 2
    log({'event': 'start', 'plan': args.plan, 'status': st,
         'shots': len(plan)})

    for n, shot in enumerate(plan, 1):
        try:
            card.hold()
            if not wait_dead():
                print('BLOCKED: PEX_RST low did not take effect before '
                      'injection (② probe); stopping', flush=True)
                log({'event': 'BLOCKED', 'shot': shot,
                     'reason': 'pex_rst_not_effective'})
                return 2
            echo = card.fb_inject(shot['pre'], shot['post'])
        except BaseException as exc:
            log({'event': 'inject_error', 'shot': shot,
                 'error': f'{type(exc).__name__}: {exc}'})
            print(f'inject error: {type(exc).__name__}: {exc}', flush=True)
            try:
                card.close()
            except Exception:
                pass
            time.sleep(1.0)
            try:
                card = pico_vid.open_card(PORT)
            except BaseException as exc2:
                print(f'BLOCKED: cannot reopen {PORT}: {exc2}', flush=True)
                return 2
            continue
        if shot['post'] == 0:
            log({'event': 'static', 'shot': shot, 'echo': echo})
            print('static', json.dumps(echo), flush=True)
            gap = shot.get('gap', 0)
            if gap:
                time.sleep(gap)
            continue
        if args.settle:
            time.sleep(args.settle)
        try:
            v = classify()
        except BaseException as exc:
            print(f'classify failed ({type(exc).__name__}: {exc}); recovering',
                  flush=True)
            v = recover(card)
            if v is None:
                log({'event': 'BLOCKED', 'shot': shot,
                     'error': f'{type(exc).__name__}: {exc}'})
                print('BLOCKED: link unrecoverable without power cycle',
                      flush=True)
                return 2
        row = {'event': 'shot', 'n': n, **shot, 'echo': echo,
               'dsov': v['dsov'], 'crc_status': v['crc_status'],
               'crc_h0': v['crc_h0'], 'plm_fusectrl': v['plm_fusectrl'],
               'goldilocks': v['goldilocks'], 'failing': v['failing'],
               'driver': v.get('driver')}
        log(row)
        if v['goldilocks']:
            print('GOLDILOCKS ' + json.dumps(row), flush=True)
            return 0
        if v['dsov'] == 0:
            print('DSOV_ZERO ' + json.dumps(row), flush=True)
            return 1
        if n % 10 == 0:
            print(f'progress {n}/{len(plan)} pre={shot["pre"]} '
                  f'post={shot["post"]} dsov={v["dsov"]} '
                  f'crc=0x{v["crc_status"]:04x}', flush=True)

    print('DONE_NO_HIT', flush=True)
    return 4


if __name__ == '__main__':
    sys.exit(main())