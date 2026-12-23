"""Every request body refuses the NUL character (TASK-15.01)."""

from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.main import create_app
from app.schemas.requests import RequestModel


def subclasses(model: type[BaseModel]) -> set[type[BaseModel]]:
    return {s for c in model.__subclasses__() for s in (c, *subclasses(c))}


def body_models(document: dict[str, Any]) -> set[str]:
    """Names of the models request bodies use, nested ones included."""
    schemas = document["components"]["schemas"]
    found: set[str] = set()

    def visit(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                visit(item)
        elif isinstance(node, dict):
            name = str(node.get("$ref", "")).rsplit("/", 1)[-1]
            if name and name not in found and "properties" in schemas[name]:
                found.add(name)
                visit(schemas[name])
            for value in node.values():
                visit(value)

    for operations in document["paths"].values():
        for operation in operations.values():
            visit(operation.get("requestBody"))
    return found


def test_every_request_body_is_a_request_model() -> None:
    names = body_models(create_app(Settings(_env_file=None)).openapi())

    assert {"LoginRequest", "AskRequest", "AskOptions"} <= names  # the walk finds them
    assert names <= {m.__name__ for m in subclasses(RequestModel)}


class Inner(RequestModel):
    text: str


class Outer(RequestModel):
    name: str | None = None
    number: int = 0
    inner: Inner | None = None


def test_nul_is_refused_at_any_depth_and_other_text_is_untouched() -> None:
    fine = Outer(name="tab\t, newline\n, é, 日本", number=3, inner=Inner(text=""))
    assert fine.name == "tab\t, newline\n, é, 日本"

    with pytest.raises(ValidationError) as error:
        Outer.model_validate({"name": "a\x00", "inner": {"text": "\x00"}})

    assert [e["loc"] for e in error.value.errors()] == [("name",), ("inner", "text")]
