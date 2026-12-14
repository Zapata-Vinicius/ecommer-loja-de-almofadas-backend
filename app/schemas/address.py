import re
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

ZIP_CODE_PATTERN = re.compile(r"^\d{5}-?\d{3}$")

BRAZILIAN_STATES: frozenset[str] = frozenset(
    {
        "AC",
        "AL",
        "AP",
        "AM",
        "BA",
        "CE",
        "DF",
        "ES",
        "GO",
        "MA",
        "MT",
        "MS",
        "MG",
        "PA",
        "PB",
        "PR",
        "PE",
        "PI",
        "RJ",
        "RN",
        "RS",
        "RO",
        "RR",
        "SC",
        "SP",
        "SE",
        "TO",
    }
)


class AddressCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    zip_code: str
    street: str = Field(min_length=1, max_length=255)
    number: str = Field(min_length=1, max_length=32)
    complement: str | None = Field(default=None, max_length=255)
    neighborhood: str = Field(min_length=1, max_length=120)
    city: str = Field(min_length=1, max_length=120)
    state: str
    is_default: bool = False

    @field_validator("zip_code")
    @classmethod
    def validate_and_normalize_zip_code(cls, value: str) -> str:
        if not ZIP_CODE_PATTERN.fullmatch(value):
            raise ValueError("zip_code must match 00000-000 or 00000000")
        return value.replace("-", "")

    @field_validator("complement")
    @classmethod
    def normalize_complement(cls, value: str | None) -> str | None:
        if value == "":
            return None
        return value

    @field_validator("state")
    @classmethod
    def validate_and_normalize_state(cls, value: str) -> str:
        normalized = value.upper()
        if normalized not in BRAZILIAN_STATES:
            raise ValueError("state must be a valid Brazilian UF (2 letters)")
        return normalized


class AddressResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    zip_code: str
    street: str
    number: str
    complement: str | None
    neighborhood: str
    city: str
    state: str
    is_default: bool
