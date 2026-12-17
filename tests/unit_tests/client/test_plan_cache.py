from collections.abc import Callable
from textwrap import dedent
from typing import Any
from unittest.mock import Mock

import pytest
from bluesky.protocols import Movable, Readable
from bluesky.utils import MsgGenerator
from pydantic import BaseModel

from blueapi.client import BlueapiClient
from blueapi.client.client import PlanCache
from blueapi.client.plan_cache import Plan
from blueapi.client.rest import InvalidParametersError, ParameterError
from blueapi.core import BlueskyContext
from blueapi.service.model import PlanModel, TaskRequest

FULL_PLAN = PlanModel(
    name="foobar",
    description="Description of plan foobar",
    schema={
        "title": "foobar",
        "description": "Model description of plan foobar",
        "properties": {
            "one": {},
            "two": {},
        },
        "required": ["one"],
    },
)


def plan_from_server_to_client(
    plan_function: Callable[..., MsgGenerator], client: BlueapiClient
) -> Plan:
    """
    A client plan for a plan registered on the server, with the schema the server
    generates for it.

    The server uses the plan's docstring as its description, which is shown as the
    help text instead of the signature, so plans testing the signature have none.
    """
    context = BlueskyContext()
    context.register_plan(plan_function)
    model = PlanModel.from_plan(context.plans[plan_function.__name__])
    return Plan(model.name, model, client)


def test_plan_cache_ignores_underscores(client: BlueapiClient):
    cache = PlanCache(client, [PlanModel(name="_ignored"), PlanModel(name="used")])
    with pytest.raises(AttributeError, match="_ignored"):
        _ = cache._ignored


def test_plan_cache_repr(client: BlueapiClient):
    assert repr(client.plans) == "PlanCache(2 plans)"


def test_plan_help_text(client: BlueapiClient):
    plan = Plan("foo", PlanModel(name="foo", description="help for foo"), client)
    assert plan.help_text == "help for foo"


def test_plan_fallback_help_text(client: BlueapiClient):
    def foo(one: Any, two: Any | None = None) -> MsgGenerator:
        yield from []

    assert (
        plan_from_server_to_client(foo, client).help_text
        == "Plan foo(one: Any, two: Any | None = None)"
    )


def test_plan_multi_parameter_fallback_help_text(client: BlueapiClient):
    def foo(
        one: Any, two: list | bool, three: Any = 3, four: Any = None
    ) -> MsgGenerator:
        yield from []

    assert plan_from_server_to_client(foo, client).help_text == dedent("""\
            Plan foo(
                one: Any,
                two: list[Any] | bool,
                three: Any = 3,
                four: Any | None = None
            )""")


class InnerSpec(BaseModel):
    x: float
    y: float = 10


class Spec(BaseModel):
    foo: int
    bar: InnerSpec


def test_plan_help_text_with_ref(client: BlueapiClient):
    def ref_plan(spec: Spec, meta: str = "abc") -> MsgGenerator:
        yield from []

    assert (
        plan_from_server_to_client(ref_plan, client).help_text
        == "Plan ref_plan(spec: Spec, meta: str = 'abc')"
    )


def test_plan_properties(client: BlueapiClient):
    plan = Plan(
        "foo",
        PlanModel(
            name="foo",
            schema={"properties": {"one": {}, "two": {}}, "required": ["one"]},
        ),
        client,
    )
    assert plan.properties == {"one": {}, "two": {}}
    assert plan.required == ["one"]


def test_plan_empty_fallback_help_text(client: BlueapiClient):
    def foo() -> MsgGenerator:
        yield from []

    assert plan_from_server_to_client(foo, client).help_text == "Plan foo()"


p = pytest.param


@pytest.mark.parametrize(
    "args,kwargs",
    [
        p((1,), {}, id="required_as_positional"),
        p((), {"one": 7}, id="required_as_keyword"),
        p((1,), {"two": 23}, id="all_as_mixed_args_kwargs"),
        p((1, 2), {}, id="all_as_positional"),
        p((), {"one": 21, "two": 42}, id="all_as_keyword"),
    ],
)
def test_plan_param_forwarding(args, kwargs):
    client = Mock()
    client.instrument_session = "cm12345-1"
    plan = Plan("foobar", FULL_PLAN, client)

    plan(*args, **kwargs)
    client.run_task.assert_called_once_with(
        TaskRequest(
            name="foobar", instrument_session="cm12345-1", args=args, params=kwargs
        )
    )


