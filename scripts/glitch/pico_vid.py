#!/usr/bin/env python3
"""Host client for the 90HX MSVDD FB injector.

The firmware is firmware/90hx/pwmvid.c; wiring is docs/90hx-msvdd-fb-injector.md.
Every command is a line and ends with `ok` or `err <reason>`.

The injector acts only on demand: PEX_RST is high-Z at power-up and the FB
injection is off, so the card boots stock.  `hold` asserts PEX_RST, `fb-inject`
injects current into U503 pin 31 (PS_MSVDD_FB) to lower MSVDD, `rst-inj` places
the droop after a release, and `trace` dumps the ADC window around t0.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any

SYSFS_PCI = "/sys/bus/pci/devices"

# Mirrors the dispatch table in firmware/90hx/pwmvid.c.  The contract test
# keeps the two sides from drifting.
PROTOCOL_COMMANDS = frozenset("v s j J r k m y b".split())

# Fields of the `fb inj done` echo: the values the firmware used after
# clamping, its own measurements, and the trace/t0 labels.
FB_ECHO_KEYS = ("pre", "post", "premeas", "postmeas", "trace", "t0")

# Fields of the `rst-inj done` echo (m).
RST_INJ_ECHO_KEYS = ("delay", "hold", "trace")

# Commands that change the card or PEX_RST; all of them need the card
# driverless.  The bench escape hatch covers Pico-only commands only.
STATE_CHANGING = frozenset({
    "hold", "release", "pulse", "fb-inject", "rst-inj", "rst-test",
})
HARD_DRIVERLESS = frozenset({"fb-inject", "rst-inj"})


def driver_gate(cmd: str, driver: str | None, allow_bound: bool = False) -> bool:
    """True when `cmd` may run with `driver` bound (None means no driver).

    An injection into a driver-bound card would lower a rail the driver is
    regulating, so the injection commands stay refused even on the bench.
    """
    if cmd not in STATE_CHANGING or not driver:
        return True
    return allow_bound and cmd not in HARD_DRIVERLESS


def bound_driver(sysfs_root: str = SYSFS_PCI) -> str | None:
    """Name of the driver bound to a 10de:220d card, or None.

    The experiments require the card to have no driver: nvidia owns the same
    BAR0 and re-locks the VRM.  Unreadable sysfs entries are ignored.
    """
    try:
        entries = os.listdir(sysfs_root)
    except OSError:
        return None
    for name in entries:
        base = os.path.join(sysfs_root, name)
        try:
            with open(os.path.join(base, "vendor")) as fh:
                vendor = fh.read().strip()
            with open(os.path.join(base, "device")) as fh:
                device = fh.read().strip()
        except OSError:
            continue
        if vendor != "0x10de" or device != "0x220d":
            continue
        link = os.path.join(base, "driver")
        if os.path.islink(link):
            return os.path.basename(os.path.realpath(link))
    return None


class CardError(RuntimeError):
    pass


class SerialLink:
    """pyserial wrapper; imported lazily so tests do not need pyserial."""

    def __init__(self, port: str, baud: int = 115200, read_timeout: float = 0.2):
        try:
            import serial  # noqa: PLC0415 - optional hardware dependency
        except ImportError as exc:
            raise RuntimeError(
                "pyserial is required for hardware access: "
                "python3 -m pip install --user pyserial") from exc
        self._ser = serial.Serial(port, baud, timeout=read_timeout)

    def write_line(self, line: str) -> None:
        self._ser.write((line + "\n").encode())

    def read_line(self) -> str | None:
        raw = self._ser.readline()
        if not raw:
            return None
        return raw.decode(errors="replace").rstrip("\r\n")

    def close(self) -> None:
        self._ser.close()


def parse_kv(line: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for token in line.split():
        if "=" not in token:
            continue
        key, value = token.split("=", 1)
        if value.endswith("%"):
            value = value[:-1]
        elif value.endswith("MHz"):
            value = value[:-3]
        try:
            out[key] = int(value)
        except ValueError:
            try:
                out[key] = float(value)
            except ValueError:
                out[key] = value
    return out


def parse_status(line: str) -> dict[str, Any]:
    parsed = parse_kv(line)
    for key in ("clk", "adc", "mv"):
        if key in parsed and not isinstance(parsed[key], int):
            raise CardError(f"status: bad {key} in {line!r}")
    return parsed


def parse_adc(line: str) -> dict[str, int]:
    parsed = parse_kv(line)
    try:
        return {"avg": int(parsed["avg"]), "n": int(parsed["n"]),
                "mv": int(parsed["mv"])}
    except (KeyError, TypeError, ValueError) as exc:
        raise CardError(f"adc: bad line {line!r}") from exc


def trace_times(header: dict[str, Any], count: int) -> list[float] | None:
    """Time of each sample relative to t0, in us.  t0 is the PEX_RST release,
    or the injection start for `fb-inject --post-us 0`."""
    t0 = header.get("t0")
    ns_per = header.get("ns_per")
    first = header.get("first")
    if not all(isinstance(v, int) for v in (t0, ns_per, first)):
        return None
    return [round((first + i - t0) * ns_per / 1000.0, 3) for i in range(count)]


class Card:
    def __init__(self, link: Any, timeout: float = 2.0):
        self.link = link
        self.timeout = timeout

    def close(self) -> None:
        close = getattr(self.link, "close", None)
        if close:
            close()

    def drain(self) -> None:
        while self.link.read_line() is not None:
            pass

    def _cmd(self, line: str, timeout: float | None = None) -> list[str]:
        self.link.write_line(line)
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        out: list[str] = []
        while time.monotonic() < deadline:
            reply = self.link.read_line()
            if reply is None:
                continue
            if reply == "ok":
                return out
            if reply.startswith("err"):
                raise CardError(f"{line}: {reply}")
            out.append(reply)
        raise CardError(f"{line}: timeout")

    def status(self) -> dict[str, Any]:
        lines = self._cmd("v")
        if not lines:
            raise CardError("v: empty response")
        return parse_status(lines[0])

    def adc(self) -> dict[str, int]:
        lines = self._cmd("s")
        if not lines:
            raise CardError("s: empty response")
        return parse_adc(lines[0])

    def hold(self) -> list[str]:
        return self._cmd("j")

    def release(self) -> list[str]:
        return self._cmd("J")

    def pulse(self) -> list[str]:
        return self._cmd("r")

    def fb_inject(self, pre_us: int, post_us: int = 0) -> dict[str, Any]:
        """Inject for pre_us, then (post_us > 0) release PEX_RST and keep
        injecting for post_us.  Returns the firmware echo, including its own
        premeas/postmeas and the trace t0 label: `rel` (PEX_RST release) or
        `injstart` (post_us = 0, t0 at the injection start)."""
        if not 0 <= pre_us <= 30_000_000:
            raise ValueError("pre_us outside 0..30000000")
        if not 0 <= post_us <= 30_000_000:
            raise ValueError("post_us outside 0..30000000")
        # The firmware replies after pre + post + the 12 ms trace tail.
        timeout = (pre_us + post_us) / 1e6 + 3.0
        lines = self._cmd(f"k {pre_us} {post_us}", timeout=timeout)
        if not lines:
            raise CardError("k: empty response")
        summary = parse_kv(lines[0])
        missing = [key for key in FB_ECHO_KEYS if key not in summary]
        if missing:
            raise CardError(
                f"k: missing {'/'.join(missing)} in {lines[0]!r}")
        return summary

    def rst_inj(self, delay_us: int, hold_us: int) -> dict[str, Any]:
        """Release PEX_RST first, then inject for hold_us after delay_us.  t0
        is the release, so the falling edge lands at t0 + delay."""
        if not 0 <= delay_us <= 30_000_000:
            raise ValueError("delay_us outside 0..30000000")
        if not 0 <= hold_us <= 30_000_000:
            raise ValueError("hold_us outside 0..30000000")
        timeout = (delay_us + hold_us) / 1e6 + 3.0
        lines = self._cmd(f"m {delay_us} {hold_us}", timeout=timeout)
        if not lines:
            raise CardError("m: empty response")
        summary = parse_kv(lines[0])
        missing = [key for key in RST_INJ_ECHO_KEYS if key not in summary]
        if missing:
            raise CardError(
                f"m: missing {'/'.join(missing)} in {lines[0]!r}")
        return summary

    def trace(self) -> tuple[dict[str, Any], list[str]]:
        lines = self._cmd("y", timeout=30.0)
        header = parse_kv(lines[0]) if lines else {}
        return header, lines[1:]

    def bootsel(self) -> None:
        self._cmd("b")


def open_card(port: str, baud: int = 115200, timeout: float = 2.0) -> Card:
    card = Card(SerialLink(port, baud), timeout)
    card.drain()
    return card


def _print(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def _find_answer_card() -> str | None:
    """BDF of the 10de:220d card whose config space answers."""
    import glob
    for cfgp in sorted(glob.glob(os.path.join(SYSFS_PCI, "*", "config"))):
        cand = cfgp.split("/")[-2]
        try:
            with open(cfgp, "rb", buffering=0) as fh:
                head = fh.read(4)
            with open(os.path.join(SYSFS_PCI, cand, "vendor")) as fh:
                vendor = fh.read().strip()
            with open(os.path.join(SYSFS_PCI, cand, "device")) as fh:
                device = fh.read().strip()
        except OSError:
            continue
        if head not in (b"", b"\xff\xff\xff\xff") and \
                vendor == "0x10de" and device == "0x220d":
            return cand
    return None


def rst_test(card: Card, bdf: str | None, settle: float) -> int:
    """Verify PEX_RST reaches the card: hold -> config all-ones,
    release+rescan -> card back."""
    bdf = bdf or _find_answer_card()
    if bdf is None:
        _print({"error": "no answering 10de:220d card", "pass": False})
        return 1
    cfg = os.path.join(SYSFS_PCI, bdf, "config")

    def cfg_head() -> bytes:
        try:
            with open(cfg, "rb", buffering=0) as fh:
                return fh.read(4)
        except OSError:
            return b""

    pre = cfg_head()
    if len(pre) != 4 or pre == b"\xff\xff\xff\xff":
        _print({"precheck": "config space unreadable before the test; "
                            "PCIe link is already down",
                "vendor_device": pre[:4].hex() or None,
                "pass": False})
        return 1
    card.hold()
    time.sleep(0.3)
    dead = cfg_head() == b"\xff\xff\xff\xff"
    card.release()
    head = b""
    for _ in range(4):
        time.sleep(settle)
        try:
            with open("/sys/bus/pci/rescan", "w") as fh:
                fh.write("1")
        except OSError:
            pass
        time.sleep(settle)
        head = cfg_head()
        if len(head) == 4 and head != b"\xff\xff\xff\xff":
            break
    back = len(head) == 4 and head != b"\xff\xff\xff\xff"
    ok = dead and back
    _print({"hold_cfg_all_ones": dead,
            "card_back": back,
            "vendor_device": head[:4].hex() if back else None,
            "pass": ok})
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", default="/dev/ttyACM0")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--timeout", type=float, default=2.0)
    ap.add_argument("--allow-driver-bound", action="store_true",
                    help="only for a Pico-only bench (②/⑤ disconnected); "
                         "fb-inject/rst-inj still require no driver")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")
    sub.add_parser("adc")
    sub.add_parser("hold")
    sub.add_parser("release")
    sub.add_parser("pulse")
    p = sub.add_parser("fb-inject",
                       help="inject into U503 FB for --pre-us, then (with "
                            "--post-us>0) release PEX_RST and keep injecting")
    p.add_argument("--pre-us", type=int, required=True,
                   help="injection time before the PEX_RST release "
                        "(0..30000000 us)")
    p.add_argument("--post-us", type=int, default=0,
                   help="with >0: release PEX_RST and keep injecting this "
                        "long across the sense window")
    p = sub.add_parser("rst-inj",
                       help="release PEX_RST, then lower MSVDD after a delay")
    p.add_argument("--delay-us", type=int, required=True,
                   help="time from release to the start of the droop "
                        "(0..30000000)")
    p.add_argument("--hold-us", type=int, required=True,
                   help="droop hold time (0..30000000)")
    p = sub.add_parser("rst-test",
                       help="verify PEX_RST reaches the card: hold -> config "
                            "all-ones, release+rescan -> card back")
    p.add_argument("--bdf", default=None,
                   help="default: scan for the 10de:220d card that answers")
    p.add_argument("--settle", type=float, default=1.2)
    p = sub.add_parser("trace")
    p.add_argument("--out", help="write header + samples as JSON")
    sub.add_parser("bootsel")

    args = ap.parse_args(argv)
    if args.cmd in STATE_CHANGING:
        driver = bound_driver()
        if driver and not driver_gate(args.cmd, driver, args.allow_driver_bound):
            print(f"error: 10de:220d is bound to {driver}; unload it first "
                  "(modprobe -r nvidia_uvm nvidia) and keep it unloaded; "
                  "--allow-driver-bound is only for a Pico-only bench with "
                  "②/⑤ disconnected", file=sys.stderr)
            return 1
    try:
        card = open_card(args.port, args.baud, args.timeout)
    except Exception as exc:  # serial import/open failure
        print(f"error: cannot open {args.port}: {exc}", file=sys.stderr)
        return 1
    try:
        if args.cmd == "status":
            _print(card.status())
        elif args.cmd == "adc":
            _print(card.adc())
        elif args.cmd == "hold":
            _print(card.hold())
        elif args.cmd == "release":
            _print(card.release())
        elif args.cmd == "pulse":
            _print(card.pulse())
        elif args.cmd == "fb-inject":
            _print(card.fb_inject(args.pre_us, args.post_us))
        elif args.cmd == "rst-inj":
            _print(card.rst_inj(args.delay_us, args.hold_us))
        elif args.cmd == "rst-test":
            return rst_test(card, args.bdf, args.settle)
        elif args.cmd == "trace":
            header, rows = card.trace()
            samples = [int(tok, 16) for row in rows for tok in row.split()]
            times = trace_times(header, len(samples))
            if args.out:
                payload = dict(header)
                if times is not None:
                    payload["time_us"] = times
                with open(args.out, "w", encoding="utf-8") as fh:
                    json.dump({"header": payload, "samples": samples}, fh)
                _print({"out": args.out, "samples": len(samples),
                        **{k: v for k, v in header.items() if k != "time_us"}})
            else:
                _print(header)
                for i in range(0, len(samples), 8):
                    print(" ".join(f"{v:03X}" for v in samples[i:i + 8]))
        elif args.cmd == "bootsel":
            card.bootsel()
            _print({"reboot": "bootsel"})
    except CardError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        card.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())