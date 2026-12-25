from fastapi import APIRouter

from app.api.v1.endpoints import (
    auth,
    billing,
    complaints,
    customers,
    dashboard,
    health,
    leads,
    notifications,
    performance,
    premium_crm,
    reports,
    system,
    teams,
    tracking,
    users,
    visits,
    work_reports,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(dashboard.router)
api_router.include_router(users.router)
api_router.include_router(teams.router)
# premium_crm declares /customers/duplicates and /customers/duplicate-groups, which must be
# matched before customers' /customers/{customer_id}.
api_router.include_router(premium_crm.router)
api_router.include_router(customers.router)
api_router.include_router(visits.router)
api_router.include_router(leads.router)
api_router.include_router(billing.router)
api_router.include_router(complaints.router)
api_router.include_router(tracking.router)
api_router.include_router(performance.router)
api_router.include_router(notifications.router)
api_router.include_router(reports.router)
api_router.include_router(work_reports.router)
api_router.include_router(system.router)
