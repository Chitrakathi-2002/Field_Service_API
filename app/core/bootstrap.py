from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.user import AccountStatus, RoleName, User
from app.repositories.user_repository import UserRepository


async def ensure_permanent_admin(session: AsyncSession) -> None:
    """Ensure the permanent Sales Administrator account exists and is active."""
    repo = UserRepository(session)
    roles = await repo.ensure_default_roles()
    admin_role = roles[RoleName.SALES_ADMINISTRATOR]

    admin_email = "admin@gmail.com"
    admin_user = await session.scalar(select(User).where(User.email == admin_email))
    if admin_user is None:
        admin_user = User(
            full_name="Sales Administrator",
            email=admin_email,
            mobile_number="9000000001",
            password_hash=hash_password("Admin@0987"),
            role_id=admin_role.id,
            account_status=AccountStatus.ACTIVE.value,
        )
        session.add(admin_user)
    else:
        admin_user.role_id = admin_role.id
        admin_user.account_status = AccountStatus.ACTIVE.value
        admin_user.password_hash = hash_password("Admin@0987")
    await session.commit()
