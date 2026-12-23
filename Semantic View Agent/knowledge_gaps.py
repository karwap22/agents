"""Find terms that a question depends on but no visible definition or column explains."""

import re

from knowledge_brief import match_entries


# Words that are written in capitals without being business terms.
ORDINARY_WORDS = set(
    "ABS ALL AM AND AVG BUT CASE COUNT ELSE END EXP FALSE ID IF IN IS JSON JSONB LN LOG LOG10 MAX MIN NOT NTILE NULL "
    "OR PERCENT PM SQL SQRT STDDEV SUM THEN TRUE USD UTC WHEN".split())


def _acronyms(text):
    return re.findall(r"\b[A-Z][A-Z0-9]{1,6}\b", text)


def undefined_terms(questions, entries, schema):
    """Return acronyms in the questions and their matching definitions that nothing visible defines."""
    explained = {word.upper() for word in re.findall(r"[A-Za-z0-9]+", schema)}
    for entry in entries:
        explained.update(word.upper() for word in re.findall(r"[A-Za-z0-9]+", entry["knowledge"]))
    texts = [*questions, *(entry["definition"] for entry in match_entries(questions, entries))]
    terms = [term for text in texts for term in _acronyms(text)]
    return [term for term in dict.fromkeys(terms) if term not in explained | ORDINARY_WORDS]


def gap_note(terms):
    """Tell the agent which terms are undefined and when to ask about them."""
    if not terms:
        return ""
    return (f"Terms used in the question or its definitions, but defined nowhere you can see: {', '.join(terms)}.\n"
            "If the answer depends on one of them, ask the user what it means, one term per question, before you "
            "submit. Don't guess its formula. Skip terms this question doesn't need.")
