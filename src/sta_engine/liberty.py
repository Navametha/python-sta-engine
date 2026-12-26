"""Liberty NLDM reader for educational, combinational STA.

A small tokenizer and recursive parser turn the library into a group tree, and
``parse_liberty`` extracts the pins and timing arcs the engine needs. Values are
normalized to ns and pF using the units declared by the library.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field
from math import isfinite

TABLE_NAMES = ("cell_rise", "cell_fall", "rise_transition", "fall_transition")
SENSES = ("negative_unate", "positive_unate", "non_unate")
SLEW_AXES = ("input_net_transition", "input_transition_time")
LOAD_AXIS = "total_output_net_capacitance"


@dataclass(frozen=True)
class Table:
    """NLDM table indexed as ``values[slew][load]``."""

    slew_points: tuple[float, ...]
    load_points: tuple[float, ...]
    values: tuple[tuple[float, ...], ...]

    def lookup(self, slew: float, load: float) -> float:
        """Bilinear interpolation; clamp queries outside characterized bounds."""
        x0, x1, tx = _bracket(self.slew_points, slew)
        y0, y1, ty = _bracket(self.load_points, load)
        lower = self.values[x0][y0] * (1 - ty) + self.values[x0][y1] * ty
        upper = self.values[x1][y0] * (1 - ty) + self.values[x1][y1] * ty
        return lower * (1 - tx) + upper * tx


@dataclass(frozen=True)
class Arc:
    related_pin: str
    sense: str
    tables: dict[str, Table]


@dataclass(frozen=True)
class Pin:
    direction: str
    capacitance: float
    arcs: tuple[Arc, ...]
    rise_capacitance: float | None = None
    fall_capacitance: float | None = None

    def load(self, edge: str) -> float:
        """Capacitance seen by a driver's ``edge``, falling back to the average value."""
        value = self.rise_capacitance if edge == "rise" else self.fall_capacitance
        return self.capacitance if value is None else value


@dataclass(frozen=True)
class Cell:
    pins: dict[str, Pin]


@dataclass
class _Group:
    kind: str
    args: list[str]
    attributes: dict[str, str] = field(default_factory=dict)
    lists: dict[str, list[str]] = field(default_factory=dict)
    groups: list[_Group] = field(default_factory=list)

    def children(self, kind: str) -> list[_Group]:
        return [g for g in self.groups if g.kind == kind]


def _bracket(axis: tuple[float, ...], x: float) -> tuple[int, int, float]:
    """Return the two neighboring indices and the fraction between them."""
    if len(axis) == 1 or x <= axis[0]:
        return 0, 0, 0.0
    if x >= axis[-1]:
        return len(axis) - 1, len(axis) - 1, 0.0
    i = bisect_right(axis, x) - 1
    return i, i + 1, (x - axis[i]) / (axis[i + 1] - axis[i])


_TOKEN = re.compile(
    r'''(?P<skip>/\*.*?\*/|//[^\n]*|\\\r?\n|[ \t\r\f\v]+)'''
    r'''|(?P<string>"(?:[^"\\]|\\.)*")|(?P<mark>[{}():;,\n])'''
    r'''|(?P<word>(?:(?!/\*|//)[^\s{}():;,"\\])+)''', re.S)


def _tokenize(text: str) -> list[tuple[str, int]]:
    tokens = []
    position, line = 0, 1
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None:
            raise ValueError(f"Liberty line {line}: unexpected character {text[position]!r}")
        if match.lastgroup != "skip":
            tokens.append((match.group(), line))
        line += match.group().count("\n")
        position = match.end()
    return tokens


def _unquote(token: str) -> str:
    if token.startswith('"'):
        token = re.sub(r"\\\r?\n", " ", token[1:-1])
    return token.strip()


def _parse_tree(text: str) -> _Group:
    """Parse Liberty text into its top-level ``library`` group."""
    tokens = _tokenize(text)
    root = _Group("", [])
    stack = [root]
    i = 0

    def skip_newlines(k: int) -> int:
        while k < len(tokens) and tokens[k][0] == "\n":
            k += 1
        return k

    while i < len(tokens):
        token, line = tokens[i]
        if token in ("\n", ";"):
            i += 1
            continue
        if token == "}":
            if len(stack) == 1:
                raise ValueError(f"Liberty line {line}: unexpected '}}'")
            stack.pop()
            i += 1
            continue
        following = tokens[i + 1][0] if i + 1 < len(tokens) else ""
        if following == ":":
            i += 2
            value = []
            while i < len(tokens) and tokens[i][0] not in (";", "\n", "}"):
                value.append(_unquote(tokens[i][0]))
                i += 1
            stack[-1].attributes[token] = " ".join(value)
        elif following == "(":
            i += 2
            args = []
            while i < len(tokens) and tokens[i][0] != ")":
                if tokens[i][0] not in (",", "\n"):
                    args.append(_unquote(tokens[i][0]))
                i += 1
            if i == len(tokens):
                raise ValueError(f"Liberty line {line}: unclosed '(' after {token}")
            i += 1
            brace = skip_newlines(i)
            if brace < len(tokens) and tokens[brace][0] == "{":
                group = _Group(token, args)
                stack[-1].groups.append(group)
                stack.append(group)
                i = brace + 1
            else:
                stack[-1].lists[token] = args
        else:
            raise ValueError(f"Liberty line {line}: cannot parse {token!r}")
    if len(stack) != 1:
        raise ValueError(f"Unbalanced Liberty group: {stack[-1].kind} ({', '.join(stack[-1].args)})")
    libraries = root.children("library")
    if len(libraries) != 1:
        raise ValueError("Expected exactly one library group in Liberty file")
    return libraries[0]


