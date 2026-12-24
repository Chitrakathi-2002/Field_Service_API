"""The colours of the PDF and Excel files, one set per theme version.

``APP_THEME`` picks the set when the server starts, the same flag as in the app. V1 is locked: a
changed colour belongs in a later version. For V3 add it here and to ``PALETTES``.
The app keeps its own colours: Field_Service_App/FOLDER_STRUCTURE.md, section 5.
"""

import logging
from dataclasses import dataclass, replace

from app.core.config import settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReportPalette:
    heading: str  # titles, the line below the letterhead, the table's top row
    heading_text: str  # text on that row
    muted: str  # small print
    line: str  # between rows
    band: str  # every second row
    total: str  # the row with the totals


V1 = ReportPalette(
    heading="#17324D",
    heading_text="#FFFFFF",
    muted="#5B6B7A",
    line="#D5DDE4",
    band="#F5F8FA",
    total="#EAF1F6",
)
# V1 plus the colours named here, for example: replace(V1, heading="#123456")
V2 = replace(V1)

PALETTES = {"v1": V1, "v2": V2}
STANDARD = "v1"


def palette_for(flag: str) -> ReportPalette:
    name = flag.strip().lower() or STANDARD
    if name not in PALETTES:
        logger.warning("APP_THEME %r is not a theme; using %s", flag, STANDARD)
        name = STANDARD
    return PALETTES[name]


PALETTE = palette_for(settings.app_theme)
