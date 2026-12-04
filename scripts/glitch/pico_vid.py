#!/usr/bin/env python3
"""Host client and calibration flow for the 90HX Pico 2 MSVDD PWMVID injector.

The firmware is firmware/90hx/pwmvid.c; wiring is
docs/90hx-msvdd-glitch.md.  Every command is a line and ends with
`ok` or `err <reason>`.  The firmware is built for one reference network
(`REF_NET=stock` with R570 fitted, `REF_NET=direct` with R570 bridged); it is
the only validator of the network-specific CCR range.

Calibration is the ADC servo, not a duty measurement:

  1. record-v0           before R568 removal, stock boot + idle
  2. calibrate --v0 N    calib-mode servo, release PEX_RST, idle recheck
  3. persist             only after the idle recheck agrees

`calibrate --persist` refuses to write the flash slot when the idle reading
is more than 5 counts off; run `servo` again in the idle state (or pass
`--refine`) first.

`calibrate` also refuses to start while a stock slot is stored
(`flash != none`), because `p` pulls the running card into reset: run
`erase-stock` first.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any

CCR_MIN = 2
CCR_ABS_MAX = 150
IDLE_TOLERANCE_COUNTS = 5

# Mirrors the dispatch table in firmware/90hx/pwmvid.c.  The contract test
# keeps the two sides from drifting.
PROTOCOL_COMMANDS = frozenset("v d s c p e j J r g w y b".split())

# Fields of the `glitch done` echo: the values the firmware used.
GLITCH_ECHO_KEYS = ("steps", "post", "first", "last", "restore", "adc",
                    "trace")

# Offsets (us, relative to the PEX_RST release) reported by `trace --summary`.
TRACE_SUMMARY_OFFSETS = (-300, -200, -100, -50, 0, 50, 100, 150, 200, 300,
                         500, 1000)

SYSFS_PCI = "/sys/bus/pci/devices"
# Commands that change the card, the rail, PEX_RST or the stored slot.
STATE_CHANGING = frozenset({
    "set", "servo", "hold", "release", "pulse", "persist", "prepare",
    "erase-stock", "glitch", "transfer", "rst-test", "record-v0", "calibrate",
})


HARD_DRIVERLESS = frozenset({"record-v0", "calibrate"})


def driver_gate(cmd: str, driver: str | None, allow_bound: bool = False) -> bool:
    """True when `cmd` may run with `driver` bound (None means no driver).

    The bench escape hatch covers Pico-only commands only: V0 and calibration
    always need the card driverless, otherwise their readings are invalid.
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
    for key in ("clk", "wrap", "ccr", "adc", "mv", "stock"):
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


def parse_servo(lines: list[str]) -> dict[str, Any]:
    summary: dict[str, Any] = {"follow_delta": None, "steps": [], "done": None}
    for line in lines:
        if line.startswith("servo follow"):
            summary["follow_delta"] = int(parse_kv(line)["delta"])
        elif line.startswith("servo step"):
            parsed = parse_kv(line)
            summary["steps"].append({"ccr": int(parsed["ccr"]),
                                     "adc": int(parsed["adc"])})
        elif line.startswith("servo done"):
            parsed = parse_kv(line)
            summary["done"] = {
                "ccr": int(parsed["ccr"]),
                "adc": int(parsed["adc"]),
                "target": int(parsed["target"]),
                "status": str(parsed["status"]),
            }
    if summary["done"] is None:
        raise CardError(f"servo: missing done line in {lines!r}")
    return summary


def trace_times(header: dict[str, Any], count: int) -> list[float] | None:
    """Time of each sample relative to t0 (PEX_RST release), in us."""
    t0 = header.get("t0")
    ns_per = header.get("ns_per")
    first = header.get("first")
    if not all(isinstance(v, int) for v in (t0, ns_per, first)):
        return None
    return [round((first + i - t0) * ns_per / 1000.0, 3) for i in range(count)]


def trace_summary(header: dict[str, Any], samples: list[int]) -> dict[str, Any]:
    """Depth, its time, and the voltage near the release edge.

    Counts are converted with the firmware's 3300 mV / 4095 full scale; the
    `at_mv` entries take the sample nearest each offset.
    """
    times = trace_times(header, len(samples))
    if times is None:
        raise CardError("trace: header has no t0/ns_per/first")
    mv = [c * 3300 / 4095 for c in samples]
    lo = min(range(len(mv)), key=mv.__getitem__)
    hi = max(range(len(mv)), key=mv.__getitem__)
    at: dict[str, float] = {}
    for off in TRACE_SUMMARY_OFFSETS:
        k = min(range(len(times)), key=lambda i: abs(times[i] - off))
        at[str(off)] = round(mv[k], 1)
    return {
        "min_mv": round(mv[lo], 1),
        "min_at_us": times[lo],
        "max_mv": round(mv[hi], 1),
        "max_at_us": times[hi],
        "at_mv": at,
    }


