import dataclasses
import sys
from enum import StrEnum
from typing import TypeVar

import pytest
from pydantic import BaseModel, ConfigDict, Field, computed_field
from pydantic.dataclasses import dataclass as pydantic_dataclass

from blueapi.utils.type_tagging import (
    TYPE_KEY,
    decode_value,
    encode_value,
    is_model_type,
    qualified_type_name,
    resolve_type_name,
)

T = TypeVar("T")

THIS_MODULE = __name__


class Mode(StrEnum):
    A = "a"
    B = "b"


class Base(BaseModel):
    value1: int


class Child(Base):
    value2: str


class Container(BaseModel):
    item: Base
    items: list[Base] = Field(default_factory=list)
    by_name: dict[str, Base] = Field(default_factory=dict)


class GenericModel[T](BaseModel):
    value: T


class WithComputed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: int

    @computed_field
    @property
    def doubled(self) -> int:
        return self.value * 2


class Aliased(BaseModel):
    some_field: int = Field(alias="someField")


@dataclasses.dataclass
class BaseDataclass:
    value1: int


@dataclasses.dataclass
class ChildDataclass(BaseDataclass):
    value2: Mode


@dataclasses.dataclass
class DataclassContainer:
    item: BaseDataclass
    model: Base


class ModelWithDataclass(BaseModel):
    item: BaseDataclass


@dataclasses.dataclass
class GenericDataclass[T]:
    value: T


@pydantic_dataclass(config=ConfigDict(extra="forbid"))
class PydanticDataclass:
    value: int

    @computed_field
    @property
    def doubled(self) -> int:
        return self.value * 2


def allow_all(_: type) -> bool:
    return True


def allow_none(_: type) -> bool:
    return False


def test_qualified_type_name_of_plain_model():
    assert qualified_type_name(Child) == f"{THIS_MODULE}.Child"


def test_qualified_type_name_of_parametrized_generic():
    assert (
        qualified_type_name(GenericModel[Mode])
        == f"{THIS_MODULE}.GenericModel[{THIS_MODULE}.Mode]"
    )


def test_qualified_type_name_of_builtin_parameter():
    assert (
        qualified_type_name(GenericModel[int])
        == f"{THIS_MODULE}.GenericModel[builtins.int]"
    )


def test_qualified_type_name_of_unparametrized_generic_falls_back_to_origin():
    unparametrized = GenericModel[T]  # type: ignore[valid-type]
    assert qualified_type_name(unparametrized) == f"{THIS_MODULE}.GenericModel"


def test_qualified_type_name_of_local_class_is_none():
    class Local(BaseModel):
        pass

    assert qualified_type_name(Local) is None


def test_encode_adds_type():
    assert encode_value(Child(value1=1, value2="x")) == {
        TYPE_KEY: f"{THIS_MODULE}.Child",
        "value1": 1,
        "value2": "x",
    }


def test_encode_leaves_other_values_unchanged():
    assert encode_value({"a": [1, "b", None]}) == {"a": [1, "b", None]}


def test_encode_tags_nested_models():
    encoded = encode_value(
        Container(item=Child(value1=1, value2="x"), items=[Base(value1=2)])
    )
    assert encoded[TYPE_KEY] == f"{THIS_MODULE}.Container"
    assert encoded["item"][TYPE_KEY] == f"{THIS_MODULE}.Child"
    assert encoded["items"][0][TYPE_KEY] == f"{THIS_MODULE}.Base"


def test_encode_uses_aliases():
    assert encode_value(Aliased(someField=3))["someField"] == 3


@pytest.mark.parametrize(
    "model",
    [
        Child(value1=1, value2="x"),
        Container(
            item=Child(value1=1, value2="x"), items=[Child(value1=2, value2="y")]
        ),
        GenericModel[Mode](value=Mode.B),
        GenericModel[Child](value=Child(value1=1, value2="x")),
        Aliased(someField=3),
        WithComputed(value=2),
    ],
)
def test_round_trip_preserves_type(model: BaseModel):
    decoded = decode_value(encode_value(model), allow_all)
    assert type(decoded) is type(model)
    assert decoded == model


def test_round_trip_preserves_nested_subclass():
    decoded = decode_value(
        encode_value(Container(item=Child(value1=1, value2="x"))), allow_all
    )
    assert isinstance(decoded.item, Child)


def test_round_trip_preserves_subclass_in_dict_field():
    decoded = decode_value(
        encode_value(
            Container(item=Base(value1=1), by_name={"a": Child(value1=2, value2="x")})
        ),
        allow_all,
    )
    assert isinstance(decoded.by_name["a"], Child)


def test_round_trip_in_containers():
    decoded = decode_value(
        encode_value({"a": [Child(value1=1, value2="x")]}), allow_all
    )
    assert isinstance(decoded["a"][0], Child)


def test_disallowed_type_falls_back_to_dict():
    decoded = decode_value(encode_value(Child(value1=1, value2="x")), allow_none)
    assert decoded == {"value1": 1, "value2": "x"}


