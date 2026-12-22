from fastapi import APIRouter

from app.api.v1.endpoints import (
    auth,
    billing,
    complaints,
    customers,
    dashboard,
    health,
    leads,
    system,
    teams,
    users,
    visits,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(dashboard.router)
api_router.include_router(users.router)
api_router.include_router(teams.router)
api_router.include_router(customers.router)
api_router.include_router(visits.router)
api_router.include_router(leads.router)
api_router.include_router(billing.router)
api_router.include_router(complaints.router)
api_router.include_router(system.router)
