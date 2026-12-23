"""The base of every request body (TASK-15.01).

PostgreSQL text cannot hold the NUL character (U+0000), but JSON can carry it: without this
check such a request passed validation and failed in the database as a 500. Refused here as an
ordinary 422 that names the field. ``tests/unit/test_request_models.py`` fails when a route
takes a body that is not a ``RequestModel``. Text query parameters use ``no_nul`` themselves.
"""

from typing import Any

from pydantic import BaseModel, field_validator
from pydantic_core import PydanticCustomError

NUL = "\x00"


def no_nul(value: Any) -> Any:
    if isinstance(value, str) and NUL in value:
        raise PydanticCustomError("nul_character", "Text must not contain the NUL character.")
    return value


class RequestModel(BaseModel):
    @field_validator("*", mode="before")
    @classmethod
    def _refuse_nul(cls, value: Any) -> Any:
        return no_nul(value)