def choose_closest(prev_adc: int, cur_adc: int, target: int) -> int:
    """The firmware's closest-CCR rule: keep prev only if strictly closer."""
    return prev_adc if abs(prev_adc - target) < abs(cur_adc - target) else cur_adc


def servo_report(summary: dict[str, Any]) -> dict[str, Any]:
    """Cross-check the firmware's final CCR against every observed step."""
    done = summary["done"]
    observations = [(step["ccr"], step["adc"]) for step in summary["steps"]]
    observations.append((done["ccr"], done["adc"]))
    best_ccr, best_adc = observations[0]
    for ccr, adc in observations[1:]:
        if choose_closest(best_adc, adc, done["target"]) == adc:
            best_ccr, best_adc = ccr, adc
    summary["best_observed"] = {
        "ccr": best_ccr,
        "adc": best_adc,
        "agrees": best_ccr == done["ccr"],
    }
    return summary


def require_servo(summary: dict[str, Any]) -> None:
    """Refuse a servo that did not end on its best observed step."""
    status = summary["done"]["status"]
    if status not in ("OK", "CLOSEST_BACK"):
        raise CardError(f"servo ended with status={status}")
    if not summary["best_observed"]["agrees"]:
        raise CardError("servo ended away from the best observed step")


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

    def set_ccr(self, ccr: int) -> dict[str, Any]:
        if not CCR_MIN <= ccr <= CCR_ABS_MAX:
            raise ValueError(f"ccr {ccr} outside {CCR_MIN}..{CCR_ABS_MAX}")
        lines = self._cmd(f"d {ccr}")
        return parse_kv(lines[0]) if lines else {}

    def servo(self, target: int) -> dict[str, Any]:
        if not 0 <= target <= 4095:
            raise ValueError("target counts outside 0..4095")
        lines = self._cmd(f"c {target}", timeout=180.0)
        return servo_report(parse_servo(lines))

    def hold(self) -> list[str]:
        return self._cmd("j")

    def release(self) -> list[str]:
        return self._cmd("J")

    def pulse(self) -> list[str]:
        return self._cmd("r")

    def persist(self) -> list[str]:
        return self._cmd("w")

    def prepare(self) -> list[str]:
        return self._cmd("p")

    def erase_stock(self) -> list[str]:
        return self._cmd("e")

    def glitch(self, steps: list[tuple[int, int]],
               post: int = 200) -> dict[str, Any]:
        """Run one step list; the echo carries the values the firmware used.

        `steps` are `(t_us, ccr)` pairs relative to the PEX_RST release.  The
        network-specific CCR range is the firmware's to enforce: a step outside
        it comes back as `err step-range`.
        """
        if not 1 <= len(steps) <= 8:
            raise ValueError(f"{len(steps)} steps outside 1..8")
        for t_us, _ in steps:
            if not -5000 <= t_us <= 20000:
                raise ValueError(f"t_us {t_us} outside -5000..20000")
        if not 0 <= post <= 100000:
            raise ValueError(f"post {post} outside 0..100000")
        frame = "g {} {}".format(post, " ".join(f"{t}:{c}" for t, c in steps))
        lines = self._cmd(frame, timeout=post / 1e6 + 15)
        if not lines:
            raise CardError("g: empty response")
        summary = parse_kv(lines[0])
        missing = [key for key in GLITCH_ECHO_KEYS if key not in summary]
        if missing:
            raise CardError(
                f"g: missing {'/'.join(missing)} in {lines[0]!r}")
        return summary

    def transfer(self, ccrs: list[int],
                 hold_s: float = 1.0) -> list[dict[str, Any]]:
        """Step through `ccrs`, holding each level, and record its ADC.

        Refused unless `PEX_RST` is held low: on a running card the first
        level would droop the live rail.
        """
        status = self.status()
        if status.get("rst") != "low":
            raise CardError(
                "transfer needs PEX_RST held low (send `p` or `j` first); "
                "a live rail would droop")
        out: list[dict[str, Any]] = []
        for ccr in ccrs:
            self.set_ccr(ccr)
            time.sleep(hold_s)
            adc = self.adc()
            out.append({"ccr": ccr, "avg": adc["avg"], "mv": adc["mv"]})
        return out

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


