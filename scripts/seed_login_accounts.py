"""Create or reset the three documented Phase 01 Field Service API login accounts."""

import asyncio

from sqlalchemy import select

from app.core.bootstrap import ensure_permanent_admin  # noqa: F401
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.user import AccountStatus, RoleName, User
from app.repositories.user_repository import UserRepository

ACCOUNTS = (
    (
        "Sales Administrator",
        "Admin@gmail.com",
        "Admin@0987",
        "9000000001",
        RoleName.SALES_ADMINISTRATOR,
    ),
    (
        "Sales Supervisor",
        "supervisor@fieldservice.com",
        "Supervisor@123",
        "9000000002",
        RoleName.SALES_SUPERVISOR,
    ),
    (
        "Field Sales Executive",
        "exec@fieldservice.com",
        "Exec@123",
        "9000000003",
        RoleName.FIELD_SALES_EXECUTIVE,
    ),
)


async def seed_login_accounts() -> None:
    async with AsyncSessionLocal() as session:
        repo = UserRepository(session)
        roles = await repo.ensure_default_roles()

        for full_name, email, password, mobile_number, role_name in ACCOUNTS:
            normalized_email = email.lower()
            user = await session.scalar(select(User).where(User.email == normalized_email))
            password_hash = hash_password(password)
            role_obj = roles[role_name]

            if user is None:
                user = User(
                    full_name=full_name,
                    email=normalized_email,
                    mobile_number=mobile_number,
                    password_hash=password_hash,
                    role_id=role_obj.id,
                    account_status=AccountStatus.ACTIVE.value,
                )
                session.add(user)
            else:
                user.full_name = full_name
                user.mobile_number = mobile_number
                user.password_hash = password_hash
                user.role_id = role_obj.id
                user.account_status = AccountStatus.ACTIVE.value

        await session.commit()

    print("Seeded or reset all 3 Phase 01 login accounts successfully.")


if __name__ == "__main__":
    asyncio.run(seed_login_accounts())
