"""Query parameter types shared by the list endpoints.

Each endpoint still states its own default (``page_size: PageSize = 50``), because the defaults
differ and clients rely on them.
"""

from datetime import date
from typing import Annotated

from fastapi import Query

PageNumber = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]
SearchText = Annotated[str | None, Query(max_length=100)]
FromDate = Annotated[date | None, Query(alias="from")]
ToDate = Annotated[date | None, Query(alias="to")]
