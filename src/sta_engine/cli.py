"""Command-line interface for an illustrative combinational STA engine."""
import argparse
from pathlib import Path

from . import __version__
from .engine import SLEW_MODES, run
from .reports import check_paths, write_reports


def main() -> None:
    parser = argparse.ArgumentParser(description="Run 2-D NLDM combinational max-delay timing analysis")
    parser.add_argument("--liberty", type=Path, required=True, help="Liberty .lib file with supported NLDM tables")
    parser.add_argument("--netlist", type=Path, required=True, help="JSON netlist and constraints")
    parser.add_argument("--out", type=Path, default=Path("timing_results.json"))
    parser.add_argument("--csv", type=Path, help="Optional CSV with one row per endpoint")
    parser.add_argument("--report", type=Path, help="Optional report_timing-like text report")
    parser.add_argument("--slew-mode", choices=SLEW_MODES, default="latest",
                        help="Slew kept where arcs merge: that of the latest arc, or the worst of all arcs")
    parser.add_argument("--fail-on-violation", action="store_true",
                        help="Exit with status 1, after writing reports, if any endpoint has negative slack")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args()
    try:
        check_paths([args.liberty, args.netlist], [args.out, args.csv, args.report])
        result = run(args.liberty, args.netlist, slew_mode=args.slew_mode)
        write_reports(result, args.out, args.csv, args.report)
    except (OSError, ValueError) as error:
        parser.exit(2, f"error: {error}\n")
    print("Endpoint       Arrival(ns) Required(ns) Slack(ns)  Edge")
    for e in result["endpoints"]:
        print(f"{e['endpoint']:<14} {e['arrival_ns']:>10.3f} {e['required_ns']:>12.3f} "
              f"{e['slack_ns']:>9.3f}  {e['worst_transition']}")
    m = result["metrics"]
    print(f"WNS={m['wns_ns']:.3f} ns  TNS={m['tns_ns']:.3f} ns  Violations={m['violating_endpoints']}")
    print(f"Wrote {args.out}")
    if args.fail_on_violation and m["violating_endpoints"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
