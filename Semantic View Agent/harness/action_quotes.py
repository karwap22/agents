"""Read SQL that an agent wrapped in single quotes, for BIRD-Interact's action parser.

The harness reads submit('... ''Low'' ...') as adjacent Python strings and drops the inner quotes, so the
SQL fails. run_bird_interact.sh copies this file into the checkout, and the patch calls it.
"""

import re


# Next to anything but a delimiter, '' can't be an empty string, so it is a doubled quote.
DOUBLED_QUOTE = re.compile(r"''[^\s(),;|:=<>]|[^\s(),;|:=<>]''")


def normalize_sql_argument(raw):
    """Return the argument in triple double quotes, with doubled quotes made single; others are unchanged."""
    if len(raw) < 2 or raw.startswith("'''") or not (raw.startswith("'") and raw.endswith("'")):
        return raw
    sql = raw[1:-1]
    if "''" not in sql or "\\'" in sql:
        return raw
    all_pairs = all(len(run) % 2 == 0 for run in re.findall("'+", sql))
    if all_pairs and DOUBLED_QUOTE.search(sql):
        sql = sql.replace("''", "'")
    return f'"""{sql}"""'
