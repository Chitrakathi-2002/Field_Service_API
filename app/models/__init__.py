"""Import every model module so ``Base.metadata`` is always complete."""

from app.models import (  # noqa: F401
    auth,
    billing,
    complaint,
    customer,
    jobs,
    lead,
    system,
    user,
    visit,
)
