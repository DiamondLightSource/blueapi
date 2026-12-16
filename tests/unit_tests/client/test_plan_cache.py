from textwrap import dedent
from unittest.mock import Mock

import pytest

from blueapi.client.client import PlanCache
from blueapi.client.plan_cache import Plan
from blueapi.client.rest import InvalidParametersError, ParameterError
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


def test_plan_cache_ignores_underscores(client):
    cache = PlanCache(client, [PlanModel(name="_ignored"), PlanModel(name="used")])
    with pytest.raises(AttributeError, match="_ignored"):
        _ = cache._ignored


def test_plan_cache_repr(client):
    assert repr(client.plans) == "PlanCache(2 plans)"


def test_plan_help_text(client):
    plan = Plan("foo", PlanModel(name="foo", description="help for foo"), client)
    assert plan.help_text == "help for foo"


def test_plan_fallback_help_text(client):
    plan = Plan(
        "foo",
        PlanModel(
            name="foo",
            schema={"properties": {"one": {}, "two": {}}, "required": ["one"]},
        ),
        client,
    )
    assert plan.help_text == "Plan foo(one: Any, two: Any | None = None)"


def test_plan_multi_parameter_fallback_help_text(client):
    plan = Plan(
        "foo",
        PlanModel(
            name="foo",
            schema={
                "properties": {
                    "one": {},
                    "two": {
                        "anyOf": [{"items": {}, "type": "array"}, {"type": "boolean"}],
                    },
                    "three": {"default": 3},
                    "four": {"default": None},
                },
                "required": ["one", "two"],
            },
        ),
        client,
    )
    assert plan.help_text == dedent("""\
            Plan foo(
                one: Any,
                two: list[Any] | bool,
                three: Any = 3,
                four: Any | None = None
            )""")


def test_plan_help_text_with_ref(client):
    schema = {
        "$defs": {
            "Spec": {
                "properties": {
                    "foo": {"type": "integer"},
                    "bar": {"$ref": "#/$defs/InnerSpec"},
                },
                "required": ["foo", "bar"],
            },
            "InnerSpec": {
                "properties": {
                    "x": {"type": "number"},
                    "y": {"default": 10, "type": "number"},
                },
                "required": ["x"],
            },
        },
        "properties": {
            "spec": {"$ref": "#/$defs/Spec"},
            "meta": {"type": "string", "default": "abc"},
        },
        "required": ["spec"],
    }

    plan = Plan("ref_plan", PlanModel(name="ref_plan", schema=schema), client)
    expected = "Plan ref_plan(spec: Spec, meta: str = 'abc')"

    assert plan.help_text == expected


def test_plan_properties(client):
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


def test_plan_empty_fallback_help_text(client):
    plan = Plan(
        "foo", PlanModel(name="foo", schema={"properties": {}, "required": []}), client
    )
    assert plan.help_text == "Plan foo()"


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


def test_plan_repr_shows_var_positional_and_var_keyword(client):
    plan = Plan(
        "foo",
        PlanModel(
            name="foo",
            schema={
                "properties": {
                    "args": {
                        "items": {"type": "number"},
                        "type": "array",
                        "kind": "var_positional",
                    },
                    "kwargs": {
                        "additionalProperties": {"type": "integer"},
                        "type": "object",
                        "kind": "var_keyword",
                    },
                },
                "required": [],
            },
        ),
        client,
    )
    assert repr(plan) == "foo(*args: float, **kwargs: int)"


def test_plan_repr_shows_any_var_keyword(client):
    # The schema of **kwargs: Any has additionalProperties true, not a schema
    plan = Plan(
        "foo",
        PlanModel(
            name="foo",
            schema={
                "properties": {
                    "kwargs": {
                        "additionalProperties": True,
                        "type": "object",
                        "kind": "var_keyword",
                    },
                },
                "required": [],
            },
        ),
        client,
    )
    assert repr(plan) == "foo(**kwargs: Any)"


def test_plan_repr_shows_parameters_around_var_positional(client):
    # As for foo(x: int, *args: float, y: str = "a", **kwargs: int)
    plan = Plan(
        "foo",
        PlanModel(
            name="foo",
            schema={
                "properties": {
                    "x": {"type": "integer"},
                    "args": {
                        "items": {"type": "number"},
                        "type": "array",
                        "kind": "var_positional",
                    },
                    "y": {"type": "string", "default": "a"},
                    "kwargs": {
                        "additionalProperties": {"type": "integer"},
                        "type": "object",
                        "kind": "var_keyword",
                    },
                },
                "required": ["x"],
            },
        ),
        client,
    )
    assert repr(plan) == dedent("""\
        foo(
            x: int,
            *args: float,
            y: str = 'a',
            **kwargs: int
        )""")


def test_plan_repr_shows_falsy_defaults(client):
    plan = Plan(
        "foo",
        PlanModel(
            name="foo",
            schema={
                "properties": {
                    "wait": {"type": "boolean", "default": False},
                    "num": {"type": "integer", "default": 0},
                },
                "required": [],
            },
        ),
        client,
    )
    assert repr(plan) == "foo(wait: bool = False, num: int = 0)"
