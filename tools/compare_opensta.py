"""Compare python-sta-engine with OpenSTA on random combinational netlists.

Needs an OpenSTA binary (https://github.com/parallaxsw/OpenSTA):

    python tools/compare_opensta.py --sta /path/to/sta --liberty examples/demo.lib

Both tools read the same Liberty file and netlist, with no wire parasitics. The
engine runs with ``slew_mode="worst"``, the policy OpenSTA uses where arcs merge.
Exits with status 1 if any endpoint differs by more than the tolerance.
"""
import argparse
import random
import re
import subprocess
import tempfile
from pathlib import Path

from sta_engine import analyze, parse_liberty


def random_model(cells, names, gates, rng, load):
    inputs = [f"i{k}" for k in range(16)]
    nets, instances, used = list(inputs), [], set()
    for k in range(gates):
        name = rng.choice(names)
        pins = [p for p, v in cells[name].pins.items() if v.direction == "input"]
        # Favor nets with no fanout yet, which keeps loads inside the tables.
        chosen = {}
        for pin in pins:
            recent = nets[-60:]
            unused = [n for n in recent if n not in used]
            chosen[pin] = rng.choice(unused if unused and rng.random() < 0.3 else recent)
        used.update(chosen.values())
        instances.append({"name": f"u{k}", "cell": name, "inputs": chosen, "output": f"n{k}"})
        nets.append(f"n{k}")
    outputs = [n for n in nets if n not in used and n not in inputs]
    return {"inputs": inputs, "outputs": outputs, "instances": instances, "constraints": {
        "input_arrival_ns": {n: round(rng.uniform(0, 0.1), 4) for n in inputs},
        "input_slew_ns": {n: round(rng.uniform(0.03, 0.09), 4) for n in inputs},
        "output_required_ns": {n: 1.0 for n in outputs},
        "output_load_pf": {n: load for n in outputs}}}


def opensta_arrivals(sta, liberty, model, cells, folder):
    ports = model["inputs"] + model["outputs"]
    wires = [g["output"] for g in model["instances"] if g["output"] not in model["outputs"]]
    lines = [f"module top ({', '.join(ports)});"]
    lines += [f"input {n};" for n in model["inputs"]] + [f"output {n};" for n in model["outputs"]]
    lines += [f"wire {n};" for n in wires]
    for g in model["instances"]:
        out = next(p for p, v in cells[g["cell"]].pins.items() if v.direction == "output")
        pins = ", ".join(f".{p}({n})" for p, n in [*g["inputs"].items(), (out, g["output"])])
        lines.append(f"{g['cell']} {g['name']} ({pins});")
    (folder / "top.v").write_text("\n".join([*lines, "endmodule", ""]))
    limits = model["constraints"]
    tcl = [f"read_liberty {{{Path(liberty).resolve()}}}", f"read_verilog {{{folder / 'top.v'}}}", "link_design top",
           "set_cmd_units -time ns -capacitance pF", "create_clock -name clk -period 1000"]
    for n in model["inputs"]:
        tcl += [f"set_input_delay {limits['input_arrival_ns'][n]} -clock clk [get_ports {n}]",
                f"set_input_transition {limits['input_slew_ns'][n]} [get_ports {n}]"]
    for n in model["outputs"]:
        tcl += [f"set_output_delay 0 -clock clk [get_ports {n}]",
                f"set_load -pin_load {limits['output_load_pf'][n]} [get_ports {n}]"]
    for n in model["outputs"]:
        for edge in ("rise", "fall"):
            tcl += [f'puts "AT {n} {edge}"',
                    f"report_checks -path_delay max -{edge}_to [get_ports {n}] -format full -digits 6"]
    (folder / "run.tcl").write_text("\n".join([*tcl, "exit", ""]))
    text = subprocess.run([sta, "-no_splash", "-exit", str(folder / "run.tcl")],
                          capture_output=True, text=True, check=True).stdout
    found = {}
    for block in text.split("AT ")[1:]:
        net, edge = block.split()[:2]
        match = re.search(r"([-\d.]+)\s+data arrival time", block)
        if match is None:
            raise RuntimeError(f"No OpenSTA path to {net} ({edge}):\n{block}")
        found[net, edge] = float(match.group(1))
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sta", required=True, help="OpenSTA executable")
    parser.add_argument("--liberty", required=True)
    parser.add_argument("--cells", nargs="+", help="Cells to use (default: every usable cell)")
    parser.add_argument("--gates", type=int, default=300)
    parser.add_argument("--trials", type=int, default=5)
    parser.add_argument("--load-pf", type=float, default=0.02)
    parser.add_argument("--tolerance-ps", type=float, default=0.01)
    args = parser.parse_args()
    cells = parse_liberty(Path(args.liberty).read_text())
    names = args.cells or list(cells)
    worst, count, latest = 0.0, 0, 0.0
    for seed in range(args.trials):
        model = random_model(cells, names, args.gates, random.Random(seed), args.load_pf)
        with tempfile.TemporaryDirectory() as tmp:
            reference = opensta_arrivals(args.sta, args.liberty, model, cells, Path(tmp))
        for e in analyze(model, cells, slew_mode="worst")["endpoints"]:
            for edge in ("rise", "fall"):
                difference = abs(e[f"{edge}_arrival_ns"] - reference[e["endpoint"], edge]) * 1000
                worst, count = max(worst, difference), count + 1
                latest = max(latest, reference[e["endpoint"], edge])
    print(f"{args.trials} netlists x {args.gates} gates: {count} endpoint arrivals compared, "
          f"latest {latest:.3f} ns, largest difference {worst:.6f} ps")
    raise SystemExit(worst > args.tolerance_ps)


if __name__ == "__main__":
    main()