def _unit_scales(library: _Group) -> tuple[float, float]:
    """Factors that convert library time and capacitance to ns and pF."""
    raw = library.attributes.get("time_unit", "1ns")
    match = re.fullmatch(r"([\d.]+)\s*(ns|ps|fs|us)", raw.lower())
    if not match:
        raise ValueError(f"Unsupported time_unit: {raw}")
    time = float(match.group(1)) * {"us": 1e3, "ns": 1.0, "ps": 1e-3, "fs": 1e-6}[match.group(2)]
    raw_cap = library.lists.get("capacitive_load_unit", ["1", "pf"])
    if len(raw_cap) != 2 or raw_cap[1].lower() not in ("pf", "ff"):
        raise ValueError(f"Unsupported capacitive_load_unit: {raw_cap}")
    return time, float(raw_cap[0]) * {"pf": 1.0, "ff": 1e-3}[raw_cap[1].lower()]


def _numbers(items: list[str]) -> tuple[float, ...]:
    values = tuple(float(v) for item in items for v in re.split(r"[,\s]+", item) if v)
    if not all(isfinite(v) for v in values):
        raise ValueError("Non-finite NLDM value")
    return values


def _table(group: _Group, templates: dict[str, _Group], time: float, cap: float) -> Table:
    template = templates.get(group.args[0]) if group.args else None
    variables: list[str] = []
    if template is not None:
        variables = [template.attributes[k] for k in ("variable_1", "variable_2") if k in template.attributes]
    axes = []
    for key in ("index_1", "index_2"):
        items = group.lists.get(key) or (template.lists.get(key) if template is not None else None)
        if items:
            axis = _numbers(items)
            if any(a >= b for a, b in zip(axis, axis[1:])):
                raise ValueError(f"NLDM {key} must be strictly increasing")
            axes.append(axis)
    if not variables:
        # No template: use the common convention index_1 = slew, index_2 = load.
        if len(axes) == 1:
            raise ValueError("1-D NLDM table needs a template that names its axis")
        variables = [SLEW_AXES[0], LOAD_AXIS][:len(axes)]
    if len(axes) != len(variables):
        raise ValueError(f"NLDM table {group.kind} has no indices for its axes")
    kinds = []
    for variable in variables:
        if variable not in (*SLEW_AXES, LOAD_AXIS):
            raise ValueError(f"Unsupported NLDM axis: {variable}")
        kinds.append("load" if variable == LOAD_AXIS else "slew")
    if len(set(kinds)) != len(kinds):
        raise ValueError("NLDM table uses the same axis twice")

    if "values" not in group.lists:
        raise ValueError("Missing NLDM values")
    flat = _numbers(group.lists["values"])
    by_kind = dict(zip(kinds, axes))
    slews, loads = by_kind.get("slew", (0.0,)), by_kind.get("load", (0.0,))
    if len(flat) != len(slews) * len(loads):
        raise ValueError("NLDM dimensions do not match indices")
    if kinds[:1] == ["load"]:
        rows = [flat[i::len(slews)] for i in range(len(slews))]
    else:
        rows = [flat[i:i + len(loads)] for i in range(0, len(flat), len(loads))]
    return Table(tuple(s * time for s in slews), tuple(c * cap for c in loads),
                 tuple(tuple(v * time for v in row) for row in rows))


def _arcs(cell: str, pin: _Group, templates: dict[str, _Group], time: float, cap: float) -> list[Arc]:
    arcs = []
    for timing in pin.children("timing"):
        if not timing.attributes.get("timing_type", "combinational").startswith("combinational"):
            continue  # Setup, hold, clock and tristate arcs are outside this engine.
        related = timing.attributes.get("related_pin", "").split()
        where = f"{cell}/{pin.args[0]} from {' '.join(related) or '?'}"
        sense = timing.attributes.get("timing_sense", "non_unate")
        if sense not in SENSES:
            raise ValueError(f"Unsupported timing_sense: {sense} ({where})")
        found = {name: timing.children(name) for name in TABLE_NAMES}
        # One-sided arcs are legal (clock gates, for example). They are kept as they
        # are, and the engine rejects them if the design uses such a cell.
        tables = {name: _table(groups[0], templates, time, cap) for name, groups in found.items() if groups}
        arcs.extend(Arc(name, sense, tables) for name in related)
    return arcs


def parse_liberty(text: str) -> dict[str, Cell]:
    """Return cells by name, with times in ns and capacitances in pF."""
    library = _parse_tree(text)
    time, cap = _unit_scales(library)
    templates = {g.args[0]: g for g in library.children("lu_table_template") if g.args}
    cells: dict[str, Cell] = {}
    for group in library.children("cell"):
        name = group.args[0]
        if name in cells:
            raise ValueError(f"Duplicate cell: {name}")
        pins = {}
        for pin in group.children("pin"):
            direction = pin.attributes.get("direction")
            if direction not in ("input", "output"):
                continue
            capacitance = float(pin.attributes.get("capacitance", "0")) * cap
            arcs = tuple(_arcs(name, pin, templates, time, cap)) if direction == "output" else ()
            by_edge = [float(pin.attributes[k]) * cap if k in pin.attributes else None
                       for k in ("rise_capacitance", "fall_capacitance")]
            if not all(isfinite(c) and c >= 0 for c in (capacitance, *by_edge) if c is not None):
                raise ValueError(f"Invalid capacitance on {name}/{' '.join(pin.args)}")
            for pin_name in pin.args:
                pins[pin_name] = Pin(direction, capacitance, arcs, *by_edge)
        if pins:
            cells[name] = Cell(pins)
    if not cells:
        raise ValueError("No supported cells found in Liberty")
    return cells
