"""Combinational, max-delay, NLDM static timing analysis on a JSON netlist."""
from __future__ import annotations

import json
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .liberty import TABLE_NAMES, Cell, parse_liberty

SLEW_MODES = ("latest", "worst")


@dataclass
class Arrival:
    time: float
    slew: float
    predecessor: tuple[str, str, str, str, float] | None = None
    # (source net, source transition, instance, source pin, arc delay)


def _validate_and_order(model: dict[str, Any], cells: dict[str, Cell]) -> list[dict[str, Any]]:
    """Check connectivity and return the gates in topological order."""
    for key in ("inputs", "instances", "outputs", "constraints"):
        if key not in model:
            raise ValueError(f"Netlist is missing '{key}'")
    if not model["outputs"]:
        raise ValueError("Netlist has no outputs to analyze")
    inputs = set(model["inputs"])
    if len(inputs) != len(model["inputs"]):
        raise ValueError("Duplicate primary inputs")
    gates = model["instances"]
    driven = set(inputs)
    for gate in gates:
        if gate["cell"] not in cells:
            raise ValueError(f"Unknown cell {gate['cell']} for instance {gate['name']}")
        cell = cells[gate["cell"]]
        outputs = [name for name, pin in cell.pins.items() if pin.direction == "output"]
        if len(outputs) != 1:
            raise ValueError(f"Only single-output cells supported: {gate['cell']}")
        if gate.get("output_pin", outputs[0]) != outputs[0]:
            raise ValueError(f"Invalid output pin for {gate['name']}")
        output = gate["output"]
        if output in driven:
            raise ValueError(f"Multiple drivers for net: {output}")
        driven.add(output)
        required_pins = {p for p, info in cell.pins.items() if info.direction == "input"}
        if set(gate["inputs"]) != required_pins:
            raise ValueError(f"Incorrect input pin mapping for {gate['name']}")
    for endpoint in model["outputs"]:
        if endpoint not in driven:
            raise ValueError(f"Undriven output: {endpoint}")
    # Kahn's algorithm: each gate waits for the input nets that are not ready yet.
    waiting: dict[str, list[int]] = defaultdict(list)
    missing = []
    for index, gate in enumerate(gates):
        nets = set(gate["inputs"].values())
        undriven = sorted(nets - driven)
        if undriven:
            raise ValueError(f"Undriven input nets for {gate['name']}: {', '.join(undriven)}")
        internal = nets - inputs
        missing.append(len(internal))
        for net in internal:
            waiting[net].append(index)
    queue = deque(i for i, count in enumerate(missing) if count == 0)
    ordered = []
    while queue:
        gate = gates[queue.popleft()]
        ordered.append(gate)
        for index in waiting[gate["output"]]:
            missing[index] -= 1
            if missing[index] == 0:
                queue.append(index)
    if len(ordered) != len(gates):
        raise ValueError("Netlist has a combinational cycle")
    return ordered


