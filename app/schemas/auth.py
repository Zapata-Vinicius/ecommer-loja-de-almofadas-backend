from datetime import datetime
import re
import uuid

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.models.user import UserRole


PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128


def _validate_strong_password(value: str) -> str:
    if len(value.strip()) < PASSWORD_MIN_LENGTH:
        raise ValueError(
            f"A senha deve ter pelo menos {PASSWORD_MIN_LENGTH} caracteres não-em-branco."
        )
    return value


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=255)
    email: EmailStr
    password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)
    cpf_cnpj: str = Field(min_length=11, max_length=18)
    phone: str = Field(min_length=8, max_length=32)

    @field_validator("password")
    @classmethod
    def validate_password_not_blank(cls, value: str) -> str:
        return _validate_strong_password(value)

    @field_validator("cpf_cnpj", mode="before")
    @classmethod
    def normalize_document(cls, value: object) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[0-9.\-/\s]+", value):
            raise ValueError("Informe um CPF ou CNPJ com números e pontuação válida.")
        digits = re.sub(r"[^0-9]", "", value)
        if len(digits) not in (11, 14):
            raise ValueError("O CPF deve ter 11 dígitos e o CNPJ, 14 dígitos.")
        return digits


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)
    new_password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)

    @field_validator("new_password")
    @classmethod
    def validate_new_password_not_blank(cls, value: str) -> str:
        return _validate_strong_password(value)


class ForgotPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr


class ForgotPasswordResponse(BaseModel):
    detail: str


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)

    @field_validator("new_password")
    @classmethod
    def validate_new_password_not_blank(cls, value: str) -> str:
        return _validate_strong_password(value)


class ResetPasswordResponse(BaseModel):
    reset: bool
    detail: str


class VerifyEmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=256)


class VerifyEmailResponse(BaseModel):
    verified: bool
    email_verified_at: datetime


class ResendVerificationResponse(BaseModel):
    sent: bool
    detail: str


class UserPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    email: EmailStr
    role: UserRole
    is_primary_admin: bool
    email_verified: bool
    email_verified_at: datetime | None = None
