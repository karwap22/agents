"""Pick the business definitions a question needs, with the definitions those depend on."""

import re

from field_search import keyword_ranking


MATCH_LIMIT = 10


def _mentions(text, entry):
    """Whether the text uses an entry's name, or the acronym its name gives in brackets."""
    name = re.sub(r"\s*\(.*?\)", "", entry["knowledge"]).strip().lower()
    acronyms = re.findall(r"\(([A-Za-z0-9_-]{2,})\)", entry["knowledge"])
    return name in text.lower() or any(re.search(rf"\b{re.escape(acronym)}\b", text) for acronym in acronyms)


def match_entries(questions, entries, limit=MATCH_LIMIT):
    """Return each question's best keyword matches, best first."""
    documents = [f"{entry['knowledge']} {entry['description']} {entry['definition']}" for entry in entries]
    matches = []
    for question in questions:
        matches += [index for index in keyword_ranking(question, documents)[:limit] if index not in matches]
    return [entries[index] for index in matches]


def select_entries(questions, entries, limit=MATCH_LIMIT):
    """Return (shown, rest): the best matches, then every definition they rely on."""
    shown = match_entries(questions, entries, limit)
    for entry in shown:  # grows while it runs, so dependencies of dependencies are followed too
        shown += [other for other in entries if other not in shown and _mentions(entry["definition"], other)]
    return shown, [entry for entry in entries if entry not in shown]


def knowledge_brief(questions, entries, can_look_up=True):
    """Describe the selected definitions and name the others. Entry ids are left out on purpose."""
    shown, rest = select_entries(questions, entries)
    lines = [f"Definitions that match the question, and those they rely on ({len(shown)} of {len(entries)}):"
             if shown else "No definition matches the question's words."]
    for entry in shown:
        lines.append(f"- {entry['knowledge']}: {entry['description']} Definition: {entry['definition']}")
    if rest:
        heading = "Other definitions, by name only" + (". Look one up if the question needs it:" if can_look_up else ":")
        lines += ["", heading, "; ".join(entry["knowledge"] for entry in rest)]
    return "\n".join(lines)
