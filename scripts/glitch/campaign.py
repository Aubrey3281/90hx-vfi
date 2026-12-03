#!/usr/bin/env python3
"""Grid campaign for the 90HX MSVDD PWMVID injector.

Default is a dry run: the attempt plan is written as JSONL and no serial port
or BAR0 is opened.  `--execute` is required to touch hardware.

Each attempt issues one firmware glitch (`g`) on the MSVDD PWMVID input, then
classifies the card with scripts/glitch/ga102_classify.py and appends one JSON
line to --log (default artifacts/90hx/msvdd_pwmvid_attempts.jsonl).  The row
also carries FUSECTRL so a shot whose sense did not run is not counted.  The
run stops on the first goldilocks verdict.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import ga102_classify  # noqa: E402
from pico_vid import CCR_MAX, CCR_MIN, Card, open_card  # noqa: E402

DEFAULT_GAP = 50
DEFAULT_PULSES = 3
DEFAULT_POST = 200
DEFAULT_LOG = Path(__file__).resolve().parents[2] / "artifacts" / "90hx" / \
    "msvdd_pwmvid_attempts.jsonl"


def build_grid(deltas: list[int], pws: list[int], delays: list[int],
               budget: int | None = None) -> list[dict[str, int]]:
    plan = [{"delta": delta, "pw": pw, "delay": delay}
            for delta in sorted(set(deltas))
            for pw in sorted(set(pws))
            for delay in sorted(set(delays))]
    if budget is not None:
        plan = plan[:budget]
    return plan


def plan_rows(plan: list[dict[str, int]],
              stock_ccr: int | None = None) -> list[dict[str, Any]]:
    rows = []
    for attempt, item in enumerate(plan, 1):
        rows.append({
            "attempt": attempt,
            **item,
            "dip_ccr": (stock_ccr - item["delta"]
                        if stock_ccr is not None else None),
        })
    return rows


def _write_rows(path: str | None, rows: list[dict[str, Any]],
                mode: str = "w") -> None:
    if not path:
        return
    with open(path, mode, encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def dry_run(plan: list[dict[str, int]], stock_ccr: int | None,
            log_path: str | None) -> list[dict[str, Any]]:
    rows = plan_rows(plan, stock_ccr)
    _write_rows(log_path, rows)
    return rows


def _effective_fields(echo: dict[str, Any]) -> dict[str, Any]:
    """The values the firmware actually used, for the JSONL attempt row."""
    return {
        "eff_dip_ccr": echo["dip"],
        "eff_pw": echo["pw"],
        "eff_gap": echo["gap"],
        "eff_pulses": echo["pulses"],
        "eff_delay": echo["delay"],
        "eff_post": echo["post"],
        "steps": echo["steps"],
    }


def run_live(card: Card, bdf: str, plan: list[dict[str, int]],
             gap: int, pulses: int, post: int, log_path: str | None,
             classifier: Callable[..., dict[str, Any]] | None = None,
             link_retry_s: float = 1.0,
             ) -> list[dict[str, Any]]:
    classifier = classifier or ga102_classify.classify_bdf
    driver = Path(f"/sys/bus/pci/devices/{bdf}/driver")
    if driver.is_symlink():
        raise SystemExit(f"{bdf} has {driver.resolve().name} bound; unbind and "
                         "disable the boot-time GPU stack first (injector document §11)")
    status = card.status()
    if status.get("mode") != "normal":
        raise SystemExit(
            "card is in calib mode; run `pico_vid.py calibrate --v0 <N> "
            "--persist` first, then reboot into normal mode")
    if status.get("flash") != "valid":
        raise SystemExit(
            "no stored stock_ccr; run `pico_vid.py calibrate --v0 <N> "
            "--persist` first")
    if status.get("rst") != "hz":
        raise SystemExit("PEX_RST is held low; release it before a campaign")
    stock = int(status["stock"])
    if not CCR_MIN <= stock <= CCR_MAX:
        raise SystemExit(f"stored stock_ccr {stock} outside {CCR_MIN}..{CCR_MAX}")
    dips = [stock - item["delta"] for item in plan]
    for item, dip in zip(plan, dips):
        if not CCR_MIN <= dip <= CCR_MAX:
            raise SystemExit(
                f"delta {item['delta']} gives dip {dip}, outside "
                f"{CCR_MIN}..{CCR_MAX} for stock_ccr {stock}")

    rows: list[dict[str, Any]] = []
    for attempt, (item, dip) in enumerate(zip(plan, dips), 1):
        echo = card.glitch(dip, pw=item["pw"], gap=gap, pulses=pulses,
                           delay=item["delay"], post=post)
        try:
            verdict = classifier(bdf=bdf)
        except ga102_classify.CardLinkDown as first_exc:
            # Do not issue another glitch: the card may be a goldilocks that
            # is still booting, and the next shot would reset it away.  Wait
            # once, retry classification, then stop for a manual rescan.
            time.sleep(link_retry_s)
            try:
                verdict = classifier(bdf=bdf)
            except ga102_classify.CardLinkDown as exc:
                row = {
                    "attempt": attempt,
                    "utc": datetime.now(timezone.utc).isoformat(),
                    "delta": item["delta"], "pw": item["pw"],
                    "delay": item["delay"], "dip_ccr": dip,
                    "pci_link": False, "goldilocks": False,
                    "failing": ["pci_link"], "error": str(exc),
                    "fusectrl": None, "fusectrl_idle": None,
                    **_effective_fields(echo),
                }
                rows.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
                _write_rows(log_path, [row], mode="a")
                raise SystemExit(
                    f"no PCIe link after attempt {attempt} "
                    f"({first_exc}); stop, rescan/cold-boot, then classify "
                    "the card before any further glitch")
        row = {
            "attempt": attempt,
            "utc": datetime.now(timezone.utc).isoformat(),
            "delta": item["delta"],
            "pw": item["pw"],
            "delay": item["delay"],
            "dip_ccr": dip,
            "dsov": verdict["dsov"],
            "crc_status": verdict.get("crc_status"),
            "crc_h0": verdict["crc_h0"],
            "plm_fusectrl": verdict["plm_fusectrl"],
            "fusectrl": verdict.get("fusectrl"),
            "fusectrl_idle": verdict.get("fusectrl_idle"),
            "goldilocks": verdict["goldilocks"],
            "failing": verdict["failing"],
            **_effective_fields(echo),
        }
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        _write_rows(log_path, [row], mode="a")
        if verdict.get("fusectrl_idle") is False:
            print(f"WARN attempt {attempt}: FUSECTRL="
                  f"0x{verdict['fusectrl']:08X} is not IDLE; sense did not run",
                  flush=True)
        if verdict["goldilocks"]:
            break
    return rows


def _ints(text: str) -> list[int]:
    return [int(part) for part in text.split(",") if part.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", default="/dev/ttyACM0")
    ap.add_argument("--bdf")
    ap.add_argument("--stock-ccr", type=int,
                    help="stock CCR for dry-run dip numbers")
    ap.add_argument("--deltas", default="6,12,18",
                    help="CCR deltas below stock_ccr")
    ap.add_argument("--pws", default="50,100", help="dip low times, us")
    ap.add_argument("--delays", default="80,120",
                    help="dip start before PEX_RST release, us")
    ap.add_argument("--gap", type=int, default=DEFAULT_GAP)
    ap.add_argument("--pulses", type=int, default=DEFAULT_PULSES)
    ap.add_argument("--post", type=int, default=DEFAULT_POST)
    ap.add_argument("--budget", type=int, default=200)
    ap.add_argument("--log")
    ap.add_argument("--execute", action="store_true",
                    help="arm real glitches (default: dry run)")
    args = ap.parse_args(argv)

    plan = build_grid(_ints(args.deltas), _ints(args.pws), _ints(args.delays),
                      args.budget)
    if not plan:
        raise SystemExit("empty plan")
    log = args.log or (str(DEFAULT_LOG) if args.execute else None)

    if not args.execute:
        rows = dry_run(plan, args.stock_ccr, log)
        for row in rows:
            print(json.dumps(row, ensure_ascii=False))
        return 0

    if not args.bdf:
        raise SystemExit("--execute requires --bdf")
    print(f"log {log}", flush=True)
    card = open_card(args.port)
    try:
        run_live(card, args.bdf, plan, args.gap, args.pulses, args.post,
                 log)
    finally:
        card.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())