def record_v0(card: Card, samples: int = 20, interval: float = 0.25,
              max_spread: int = 3) -> dict[str, Any]:
    """Sample the stock rail with the Pico not driving PEX_RST.

    R568 must still be fitted, so `J` is the only way to get a booting card
    with no stock slot.  The spread check rejects a rail that is still
    moving (GPU still booting, load-line settling).
    """
    status = card.status()
    if status.get("mode") not in ("calib", "normal"):
        raise CardError(f"unexpected mode {status.get('mode')!r}")
    if status.get("rst") != "hz":
        raise CardError("PEX_RST is held low; send J before record-v0")
    if status.get("mode") == "normal" or status.get("flash") != "none":
        raise CardError("stock slot already valid; erase-stock first, then J")
    values = []
    for i in range(samples):
        values.append(card.adc()["avg"])
        if i + 1 < samples and interval:
            time.sleep(interval)
    spread = max(values) - min(values)
    if spread > max_spread:
        raise CardError(f"rail not stable: spread {spread} counts > "
                        f"{max_spread}; wait for idle and retry")
    mean = sum(values) / len(values)
    return {
        "samples": values,
        "spread": spread,
        "mean": mean,
        "target": int(round(mean)),
        "mv": int(round(mean * 3300 / 4095)),
    }


def wait_stable_idle(card: Card, settle: float = 30.0, interval: float = 0.5,
                     need: int = 4, max_spread: int = 2) -> dict[str, Any]:
    """Poll `s` until the rail stops moving (GPU boot settles) or settle ends."""
    deadline = time.monotonic() + settle
    window: list[int] = []
    value = card.adc()
    while True:
        window.append(value["avg"])
        if len(window) >= need:
            recent = window[-need:]
            if max(recent) - min(recent) <= max_spread:
                return {"stable": True, "samples": recent, "adc": value}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"stable": False,
                    "samples": window[-need:] if window else [],
                    "adc": value}
        time.sleep(min(interval, remaining))
        value = card.adc()


def wait_stable(card: Card, need: int = 3, interval: float = 0.25,
                timeout: float = 10.0,
                max_spread: int = 2) -> dict[str, Any]:
    """Poll `s` until `need` consecutive readings span at most `max_spread`."""
    deadline = time.monotonic() + timeout
    window: list[int] = []
    value = card.adc()
    while True:
        window.append(value["avg"])
        if len(window) >= need:
            recent = window[-need:]
            if max(recent) - min(recent) <= max_spread:
                return {"ok": True, "samples": recent, "adc": value}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"ok": False, "samples": window[-need:], "adc": value}
        time.sleep(min(interval, remaining))
        value = card.adc()


def calibrate(card: Card, v0: int, persist: bool = False,
              refine: bool = False, settle: float = 30.0,
              release_first: bool = False,
              boot_settle: float = 2.0) -> dict[str, Any]:
    """Servo the rail to V0 and, with `persist`, store it as the stock point.

    Default path keeps PEX_RST low: the rail must follow PWMVID while the GPU
    is held in reset.  If the board's VRM stays in boot mode until the GPU
    runs, the servo reports NOT_FOLLOWING; `release_first` then releases reset
    at the 45 % starting duty (near the stock point), servos with the VID path
    active, and pulses reset so the card reboots at V0.

    `p` pulls a running card into reset, so a stored stock slot is refused
    before any command that changes the hardware state is sent.  After `p`
    the rail must be stable before the servo; the servo's first step is the
    direction-checked proof that the VID path follows.
    """
    status = card.status()
    if status.get("flash") != "none":
        raise CardError(
            f"stock slot is stored (flash={status.get('flash')!r}); "
            "run erase-stock first")
    if not 400 <= v0 <= 1400:
        raise CardError(f"v0 {v0} outside 400..1400 counts; "
                        "record-v0 on the stock rail first")
    out: dict[str, Any] = {"v0": v0, "prepare": card.prepare()}
    out["prepare_wait"] = wait_stable(card)
    if not out["prepare_wait"]["ok"]:
        raise CardError("rail not stable after prepare")
    if release_first:
        out["release"] = card.release()
        time.sleep(boot_settle)
    out["servo"] = card.servo(v0)
    require_servo(out["servo"])
    if release_first:
        out["pulse"] = card.pulse()
    else:
        out["release"] = card.release()
    out["idle_wait"] = wait_stable_idle(card, settle)
    idle = out["idle_wait"]["adc"]
    delta = idle["avg"] - v0
    if refine and out["idle_wait"]["stable"] and abs(delta) > IDLE_TOLERANCE_COUNTS:
        out["refine"] = card.servo(v0)
        require_servo(out["refine"])
        out["idle_wait"] = wait_stable_idle(card, settle)
        idle = out["idle_wait"]["adc"]
        delta = idle["avg"] - v0
    out.update({"idle": idle, "delta": delta, "persisted": False})
    if not out["idle_wait"]["stable"]:
        out["reason"] = ("idle rail did not settle; not persisting "
                         "(GPU may still be booting)")
    elif persist:
        if abs(delta) <= IDLE_TOLERANCE_COUNTS:
            out["persist"] = card.persist()
            out["persisted"] = True
        else:
            out["reason"] = (f"idle delta {delta} counts > "
                             f"{IDLE_TOLERANCE_COUNTS}; re-servo in the idle state")
    return out


