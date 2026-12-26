"""Command-line interface for an illustrative combinational STA engine."""
import argparse
import json
from pathlib import Path

from . import __version__
from .engine import SLEW_MODES, format_report, run


def main() -> None:
    parser = argparse.ArgumentParser(description="Run 2-D NLDM combinational max-delay timing analysis")
    parser.add_argument("--liberty", type=Path, required=True, help="Liberty .lib file with supported NLDM tables")
    parser.add_argument("--netlist", type=Path, required=True, help="JSON netlist and constraints")
    parser.add_argument("--out", type=Path, default=Path("timing_results.json"))
    parser.add_argument("--report", type=Path, help="Optional report_timing-like text report")
    parser.add_argument("--slew-mode", choices=SLEW_MODES, default="latest",
                        help="Slew kept where arcs merge: that of the latest arc, or the worst of all arcs")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args()
    try:
        result = run(args.liberty, args.netlist, slew_mode=args.slew_mode)
    except (OSError, ValueError) as error:
        parser.exit(2, f"error: {error}\n")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(format_report(result), encoding="utf-8")
    print("Endpoint       Arrival(ns) Required(ns) Slack(ns)  Edge")
    for e in result["endpoints"]:
        print(f"{e['endpoint']:<14} {e['arrival_ns']:>10.3f} {e['required_ns']:>12.3f} "
              f"{e['slack_ns']:>9.3f}  {e['worst_transition']}")
    m = result["metrics"]
    print(f"WNS={m['wns_ns']:.3f} ns  TNS={m['tns_ns']:.3f} ns  Violations={m['violating_endpoints']}")
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
