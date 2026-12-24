from uuid import UUID

from sqlalchemy import select, update

from app.core.clock import utcnow
from app.models.auth import PasswordResetToken, RefreshToken
from app.repositories.base import BaseRepository


class TokenRepository(BaseRepository):
    # ---- refresh tokens ----------------------------------------------------------------
    async def add_refresh_token(self, token: RefreshToken) -> None:
        await self._add(token)

    async def get_refresh_token(self, jti: UUID) -> RefreshToken | None:
        return await self._one(select(RefreshToken).where(RefreshToken.id == jti).with_for_update())

    async def revoke_all_for_user(self, user_id: UUID) -> int:
        res = await self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        )
        return int(res.rowcount or 0)

    # ---- password reset ----------------------------------------------------------------
    async def add_reset_token(self, token: PasswordResetToken) -> None:
        await self._add(token)

    async def get_reset_token_by_hash(self, token_hash: str) -> PasswordResetToken | None:
        return await self._one(
            select(PasswordResetToken)
            .where(PasswordResetToken.token_hash == token_hash)
            .with_for_update()
        )

    async def invalidate_open_reset_tokens(self, user_id: UUID) -> None:
        await self.session.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.user_id == user_id, PasswordResetToken.used_at.is_(None))
            .values(used_at=utcnow())
        )