def test_plan_invalid_param_mapping():
    client = Mock()
    client.instrument_session = "cm12345-1"
    client.run_task.side_effect = InvalidParametersError(
        [
            ParameterError(
                msg="foo is not valid",
                loc=["body", "params", "foo"],
                input="bar",
                type="invalid",
            )
        ]
    )
    plan = Plan("foobar", FULL_PLAN, client)

    with pytest.raises(TypeError, match="foo is not valid"):
        plan(1, 2, foo="bar")
    client.run_task.assert_called_once()


def test_plan_repr_shows_var_positional_and_var_keyword(client: BlueapiClient):
    def foo(*args: float, **kwargs: int) -> MsgGenerator:
        yield from []

    assert (
        repr(plan_from_server_to_client(foo, client))
        == "foo(*args: float, **kwargs: int)"
    )


def test_plan_repr_shows_any_var_keyword(client: BlueapiClient):
    # The schema of **kwargs: Any has additionalProperties true, not a schema
    def foo(**kwargs: Any) -> MsgGenerator:
        yield from []

    assert repr(plan_from_server_to_client(foo, client)) == "foo(**kwargs: Any)"


def test_plan_repr_shows_parameters_around_var_positional(client: BlueapiClient):
    def foo(x: int, *args: float, y: str = "a", **kwargs: int) -> MsgGenerator:
        yield from []

    assert repr(plan_from_server_to_client(foo, client)) == dedent("""\
        foo(
            x: int,
            *args: float,
            y: str = 'a',
            **kwargs: int
        )""")


def test_plan_repr_shows_falsy_defaults(client: BlueapiClient):
    def foo(wait: bool = False, num: int = 0) -> MsgGenerator:
        yield from []

    assert (
        repr(plan_from_server_to_client(foo, client))
        == "foo(wait: bool = False, num: int = 0)"
    )


def plan_taking(annotation: Any) -> Callable[..., MsgGenerator]:
    """A plan foo(x) where x has the given annotation."""

    def foo(x) -> MsgGenerator:
        yield from []

    foo.__annotations__["x"] = annotation
    return foo


@pytest.mark.parametrize(
    "annotation,expected",
    [
        p(tuple[int, str], "tuple[int, str]", id="tuple"),
        # Valid Python for a tuple with no elements
        p(tuple[()], "tuple[()]", id="empty_tuple"),
        # Has the same schema as list[int], so can't be told apart
        p(tuple[int, ...], "list[int]", id="variable_length_tuple"),
        p(dict, "dict[str, Any]", id="dict"),
        p(dict[str, int], "dict[str, int]", id="dict_with_value_type"),
        p(list[dict[str, int]], "list[dict[str, int]]", id="nested_dict"),
        p(Movable, "Movable", id="device"),
        p(Movable[float], "Movable[float]", id="generic_device"),
        p(
            tuple[Movable[float], float],
            "tuple[Movable[float], float]",
            id="tuple_with_device",
        ),
    ],
)
def test_plan_repr_shows_type(client: BlueapiClient, annotation: Any, expected: str):
    plan = plan_from_server_to_client(plan_taking(annotation), client)
    assert repr(plan) == f"foo(x: {expected})"


def test_plan_repr_shows_strongly_typed_step_grid_scan(client: BlueapiClient):
    def step_grid_scan(
        detectors: list[Readable],
        trajectory: tuple[Movable[float], float, float, float],
        *extra_trajectories: tuple[Movable[float], float, float, float],
        snake_axes: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> MsgGenerator:
        yield from []

    assert repr(plan_from_server_to_client(step_grid_scan, client)) == dedent("""\
        step_grid_scan(
            detectors: list[Readable],
            trajectory: tuple[Movable[float], float, float, float],
            *extra_trajectories: tuple[Movable[float], float, float, float],
            snake_axes: bool = True,
            metadata: dict[str, Any] | None = None
        )""")
