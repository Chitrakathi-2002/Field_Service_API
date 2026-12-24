from typing import Annotated

from pydantic import AfterValidator, BaseModel, EmailStr, Field

from app.core.security import validate_password_strength
from app.schemas.user import UserSummary

StrongPassword = Annotated[
    str, Field(min_length=8, max_length=128), AfterValidator(validate_password_strength)
]


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=6, max_length=128)


class RefreshTokenRequest(BaseModel):
    refresh_token: str = Field(min_length=10)


class LogoutRequest(BaseModel):
    refresh_token: str = Field(min_length=10)
    all_devices: bool = False


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=6, max_length=128)
    new_password: StrongPassword


class RegisterRequest(BaseModel):
    """Public self-registration. Deliberately has no role/team fields: an administrator
    assigns those on approval."""

    name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    mobile: str = Field(min_length=10, max_length=15, pattern=r"^\+?[0-9]{10,14}$")
    password: StrongPassword


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    new_password: StrongPassword


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserSummary
