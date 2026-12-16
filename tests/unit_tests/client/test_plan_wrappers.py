import inspect
from textwrap import dedent
from typing import Any, Optional
from unittest.mock import Mock

import bluesky.plan_stubs as bps
import pytest

from blueapi.client import BlueapiClient, Plan
from blueapi.client.plan_cache import (
    PlanCache,
    WrappedPlan,
    _pretty_annotation,
    add_wrapper,
)
from blueapi.client.plan_wrappers import device_name, mv, mvr
from blueapi.client.protocols import ClientObjectRef
from blueapi.client.rest import BlueapiRestClient
from blueapi.service.model import PlanModel, PlanResponse, TaskRequest

p = pytest.param

MOVE_SCHEMA = {
    "properties": {"moves": {"type": "object"}, "group": {"type": "string"}},
    "required": ["moves"],
}
COUNT = PlanModel(
    name="count",
    description="Server count",
    schema={"properties": {"detectors": {}, "num": {}}, "required": ["detectors"]},
)


class _Device(ClientObjectRef):
    def __init__(self, name: str):
        self.name = name


MOTOR1 = _Device("motor1")
MOTOR2 = _Device("motor2")


@pytest.fixture
def client() -> Mock:
    client = Mock()
    client.instrument_session = "cm12345-1"
    return client


@pytest.fixture
def bc() -> BlueapiClient:
    rest = Mock(spec=BlueapiRestClient)
    rest.get_plans.return_value = PlanResponse(plans=[COUNT])
    bc = BlueapiClient(rest)
    bc.instrument_session = "cm12345-1"
    return bc


def sent(client: Mock) -> TaskRequest:
    client.run_task.assert_called_once()
    return client.run_task.call_args.args[0]


def test_wrap_plan_replaces_plan(bc: BlueapiClient):
    @bc.wrap_plan("count")
    def count(plan: Plan, *detectors: Any, num: int = 1) -> Any:
        """Count some detectors"""
        return plan(detectors=list(detectors), num=num)

    assert isinstance(bc.plans.count, WrappedPlan)
    assert bc.plans["count"] is bc.plans.count
    assert bc.plans.count.plan.name == "count"


def test_wrap_plan_returns_wrapper_unchanged(bc: BlueapiClient):
    def count(plan: Plan) -> None: ...

    assert bc.wrap_plan("count")(count) is count


def test_wrap_plan_fails_immediately_for_missing_plan(bc: BlueapiClient):
    with pytest.raises(AttributeError, match="No plan named 'missing'"):
        bc.wrap_plan("missing")


def test_wrapper_is_called_with_server_plan(client: Mock):
    plans = PlanCache(client, [COUNT])

    def count(plan: Plan, *detectors: Any, num: int = 1) -> Any:
        return plan(detectors=list(detectors), num=num)

    add_wrapper(plans, "count", count)
    plans.count("det1", "det2", num=3)
    assert sent(client).params == {"detectors": ["det1", "det2"], "num": 3}


def test_wrapper_under_new_name_keeps_plan(client: Mock):
    plans = PlanCache(client, [COUNT])

    def quick_count(plan: Plan, detector: Any) -> Any:
        return plan(detectors=[detector], num=1)

    add_wrapper(plans, "count", quick_count, name="quick_count")
    assert isinstance(plans.count, Plan)
    plans.quick_count("det")
    assert sent(client) == TaskRequest(
        name="count",
        instrument_session="cm12345-1",
        params={"detectors": ["det"], "num": 1},
    )


def test_rewrapping_wraps_server_plan(client: Mock):
    plans = PlanCache(client, [COUNT])
    add_wrapper(plans, "count", lambda plan: plan(detectors=["a"]))
    add_wrapper(plans, "count", lambda plan: plan(detectors=["b"]))
    plans.count()
    assert sent(client).params == {"detectors": ["b"]}


def test_wrapping_missing_plan_fails(client: Mock):
    with pytest.raises(AttributeError, match="No plan named 'missing'"):
        add_wrapper(PlanCache(client, [COUNT]), "missing", lambda plan: None)


def test_wrapped_plan_signature_and_help(client: Mock):
    plans = PlanCache(client, [COUNT])

    def count(plan: Plan, *detectors: Any, num: int = 1) -> Any:
        """Count some detectors"""

    add_wrapper(plans, "count", count)
    assert str(inspect.signature(plans.count)) == (
        "(*detectors: Any, num: int = 1) -> Any"
    )
    assert repr(plans.count) == "count(*detectors: Any, num: int = 1)"
    assert plans.count.__doc__ == "Count some detectors"
    assert plans.count.help_text == "Count some detectors"


def test_wrapped_plan_without_docstring_uses_plan_help(client: Mock):
    plans = PlanCache(client, [COUNT])
    add_wrapper(plans, "count", lambda plan: None)
    assert plans.count.help_text == "Server count"


@pytest.mark.parametrize("name", ["add_wrapper", "wrap", "wrap_plan"])
def test_any_plan_name_is_available_as_attribute(client: Mock, name: str):
    plans = PlanCache(
        client, [PlanModel(name=name), PlanModel(name="move", schema=MOVE_SCHEMA)]
    )
    # Registering the default move wrapper does not run any plan
    client.run_task.assert_not_called()
    assert isinstance(plans.move, WrappedPlan)
    assert getattr(plans, name) is plans[name]
    assert isinstance(plans[name], Plan)


