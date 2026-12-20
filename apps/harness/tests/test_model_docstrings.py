import importlib
from pathlib import Path

from pydantic import BaseModel, ConfigDict

SRC = Path(__file__).parent.parent / "src"


def _undocumented(models: list[type[BaseModel]]) -> list[str]:
    """Each model that doesn't take descriptions from attribute docstrings, and each
    field left with no description"""
    return [
        f"{model.__module__}.{model.__qualname__}: no use_attribute_docstrings"
        for model in models
        if not model.model_config.get("use_attribute_docstrings")
    ] + [
        f"{model.__module__}.{model.__qualname__}.{name}: no docstring"
        for model in models
        for name, field in model.model_fields.items()
        if not field.description
    ]


def test_every_model_takes_its_field_descriptions_from_docstrings():
    modules = [
        importlib.import_module(
            ".".join(path.relative_to(SRC.parent).with_suffix("").parts).removesuffix(
                ".__init__"
            )
        )
        for path in sorted(SRC.rglob("*.py"))
    ]
    models = [
        value
        for module in modules
        for value in vars(module).values()
        if isinstance(value, type)
        and issubclass(value, BaseModel)
        and value.__module__ == module.__name__
    ]
    assert models
    offenders = _undocumented(models)

    assert offenders == [], "\n".join(["models without docstrings:", *offenders])


def test_docstring_check_catches_a_model_without_them():
    class Plain(BaseModel):
        name: str
        """Never read"""

    class Documented(BaseModel):
        model_config = ConfigDict(use_attribute_docstrings=True)

        name: str
        """The name"""

        size: int

    assert _undocumented([Plain, Documented]) == [
        f"{__name__}.{Plain.__qualname__}: no use_attribute_docstrings",
        f"{__name__}.{Plain.__qualname__}.name: no docstring",
        f"{__name__}.{Documented.__qualname__}.size: no docstring",
    ]
