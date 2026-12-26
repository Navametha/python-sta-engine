"""Liberty reader tests: units, templates, axis order and malformed input."""
import json
import re
import unittest
from pathlib import Path

from sta_engine import analyze, parse_liberty

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
DEMO = (EXAMPLES / "demo.lib").read_text()
MODEL = json.loads((EXAMPLES / "demo_netlist.json").read_text())


def library(table: str, header: str = "", timing: str = "", kind: str = "t") -> str:
    tables = "".join(f"{name} ({kind}) {{ {table} }}\n"
                     for name in ("cell_rise", "cell_fall", "rise_transition", "fall_transition"))
    return f"""library (x) {{
      {header}
      cell (BUF) {{
        pin (A) {{ direction : input; capacitance : 2; }}
        pin (Y) {{ direction : output;
          timing () {{ related_pin : "A"; timing_sense : positive_unate; {timing} {tables} }} }}
      }}
    }}"""


def only_table(text: str):
    return parse_liberty(text)["BUF"].pins["Y"].arcs[0].tables["cell_rise"]


class TestUnits(unittest.TestCase):
    TABLE = 'index_1 ("10, 20"); index_2 ("1, 3"); values ("100, 200", "300, 400");'

    def test_ps_and_ff_are_normalized(self):
        text = library(self.TABLE, 'time_unit : "1ps"; capacitive_load_unit (1, ff);')
        table = only_table(text)
        self.assertAlmostEqual(table.slew_points[1], 0.020)
        self.assertAlmostEqual(table.load_points[1], 0.003)
        self.assertAlmostEqual(table.values[1][0], 0.300)
        self.assertAlmostEqual(parse_liberty(text)["BUF"].pins["A"].capacitance, 0.002)

    def test_unit_multiplier(self):
        self.assertAlmostEqual(only_table(library(self.TABLE, 'time_unit : "10ps";')).values[0][0], 1.0)

    def test_rise_and_fall_pin_capacitance(self):
        text = library(self.TABLE).replace("capacitance : 2;", "capacitance : 2; rise_capacitance : 3;")
        pin = parse_liberty(text)["BUF"].pins["A"]
        self.assertEqual((pin.load("rise"), pin.load("fall")), (3, 2))

    def test_unknown_units_rejected(self):
        with self.assertRaisesRegex(ValueError, "time_unit"):
            parse_liberty(library(self.TABLE, 'time_unit : "1 fortnight";'))
        with self.assertRaisesRegex(ValueError, "capacitive_load_unit"):
            parse_liberty(library(self.TABLE, "capacitive_load_unit (1, nf);"))


class TestTemplates(unittest.TestCase):
    def test_indices_from_template(self):
        header = """lu_table_template (t) { variable_1 : input_net_transition;
          variable_2 : total_output_net_capacitance; index_1 ("1, 2"); index_2 ("5, 6, 7"); }"""
        table = only_table(library('values ("1, 2, 3", "4, 5, 6");', header))
        self.assertEqual(table.slew_points, (1.0, 2.0))
        self.assertEqual(table.load_points, (5.0, 6.0, 7.0))
        self.assertEqual(table.values, ((1, 2, 3), (4, 5, 6)))

    def test_load_first_template_is_transposed(self):
        header = """lu_table_template (t) { variable_1 : total_output_net_capacitance;
          variable_2 : input_net_transition; }"""
        text = library('index_1 ("5, 6, 7"); index_2 ("1, 2"); values ("1, 4", "2, 5", "3, 6");', header)
        table = only_table(text)
        self.assertEqual(table.slew_points, (1.0, 2.0))
        self.assertEqual(table.load_points, (5.0, 6.0, 7.0))
        self.assertEqual(table.values, ((1, 2, 3), (4, 5, 6)))

    def test_one_dimensional_load_table(self):
        header = 'lu_table_template (t) { variable_1 : total_output_net_capacitance; index_1 ("1, 3"); }'
        self.assertAlmostEqual(only_table(library('values ("10, 20");', header)).lookup(99, 2), 15)

    def test_scalar_table(self):
        self.assertEqual(only_table(library('values ("0.5");', kind="scalar")).lookup(1, 1), 0.5)

    def test_wrong_dimensions_rejected(self):
        with self.assertRaisesRegex(ValueError, "dimensions"):
            parse_liberty(library('index_1 ("1, 2"); index_2 ("1, 2"); values ("1, 2, 3");'))


class TestGrammar(unittest.TestCase):
    TABLE = 'index_1 ("1, 2"); index_2 ("1, 2"); values ("1, 2", "3, 4");'

    def test_comments_and_braces_in_strings(self):
        header = '/* { */ comment : "a } brace // and slashes"; // trailing {'
        self.assertIn("BUF", parse_liberty(library(self.TABLE, header)))

    def test_unbalanced_group_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unbalanced"):
            parse_liberty(DEMO.rstrip().removesuffix("}"))

    def test_sequential_arcs_are_ignored(self):
        cell = parse_liberty(library(self.TABLE, timing="timing_type : rising_edge;"))["BUF"]
        self.assertEqual(cell.pins["Y"].arcs, ())


class TestIncompleteArcs(unittest.TestCase):
    def test_missing_table_is_an_error_when_the_cell_is_used(self):
        start = DEMO.index('related_pin : "B"')
        text = DEMO[:start] + DEMO[start:].replace("cell_fall", "ignored_table", 1)
        with self.assertRaisesRegex(ValueError, "missing cell_fall"):
            analyze(MODEL, parse_liberty(text))

    def test_missing_arc_is_an_error_when_the_cell_is_used(self):
        text = re.sub(r'related_pin : "B"', 'related_pin : "A"', DEMO)
        with self.assertRaisesRegex(ValueError, "No timing arc from NAND2_X1 pins B"):
            analyze(MODEL, parse_liberty(text))


if __name__ == "__main__":
    unittest.main()
