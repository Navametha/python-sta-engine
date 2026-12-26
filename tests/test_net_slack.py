"""Net slack, input validation and report-file tests."""
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sta_engine import analyze, parse_liberty
from sta_engine.course_isc import analyze_course

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
LIB = (EXAMPLES / "demo.lib").read_text()
CELLS = parse_liberty(LIB)


def buffer(name, source, output):
    return {"cell": "BUF_X1", "name": name, "inputs": {"A": source}, "output": output}


class NetSlackTests(unittest.TestCase):
    def setUp(self):
        self.model = json.loads((EXAMPLES / "demo_netlist.json").read_text())

    def test_slack_is_constant_along_the_critical_path(self):
        result = analyze(self.model, CELLS)
        wns = result["metrics"]["wns_ns"]
        for net, edge in [("b", "fall"), ("n1", "rise"), ("n2", "fall"), ("y", "fall")]:
            self.assertAlmostEqual(result["nets"][net][edge]["slack_ns"], wns, places=8)

    def test_noncritical_fanin_has_slack(self):
        nets = analyze(self.model, CELLS)["nets"]
        self.assertGreater(nets["a"]["fall"]["slack_ns"], nets["b"]["fall"]["slack_ns"])

    def test_fanout_uses_the_tightest_branch(self):
        self.model["instances"] = [buffer("1", "a", "y"), buffer("2", "a", "z")]
        self.model["constraints"]["output_load_pf"] = {"y": 0.02, "z": 0.02}
        nets = analyze(self.model, CELLS)["nets"]
        for edge in ("rise", "fall"):
            self.assertEqual(nets["a"][edge]["slack_ns"], nets["z"][edge]["slack_ns"])

    def test_tied_pins_count_both_loads(self):
        self.model["instances"][3]["inputs"] = {"A": "n1", "B": "n1"}
        self.assertAlmostEqual(analyze(self.model, CELLS)["nets"]["n1"]["rise"]["load_pf"], 0.03)

    def test_net_without_an_endpoint_has_no_slack(self):
        self.model["instances"].append(buffer("U5", "a", "unused"))
        self.assertIsNone(analyze(self.model, CELLS)["nets"]["unused"]["rise"]["slack_ns"])

    def test_non_unate_arc_considers_both_edges(self):
        cells = parse_liberty(LIB.replace("positive_unate", "non_unate"))
        nets = analyze(self.model, cells)["nets"]
        table = cells["BUF_X1"].pins["Y"].arcs[0].tables["cell_rise"]
        expected = max(v["arrival_ns"] + table.lookup(v["slew_ns"], 0.04) for v in nets["n2"].values())
        self.assertAlmostEqual(nets["y"]["rise"]["arrival_ns"], expected, places=8)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.model = json.loads((EXAMPLES / "demo_netlist.json").read_text())

    def test_bad_ports_and_instances(self):
        first = self.model["instances"][0]
        for change in ({"outputs": []}, {"outputs": ["y", "y"]}, {"outputs": ["missing"]}, {"inputs": "abc"},
                       {"instances": {}}, {"instances": [first, dict(first, output="other")]},
                       {"instances": [{"inputs": {}}]}, {"constraints": []}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                analyze(dict(self.model, **change), CELLS)

    def test_bad_numbers(self):
        for value in (float("nan"), float("inf"), -1, True, "0.1", None):
            self.model["constraints"]["input_slew_ns"]["a"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                analyze(self.model, CELLS)

    def test_bad_liberty_numbers(self):
        for before, after in [("0.0360", "nan"), ("capacitance : 0.010", "capacitance : -0.010")]:
            with self.subTest(after=after), self.assertRaises(ValueError):
                parse_liberty(LIB.replace(before, after, 1))

    def test_bad_isc_gates(self):
        library = (EXAMPLES / "demo_simplified.lib").read_text()
        for netlist in ("INPUT(1)\nOUTPUT(2)\n2=DFF(1,1)", "INPUT(1)\nINPUT(2)\nOUTPUT(2)\n2=DFF(1)"):
            with self.subTest(netlist=netlist), self.assertRaises(ValueError):
                analyze_course(netlist, library)


class ReportFileTests(unittest.TestCase):
    def call(self, *args):
        command = [sys.executable, "-m", "sta_engine.cli", "--liberty", EXAMPLES / "demo.lib",
                   "--netlist", EXAMPLES / "demo_netlist.json", *args]
        return subprocess.run([str(c) for c in command], capture_output=True, text=True)

    def test_reports_are_written_before_a_failing_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "results"
            done = self.call("--out", out / "r.json", "--csv", out / "r.csv", "--report", out / "r.rpt",
                             "--fail-on-violation")
            self.assertEqual(done.returncode, 1)
            self.assertIn("U1/B -> n1", (out / "r.rpt").read_text())
            with (out / "r.csv").open() as handle:
                self.assertEqual([row["endpoint"] for row in csv.DictReader(handle)], ["y", "z"])

    def test_conflicting_paths_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            same = Path(tmp) / "same"
            done = self.call("--out", same, "--csv", same)
            self.assertEqual(done.returncode, 2)
            self.assertIn("conflicts", done.stderr)
            self.assertFalse(same.exists())


if __name__ == "__main__":
    unittest.main()
