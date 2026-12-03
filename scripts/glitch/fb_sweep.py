#!/usr/bin/env python3
"""MSVDD FB-injection sweep for the 90HX.

Per shot: hold PEX_RST (verified dead), inject for pre_us, release PEX_RST and
keep injecting for post_us across the fuse sense window, then classify.

The preflight and the per-shot check refuse to inject unless PEX_RST is
actually asserted: a broken ② probe would otherwise lower MSVDD while the GPU
is running.  A shot is only counted when the fuse controller is back in IDLE
afterwards; a rail that stays at 0 means a UVP/OVP latch, which needs a power
cycle, so the run stops.

`--plan static` is a batch of soak shots (`post_us = 0`) for meter readings of
the depth; each `k` overwrites the capture ring, so fall-time traces are taken
one shot at a time (`pico_vid.py fb-inject` + `trace`, t0 = injection start).
`--plan sweep` is the grid that can open a window.

Hardware, depth calibration and the fall-time measurement are in
docs/90hx-msvdd-fb-injector.md.

Exit codes:
  0 goldilocks (dsov=0, crc_h0=5, plm all ones, link up)
  1 dsov=0 but not a clean window (report, do not arm)
  2 blocked: PEX_RST not effective, driver bound, rail latched, fuse
    controller not IDLE, or link unrecoverable
  4 plan exhausted without a hit
"""
import argparse
import importlib.util
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pico_vid            # noqa: E402
import ga102_classify      # noqa: E402

ROOT = Path(HERE).resolve().parent.parent
SCAN_SCRIPT = ROOT / 'scan' / 'ga102_row_dump.py'
LOG = str(ROOT.parent / 'artifacts' / '90hx' / 'msvdd_fb_sweep.jsonl')
RAIL = 'msvdd_fb'
FUSE_CTRL = 0x00820000
FUSE_CTRL_IDLE = 0xE0040000

BDF = '0000:01:00.0'  # updated at startup by find_card()
PORT = '/dev/ttyACM0'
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


def log(obj, path=None):
    with open(path or LOG, 'a') as fh:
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


def fusectrl():
    """FUSECTRL (0x820000): IDLE reads 0xE0040000 after a completed sense."""
    spec = importlib.util.spec_from_file_location('ga102_row_dump', SCAN_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f'cannot load {SCAN_SCRIPT}')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sysdir = f'/sys/bus/pci/devices/{BDF}'
    bar = mod.Bar0(os.path.join(sysdir, 'resource0'), readonly=True)
    try:
        return int(bar.rd(FUSE_CTRL))
    finally:
        bar.close()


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
    """Release and rescan only: `pulse` would reset a window that just opened."""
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
    return None


def parse_us_list(text):
    values = [int(tok, 0) for tok in str(text).replace(' ', '').split(',') if tok]
    if not values:
        raise SystemExit('empty microsecond list')
    for v in values:
        if not 0 <= v <= 30_000_000:
            raise SystemExit(f'{v} outside 0..30000000 us')
    return values


