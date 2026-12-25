import unittest

from knowledge_gaps import gap_note, undefined_terms


def entry(name, definition):
    return {"knowledge": name, "description": "", "definition": definition}


ENTRIES = [
    entry("Bean Freshness Score (BFS)", "BFS = 10 - RAI, never below MIN(age, 0)"),
    entry("Milk Rule", "Milk is wasted when MTT exceeds 2 days."),
    entry("ROI Target", "At least 5 percent."),
]
SCHEMA = "CREATE TABLE milk (open_ph real, SKU text)"


class UndefinedTermsTests(unittest.TestCase):
    def test_finds_an_acronym_that_a_matching_definition_uses_but_nothing_defines(self):
        self.assertEqual(undefined_terms(["Which beans have good freshness?"], ENTRIES, SCHEMA), ["RAI"])

    def test_finds_an_undefined_acronym_in_the_question(self):
        self.assertEqual(undefined_terms(["Rank shops by QZX"], ENTRIES, SCHEMA), ["QZX"])

    def test_ignores_terms_from_definitions_that_do_not_match(self):
        self.assertNotIn("MTT", undefined_terms(["bean freshness"], ENTRIES, SCHEMA))

    def test_ignores_terms_that_a_name_or_the_schema_explains(self):
        self.assertEqual(undefined_terms(["Show BFS, ROI, SKU and PH"], ENTRIES[2:] + ENTRIES[:1], SCHEMA), ["RAI"])

    def test_ignores_sql_words(self):
        self.assertEqual(undefined_terms(["COUNT rows AND AVG values"], [], SCHEMA), [])


class GapNoteTests(unittest.TestCase):
    def test_names_the_terms_and_says_when_to_ask(self):
        note = gap_note(["RAI", "MTT"])

        self.assertIn("RAI, MTT", note)
        self.assertIn("ask", note)

    def test_is_empty_without_gaps(self):
        self.assertEqual(gap_note([]), "")


if __name__ == "__main__":
    unittest.main()
