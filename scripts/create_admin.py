"""Create the first administrator of a new environment. Everybody else is added in the app.

    docker exec -it field-service-api python -m scripts.create_admin

It asks for the name, e-mail, mobile number and password, with the same rules as the app, and
refuses when an administrator already exists. ``seed_dev.py`` is not for this: its passwords are
public, and it refuses production.
"""

import asyncio
import sys
from getpass import getpass

from pydantic import ValidationError
from sqlalchemy import select

import app.models  # noqa: F401  (registers every table)
from app.core.database import AsyncSessionLocal, engine
from app.core.security import hash_password
from app.models.user import User, UserRole
from app.schemas.user import AdminUserCreate


def ask() -> AdminUserCreate:
    # Without a terminal (the deployment rehearsal) the four answers come from standard input.
    secret = getpass if sys.stdin.isatty() else input
    return AdminUserCreate(
        name=input("Name: "),
        email=input("E-mail: "),
        mobile=input("Mobile (10 to 15 characters): "),
        password=secret("Password: "),
        role=UserRole.SALES_ADMINISTRATOR,
    )


async def create(new: AdminUserCreate) -> bool:
    try:
        async with AsyncSessionLocal() as session:
            admins = select(User.id).where(User.role == UserRole.SALES_ADMINISTRATOR).limit(1)
            if await session.scalar(admins) is not None:
                return False
            session.add(
                User(
                    name=new.name.strip(),
                    email=new.email.lower().strip(),
                    mobile=new.mobile.strip(),
                    password_hash=hash_password(new.password),
                    role=new.role,
                )
            )
            await session.commit()
            return True
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        answers = ask()
    except ValidationError as error:
        # Only the field and the rule: the message of pydantic itself would repeat the password.
        sys.exit("\n".join(f"{e['loc'][0]}: {e['msg']}" for e in error.errors()))
    if not asyncio.run(create(answers)):
        sys.exit("An administrator already exists. Add more people in the app.")
    print("The administrator was created. Sign in to the app now.")
