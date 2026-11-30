"""Validated request bodies for employee credential creation."""

from datetime import date
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator, model_validator


class CredentialCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    credential_type: Literal["food_protection", "minor_work_permit"]
    valid_from: date
    valid_to: date | None = None
    document_reference: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None

    @field_validator("valid_from", "valid_to", mode="before")
    @classmethod
    def _calendar_date(cls, value):
        if value is None or type(value) is date:
            return value
        if not isinstance(value, str):
            raise ValueError("Use a calendar date in YYYY-MM-DD format.")
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError("Use a calendar date in YYYY-MM-DD format.")
        return day

    @field_validator("document_reference")
    @classmethod
    def _reference(cls, value: str | None) -> str | None:
        if value and "\x00" in value:
            raise ValueError("Document reference contains an invalid character.")
        return value or None

    @model_validator(mode="after")
    def _valid_period(self) -> Self:
        if self.valid_to is not None and self.valid_to <= self.valid_from:
            raise ValueError("Expiry date must be after the start date.")
        return self
