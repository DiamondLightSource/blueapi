# Annotations containing TypeVars are built as values here, which pyright flags
# pyright: reportGeneralTypeIssues=false
from collections.abc import Mapping
from enum import StrEnum
from typing import TypeVar

import pytest
from bluesky.protocols import Locatable, Location, Movable
from ophyd_async.core import AsyncStatus
from pydantic import ValidationError

from blueapi.utils.typevar_inference import (
    infer_typevars,
    substitute,
    validate_with_inferred_types,
)

T = TypeVar("T")
U = TypeVar("U")


class Pol(StrEnum):
    LH = "lh"
    PC = "pc"


class PolDevice(Locatable[Pol]):
    @AsyncStatus.wrap
    async def set(self, value: Pol) -> None: ...

    async def locate(self) -> Location[Pol]: ...  # type: ignore[empty-body]


class FloatDevice(Movable[float]):
    @AsyncStatus.wrap
    async def set(self, value: float) -> None: ...


class GenericBase[T](Movable[T]):
    @AsyncStatus.wrap
    async def set(self, value: T) -> None: ...


class IntViaGenericBase(GenericBase[int]):
    pass


class Unparametrized(Movable):  # type: ignore[type-arg]
    @AsyncStatus.wrap
    async def set(self, value) -> None: ...


@pytest.mark.parametrize(
    "device, expected",
    [
        (PolDevice(), Pol),  # via Locatable[Pol] -> Movable[Pol]
        (FloatDevice(), float),
        (IntViaGenericBase(), int),  # via GenericBase[int] -> Movable[int]
    ],
)
def test_typevar_is_inferred_from_device(device, expected):
    bindings, sources = infer_typevars(
        {"movable": Movable[T], "value": T}, {"movable": device, "value": "x"}
    )
    assert bindings == {T: expected}
    assert sources == {"movable"}


def test_nothing_is_inferred_from_unparametrized_device():
    assert infer_typevars({"movable": Movable[T]}, {"movable": Unparametrized()}) == (
        {},
        set(),
    )


def test_conflicting_bindings_are_dropped():
    bindings, _ = infer_typevars(
        {"a": Movable[T], "b": Movable[T]}, {"a": PolDevice(), "b": FloatDevice()}
    )
    assert bindings == {}


@pytest.mark.parametrize(
    "annotation, expected",
    [
        (T, Pol),
        (list[T], list[Pol]),
        (T | None, Pol | None),
        (dict[str, T], dict[str, Pol]),
        (U, U),
        (int, int),
    ],
)
def test_substitute(annotation, expected):
    assert substitute(annotation, {T: Pol}) == expected


def test_value_is_validated_as_inferred_type():
    assert validate_with_inferred_types(
        {"movable": Movable[T], "value": T, "wait": bool},
        {"movable": PolDevice(), "value": "pc", "wait": True},
    ) == {"value": Pol.PC}


def test_nested_value_is_validated_as_inferred_type():
    assert validate_with_inferred_types(
        {"movable": Movable[T], "values": list[T]},
        {"movable": FloatDevice(), "values": ["1.5", 2]},
    ) == {"values": [1.5, 2.0]}


def test_invalid_value_is_rejected():
    with pytest.raises(ValidationError) as e:
        validate_with_inferred_types(
            {"movable": Movable[T], "value": T},
            {"movable": PolDevice(), "value": "bogus"},
        )
    assert e.value.errors()[0]["loc"] == ("value",)


def test_nothing_changes_without_inference():
    assert (
        validate_with_inferred_types(
            {"movable": Movable[T], "value": T},
            {"movable": Unparametrized(), "value": "pc"},
        )
        == {}
    )


def test_mapping_values_are_validated_per_entry():
    pol, flt = PolDevice(), FloatDevice()
    assert validate_with_inferred_types(
        {"moves": Mapping[Movable[T], T]}, {"moves": {pol: "pc", flt: "1.5"}}
    ) == {"moves": {pol: Pol.PC, flt: 1.5}}


def test_mapping_entries_without_inference_are_unchanged():
    device = Unparametrized()
    assert validate_with_inferred_types(
        {"moves": dict[Movable[T], T]}, {"moves": {device: "pc"}}
    ) == {"moves": {device: "pc"}}


def test_invalid_mapping_value_is_rejected_with_its_key():
    pol = PolDevice()
    pol.name = "pol"  # type: ignore[attr-defined]
    with pytest.raises(ValidationError) as e:
        validate_with_inferred_types(
            {"moves": Mapping[Movable[T], T]}, {"moves": {pol: "bogus"}}
        )
    assert e.value.errors()[0]["loc"] == ("moves", "pol")


@pytest.mark.parametrize(
    "annotation",
    [Mapping[str, T], Mapping[Movable[T], int], dict[Movable[T], U], list[T]],
)
def test_other_annotations_are_not_validated_per_entry(annotation):
    assert (
        validate_with_inferred_types({"moves": annotation}, {"moves": {"a": "b"}}) == {}
    )


class GenericDevice[T](Movable[T]):
    @AsyncStatus.wrap
    async def set(self, value: T) -> None: ...


def test_typevar_is_inferred_from_type_given_when_device_was_created():
    bindings, _ = infer_typevars(
        {"movable": Movable[T]}, {"movable": GenericDevice[Pol]()}
    )
    assert bindings == {T: Pol}


def test_nothing_is_inferred_from_unparametrized_generic_device():
    assert infer_typevars({"movable": Movable[T]}, {"movable": GenericDevice()}) == (
        {},
        set(),
    )
