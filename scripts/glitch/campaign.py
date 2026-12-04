#!/usr/bin/env python3
"""Grid campaign for the 90HX MSVDD PWMVID injector.

Default is a dry run: the attempt plan is written as JSONL and no serial port
or BAR0 is opened.  `--execute` is required to touch hardware.

Each attempt issues one firmware glitch (`g`): one dip step at `start_us`,
restored after `hold_us`.  One step per shot only works on the stock network;
the direct network needs a mid level and is run by hand with
`pico_vid.py glitch --steps`.  It then classifies the card with
scripts/glitch/ga102_classify.py and appends one JSON line to --log (default
artifacts/90hx/msvdd_attempts.jsonl).  The row also carries FUSECTRL so a shot
whose sense did not run is not counted.  The run stops on the first goldilocks
verdict.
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
from pico_vid import Card, fold_negative_values, open_card  # noqa: E402

DEFAULT_LOG = Path(__file__).resolve().parents[2] / "artifacts" / "90hx" / \
    "msvdd_attempts.jsonl"


def build_grid(dips: list[int], starts: list[int], holds: list[int],
               budget: int | None = None) -> list[dict[str, int]]:
    plan = [{"dip_ccr": dip, "start_us": start, "hold_us": hold}
            for dip in sorted(set(dips))
            for start in sorted(set(starts))
            for hold in sorted(set(holds))]
    if budget is not None:
        plan = plan[:budget]
    return plan


def validate_plan(plan: list[dict[str, int]], stock: int) -> None:
    """Refuse a plan whose dips are not real dips below the stock CCR."""
    for item in plan:
        dip = item["dip_ccr"]
        if dip >= stock:
            raise SystemExit(
                f"dip {dip} is at or above stock_ccr {stock}: not a dip")
        if stock - dip < 2:
            raise SystemExit(
                f"dip {dip} is less than 2 CCR below stock_ccr {stock}")


def plan_rows(plan: list[dict[str, int]]) -> list[dict[str, Any]]:
    rows = []
    for attempt, item in enumerate(plan, 1):
        rows.append({"attempt": attempt, **item})
    return rows


def _write_rows(path: str | None, rows: list[dict[str, Any]],
                mode: str = "w") -> None:
    if not path:
        return
    with open(path, mode, encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def dry_run(plan: list[dict[str, int]],
            log_path: str | None) -> list[dict[str, Any]]:
    rows = plan_rows(plan)
    _write_rows(log_path, rows)
    return rows


def _effective_fields(echo: dict[str, Any]) -> dict[str, Any]:
    """The values the firmware actually used, for the JSONL attempt row."""
    return {
        "eff_steps": echo["steps"],
        "eff_post": echo["post"],
        "eff_first": echo["first"],
        "eff_last": echo["last"],
        "eff_restore": echo["restore"],
    }


def run_live(card: Card, bdf: str, plan: list[dict[str, int]],
             log_path: str | None,
             classifier: Callable[..., dict[str, Any]] | None = None,
             link_retry_s: float = 1.0,
             ) -> list[dict[str, Any]]:
    classifier = classifier or ga102_classify.classify_bdf
    driver = Path(f"/sys/bus/pci/devices/{bdf}/driver")
    if driver.is_symlink():
        raise SystemExit(f"{bdf} has {driver.resolve().name} bound; unbind and "
                         "disable the boot-time GPU stack first "
                         "(docs/90hx-msvdd-glitch.md §11)")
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
    if status.get("ccr") != stock:
        raise SystemExit(
            f"ccr {status.get('ccr')} is not the stock CCR {stock}; reboot the "
            "card or persist the stock CCR before a campaign")
    if status.get("net") == "direct":
        raise SystemExit(
            "direct network: a single dip step outruns the loop and latches "
            "the controller; run the two-level shape with `pico_vid.py "
            "glitch --steps -200:<mid>,-50:<dip>` instead")
    validate_plan(plan, stock)

    rows: list[dict[str, Any]] = []
    for attempt, item in enumerate(plan, 1):
        echo = card.glitch([(item["start_us"], item["dip_ccr"])],
                           post=item["hold_us"])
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
                    "dip_ccr": item["dip_ccr"],
                    "start_us": item["start_us"],
                    "hold_us": item["hold_us"],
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
            "dip_ccr": item["dip_ccr"],
            "start_us": item["start_us"],
            "hold_us": item["hold_us"],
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
                    help="stock CCR; a dry run needs it, --execute reads it "
                         "from the firmware")
    ap.add_argument("--dips", required=True,
                    help="dip CCRs, one dip step per shot")
    ap.add_argument("--starts", default="-60,-40,-20,0",
                    help="step time before the PEX_RST release, us")
    ap.add_argument("--holds", default="200,300",
                    help="restore hold after the step, us")
    ap.add_argument("--budget", type=int, default=200)
    ap.add_argument("--log")
    ap.add_argument("--execute", action="store_true",
                    help="arm real glitches (default: dry run)")
    args = ap.parse_args(fold_negative_values(
        list(sys.argv[1:] if argv is None else argv), ("--starts",)))

    plan = build_grid(_ints(args.dips), _ints(args.starts), _ints(args.holds),
                      args.budget)
    if not plan:
        raise SystemExit("empty plan")
    if args.stock_ccr is not None:
        validate_plan(plan, args.stock_ccr)
    elif not args.execute:
        raise SystemExit("a dry run needs --stock-ccr")
    log = args.log or (str(DEFAULT_LOG) if args.execute else None)

    if not args.execute:
        rows = dry_run(plan, log)
        for row in rows:
            print(json.dumps(row, ensure_ascii=False))
        return 0

    if not args.bdf:
        raise SystemExit("--execute requires --bdf")
    print(f"log {log}", flush=True)
    card = open_card(args.port)
    try:
        run_live(card, args.bdf, plan, log)
    finally:
        card.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())