def analyze(model: dict[str, Any], cells: dict[str, Cell], *, slew_mode: str = "latest") -> dict[str, Any]:
    """Analyze late rise/fall arrivals. All times in ns; loads in pF.

    ``slew_mode`` selects the slew passed on where several arcs meet: "latest"
    keeps the slew of the latest-arriving arc, "worst" keeps the largest slew
    of any arc, which is more pessimistic.
    """
    if slew_mode not in SLEW_MODES:
        raise ValueError(f"slew_mode must be one of {SLEW_MODES}")
    ordered = _validate_and_order(model, cells)
    constraints = model["constraints"]
    input_arrivals = constraints["input_arrival_ns"]
    input_slews = constraints["input_slew_ns"]
    required = constraints["output_required_ns"]
    external_loads = constraints.get("output_load_pf", {})
    for pi in model["inputs"]:
        if pi not in input_arrivals or pi not in input_slews:
            raise ValueError(f"Missing arrival or slew for input: {pi}")
    if any(float(x) < 0 for x in input_slews.values()) or any(float(x) < 0 for x in external_loads.values()):
        raise ValueError("Slew and load must be nonnegative")
    loads = {edge: defaultdict(float, {k: float(v) for k, v in external_loads.items()})
             for edge in ("rise", "fall")}
    for gate in ordered:
        cell = cells[gate["cell"]]
        for pin_name, source_net in gate["inputs"].items():
            for edge in ("rise", "fall"):
                loads[edge][source_net] += cell.pins[pin_name].load(edge)

    states: dict[str, dict[str, Arrival]] = {}
    for pi in model["inputs"]:
        states[pi] = {edge: Arrival(float(input_arrivals[pi]), float(input_slews[pi])) for edge in ("rise", "fall")}

    for gate in ordered:
        cell = cells[gate["cell"]]
        output_pin = gate.get("output_pin") or next(p for p, v in cell.pins.items() if v.direction == "output")
        out = gate["output"]
        untimed = sorted(set(gate["inputs"]) - {arc.related_pin for arc in cell.pins[output_pin].arcs})
        if untimed:
            raise ValueError(f"No timing arc from {gate['cell']} pins {', '.join(untimed)} ({gate['name']})")
        options: dict[str, list[Arrival]] = {"rise": [], "fall": []}
        for arc in cell.pins[output_pin].arcs:
            if arc.related_pin not in gate["inputs"]:
                continue
            absent = [name for name in TABLE_NAMES if name not in arc.tables]
            if absent:
                # Skipping the arc would silently make the analysis optimistic.
                raise ValueError(f"Timing arc {gate['cell']}/{arc.related_pin} is missing "
                                 f"{', '.join(absent)} ({gate['name']})")
            net = gate["inputs"][arc.related_pin]
            for out_edge in ("rise", "fall"):
                load = loads[out_edge][out]
                if arc.sense == "positive_unate":
                    source_edges = (out_edge,)
                elif arc.sense == "negative_unate":
                    source_edges = ("fall" if out_edge == "rise" else "rise",)
                else:
                    source_edges = ("rise", "fall")
                for in_edge in source_edges:
                    input_state = states[net][in_edge]
                    delay = arc.tables["cell_" + out_edge].lookup(input_state.slew, load)
                    slew = arc.tables[out_edge + "_transition"].lookup(input_state.slew, load)
                    options[out_edge].append(Arrival(
                        input_state.time + delay, slew,
                        (net, in_edge, gate["name"], arc.related_pin, delay),
                    ))
        states[out] = {edge: max(options[edge], key=lambda state: state.time) for edge in ("rise", "fall")}
        if slew_mode == "worst":
            for edge, state in states[out].items():
                state.slew = max(option.slew for option in options[edge])

    endpoints = []
    for net in model["outputs"]:
        if net not in required:
            raise ValueError(f"Missing required time for output: {net}")
        worst_edge = max(("rise", "fall"), key=lambda edge: states[net][edge].time)
        arrival = states[net][worst_edge]
        req = float(required[net])
        path = []
        current, edge = net, worst_edge
        while True:
            state = states[current][edge]
            pred = state.predecessor
            if pred is None:
                path.append({"net": current, "transition": edge, "arrival_ns": round(state.time, 6),
                             "source": "primary_input"})
                break
            src, src_edge, instance, pin, arc_delay = pred
            path.append({"net": current, "transition": edge, "arrival_ns": round(state.time, 6),
                         "cell_instance": instance, "related_pin": pin, "cell_delay_ns": round(arc_delay, 6)})
            current, edge = src, src_edge
        path.reverse()
        endpoints.append({
            "endpoint": net,
            "arrival_ns": round(arrival.time, 6),
            "rise_arrival_ns": round(states[net]["rise"].time, 6),
            "fall_arrival_ns": round(states[net]["fall"].time, 6),
            "required_ns": round(req, 6),
            "slack_ns": round(req - arrival.time, 6),
            "worst_transition": worst_edge,
            "critical_path": path,
        })
    endpoints.sort(key=lambda e: (e["slack_ns"], e["endpoint"]))
    return {
        "analysis": "combinational_max_delay",
        "units": {"time": "ns", "capacitance": "pF"},
        "slew_mode": slew_mode,
        "metrics": {
            "wns_ns": round(min(0.0, min(e["slack_ns"] for e in endpoints)), 6),
            "tns_ns": round(sum(min(0.0, e["slack_ns"]) for e in endpoints), 6),
            "violating_endpoints": sum(e["slack_ns"] < 0 for e in endpoints),
            "endpoints_analyzed": len(endpoints),
        },
        "endpoints": endpoints,
    }


def run(liberty_path: Path, netlist_path: Path, *, slew_mode: str = "latest") -> dict[str, Any]:
    model = json.loads(netlist_path.read_text(encoding="utf-8"))
    return analyze(model, parse_liberty(liberty_path.read_text(encoding="utf-8")), slew_mode=slew_mode)


def format_report(result: dict[str, Any]) -> str:
    """Render every endpoint's worst path in a report_timing-like layout."""
    lines = []
    for endpoint in result["endpoints"]:
        path = endpoint["critical_path"]
        lines += [f"Startpoint: {path[0]['net']}", f"Endpoint: {endpoint['endpoint']}", "Path Type: max", "",
                  f"  {'Point':<28}{'Incr':>10}{'Path':>10}", "  " + "-" * 48]
        for step in path:
            if "cell_instance" in step:
                point = f"{step['cell_instance']}/{step['related_pin']} -> {step['net']}"
                increment = step["cell_delay_ns"]
            else:
                point, increment = f"{step['net']} (input arrival)", step["arrival_ns"]
            edge = "r" if step["transition"] == "rise" else "f"
            lines.append(f"  {point:<28}{increment:>10.4f}{step['arrival_ns']:>10.4f} {edge}")
        status = "VIOLATED" if endpoint["slack_ns"] < 0 else "MET"
        lines += ["", f"  {'data required time':<38}{endpoint['required_ns']:>10.4f}",
                  f"  {'data arrival time':<38}{endpoint['arrival_ns']:>10.4f}",
                  f"  {f'slack ({status})':<38}{endpoint['slack_ns']:>10.4f}", ""]
    return "\n".join(lines)