def build_plan(name, pres, posts):
    shots = []
    if name == 'static':
        for pre in pres:
            shots.append(dict(stage=name, pre=pre, post=0, gap=0.5))
    elif name == 'sweep':
        for pre in pres:
            for post in posts:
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
    ap.add_argument('--plan', required=True, choices=('static', 'sweep'))
    ap.add_argument('--pre', required=True,
                    help='comma list of injection times before the release, us')
    ap.add_argument('--post', default='100,200,500',
                    help='comma list of post-release injection times, us '
                         '(sweep only)')
    ap.add_argument('--note', default='', help='free-text tag, e.g. pot setting')
    ap.add_argument('--settle', type=float, default=2.0,
                    help='seconds from injection end to the fuse-controller '
                         'read and classify (rail recovery + fuse busy)')
    ap.add_argument('--max-shots', type=int, default=0)
    ap.add_argument('--log', default=LOG)
    ap.add_argument('--skip-preflight', action='store_true',
                    help='only for bench tests with no card attached')
    args = ap.parse_args()

    if pico_vid.bound_driver():
        print('BLOCKED: 10de:220d has a driver bound', flush=True)
        return 2
    plan = build_plan(args.plan, parse_us_list(args.pre),
                      parse_us_list(args.post))
    if args.max_shots:
        plan = plan[:args.max_shots]
    card = pico_vid.open_card(PORT)
    st = card.status()
    print('start', args.plan, json.dumps(st), 'shots', len(plan), flush=True)
    if st.get('rst') != 'hz':
        print('BLOCKED: Pico is holding PEX_RST low', flush=True)
        return 2
    rail0 = card.adc()['avg']
    if rail0 == 0:
        print('BLOCKED: rail reads 0 (③ not on TP513 or card off)', flush=True)
        return 2
    if not args.skip_preflight and not preflight(card):
        return 2
    log({'event': 'start', 'plan': args.plan, 'status': st, 'rail': RAIL,
         'rail0': rail0, 'note': args.note, 'shots': len(plan)}, args.log)

    for n, shot in enumerate(plan, 1):
        try:
            card.hold()
            if not wait_dead():
                print('BLOCKED: PEX_RST low did not take effect before '
                      'injection (② probe); stopping', flush=True)
                log({'event': 'BLOCKED', 'shot': shot, 'rail': RAIL,
                     'reason': 'pex_rst_not_effective'}, args.log)
                return 2
            echo = card.fb_inject(shot['pre'], shot['post'])
        except BaseException as exc:
            log({'event': 'inject_error', 'shot': shot, 'rail': RAIL,
                 'error': f'{type(exc).__name__}: {exc}'}, args.log)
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
            log({'event': 'static', 'shot': shot, 'echo': echo,
                 'rail': RAIL, 'note': args.note}, args.log)
            print('static', json.dumps(echo), flush=True)
            gap = shot.get('gap', 0)
            if gap:
                time.sleep(gap)
            continue
        if args.settle:
            time.sleep(args.settle)
        adc_after = card.adc()['avg']
        if adc_after == 0:
            log({'event': 'BLOCKED', 'shot': shot, 'rail': RAIL,
                 'reason': 'rail_zero', 'adc_after': adc_after}, args.log)
            print('BLOCKED: MSVDD reads 0 after the shot (UVP/OVP latch?); '
                  'power-cycle the host and check the pot setting', flush=True)
            return 2
        try:
            fctrl = fusectrl()
        except BaseException as exc:
            print(f'fuse-controller read failed ({type(exc).__name__}: {exc})',
                  flush=True)
            fctrl = None
        try:
            v = classify()
        except BaseException as exc:
            print(f'classify failed ({type(exc).__name__}: {exc}); recovering',
                  flush=True)
            v = recover(card)
            if v is None:
                log({'event': 'BLOCKED', 'shot': shot, 'rail': RAIL,
                     'error': f'{type(exc).__name__}: {exc}'}, args.log)
                print('BLOCKED: link unrecoverable without power cycle',
                      flush=True)
                return 2
        idle = fctrl == FUSE_CTRL_IDLE
        row = {'event': 'shot', 'n': n, 'rail': RAIL, 'note': args.note,
               **shot, 'echo': echo, 'adc_after': adc_after,
               'fusectrl': fctrl, 'fusectrl_idle': idle,
               'dsov': v['dsov'], 'crc_status': v['crc_status'],
               'crc_h0': v['crc_h0'], 'plm_fusectrl': v['plm_fusectrl'],
               'goldilocks': v['goldilocks'], 'failing': v['failing'],
               'driver': v.get('driver')}
        log(row, args.log)
        if not idle:
            print('BLOCKED: fuse controller not IDLE '
                  f'(0x{(fctrl or 0):08X}); the shot is not interpretable',
                  flush=True)
            return 2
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