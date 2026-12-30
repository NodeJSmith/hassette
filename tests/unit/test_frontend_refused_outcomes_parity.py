"""The web UI's copy of which call outcomes count as refused matches the server's."""

import re
from pathlib import Path

from hassette.core.database.telemetry.helpers import SQL_REFUSED_OUTCOMES

FRONTEND_RUN_DESCRIPTION = Path(__file__).parents[2] / "frontend" / "src" / "utils" / "run-description.ts"
REFUSED_SET_LITERAL = re.compile(r"const REFUSED_OUTCOMES\b[^=]*=\s*new Set\(\[(?P<items>[^\]]*)\]\)")
QUOTED = re.compile(r"[\"']([^\"']+)[\"']")


def test_frontend_refused_outcomes_match_server() -> None:
    match = REFUSED_SET_LITERAL.search(FRONTEND_RUN_DESCRIPTION.read_text())

    assert match, f"no REFUSED_OUTCOMES Set literal found in {FRONTEND_RUN_DESCRIPTION}"
    assert set(QUOTED.findall(match["items"])) == set(QUOTED.findall(SQL_REFUSED_OUTCOMES))
