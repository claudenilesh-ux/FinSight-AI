# The rules for a figure entered by hand, and its shape as we send it back (spec 17).

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from validations.memos import StorableText


LEAST_REASON_CHARACTERS = 3


class CorrectionIn(BaseModel):
    """What the analyst enters. Which figure it is stands in the address."""

    # Unknown fields are refused, and spaces around the reason are removed.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # Zero is allowed: "no maintenance spending this year" is a real answer.
    # Whether it may be below zero depends on the figure (routes/corrections.py).
    amount: Decimal = Field(max_digits=18, decimal_places=2)
    currency: Literal["AED", "USD"]
    # The day of a balance sheet figure, or the last day of the full year.
    period_end: date = Field(ge=date(2000, 1, 1), le=date(2099, 12, 31))
    reason: StorableText = Field(min_length=LEAST_REASON_CHARACTERS, max_length=500)

    # Pydantic would also turn a number of seconds or a time into a date.
    @field_validator("period_end", mode="before")
    @classmethod
    def only_a_plain_date(cls, value: object) -> object:
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError("Write the date as YYYY-MM-DD.")
        return value

    # Characters such as a zero-width space would show an empty reason.
    @field_validator("reason")
    @classmethod
    def can_be_seen(cls, value: str) -> str:
        seen = 0
        for character in value:
            if character.isprintable() and not character.isspace():
                seen = seen + 1
        if seen < LEAST_REASON_CHARACTERS:
            raise ValueError("Write at least 3 characters that can be seen.")
        return value


class Correction(BaseModel):
    """A saved correction."""

    figure_name: str
    amount: Decimal
    currency: str
    period_end: date
    reason: str
    created_at: datetime
