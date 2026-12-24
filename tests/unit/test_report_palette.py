import re
from dataclasses import asdict
from pathlib import Path

import pytest

from app.reports import palette
from app.reports.palette import PALETTES, STANDARD, V1, palette_for


def test_v1_is_locked() -> None:
    """V1 is released. Put a changed colour in a later version."""
    assert asdict(V1) == {
        "heading": "#17324D",
        "heading_text": "#FFFFFF",
        "muted": "#5B6B7A",
        "line": "#D5DDE4",
        "band": "#F5F8FA",
        "total": "#EAF1F6",
    }


@pytest.mark.parametrize(
    ("flag", "name"), [("v1", "v1"), (" V2 ", "v2"), ("", STANDARD), ("v99", STANDARD)]
)
def test_the_flag_picks_the_theme(flag: str, name: str) -> None:
    assert palette_for(flag) is PALETTES[name]


def test_colours_are_written_only_in_the_palette() -> None:
    folder = Path(palette.__file__).parent
    hits = [
        path.name
        for path in folder.glob("*.py")
        if path.name != "palette.py" and re.search(r"#[0-9A-Fa-f]{6}\b", path.read_text("utf-8"))
    ]
    assert hits == []
