"""Give the demo accounts the passwords from .env.demo instead of the ones in the seed scripts."""

import asyncio
import os

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.core.security import hash_password, verify_password
from app.models import auth, billing, complaint, customer, jobs, lead, system, visit  # noqa: F401
from app.models.user import User

ACCOUNTS = {
    "admin@fieldservice.com": "DEMO_ADMIN_PASSWORD",
    "supervisor@fieldservice.com": "DEMO_SUPERVISOR_PASSWORD",
    "exec@fieldservice.com": "DEMO_EXEC_PASSWORD",
    "exec2@fieldservice.com": "DEMO_EXEC2_PASSWORD",
}


async def main() -> None:
    async with AsyncSessionLocal() as session:
        for email, variable in ACCOUNTS.items():
            password = os.environ[variable]
            user = (await session.execute(select(User).where(User.email == email))).scalar_one()
            if not verify_password(password, user.password_hash):
                user.password_hash = hash_password(password)
        await session.commit()
    print(f"Passwords set for {len(ACCOUNTS)} demo accounts.")


if __name__ == "__main__":
    asyncio.run(main())
