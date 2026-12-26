import re
import unittest

from knowledge_brief import knowledge_brief, select_entries


def entry(id, name, definition, description=""):
    return {"id": id, "knowledge": name, "description": description, "definition": definition}


ENTRIES = [
    entry(0, "Bean Freshness Score (BFS)", "BFS = 10 - Roast Age", "How fresh a bag of beans is."),
    entry(1, "Roast Age", "Days between the roast date and today."),
    entry(2, "Premium Bag", "A bag with BFS above 8.", "Bags sold at a higher price."),
    entry(3, "Milk Waste Rate", "Litres of milk thrown away divided by litres bought."),
    entry(5, "Loyal Customer", "A customer with 10 or more visits."),
]


def names(entries):
    return [item["knowledge"] for item in entries]


class SelectEntriesTests(unittest.TestCase):
    def test_shows_matches_first_and_leaves_the_rest_out(self):
        shown, rest = select_entries(["How much milk is waste?"], ENTRIES)

        self.assertEqual(names(shown), ["Milk Waste Rate"])
        self.assertEqual(len(rest), 4)

    def test_adds_definitions_that_a_match_depends_on(self):
        # Premium Bag uses the BFS acronym, and BFS uses Roast Age by name.
        shown, _ = select_entries(["List every premium item"], ENTRIES)

        self.assertEqual(names(shown), ["Premium Bag", "Bean Freshness Score (BFS)", "Roast Age"])

    def test_an_acronym_must_be_a_whole_word(self):
        entries = [entry(0, "Shelf Rule", "Uses BFSX only."), entry(1, "Bean Freshness Score (BFS)", "10 - age")]

        self.assertEqual(names(select_entries(["shelf"], entries)[0]), ["Shelf Rule"])

    def test_every_question_gets_its_own_matches(self):
        shown, _ = select_entries(["milk waste", "loyal customer"], ENTRIES, limit=1)

        self.assertEqual(names(shown), ["Milk Waste Rate", "Loyal Customer"])

    def test_limit_applies_to_matches_not_to_dependencies(self):
        shown, _ = select_entries(["premium bag"], ENTRIES, limit=1)

        self.assertEqual(len(shown), 3)


class KnowledgeBriefTests(unittest.TestCase):
    def test_gives_definitions_for_matches_and_only_names_for_the_rest(self):
        text = knowledge_brief(["milk waste"], ENTRIES)

        self.assertIn("Litres of milk thrown away", text)
        self.assertIn("Loyal Customer", text)
        self.assertNotIn("10 or more visits", text)

    def test_ids_never_reach_the_brief(self):
        # A gap in the benchmark's ids shows which definitions are hidden, so the agent must not see them.
        renumbered = [{**item, "id": 900 + 7 * index} for index, item in enumerate(ENTRIES)]
        text = knowledge_brief(["premium"], renumbered)

        self.assertEqual(text, knowledge_brief(["premium"], ENTRIES))
        self.assertFalse(re.search(r"\b9\d\d\b", text))

    def test_says_so_when_nothing_matches(self):
        text = knowledge_brief(["zebra"], ENTRIES)

        self.assertIn("No definition matches", text)
        self.assertIn("Milk Waste Rate", text)

    def test_offers_a_lookup_only_when_the_model_can_make_one(self):
        self.assertIn("Look one up", knowledge_brief(["milk waste"], ENTRIES))
        without = knowledge_brief(["milk waste"], ENTRIES, can_look_up=False)

        self.assertNotIn("Look one up", without)
        self.assertIn("Loyal Customer", without)


if __name__ == "__main__":
    unittest.main()