def _print(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def parse_steps(text: str) -> list[tuple[int, int]]:
    """`-60:2,-200:56` -> [(-60, 2), (-200, 56)]."""
    steps: list[tuple[int, int]] = []
    for token in text.split(","):
        t_us, sep, ccr = token.strip().partition(":")
        try:
            if not sep:
                raise ValueError
            steps.append((int(t_us), int(ccr)))
        except ValueError as exc:
            raise argparse.ArgumentTypeError(
                f"bad step {token!r}; want t_us:ccr") from exc
    return steps


def parse_ccrs(text: str) -> list[int]:
    """`60,80,100` -> [60, 80, 100]."""
    try:
        return [int(token) for token in text.split(",")]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"bad ccr list {text!r}") from exc


def fold_negative_values(argv: list[str],
                         options: tuple[str, ...]) -> list[str]:
    """`--steps -200:56` is a value, not an option string; argparse reads a
    leading `-` as an option, so fold the pair into `--steps=-200:56`."""
    out: list[str] = []
    i = 0
    while i < len(argv):
        if (argv[i] in options and i + 1 < len(argv)
                and argv[i + 1].startswith("-")):
            out.append(argv[i] + "=" + argv[i + 1])
            i += 2
            continue
        out.append(argv[i])
        i += 1
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", default="/dev/ttyACM0")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--timeout", type=float, default=2.0)
    ap.add_argument("--allow-driver-bound", action="store_true",
                    help="only for a Pico-only bench (①/② disconnected); "
                         "record-v0/calibrate still require no driver")
    sub = ap.add_subparsers(dest="cmd", required=True)

    # The connection options are also accepted after the subcommand; with a
    # SUPPRESS default an omitted one keeps the top-level value.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--port", default=argparse.SUPPRESS)
    common.add_argument("--baud", type=int, default=argparse.SUPPRESS)
    common.add_argument("--timeout", type=float, default=argparse.SUPPRESS)

    def sub_parser(name: str, **kwargs: Any) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[common], **kwargs)

    sub_parser("status")
    sub_parser("adc")
    p = sub_parser("set")
    p.add_argument("ccr", type=int)
    p.add_argument("--allow-released", action="store_true",
                   help="Pico-only bench: allow `set` with PEX_RST released")
    p = sub_parser("servo")
    p.add_argument("target", type=int)
    sub_parser("hold")
    sub_parser("release")
    sub_parser("pulse")
    sub_parser("persist")
    sub_parser("prepare")
    sub_parser("erase-stock")
    p = sub_parser("glitch",
                       help="one step list around the PEX_RST release")
    p.add_argument("--steps", type=parse_steps, required=True,
                   help="comma-separated t_us:ccr, 1..8 steps, e.g. "
                        "-60:2 or -200:56,-50:31; direct build: no drop over "
                        "50 CCR between consecutive levels")
    p.add_argument("--post", type=int, default=200,
                   help="us the last step's level is held before the restore")
    p = sub_parser("transfer",
                       help="step through CCRs and record the ADC at each")
    p.add_argument("--ccrs", type=parse_ccrs, required=True,
                   help="comma-separated CCRs, e.g. 60,80,100,120")
    p.add_argument("--hold", type=float, default=1.0,
                   help="seconds to hold each level before sampling")
    p = sub_parser("rst-test",
                       help="verify PEX_RST reaches the card: hold -> config "
                            "all-ones, release+rescan -> card back")
    p.add_argument("--bdf", default=None,
                   help="default: scan for the 10de:220d card that answers")
    p.add_argument("--settle", type=float, default=1.2)
    p = sub_parser("trace")
    p.add_argument("--out", help="write header + samples as JSON")
    p.add_argument("--summary", action="store_true",
                   help="add depth, its time and the voltage near t0")
    sub_parser("bootsel")
    p = sub_parser("record-v0")
    p.add_argument("--samples", type=int, default=20)
    p.add_argument("--interval", type=float, default=0.25)
    p.add_argument("--max-spread", type=int, default=3)
    p.add_argument("--out")
    p = sub_parser("calibrate")
    p.add_argument("--v0", type=int, required=True)
    p.add_argument("--persist", action="store_true")
    p.add_argument("--refine", action="store_true")
    p.add_argument("--release-first", action="store_true",
                   help="servo with PEX_RST released (VRM stays in boot mode "
                        "while held); releases at the 45 % start, near the "
                        "stock point")
    p.add_argument("--settle", type=float, default=30.0)
    p.add_argument("--boot-settle", type=float, default=2.0,
                   help="seconds to let the card boot before the servo on "
                        "--release-first")

    args = ap.parse_args(fold_negative_values(
        list(sys.argv[1:] if argv is None else argv), ("--steps",)))
    if args.cmd in STATE_CHANGING:
        driver = bound_driver()
        if driver and not driver_gate(args.cmd, driver, args.allow_driver_bound):
            print(f"error: 10de:220d is bound to {driver}; unload it first "
                  "(modprobe -r nvidia_uvm nvidia) and keep it unloaded; "
                  "--allow-driver-bound is only for a Pico-only bench with "
                  "①/② disconnected", file=sys.stderr)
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
        elif args.cmd == "set":
            status = card.status()
            if status.get("rst") != "low" and not args.allow_released:
                print("error: `set` moves the rail; hold PEX_RST first "
                      "(`p` or `j`), or pass --allow-released on a Pico-only "
                      "bench", file=sys.stderr)
                return 1
            _print(card.set_ccr(args.ccr))
        elif args.cmd == "servo":
            _print(card.servo(args.target))
        elif args.cmd == "hold":
            _print(card.hold())
        elif args.cmd == "release":
            _print(card.release())
        elif args.cmd == "pulse":
            _print(card.pulse())
        elif args.cmd == "persist":
            _print(card.persist())
        elif args.cmd == "prepare":
            _print(card.prepare())
        elif args.cmd == "erase-stock":
            _print(card.erase_stock())
        elif args.cmd == "glitch":
            status = card.status()
            if status.get("mode") != "normal":
                print("note: mode=calib, PEX_RST is not released "
                      "(rst=held): this is a held-reset trace, not a live "
                      "shot; finish with `persist` to return to normal",
                      file=sys.stderr)
            _print(card.glitch(args.steps, args.post))
        elif args.cmd == "transfer":
            _print(card.transfer(args.ccrs, args.hold))
        elif args.cmd == "rst-test":
            status = card.status()
            if status.get("mode") != "normal" or \
                    status.get("ccr") != status.get("stock"):
                print("error: rst-test needs mode=normal and ccr==stock",
                      file=sys.stderr)
                return 1
            bdf = args.bdf
            if bdf is None:
                import glob
                for cfgp in sorted(glob.glob("/sys/bus/pci/devices/*/config")):
                    cand = cfgp.split("/")[-2]
                    try:
                        with open(cfgp, "rb", buffering=0) as fh:
                            h = fh.read(4)
                        with open(f"/sys/bus/pci/devices/{cand}/vendor") as fh:
                            ven = fh.read().strip()
                        with open(f"/sys/bus/pci/devices/{cand}/device") as fh:
                            dev = fh.read().strip()
                    except OSError:
                        continue
                    if h not in (b"", b"\xff\xff\xff\xff") and \
                            ven == "0x10de" and dev == "0x220d":
                        bdf = cand
                        break
            if bdf is None:
                _print({"error": "no answering 10de:220d card", "pass": False})
                return 1
            cfg = f"/sys/bus/pci/devices/{bdf}/config"
            def cfg_head():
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
                time.sleep(0.8)
                try:
                    with open("/sys/bus/pci/rescan", "w") as fh:
                        fh.write("1")
                except OSError:
                    pass
                time.sleep(1.2)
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
        elif args.cmd == "trace":
            header, rows = card.trace()
            samples = [int(tok, 16) for row in rows for tok in row.split()]
            times = trace_times(header, len(samples))
            summary = trace_summary(header, samples) if args.summary else None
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
            if summary is not None:
                _print(summary)
        elif args.cmd == "bootsel":
            card.bootsel()
            _print({"reboot": "bootsel"})
        elif args.cmd == "record-v0":
            value = record_v0(card, args.samples, args.interval,
                              args.max_spread)
            if args.out:
                with open(args.out, "w", encoding="utf-8") as fh:
                    json.dump(value, fh, indent=2)
            _print(value)
        elif args.cmd == "calibrate":
            _print(calibrate(card, args.v0, args.persist, args.refine,
                             args.settle, args.release_first,
                             args.boot_settle))
    except CardError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        card.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())