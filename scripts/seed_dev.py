"""Seed local development database with a Territory, Team, and 3 test role accounts."""

import asyncio

from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal, engine
from app.core.security import hash_password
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
from app.models.base import Base
from app.models.customer import Customer, CustomerSegment, Product, ProductCategory, RiskLevel
from app.models.user import Team, Territory, User, UserRole


async def seed() -> None:
    if settings.app_env == "production":
        raise SystemExit("Refusing to seed known test accounts into a production environment.")
    if settings.database_url.startswith("sqlite"):
        # Local SQLite has no migrations; create the schema directly.
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    # PostgreSQL: the schema comes from Alembic (`alembic upgrade head`), never create_all,
    # so the database never ends up with tables Alembic does not know about.

    async with AsyncSessionLocal() as session:
        existing = (
            await session.execute(select(User).where(User.email == "admin@fieldservice.com"))
        ).scalar_one_or_none()
        if existing is not None:
            print("Seed data already exists.")
            return

        territory = Territory(
            name="Pune Central",
            cluster="West Cluster",
            zone="Zone A",
            region="West (MH)",
        )
        session.add(territory)
        await session.flush()

        team = Team(name="Alpha Team", territory_id=territory.id, is_active=True)
        session.add(team)
        await session.flush()

        admin = User(
            name="Rohan Deshmukh (Admin)",
            email="admin@fieldservice.com",
            mobile="9000000001",
            password_hash=hash_password("Admin@123"),
            role=UserRole.SALES_ADMINISTRATOR,
            region="West (MH)",
            is_active=True,
        )
        supervisor = User(
            name="Priya Sharma (Supervisor)",
            email="supervisor@fieldservice.com",
            mobile="9000000002",
            password_hash=hash_password("Supervisor@123"),
            role=UserRole.SALES_SUPERVISOR,
            territory_id=territory.id,
            team_id=team.id,
            region="West (MH)",
            is_active=True,
        )
        executive = User(
            name="Amit Verma (Executive)",
            email="exec@fieldservice.com",
            mobile="9000000003",
            password_hash=hash_password("Exec@123"),
            role=UserRole.FIELD_SALES_EXECUTIVE,
            territory_id=territory.id,
            team_id=team.id,
            region="West (MH)",
            is_active=True,
        )
        session.add_all([admin, supervisor, executive])
        await session.flush()

        team.supervisor_id = supervisor.id
        session.add_all(
            [
                Product(
                    sku="POLY-001",
                    name="Polyester Thread Red 500m",
                    category=ProductCategory.POLYESTER,
                    unit="cone",
                    rate=120.00,
                ),
                Product(
                    sku="COTT-001",
                    name="Cotton Thread Natural 300m",
                    category=ProductCategory.COTTON,
                    unit="cone",
                    rate=150.00,
                ),
                Customer(
                    company_name="Apex Garments Pvt Ltd",
                    contact_person="Rajesh Kumar",
                    mobile="9822000011",
                    segment=CustomerSegment.GARMENT,
                    location="MIDC Industrial Area",
                    city="Pune",
                    territory_id=territory.id,
                    team_id=team.id,
                    assigned_user_id=executive.id,
                    risk_category=RiskLevel.LOW,
                    status="clear",
                ),
            ]
        )
        await session.commit()
        print("Seeded 3 test accounts, products, and sample customer successfully!")


if __name__ == "__main__":
    asyncio.run(seed())
