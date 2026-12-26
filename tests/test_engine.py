"""Engine behavior beyond the original tests: hand-checked values, scale, errors, CLI."""
import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sta_engine import analyze, cli, course_cli, format_report, parse_liberty, run

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class TestResults(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cells = parse_liberty((EXAMPLES / "demo.lib").read_text())
        cls.model = json.loads((EXAMPLES / "demo_netlist.json").read_text())

    def test_hand_calculated_single_gate_delay(self):
        # U4 (NAND2, output z) falling: slew 0.05 ns, load 0.02 pF.
        # Slew fraction (0.05-0.02)/0.08 = 0.375, load fraction (0.02-0.01)/0.09 = 1/9.
        low = 0.0400 + (0.0650 - 0.0400) / 9
        high = 0.0580 + (0.0900 - 0.0580) / 9
        expected = 0.020 + low + 0.375 * (high - low)
        z = next(e for e in analyze(self.model, self.cells)["endpoints"] if e["endpoint"] == "z")
        self.assertAlmostEqual(z["fall_arrival_ns"], expected, places=6)

    def test_committed_example_is_current(self):
        committed = json.loads((EXAMPLES / "demo_results.json").read_text())
        self.assertEqual(run(EXAMPLES / "demo.lib", EXAMPLES / "demo_netlist.json"), committed)

    def test_worst_slew_never_reduces_arrival(self):
        model = copy.deepcopy(self.model)
        # Input a arrives early but with a very slow edge, so the two modes differ.
        model["constraints"]["input_arrival_ns"]["a"] = -0.05
        model["constraints"]["input_slew_ns"]["a"] = 0.1
        latest = {e["endpoint"]: e["arrival_ns"] for e in analyze(model, self.cells)["endpoints"]}
        worst = {e["endpoint"]: e["arrival_ns"]
                 for e in analyze(model, self.cells, slew_mode="worst")["endpoints"]}
        self.assertGreater(worst["y"], latest["y"])
        self.assertTrue(all(worst[k] >= latest[k] for k in latest))

    def test_deep_reversed_chain(self):
        n = 20000
        model = {
            "inputs": ["n0"], "outputs": [f"n{n}"],
            "instances": [{"name": f"U{i}", "cell": "INV_X1", "inputs": {"A": f"n{i - 1}"}, "output": f"n{i}"}
                          for i in range(n, 0, -1)],
            "constraints": {"input_arrival_ns": {"n0": 0}, "input_slew_ns": {"n0": 0.04},
                            "output_required_ns": {f"n{n}": 1}},
        }
        path = analyze(model, self.cells)["endpoints"][0]["critical_path"]
        self.assertEqual(len(path), n + 1)

    def test_report_shows_path_and_slack(self):
        report = format_report(analyze(self.model, self.cells))
        self.assertIn("U3/A -> y", report)
        self.assertIn("slack (VIOLATED)", report)


class TestInputErrors(unittest.TestCase):
    def check(self, message, edit):
        model = json.loads((EXAMPLES / "demo_netlist.json").read_text())
        edit(model)
        with self.assertRaisesRegex(ValueError, message):
            analyze(model, parse_liberty((EXAMPLES / "demo.lib").read_text()))

    def test_clear_messages(self):
        self.check("Unknown cell NOPE", lambda m: m["instances"][0].update(cell="NOPE"))
        self.check("Undriven input nets for U2: ghost", lambda m: m["instances"][1]["inputs"].update(A="ghost"))
        self.check("arrival or slew for input: a", lambda m: m["constraints"]["input_slew_ns"].pop("a"))
        self.check("no outputs", lambda m: m.update(outputs=[]))
        self.check("missing 'constraints'", lambda m: m.pop("constraints"))


class TestCommandLine(unittest.TestCase):
    def call(self, main, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.argv", ["prog", *map(str, args)]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                main()
                code = 0
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def test_json_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _ = self.call(cli.main, "--liberty", EXAMPLES / "demo.lib", "--netlist",
                                     EXAMPLES / "demo_netlist.json", "--out", Path(tmp) / "r.json",
                                     "--report", Path(tmp) / "r.rpt")
            self.assertEqual(code, 0)
            self.assertIn("WNS=-0.017 ns", out)
            self.assertIn("Endpoint: y", (Path(tmp) / "r.rpt").read_text())

    def test_bundled_c17_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _ = self.call(course_cli.main, "--liberty", EXAMPLES / "demo_simplified.lib",
                                     "--isc", EXAMPLES / "c17.isc", "--out", Path(tmp) / "c17.json")
        self.assertEqual(code, 0)
        self.assertIn("Gates=6 DFFs=0 endpoints=2", out)

    def test_missing_file_gives_a_message_not_a_traceback(self):
        code, _, err = self.call(cli.main, "--liberty", "missing.lib", "--netlist", "missing.json")
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("error:"))


if __name__ == "__main__":
    unittest.main()
