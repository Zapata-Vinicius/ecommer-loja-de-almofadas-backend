import uuid

import re

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.models.user import UserRole


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=255)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    cpf_cnpj: str = Field(min_length=11, max_length=18)
    phone: str = Field(min_length=8, max_length=32)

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
    password: str = Field(min_length=1, max_length=128)


class UserPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    email: EmailStr
    role: UserRole
