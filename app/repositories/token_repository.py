from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import PasswordResetToken, RefreshToken


class TokenRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ---- refresh tokens ----------------------------------------------------------------
    async def add_refresh_token(self, token: RefreshToken) -> None:
        self.session.add(token)
        await self.session.flush()

    async def get_refresh_token(self, jti: UUID) -> RefreshToken | None:
        res = await self.session.execute(
            select(RefreshToken).where(RefreshToken.id == jti).with_for_update()
        )
        return res.scalar_one_or_none()

    async def revoke_all_for_user(self, user_id: UUID) -> int:
        res = await self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
        )
        return int(res.rowcount or 0)

    # ---- password reset ----------------------------------------------------------------
    async def add_reset_token(self, token: PasswordResetToken) -> None:
        self.session.add(token)
        await self.session.flush()

    async def get_reset_token_by_hash(self, token_hash: str) -> PasswordResetToken | None:
        res = await self.session.execute(
            select(PasswordResetToken)
            .where(PasswordResetToken.token_hash == token_hash)
            .with_for_update()
        )
        return res.scalar_one_or_none()

    async def invalidate_open_reset_tokens(self, user_id: UUID) -> None:
        await self.session.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.user_id == user_id, PasswordResetToken.used_at.is_(None))
            .values(used_at=datetime.now(UTC))
        )