def test_wrap_plan_works_when_server_has_plan_named_wrap_plan(bc: BlueapiClient):
    bc.plans["wrap_plan"] = Plan("wrap_plan", PlanModel(name="wrap_plan"), bc)

    @bc.wrap_plan("count")
    def count(plan: Plan) -> None: ...

    assert isinstance(bc.plans.count, WrappedPlan)
    assert isinstance(bc.plans.wrap_plan, Plan)


def test_plan_cache_contains_plan_names(client: Mock):
    plans = PlanCache(client, [COUNT])
    assert "count" in plans
    assert "missing" not in plans


@pytest.mark.parametrize("name", ["move", "move_relative"])
def test_move_plans_are_wrapped_by_default(client: Mock, name: str):
    plans = PlanCache(client, [PlanModel(name=name, schema=MOVE_SCHEMA)])
    assert isinstance(plans[name], WrappedPlan)


def test_move_plan_without_moves_parameter_is_not_wrapped(client: Mock):
    plans = PlanCache(client, [PlanModel(name="move")])
    assert isinstance(plans.move, Plan)


@pytest.mark.parametrize(
    "plan_name, bluesky_plan", [("move", bps.mv), ("move_relative", bps.mvr)]
)
def test_move_plans_look_like_bluesky(client: Mock, plan_name: str, bluesky_plan):
    plans = PlanCache(client, [PlanModel(name=plan_name, schema=MOVE_SCHEMA)])
    assert inspect.signature(plans[plan_name]) == inspect.signature(bluesky_plan)
    assert plans[plan_name].__doc__ == bluesky_plan.__doc__
    assert plans[plan_name].help_text == inspect.getdoc(bluesky_plan)


@pytest.mark.parametrize(
    "args",
    [
        p((MOTOR1, 1.0, MOTOR2, 2.0), id="devices"),
        p(("motor1", 1.0, "motor2", 2.0), id="device_names"),
    ],
)
def test_move_sends_devices_and_values_as_moves(client: Mock, args):
    plans = PlanCache(client, [PlanModel(name="move", schema=MOVE_SCHEMA)])
    plans.move(*args, group="g")
    assert sent(client) == TaskRequest(
        name="move",
        instrument_session="cm12345-1",
        params={"moves": {"motor1": 1.0, "motor2": 2.0}, "group": "g"},
    )


def test_move_only_sends_optional_arguments_that_are_given(client: Mock):
    plan = Plan("move", PlanModel(name="move", schema=MOVE_SCHEMA), client)
    mv(plan, MOTOR1, 1.0)
    assert sent(client).params == {"moves": {"motor1": 1.0}}


def test_move_passes_timeout_and_kwargs(client: Mock):
    plan = Plan("move", PlanModel(name="move", schema=MOVE_SCHEMA), client)
    mvr(plan, MOTOR1, 1.0, timeout=5.0, wait=True)
    assert sent(client).params == {
        "moves": {"motor1": 1.0},
        "timeout": 5.0,
        "wait": True,
    }


def test_move_drops_odd_last_argument_like_bluesky(client: Mock):
    plan = Plan("move", PlanModel(name="move", schema=MOVE_SCHEMA), client)
    mv(plan, MOTOR1, 1.0, MOTOR2)
    assert sent(client).params == {"moves": {"motor1": 1.0}}


def test_move_rejects_same_device_twice_like_bluesky(client: Mock):
    plan = Plan("move", PlanModel(name="move", schema=MOVE_SCHEMA), client)
    with pytest.raises(ValueError, match="overlapping"):
        mv(plan, MOTOR1, 1.0, MOTOR1, 2.0)
    client.run_task.assert_not_called()


def test_device_name():
    assert device_name(MOTOR1) == "motor1"
    assert device_name("motor1") == "motor1"


def test_wrapped_plan_exposes_server_model(client: Mock):
    plans = PlanCache(client, [COUNT])
    add_wrapper(plans, "count", lambda plan: None)
    assert plans.count.model is COUNT


def test_wrapped_plan_repr_matches_plan_style(client: Mock):
    plans = PlanCache(client, [PlanModel(name="move", schema=MOVE_SCHEMA)])
    assert repr(plans.move) == dedent("""\
        move(
            *args: Movable[Any] | Any,
            group: Hashable | None = None,
            timeout: float | None = None,
            **kwargs: Any
        )""")


def test_wrapped_plan_repr_shows_positional_and_keyword_only_markers(client: Mock):
    plans = PlanCache(client, [COUNT])

    def count(plan: Plan, det: str, /, *, num: int = 1) -> Any: ...

    add_wrapper(plans, "count", count)
    assert repr(plans.count) == dedent("""\
        count(
            det: str,
            /,
            *,
            num: int = 1
        )""")


def test_wrapped_plan_repr_ends_with_positional_only_marker(client: Mock):
    plans = PlanCache(client, [COUNT])

    def count(plan: Plan, det: list[str] | None, /) -> Any: ...

    add_wrapper(plans, "count", count)
    assert repr(plans.count) == "count(det: list[str] | None, /)"


def test_wrapped_plan_repr_without_annotations(client: Mock):
    plans = PlanCache(client, [COUNT])
    add_wrapper(plans, "count", lambda plan, det, num=1: None)
    assert repr(plans.count) == "count(det: Any, num: Any = 1)"


@pytest.mark.parametrize(
    "annotation, expected",
    [
        (None, "None"),
        (tuple[int, ...], "tuple[int, ...]"),
        (Optional[int], "int | None"),  # noqa: UP045
        (Any, "Any"),
        ("my_pkg.models.Region", "Region"),  # e.g. postponed annotations
    ],
)
def test_annotations_are_shown_without_modules(annotation, expected: str):
    assert _pretty_annotation(annotation) == expected
