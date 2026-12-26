# Python Static Timing Analyzer

[![Python tests](https://github.com/Navametha/python-sta-engine/actions/workflows/tests.yml/badge.svg)](https://github.com/Navametha/python-sta-engine/actions/workflows/tests.yml)

**An independent, educational static timing analysis (STA) engine for combinational logic, using Liberty NLDM tables.** Pure Python, no runtime dependencies.

It reads a Liberty library and a gate-level netlist, propagates late rise/fall arrival times and slews, and reports endpoint slack, WNS/TNS and critical paths. It is **not a replacement for PrimeTime, OpenSTA, or other signoff STA tools**.

There are two flows:

| Command | Netlist | Library | Model |
|---|---|---|---|
| `python-sta` | JSON | Liberty `.lib` | Separate rise/fall arrivals, per-pin timing arcs and unateness |
| `python-sta-isc` | ISCAS `.isc` | Simplified cell-level NLDM | One delay per gate, slack at every gate, DFFs split into endpoints |

## Quick start

Requires Python 3.10 or newer. On Windows, activate the environment with `.venv\Scripts\Activate.ps1`.

```bash
git clone https://github.com/Navametha/python-sta-engine.git
cd python-sta-engine
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .

python-sta --liberty examples/demo.lib --netlist examples/demo_netlist.json \
  --out results/demo.json --csv results/demo.csv --report results/demo.rpt
```

```text
Endpoint       Arrival(ns) Required(ns) Slack(ns)  Edge
y                   0.127        0.110    -0.017  fall
z                   0.070        0.060    -0.010  fall
WNS=-0.017 ns  TNS=-0.027 ns  Violations=2
```

### Read a violation

The example gives both outputs budgets they cannot meet. This is the worst path in [`examples/demo.rpt`](examples/demo.rpt):

```text
Startpoint: b
Endpoint: y
Path Type: max

  Point                             Load      Slew      Incr      Path
  ----------------------------------------------------------------------
  b (input arrival)               0.0200    0.0500    0.0200    0.0200 f
  U1/B -> n1                      0.0100    0.0367    0.0428    0.0628 r
  U2/A -> n2                      0.0100    0.0248    0.0328    0.0955 f
  U3/A -> y                       0.0400    0.0235    0.0315    0.1271 f

  data required time                                            0.1100
  data arrival time                                             0.1271
  slack (VIOLATED)                                             -0.0171
```

Input b falls at 20 ps. The NAND drives n1 high 42.75 ps later, the inverter drives n2 low after another 32.77 ps, and the buffer adds 31.55 ps. The result reaches y 17.06 ps late.

To see it pass, copy the netlist and set `output_required_ns` to `{"y": 0.14, "z": 0.08}`. The arrival times do not change, because only the constraints did.

### Outputs

- **JSON** has the summary metrics, every endpoint's path, and arrival, slew, load, required time and slack for both edges of every net. A null slack means the net reaches no constrained output.
- **CSV** has one row per endpoint. The **text report** shows each endpoint's worst path.
- **Exit status** is 0 when the analysis completes and 2 for invalid input. With `--fail-on-violation`, `python-sta` returns 1 if any endpoint has negative slack, after writing its reports.

The ISCAS flow, on the bundled c17 netlist:

```bash
python-sta-isc --liberty examples/demo_simplified.lib --isc examples/c17.isc --out results/c17.json
```

The bundled libraries, the JSON netlist and its constraints are **synthetic**. c17 is the public ISCAS-85 circuit.

## How it works

```mermaid
flowchart LR
  L[Liberty NLDM] --> P[Liberty reader<br/>units to ns and pF]
  N[Netlist and constraints] --> V[Connectivity checks<br/>topological order]
  P --> A[Arrival and slew<br/>propagation]
  V --> A
  A --> B[Backward required<br/>times]
  B --> S[Net and endpoint slack<br/>WNS, TNS]
  A --> C[Critical-path<br/>traceback]
  S --> R[JSON and text reports]
  C --> R
```

For a timing arc with input transition `s` and output capacitance `C`:

```text
arc_delay = interpolate_2d(cell_rise or cell_fall, s, C)
arrival(output, edge) = max(arrival(input, possible_input_edge) + arc_delay)
slack(output) = required(output) - max(arrival_rise, arrival_fall)
WNS = min(0, minimum endpoint slack)
TNS = sum(min(0, slack) across endpoints)
```

- **Required times** are propagated backward through every arc, so each net gets a slack, not only the endpoints. WNS and TNS count endpoints only, once each at their worst edge.
- **Load** is the sum of fanout input-pin capacitances plus any external output load. Separate rise and fall pin capacitances are used when the library has them.
- **Interpolation** is bilinear. Outside the table, values are **clamped**, not extrapolated.
- **Slew where arcs merge** is set by `--slew-mode`. `latest` (default) keeps the slew of the latest-arriving arc, which can miss a later path caused by a slower but earlier input. `worst` keeps the largest slew of any arc, which is more pessimistic and is the policy OpenSTA uses.

### Liberty support

- `time_unit` and `capacitive_load_unit` are read and converted to ns and pF.
- Table indices can be in the table or in its `lu_table_template`, with slew or load as the first axis. One-dimensional and scalar tables also work.
- Setup, hold, clock and tristate arcs are ignored.
- A cell the design uses must have a complete timing arc from every input pin. Otherwise the run stops with an error, because skipping an arc would make the slack look better than it is.

## Netlist format

`examples/demo_netlist.json` lists the primary `inputs`, the `instances` in any order, the `outputs` and the `constraints`:

```json
{"name":"U1","cell":"NAND2_X1","inputs":{"A":"a","B":"b"},"output":"n1"}
```

| Constraint | Meaning |
|---|---|
| `input_arrival_ns` | Arrival time of each primary input, in nanoseconds |
| `input_slew_ns` | Transition time of each primary input, in nanoseconds |
| `output_required_ns` | Latest allowed arrival at each output, in nanoseconds |
| `output_load_pf` | External load on an output, in picofarads (optional) |

## ISCAS flow

This flow follows a simplified course timing model:

- Primary inputs arrive at 0 ps with a 2 ps slew. There is no wire capacitance.
- Each gate's input capacitance loads the net that drives it. Each endpoint also drives four inverter input capacitances.
- Library tables use ns for time and fF for capacitance.
- Gates with more than two inputs have their delay and slew scaled by `n/2`.
- A forward pass finds arrivals and slews. A backward pass finds the required time and slack at every gate.
- Each DFF is split into a pseudo primary input (Q) and a pseudo primary output (D). Clock, setup and hold are **not** timed.

By default the required time is **1.1x the worst circuit delay**, so slack is never negative and WNS and TNS are zero. That is *not* evidence of timing closure. Use `--required-ps` for a fixed budget:

```bash
python-sta-isc --isc examples/c17.isc --liberty examples/demo_simplified.lib \
  --required-ps 35 --out results/c17.json --csv results/c17.csv --report results/c17.rpt
```

### Benchmark results

Run with a simplified 45 nm course library and the course's ISCAS/ITC netlists, which are **not** included here. These are outputs of this engine, **not independently verified golden values or signoff results**.

| Benchmark | Combinational gates | Split DFFs | Endpoints | Circuit delay |
|---|---:|---:|---:|---:|
| c17 | 6 | 0 | 2 | 62.501 ps |
| c1908 | 880 | 0 | 25 | 1,012.285 ps |
| c7552 | 3,512 | 0 | 108 | 868.304 ps |
| b15_1 | 12,543 | 449 | 519 | 1,749.591 ps |
| b19_1 | 212,728 | 6,642 | 6,669 | 3,625.913 ps |

The b19_1 netlist declares one output more than once; repeated declarations count as one endpoint. These figures predate version 0.2.0. Details are in `examples/course_validation_summary.json`.

## Verification

### Cross-check against OpenSTA

`tools/compare_opensta.py` builds random netlists and compares every endpoint's rise and fall arrival with [OpenSTA](https://github.com/parallaxsw/OpenSTA). Both tools read the same Liberty file, with no wire parasitics and `--slew-mode worst`. Results for 10 netlists of 300 gates per library, against OpenSTA 3.2.0:

| Library | Cell types | Arrivals compared | Latest arrival | Largest difference |
|---|---:|---:|---:|---:|
| SkyWater sky130 HD (tt) | 8 | 380 | 8.661 ns | 0.001 ps |
| Nangate45 (typ) | 5 | 464 | 1.595 ns | 0.001 ps |
| Bundled `demo.lib` | 3 | 1,292 | 0.835 ns | 8.416 ps |

0.001 ps is the resolution of the OpenSTA report. The `demo.lib` difference comes from table bounds: its 2x2 tables are often exceeded, where this engine clamps and OpenSTA extrapolates. This check covers combinational max delay in the `python-sta` flow only, not the ISCAS flow.

```bash
python tools/compare_opensta.py --sta /path/to/sta --liberty examples/demo.lib --trials 10
```

### Tests

```bash
python -m pip install -e ".[dev]"
python -m pytest
ruff check .
```

The tests cover a hand-calculated gate delay, Liberty units and templates, net slack and path traceback, DFF splitting, malformed input and both commands. CI runs them on Python 3.10, 3.12 and 3.13.

## Limitations

This is a bounded **combinational max-delay** analysis. It does not model clocks, setup/hold checks, interconnect parasitics, multi-output gates, logic sensitization, conditional (`when`) arcs by state, SDC or MCMM.

Possible next steps: a structural Verilog reader, an SDC subset, sequential cells with setup/hold checks, and RC wire delay.

## Repository layout

```text
src/sta_engine/liberty.py      Liberty reader and NLDM interpolation
src/sta_engine/engine.py       JSON netlist timing engine
src/sta_engine/reports.py      JSON, CSV and text reports
src/sta_engine/course_isc.py   ISCAS flow
src/sta_engine/cli.py          python-sta command
src/sta_engine/course_cli.py   python-sta-isc command
tools/compare_opensta.py       Cross-check against OpenSTA
examples/                      Runnable inputs and committed results
tests/                         Test suite
```
