"""Combinational, max-delay, NLDM static timing analysis on a JSON netlist."""
from __future__ import annotations

import json
from collections import defaultdict, deque
from dataclasses import dataclass
from math import fsum, isfinite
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
    for key in ("inputs", "outputs"):
        ports = model[key]
        if not isinstance(ports, list) or not ports or not all(isinstance(n, str) and n for n in ports):
            raise ValueError(f"'{key}' must be a nonempty list of net names")
        if len(set(ports)) != len(ports):
            raise ValueError(f"Duplicate primary {key}")
    inputs = set(model["inputs"])
    gates = model["instances"]
    if not isinstance(gates, list):
        raise ValueError("'instances' must be a list")
    driven = set(inputs)
    names = set()
    for gate in gates:
        if not isinstance(gate, dict) or not isinstance(gate.get("inputs"), dict):
            raise ValueError("Each instance needs an 'inputs' pin map")
        labels = [gate.get("name"), gate.get("cell"), gate.get("output"), *gate["inputs"].values()]
        if not all(isinstance(label, str) and label for label in labels):
            raise ValueError(f"Instance {gate.get('name')} needs a name, cell, output and named input nets")
        if gate["name"] in names:
            raise ValueError(f"Duplicate instance: {gate['name']}")
        names.add(gate["name"])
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


def _constraints(model: dict[str, Any]) -> list[dict[str, float]]:
    """Return checked arrival, slew, required-time and load maps for the ports."""
    if not isinstance(model["constraints"], dict):
        raise ValueError("'constraints' must be an object")
    result = []
    for key, ports, label in (
        ("input_arrival_ns", "inputs", "arrival"),
        ("input_slew_ns", "inputs", "slew"),
        ("output_required_ns", "outputs", "required time"),
        ("output_load_pf", "outputs", "load"),
    ):
        values = model["constraints"].get(key, {})
        if not isinstance(values, dict):
            raise ValueError(f"{key} must be an object")
        checked = {}
        for net in model[ports]:
            if net not in values and label != "load":
                raise ValueError(f"Missing {label} for {net}")
            value = values.get(net, 0)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
                raise ValueError(f"Expected a finite {label} for {net}")
            if label in ("slew", "load") and value < 0:
                raise ValueError(f"Negative {label} for {net}")
            checked[net] = float(value)
        result.append(checked)
    return result


def _net_report(states, loads, fanin, required) -> dict[str, Any]:
    """Propagate required times backward through every arc, not only the critical ones."""
    limits = {(net, edge): time for net, time in required.items() for edge in ("rise", "fall")}
    report = {}
    for net in reversed(states):  # states is in topological order
        report[net] = {}
        for edge, state in states[net].items():
            limit = limits.get((net, edge))
            report[net][edge] = {
                "arrival_ns": round(state.time, 9),
                "slew_ns": round(state.slew, 9),
                "load_pf": round(loads[edge][net], 9),
                "required_ns": None if limit is None else round(limit, 9),
                "slack_ns": None if limit is None else round(limit - state.time, 9),
            }
            if limit is not None:
                for source, delay in fanin[net, edge]:
                    limits[source] = min(limits.get(source, float("inf")), limit - delay)
    return report


def analyze(model: dict[str, Any], cells: dict[str, Cell], *, slew_mode: str = "latest") -> dict[str, Any]:
    """Analyze late rise/fall arrivals. All times in ns; loads in pF.

    ``slew_mode`` selects the slew passed on where several arcs meet: "latest"
    keeps the slew of the latest-arriving arc, "worst" keeps the largest slew
    of any arc, which is more pessimistic.
    """
    if slew_mode not in SLEW_MODES:
        raise ValueError(f"slew_mode must be one of {SLEW_MODES}")
    ordered = _validate_and_order(model, cells)
    input_arrivals, input_slews, required, external_loads = _constraints(model)
    loads = {edge: defaultdict(float, {k: float(v) for k, v in external_loads.items()})
             for edge in ("rise", "fall")}
    for gate in ordered:
        cell = cells[gate["cell"]]
        for pin_name, source_net in gate["inputs"].items():
            for edge in ("rise", "fall"):
                loads[edge][source_net] += cell.pins[pin_name].load(edge)

    fanin: dict[tuple[str, str], list[tuple[tuple[str, str], float]]] = defaultdict(list)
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
                    fanin[out, out_edge].append(((net, in_edge), delay))
                    options[out_edge].append(Arrival(
                        input_state.time + delay, slew,
                        (net, in_edge, gate["name"], arc.related_pin, delay),
                    ))
        states[out] = {edge: max(options[edge], key=lambda state: state.time) for edge in ("rise", "fall")}
        if slew_mode == "worst":
            for edge, state in states[out].items():
                state.slew = max(option.slew for option in options[edge])

    endpoints = []
    slacks = []
    for net in model["outputs"]:
        worst_edge = max(("rise", "fall"), key=lambda edge: states[net][edge].time)
        arrival = states[net][worst_edge]
        req = required[net]
        slacks.append(req - arrival.time)
        path = []
        current, edge = net, worst_edge
        while True:
            state = states[current][edge]
            pred = state.predecessor
            if pred is None:
                path.append({"net": current, "transition": edge, "arrival_ns": round(state.time, 9),
                             "source": "primary_input"})
                break
            src, src_edge, instance, pin, arc_delay = pred
            path.append({"net": current, "transition": edge, "arrival_ns": round(state.time, 9),
                         "cell_instance": instance, "related_pin": pin, "cell_delay_ns": round(arc_delay, 9)})
            current, edge = src, src_edge
        path.reverse()
        endpoints.append({
            "endpoint": net,
            "arrival_ns": round(arrival.time, 9),
            "rise_arrival_ns": round(states[net]["rise"].time, 9),
            "fall_arrival_ns": round(states[net]["fall"].time, 9),
            "required_ns": round(req, 9),
            "slack_ns": round(req - arrival.time, 9),
            "worst_transition": worst_edge,
            "critical_path": path,
        })
    endpoints.sort(key=lambda e: (e["slack_ns"], e["endpoint"]))
    return {
        "analysis": "combinational_max_delay",
        "units": {"time": "ns", "capacitance": "pF"},
        "slew_mode": slew_mode,
        "metrics": {
            "wns_ns": round(min(0.0, min(e["slack_ns"] for e in endpoints)), 9),
            "tns_ns": round(fsum(min(0.0, slack) for slack in slacks), 9),
            "violating_endpoints": sum(e["slack_ns"] < 0 for e in endpoints),
            "endpoints_analyzed": len(endpoints),
        },
        "endpoints": endpoints,
        "nets": _net_report(states, loads, fanin, required),
    }


def run(liberty_path: Path, netlist_path: Path, *, slew_mode: str = "latest") -> dict[str, Any]:
    model = json.loads(netlist_path.read_text(encoding="utf-8"))
    return analyze(model, parse_liberty(liberty_path.read_text(encoding="utf-8")), slew_mode=slew_mode)
