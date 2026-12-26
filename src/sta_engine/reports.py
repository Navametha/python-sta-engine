"""JSON, CSV and text reports for the pin-level flow."""
from __future__ import annotations

import csv
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

CSV_FIELDS = ("endpoint", "arrival_ns", "required_ns", "slack_ns", "worst_transition")


def check_paths(inputs: Iterable[Path], outputs: Iterable[Path | None]) -> None:
    """Refuse to overwrite an input file or write two reports to one path."""
    used = {path.resolve() for path in inputs}
    for path in outputs:
        if path is not None:
            if path.resolve() in used:
                raise ValueError(f"Report path conflicts with another file: {path}")
            used.add(path.resolve())


def format_report(result: dict[str, Any]) -> str:
    """Render every endpoint's worst path in a report_timing-like layout."""
    lines = ["Late timing analysis | time in ns | load in pF", ""]
    for endpoint in result["endpoints"]:
        path = endpoint["critical_path"]
        lines += [f"Startpoint: {path[0]['net']}", f"Endpoint: {endpoint['endpoint']}", "Path Type: max", "",
                  f"  {'Point':<28}{'Load':>10}{'Slew':>10}{'Incr':>10}{'Path':>10}", "  " + "-" * 70]
        for step in path:
            if "cell_instance" in step:
                point = f"{step['cell_instance']}/{step['related_pin']} -> {step['net']}"
                increment = step["cell_delay_ns"]
            else:
                point, increment = f"{step['net']} (input arrival)", step["arrival_ns"]
            net = result["nets"][step["net"]][step["transition"]]
            edge = "r" if step["transition"] == "rise" else "f"
            lines.append(f"  {point:<28}{net['load_pf']:>10.4f}{net['slew_ns']:>10.4f}"
                         f"{increment:>10.4f}{step['arrival_ns']:>10.4f} {edge}")
        status = "VIOLATED" if endpoint["slack_ns"] < 0 else "MET"
        lines += ["", f"  {'data required time':<58}{endpoint['required_ns']:>10.4f}",
                  f"  {'data arrival time':<58}{endpoint['arrival_ns']:>10.4f}",
                  f"  {f'slack ({status})':<58}{endpoint['slack_ns']:>10.4f}", ""]
    return "\n".join(lines)


def write_reports(result: dict[str, Any], out: Path, csv_path: Path | None = None,
                  report: Path | None = None) -> None:
    for path in (out, csv_path, report):
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    if csv_path is not None:
        with csv_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(result["endpoints"])
    if report is not None:
        report.write_text(format_report(result), encoding="utf-8")
