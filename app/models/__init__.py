"""Import every model module so ``Base.metadata`` is always complete."""

from app.models import (  # noqa: F401
    auth,
    billing,
    complaint,
    customer,
    jobs,
    lead,
    notification,
    performance,
    settings,
    system,
    tracking,
    user,
    visit,
    work_report,
)