@pytest.mark.parametrize(
    "type_name",
    [
        "not.a.real.module.Model",
        f"{THIS_MODULE}.DoesNotExist",
        f"{THIS_MODULE}.Mode",  # not a pydantic model
        f"{THIS_MODULE}.GenericModel[{THIS_MODULE}.DoesNotExist]",
        f"{THIS_MODULE}.GenericModel[",
        f"{THIS_MODULE}.GenericModel[a]]",
        f"{THIS_MODULE}.Child[builtins.int]",  # not generic
        "builtins",
        "builtins.list[builtins.int]",  # generic, but not a pydantic model
        f"{THIS_MODULE}.DoesNotExist[builtins.int]",
        f"{THIS_MODULE}.Child.__class__",  # dunder attributes are never followed
        f"{THIS_MODULE}.GenericModel[{THIS_MODULE}.__builtins__]",
        f"{THIS_MODULE}.GenericModel[sys.modules]",  # not a type
        f"{THIS_MODULE}.Child()",  # not a name
        f"{THIS_MODULE}.GenericModel[{THIS_MODULE}.Child][builtins.int]",
        "",
        "\x00",
    ],
)
def test_unresolvable_type_falls_back_to_dict(type_name: str):
    assert resolve_type_name(type_name, allow_all) is None
    assert decode_value({TYPE_KEY: type_name, "value1": 1}, allow_all) == {"value1": 1}


def test_non_string_type_falls_back_to_dict():
    assert decode_value({TYPE_KEY: 5, "value1": 1}, allow_all) == {"value1": 1}


def test_disallowed_generic_parameter_is_rejected():
    def allow_only_generic(cls: type) -> bool:
        return cls is GenericModel

    assert (
        resolve_type_name(
            f"{THIS_MODULE}.GenericModel[{THIS_MODULE}.Child]", allow_only_generic
        )
        is None
    )
    assert (
        resolve_type_name(
            f"{THIS_MODULE}.GenericModel[{THIS_MODULE}.Mode]", allow_only_generic
        )
        is GenericModel[Mode]
    )


def test_resolving_does_not_import_modules():
    # An installed module that nothing else in the test suite imports
    module = "tabnanny"
    assert module not in sys.modules
    assert resolve_type_name(f"{module}.NannyNag", allow_all) is None
    assert module not in sys.modules


@pytest.mark.parametrize(
    "cls, expected",
    [
        (Base, True),
        (BaseDataclass, True),
        (PydanticDataclass, True),
        (Mode, False),
        (int, False),
        (BaseDataclass(value1=1), False),  # an instance, not a type
    ],
)
def test_is_model_type(cls, expected: bool):
    assert is_model_type(cls) is expected


def test_encode_dataclass_adds_type():
    assert encode_value(ChildDataclass(value1=1, value2=Mode.A)) == {
        TYPE_KEY: f"{THIS_MODULE}.ChildDataclass",
        "value1": 1,
        "value2": "a",
    }


@pytest.mark.parametrize(
    "value",
    [
        ChildDataclass(value1=1, value2=Mode.B),
        PydanticDataclass(value=2),
        DataclassContainer(
            item=ChildDataclass(value1=1, value2=Mode.A),
            model=Child(value1=2, value2="x"),
        ),
        ModelWithDataclass(item=ChildDataclass(value1=1, value2=Mode.A)),
        GenericModel[ChildDataclass](value=ChildDataclass(value1=1, value2=Mode.A)),
    ],
)
def test_dataclass_round_trip_preserves_type(value):
    decoded = decode_value(encode_value(value), allow_all)
    assert type(decoded) is type(value)
    assert decoded == value


def test_dataclass_round_trip_preserves_nested_subclasses():
    decoded = decode_value(
        encode_value(
            DataclassContainer(
                item=ChildDataclass(value1=1, value2=Mode.A),
                model=Child(value1=2, value2="x"),
            )
        ),
        allow_all,
    )
    assert isinstance(decoded.item, ChildDataclass)
    assert isinstance(decoded.model, Child)


def test_generic_dataclass_is_tagged_with_its_class():
    # Generic dataclasses do not keep their parameters at runtime
    encoded = encode_value(GenericDataclass[int](value=1))
    assert encoded[TYPE_KEY] == f"{THIS_MODULE}.GenericDataclass"
    assert decode_value(encoded, allow_all) == GenericDataclass(value=1)


def test_parametrized_dataclass_name_is_resolved():
    resolved = resolve_type_name(
        f"{THIS_MODULE}.GenericDataclass[builtins.int]", allow_all
    )
    assert resolved == GenericDataclass[int]
    assert decode_value(
        {TYPE_KEY: f"{THIS_MODULE}.GenericDataclass[builtins.int]", "value": "3"},
        allow_all,
    ) == GenericDataclass(value=3)


def test_disallowed_dataclass_falls_back_to_dict():
    assert decode_value(
        encode_value(ChildDataclass(value1=1, value2=Mode.A)), allow_none
    ) == {"value1": 1, "value2": "a"}
