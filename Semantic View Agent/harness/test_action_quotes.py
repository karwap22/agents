import ast
import importlib
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from harness.action_quotes import normalize_sql_argument


AGENT_DIR = Path(__file__).resolve().parents[2] / "evaluation-data/BIRD-Interact/bird_interact_agent"
HANDLER = AGENT_DIR / "batch_run_bird_interact/action_handler.py"


class NormalizeSqlArgumentTests(unittest.TestCase):
    def sql(self, raw):
        """Read a normalized argument the way the harness does."""
        return ast.literal_eval(normalize_sql_argument(raw))

    def test_doubled_quotes_become_single_quotes(self):
        self.assertEqual(self.sql("'SELECT 1 FROM t WHERE a = ''Low'''"), "SELECT 1 FROM t WHERE a = 'Low'")

    def test_doubled_quotes_across_lines(self):
        self.assertEqual(self.sql("'SELECT a\nFROM t\nWHERE a LIKE ''%x%'' '"), "SELECT a\nFROM t\nWHERE a LIKE '%x%' ")

    def test_doubled_empty_string_and_escaped_apostrophe(self):
        self.assertEqual(self.sql("'SELECT COALESCE(a, ''''), ''It''''s'' '"), "SELECT COALESCE(a, ''), 'It''s' ")

    def test_a_doubled_empty_string_alone(self):
        self.assertEqual(self.sql("'SELECT COALESCE(a, '''') FROM t'"), "SELECT COALESCE(a, '') FROM t")

    def test_empty_strings_alone_are_kept(self):
        self.assertEqual(self.sql("'SELECT COALESCE(a, '') FROM t'"), "SELECT COALESCE(a, '') FROM t")

    def test_plain_quotes_are_kept_beside_an_empty_string(self):
        self.assertEqual(self.sql("'SELECT COALESCE(a, '') FROM t WHERE b = 'Low' '"),
                         "SELECT COALESCE(a, '') FROM t WHERE b = 'Low' ")

    def test_other_arguments_are_unchanged(self):
        for raw in ('"SELECT \'Low\', \'\'"', '"""SELECT \'\'Low\'\' """', "'''SELECT ''Low'' '''",
                    "'SELECT 1'", "'SELECT 'Low' '", "'SELECT \\'Low\\', \\'\\''", "SELECT ''", "'", ""):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_sql_argument(raw), raw)


@unittest.skipUnless(HANDLER.exists() and "normalize_sql_argument" in HANDLER.read_text(),
                     "needs the BIRD-Interact checkout with the patch applied")
class PatchedHarnessTests(unittest.TestCase):
    def parse(self, action, prefix):
        # The database modules need the evaluation image; parsing doesn't use them.
        stubs = {name: MagicMock() for name in (
            "psycopg2", "src.envs.bird_interact_env.test_case_utils.db_utils",
            "src.envs.bird_interact_env.test_case_utils.test_utils")}
        with patch.dict(sys.modules, stubs), patch.object(sys, "path", [str(AGENT_DIR), *sys.path]):
            module = importlib.import_module("batch_run_bird_interact.action_handler")
            return module.parse_action_arg(action, prefix)

    def test_execute_and_submit_read_doubled_quotes(self):
        for prefix in ("execute", "submit"):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.parse(f"{prefix}('SELECT ''Low''')", prefix), "SELECT 'Low'")

    def test_questions_are_not_touched(self):
        self.assertEqual(self.parse("ask('Is it \"Low\"?')", "ask"), 'Is it "Low"?')
        self.assertEqual(self.parse("ask('a ''b'' c')", "ask"), "a b c")


if __name__ == "__main__":
    unittest.main()
