from __future__ import annotations

import logging
from dataclasses import dataclass, field
from inspect import Parameter
from pathlib import Path
from types import ModuleType, NoneType
from typing import Any, TypeVar, Union, get_args, get_type_hints
from unittest.mock import MagicMock, Mock, patch

import pytest
import responses
from bluesky.protocols import (
    Descriptor,
    Movable,
    Readable,
    Reading,
    Stoppable,
    SyncOrAsync,
)
from bluesky.run_engine import RunEngine
from bluesky.utils import MsgGenerator
from dodal.common import PlanGenerator, inject
from ophyd_async.core import (
    Device,
    DeviceVector,
    PathProvider,
    StandardDetector,
    StaticPathProvider,
    UUIDFilenameProvider,
    init_devices,
    soft_signal_rw,
)
from ophyd_async.epics.adaravis import AravisDetector
from ophyd_async.epics.adcore import ADWriterFactory
from ophyd_async.epics.motor import Motor
from ophyd_async.sim import SimMotor
from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic.json_schema import SkipJsonSchema
from pytest import LogCaptureFixture

from blueapi import __version__
from blueapi.config import (
    ApplicationConfig,
    DeviceManagerSource,
    EnvironmentConfig,
    MetadataConfig,
    OIDCConfig,
    PlanSource,
    ServiceAccount,
    TiledConfig,
)
from blueapi.core import BlueskyContext, is_bluesky_compatible_device
from blueapi.core.bluesky_types import BlueapiDevice
from blueapi.core.context import generic_bounds, qualified_name
from blueapi.core.protocols import DeviceConnectResult, DeviceManager
from blueapi.utils.invalid_config_error import InvalidConfigError

SIM_MOTOR_NAME = "sim"
ALT_MOTOR_NAME = "alt"
EXPECTED_PLANS = {
    "plan_a",
    "plan_b",
    "plan_c",
    "plan_d",
    "plan_e",
    "plan_f",
    "plan_g",
    "plan_h",
    "plan_i",
    "plan_j",
    "plan_k",
    "plan_l",
    "plan_m",
    "plan_n",
}
EXPECTED_FAKE_DEVICE_MODULE_DEVICES = {
    "fake_motor_x",
    "fake_motor_y",
    "fake_motor_bundle_a",
    "fake_motor_bundle_b",
    "device_a",
    "device_a-motor",
}


def assert_fake_device_module_registered(context: BlueskyContext) -> None:
    # Which child signals exist depends on the upstream device classes
    assert EXPECTED_FAKE_DEVICE_MODULE_DEVICES <= context.devices.keys()
    assert all(
        name.split("-")[0] in EXPECTED_FAKE_DEVICE_MODULE_DEVICES
        for name in context.devices
    )


#
# Dummy plans
#


def has_no_params() -> MsgGenerator:
    yield from ()


def has_one_param(foo: int) -> MsgGenerator:
    yield from ()


def has_some_params(foo: int = 42, bar: str = "bar") -> MsgGenerator:
    yield from ()


def has_optional_parameter(foo: dict[str, Any] | None = None) -> MsgGenerator:
    yield from ()


def has_typeless_param(foo) -> MsgGenerator:
    yield from ()


def has_typed_and_typeless_params(foo: int, bar) -> MsgGenerator:
    yield from ()


def has_typeless_params(foo, bar) -> MsgGenerator:
    yield from ()


MOTOR: Movable = inject(SIM_MOTOR_NAME)


def has_default_reference(m: Movable = MOTOR) -> MsgGenerator:
    yield from []


MOVABLE_DEFAULT = [inject(SIM_MOTOR_NAME)]


def has_default_nested_reference(
    m: list[Movable] = MOVABLE_DEFAULT,
) -> MsgGenerator:
    yield from []


#
# Dummy devices
#


@pytest.fixture
def sim_motor(run_engine: RunEngine) -> Motor:
    with init_devices(mock=True):
        sim = Motor("FOO:")
    return sim


@pytest.fixture
def alt_motor(run_engine: RunEngine) -> Motor:
    with init_devices(mock=True):
        alt = Motor("BAR:")
    return alt


@pytest.fixture
def sim_detector(tmp_path: Path) -> StandardDetector:
    path_provider = StaticPathProvider(UUIDFilenameProvider(), tmp_path)
    with init_devices(mock=True):
        sim_det = AravisDetector("DET:", ADWriterFactory.hdf(path_provider))
    return sim_det


@pytest.fixture
def empty_context() -> BlueskyContext:
    return BlueskyContext()


@pytest.fixture
def devicey_context(sim_motor: Motor, sim_detector: StandardDetector) -> BlueskyContext:
    ctx = BlueskyContext()
    ctx.register_device(sim_motor)
    ctx.register_device(sim_detector)
    return ctx


class SomeConfigurable:
    def read_configuration(self) -> SyncOrAsync[dict[str, Reading]]:
        return {}

    def describe_configuration(self) -> SyncOrAsync[dict[str, Descriptor]]:
        return {}


@pytest.fixture
def some_configurable() -> SomeConfigurable:
    return SomeConfigurable()


@pytest.mark.parametrize(
    "plan", [has_no_params, has_one_param, has_some_params, has_optional_parameter]
)
def test_add_plan(empty_context: BlueskyContext, plan: PlanGenerator):
    empty_context.register_plan(plan)
    assert plan.__name__ in empty_context.plans


def test_generated_schema(
    devicey_context: BlueskyContext,
):
    def demo_plan(foo: int, mov: Movable) -> MsgGenerator:
        yield from ()

    devicey_context.register_plan(demo_plan)
    schema = devicey_context.plans["demo_plan"].model.model_json_schema()

    # Which child signals exist depends on the upstream Motor class
    expected_movables = sorted(
        name
        for name, entry in devicey_context.devices.items()
        if isinstance(entry.device, Movable)
    )
    assert {"sim", "sim-velocity"} <= set(expected_movables)
    assert schema["properties"] == {
        "foo": {"title": "Foo", "type": "integer"},
        "mov": {
            "title": "Mov",
            "type": "bluesky.protocols.Movable",
            "enum": expected_movables,
        },
    }


def test_generated_schema_with_generic_bounds(
    empty_context: BlueskyContext,
):
    def demo_plan(foo: int, mov: Movable[int]) -> MsgGenerator:
        yield from ()

    empty_context.register_plan(demo_plan)
    schema = empty_context.plans["demo_plan"].model.model_json_schema()
    assert schema["properties"] == {
        "foo": {"title": "Foo", "type": "integer"},
        "mov": {
            "title": "Mov",
            "type": "bluesky.protocols.Movable",
            "types": ["int"],
            "enum": [],
        },
    }


@pytest.mark.parametrize(
    "plan", [has_typeless_param, has_typed_and_typeless_params, has_typeless_params]
)
def test_add_invalid_plan(empty_context: BlueskyContext, plan: PlanGenerator):
    with pytest.raises(ValueError):
        empty_context.register_plan(plan)


def test_add_plan_from_module(empty_context: BlueskyContext):
    import tests.unit_tests.core.fake_plan_module as plan_module

    empty_context.with_plan_module(plan_module)
    assert EXPECTED_PLANS == empty_context.plans.keys()


def test_only_plans_from_source_module_detected(empty_context: BlueskyContext):
    import tests.unit_tests.core.fake_plan_module_with_imports as plan_module

    empty_context.with_plan_module(plan_module)
    assert {"plan_c", "plan_d"} == empty_context.plans.keys()


def test_only_plans_from_all_in_module_detected(empty_context: BlueskyContext):
    import tests.unit_tests.core.fake_plan_module_with_all as plan_module

    empty_context.with_plan_module(plan_module)
    assert {"plan_a", "plan_d"} == empty_context.plans.keys()


def test_add_named_device(empty_context: BlueskyContext, sim_motor: Motor):
    empty_context.register_device(sim_motor)
    assert empty_context.devices[SIM_MOTOR_NAME].device is sim_motor


def test_add_nameless_device(
    empty_context: BlueskyContext, some_configurable: SomeConfigurable
):
    empty_context.register_device(some_configurable, "conf")
    assert empty_context.devices["conf"].device is some_configurable


def test_add_nameless_device_without_override(
    empty_context: BlueskyContext,
    some_configurable: SomeConfigurable,
):
    with pytest.raises(KeyError):
        empty_context.register_device(some_configurable)


def test_override_device_name(empty_context: BlueskyContext, sim_motor: Motor):
    empty_context.register_device(sim_motor, "foo")
    assert empty_context.devices["foo"].device is sim_motor


class Axis(Device):
    def __init__(self, name: str = "") -> None:
        self.position = soft_signal_rw(float)
        self.velocity = soft_signal_rw(float)
        super().__init__(name=name)


class Stage(Device):
    def __init__(self, name: str = "") -> None:
        self.x = Axis()
        self.y = Axis()
        super().__init__(name=name)


class Table(Device):
    def __init__(self, name: str = "") -> None:
        self.mount = Stage()
        super().__init__(name=name)


def test_register_device_registers_children_by_default(
    empty_context: BlueskyContext,
):
    table = Table(name="table")
    empty_context.register_device(table)

    assert empty_context.devices.keys() == {
        "table",
        "table-mount",
        "table-mount-x",
        "table-mount-x-position",
        "table-mount-x-velocity",
        "table-mount-y",
        "table-mount-y-position",
        "table-mount-y-velocity",
    }
    assert empty_context.devices["table-mount"].device is table.mount
    assert empty_context.devices["table-mount-x"].device is table.mount.x
    assert (
        empty_context.devices["table-mount-x-velocity"].device is table.mount.x.velocity
    )


def test_child_sharing_parent_name_is_skipped_and_warned_once(
    empty_context: BlueskyContext, caplog: LogCaptureFixture
):
    # SimMotor's readback signal has the same name as the motor
    caplog.set_level(logging.DEBUG)
    motor = SimMotor(name="motor")
    empty_context.register_device(motor)
    empty_context.register_device(SimMotor(name="other"))

    assert empty_context.devices["motor"].device is motor
    assert motor.user_readback not in empty_context.devices.values()
    # motor.user_readback not registered in empty_context devices dict
    # but is still a child of motor
    assert (
        empty_context.devices["motor"].children["user_readback"].device
        is motor.user_readback
    )
    assert empty_context.find_device("motor.user_readback") is motor.user_readback
    records = caplog.get_records("call")
    assert [record.levelno for record in records] == [
        logging.WARNING,
        logging.DEBUG,
        logging.DEBUG,
    ]
    assert "'motor'" in records[1].message
    assert "'other'" in records[2].message


class AxisBank(Device):
    def __init__(self, name: str = "") -> None:
        self.axes = DeviceVector({1: Axis(), 2: Axis()})
        super().__init__(name=name)


def test_device_vector_children_are_registered(
    empty_context: BlueskyContext,
):
    bank = AxisBank(name="bank")
    empty_context.register_device(bank)

    assert empty_context.devices["bank-axes"].device is bank.axes
    assert empty_context.devices["bank-axes-1"].device is bank.axes[1]
    assert empty_context.devices["bank-axes-2-velocity"].device is bank.axes[2].velocity


def test_overridden_registration_name_does_not_rename_children(
    empty_context: BlueskyContext,
):
    # Children keep their own names when the parent is registered as "foo", so
    # the motor's readback is registered as "motor", which is not in use
    motor = SimMotor(name="motor")
    empty_context.register_device(motor, name="foo")

    assert empty_context.devices["foo"].device is motor
    assert empty_context.devices["motor"].device is motor.user_readback
    assert empty_context.devices["motor-velocity"].device is motor.velocity


def test_unrelated_name_collision_keeps_existing_device_and_logs(
    empty_context: BlueskyContext, caplog: LogCaptureFixture
):
    sentinel = SimMotor(name="sentinel")
    empty_context.register_device(sentinel, name="stage-x")

    caplog.set_level(logging.DEBUG)
    stage = Stage(name="stage")
    empty_context.register_device(stage)

    assert empty_context.devices["stage-x"].device is sentinel
    assert "stage-x-position" not in empty_context.devices
    assert empty_context.devices["stage-y"].device is stage.y
    assert any("stage-x" in record.message for record in caplog.get_records("call"))


def test_top_level_name_collision_keeps_existing_device_and_logs(
    empty_context: BlueskyContext, caplog: LogCaptureFixture
):
    stage = Stage(name="stage")
    empty_context.register_device(stage)

    caplog.set_level(logging.DEBUG)
    motor = SimMotor(name="stage-x")
    with pytest.raises(ValueError, match="Device name already registered: stage-x"):
        empty_context.register_device(motor)

    assert empty_context.devices["stage-x"].device is stage.x
    assert not any(
        wrapped.device is motor.velocity for wrapped in empty_context.devices.values()
    )
    assert any("stage-x" in record.message for record in caplog.get_records("call"))


def test_register_device_is_idempotent(
    empty_context: BlueskyContext, caplog: LogCaptureFixture
):
    stage = Stage(name="stage")
    empty_context.register_device(stage)
    before = dict(empty_context.devices)

    caplog.set_level(logging.WARNING)
    empty_context.register_device(stage)

    assert empty_context.devices == before
    assert not caplog.get_records("call")


def test_register_device_skips_unnamed_children(empty_context: BlueskyContext):
    stage = Stage()  # unnamed, so its children are too
    empty_context.register_device(stage, name="stage")

    assert empty_context.devices.keys() == {"stage"}
    assert empty_context.devices["stage"].children == {}  # no child devices


def test_register_device_can_register_only_top_level_device(
    empty_context: BlueskyContext,
):
    stage = Stage(name="stage")
    motor = SimMotor(name="motor")
    empty_context.register_device(stage, include_children=False)
    empty_context.register_device(motor, include_children=False)
    assert empty_context.devices.keys() == {
        "stage",
        "motor",
    }


def test_registering_child_and_parent_device_together_registers_one_set_of_devices(
    empty_context: BlueskyContext,
):
    stage = Stage(name="stage")
    load_device_managers_helper(
        empty_context,
        mod_a=StaticDeviceManager(devices={"stage": stage.x, "x": stage}),
    )

    assert (
        empty_context.devices["stage-x"].parent is empty_context.devices["stage"]
    )  # still a top-level device
    assert empty_context.devices.keys() == {
        "stage",
        "stage-x",
        "stage-y",
        "stage-x-position",
        "stage-x-velocity",
        "stage-y-position",
        "stage-y-velocity",
    }


def test_name_collision_with_register_device(
    empty_context: BlueskyContext, caplog: LogCaptureFixture
):
    stage = Stage(name="stage")
    empty_context.register_device(
        stage
    )  # will register child devices incl stage-x-velocity

    motor = SimMotor(name="stage-x-velocity")
    caplog.set_level(logging.DEBUG)
    with pytest.raises(
        ValueError, match="Device name already registered: stage-x-velocity"
    ):
        empty_context.register_device(motor)


def load_device_managers_helper(
    empty_context: BlueskyContext, **managers: StaticDeviceManager
):
    """Run with_config function using one device manager for one module"""
    modules = {}
    for module_name, manager in managers.items():
        module = Mock(spec=ModuleType)
        module.devices = manager
        modules[module_name] = module
    env = Mock(spec=EnvironmentConfig)
    env.metadata = None
    env.sources = [DeviceManagerSource(module=name, mock=True) for name in modules]
    with patch("blueapi.core.context.import_module") as imp_mod:
        imp_mod.side_effect = lambda mod: modules[mod]
        empty_context.with_config(env)


def test_top_level_device_takes_precedence_one_device_manager(
    empty_context: BlueskyContext,
):
    stage = Stage(name="stage")
    motor = SimMotor(
        name="stage-x"
    )  # should take precedence over child device of stage which would also be "stage-x"
    # two-layer collision test:
    # 1. top level motor called 'stage-x' with child of stage (stage.x)
    # 2. child of motor (stage-x-velocity) with grandchild of stage (stage.x.velocity)

    load_device_managers_helper(
        empty_context,
        module_a=StaticDeviceManager(devices={"stage": stage, "stage-x": motor}),
    )

    assert empty_context.devices["stage-x"].device is motor
    assert empty_context.devices["stage-x"].parent is None
    assert empty_context.devices["stage-x-velocity"].device is motor.velocity
    assert empty_context.devices["stage-x-velocity"].device is not stage.x.velocity
    assert empty_context.devices["stage-y-velocity"].device is stage.y.velocity
    # child devices of stage that clash with motor children not registered under stage

    assert empty_context.devices.keys() == {
        "stage",
        "stage-x",
        "stage-y",
        "stage-x-velocity",
        "stage-x-acceleration_time",
        "stage-x-user_setpoint",
        "stage-y-position",
        "stage-y-velocity",
    }  # no stage-x.user_readback because readback is named 'stage-x'
    # (same as top level motor)


def test_top_level_device_takes_precedence_multiple_device_managers(
    empty_context: BlueskyContext,
):
    stage = Stage(name="stage")
    motor = SimMotor(
        name="stage-x"
    )  # should take precedence over child device of stage which would also be "stage-x"

    load_device_managers_helper(
        empty_context,
        module_a=StaticDeviceManager(devices={"stage": stage}),
        module_b=StaticDeviceManager(devices={"stage-x": motor}),
    )
    assert empty_context.devices["stage-x"].device is motor
    assert empty_context.devices["stage-x"].parent is None
    assert empty_context.devices["stage-x-velocity"].device is motor.velocity
    assert empty_context.devices["stage-x-velocity"].device is not stage.x.velocity
    assert empty_context.devices["stage-y-velocity"].device is stage.y.velocity


def test_top_level_device_name_collision_one_device_manager(
    empty_context: BlueskyContext,
):
    stage = Stage(name="stage")
    motor = SimMotor(
        name="stage"
    )  # name clash so should exit without registering any child devices

    with pytest.raises(ValueError, match="Device name already registered: stage"):
        load_device_managers_helper(
            empty_context,
            module_a=StaticDeviceManager(devices={"stage": stage, "motor": motor}),
        )

    assert empty_context.devices.keys() == {"stage"}
    assert empty_context.devices["stage"].children == {}  # no child devices


def test_top_level_device_name_collision_multiple_device_managers(
    empty_context: BlueskyContext,
):
    stage = Stage(name="stage")
    motor = SimMotor(
        name="stage"
    )  # name clash so should exit without registering any child devices

    with pytest.raises(ValueError, match="Device name already registered: stage"):
        load_device_managers_helper(
            empty_context,
            module_a=StaticDeviceManager(devices={"stage": stage}),
            module_b=StaticDeviceManager(devices={"stage-x": motor}),
        )

    assert empty_context.devices.keys() == {"stage"}
    assert empty_context.devices["stage"].children == {}  # no child devices


def test_no_name_collision_so_register_all_children(
    empty_context: BlueskyContext,
):  # positive test case
    stage = Stage(name="stage")
    motor = SimMotor(name="motor")

    load_device_managers_helper(
        empty_context,
        module_a=StaticDeviceManager(devices={"stage": stage}),
        module_b=StaticDeviceManager(devices={"motor": motor}),
    )

    assert empty_context.devices.keys() == {
        "stage",
        "motor",
        "stage-x",
        "stage-y",
        "motor-velocity",
        "motor-acceleration_time",
        "motor-user_setpoint",
        "stage-x-position",
        "stage-x-velocity",
        "stage-y-position",
        "stage-y-velocity",
    }

    assert empty_context.devices["stage-x-velocity"].device is stage.x.velocity
    assert empty_context.devices["motor-velocity"].device is motor.velocity


def test_nested_tree_structure_of_devices(empty_context: BlueskyContext):
    stage = Stage(name="stage")
    motor = SimMotor(name="motor")
    load_device_managers_helper(
        empty_context,
        module_a=StaticDeviceManager(devices={"stage": stage, "motor": motor}),
    )

    expected_tree = {
        "stage": BlueapiDevice(
            "stage",
            stage,
            children={
                "x": BlueapiDevice(
                    "stage-x",
                    stage.x,
                    children={
                        "position": BlueapiDevice("stage-x-position", stage.x.position),
                        "velocity": BlueapiDevice("stage-x-velocity", stage.x.velocity),
                    },
                ),
                "y": BlueapiDevice(
                    "stage-y",
                    stage.y,
                    children={
                        "position": BlueapiDevice("stage-y-position", stage.y.position),
                        "velocity": BlueapiDevice("stage-y-velocity", stage.y.velocity),
                    },
                ),
            },
        ),
        "motor": BlueapiDevice(
            "motor",
            motor,
            children={
                # same name as the motor, so only in tree, not in ctx.devices
                "user_readback": BlueapiDevice("motor", motor.user_readback),
                "velocity": BlueapiDevice("motor-velocity", motor.velocity),
                "acceleration_time": BlueapiDevice(
                    "motor-acceleration_time", motor.acceleration_time
                ),
                "user_setpoint": BlueapiDevice(
                    "motor-user_setpoint", motor.user_setpoint
                ),
            },
        ),
    }

    actual_tree = {
        name: wrapped_device
        for name, wrapped_device in empty_context.devices.items()
        if wrapped_device.parent is None
    }
    assert actual_tree == expected_tree
    assert (
        empty_context.devices["stage-x"] is empty_context.devices["stage"].children["x"]
    )  # check that devices are not duplicated in the tree, they are just
    # referenced from two places


def test_child_device_usable_as_plan_argument(empty_context: BlueskyContext):
    stage = Stage(name="stage")
    empty_context.register_device(stage)

    def move_plan(mov: Movable) -> MsgGenerator:
        yield from ()

    empty_context.register_plan(move_plan)
    model = empty_context.plans[move_plan.__name__].model

    position = stage.x.position
    assert model.model_validate({"mov": "stage-x-position"}).mov is position  # type: ignore
    assert model.model_validate({"mov": "stage.x.position"}).mov is position  # type: ignore


def test_with_device_manager_only_registers_top_level_devices(
    empty_context: BlueskyContext,
):
    import tests.unit_tests.core.fake_device_module as device_module

    empty_context.with_device_manager(device_module.devices)  # type: ignore - protocol uses Any to avoid dependency on dodal
    assert empty_context.devices.keys() == {
        "fake_motor_x",
        "fake_motor_y",
        "fake_motor_bundle_a",
        "fake_motor_bundle_b",
        "device_a",
    }
    assert (
        "device_a-motor" not in empty_context.devices.keys()
    )  # child device of device_a not registered


def test_add_failing_devices_from_module(
    caplog: LogCaptureFixture, empty_context: BlueskyContext
):
    import tests.unit_tests.core.fake_device_module_failing as device_module

    caplog.set_level(10)
    empty_context.with_device_manager(device_module.devices)  # type: ignore - protocol uses Any to avoid dependency on dodal
    logs = caplog.get_records("call")

    assert any("TimeoutError('FooBar')" in log.message for log in logs)
    assert len(empty_context.devices.keys()) == 0


@pytest.mark.parametrize(
    "addr", ["sim", "sim_det", "sim.user_setpoint", ["sim"], ["sim", "user_setpoint"]]
)
def test_lookup_device(devicey_context: BlueskyContext, addr: str | list[str]):
    device = devicey_context.find_device(addr)
    assert is_bluesky_compatible_device(device)


def test_lookup_nonexistent_device(devicey_context: BlueskyContext):
    assert devicey_context.find_device("foo") is None


def test_lookup_nonexistent_device_child(devicey_context: BlueskyContext):
    assert devicey_context.find_device("sim.foo") is None


def test_lookup_non_device(devicey_context: BlueskyContext):
    with pytest.raises(ValueError):
        devicey_context.find_device("sim.name")


def test_add_non_plan(empty_context: BlueskyContext):
    with pytest.raises(TypeError):
        empty_context.register_plan("not a plan")  # type: ignore


def test_add_non_device(empty_context: BlueskyContext):
    with pytest.raises(TypeError):
        empty_context.register_device("not a device")  # type: ignore


def test_add_devices_and_plans_from_modules_with_config(
    empty_context: BlueskyContext,
):
    empty_context.with_config(
        EnvironmentConfig(
            sources=[
                DeviceManagerSource(
                    module="tests.unit_tests.core.fake_device_module",
                ),
                PlanSource(
                    module="tests.unit_tests.core.fake_plan_module",
                ),
            ]
        )
    )
    assert_fake_device_module_registered(empty_context)
    assert EXPECTED_PLANS == empty_context.plans.keys()


def test_blueapi_version_present_in_metadata(empty_context: BlueskyContext):
    versions = empty_context.run_engine.md["versions"]
    assert versions["blueapi"] == __version__


def test_add_metadata_with_config(
    empty_context: BlueskyContext,
):
    empty_context.with_config(
        EnvironmentConfig(metadata=MetadataConfig(instrument="p46"))
    )
    metadata = [("instrument", "p46")]

    for md in metadata:
        assert md in empty_context.run_engine.md.items()


def test_function_spec_with_some_params(empty_context: BlueskyContext):
    spec = empty_context._type_spec_for_function(has_some_params)
    assert spec["foo"][0] is int
    assert spec["foo"][1].default == 42
    assert spec["bar"][0] is str
    assert spec["bar"][1].default == "bar"


def test_function_spec_with_optional_params(empty_context: BlueskyContext):
    spec = empty_context._type_spec_for_function(has_optional_parameter)
    types = get_type_hints(has_optional_parameter)
    arg_type = types.get("foo", Parameter.empty)

    _type = SkipJsonSchema[empty_context._convert_type(arg_type, False)]
    inner_type, *annotations = get_args(_type)
    assert spec["foo"][0] == inner_type
    assert spec["foo"][1].default_factory() is None  # type: ignore


def test_basic_type_conversion(empty_context: BlueskyContext):
    assert empty_context._convert_type(int) is int
    assert empty_context._convert_type(dict[str, int]) == dict[str, int]


def test_device_reference_cache(empty_context: BlueskyContext):
    assert empty_context._reference(Movable) is empty_context._reference(Movable)
    assert empty_context._reference(Movable) is not empty_context._reference(Readable)


def test_device_reference_cache_with_generics(empty_context: BlueskyContext):
    motor = Movable[float]
    assert empty_context._reference(motor) is empty_context._reference(motor)
    assert empty_context._reference(motor) is not empty_context._reference(Movable[int])
    assert empty_context._reference(motor) is not empty_context._reference(Movable)


def test_unregister_all_devices(devicey_context: BlueskyContext):
    assert len(devicey_context.devices) > 0
    devicey_context.unregister_all_devices()

    assert len(devicey_context.devices) == 0


def test_reference_type_conversion(empty_context: BlueskyContext):
    movable_ref: type = empty_context._reference(Movable)
    assert empty_context._convert_type(Movable) == movable_ref
    assert (
        empty_context._convert_type(dict[Movable, list[tuple[int, Movable]]])
        == dict[movable_ref, list[tuple[int, movable_ref]]]
    )


def test_generic_reference_type_conversion(empty_context: BlueskyContext):
    motor = Movable[float]
    motor_ref: type = empty_context._reference(motor)
    assert empty_context._convert_type(motor) == motor_ref
    assert (
        empty_context._convert_type(dict[motor, list[tuple[int, motor]]])
        == dict[motor_ref, list[tuple[int, motor_ref]]]
    )


def test_reference_type_conversion_union(empty_context: BlueskyContext):
    movable_ref: type = empty_context._reference(Movable)
    assert empty_context._convert_type(Movable) == movable_ref
    assert (
        empty_context._convert_type(Union[Movable, int]) == Union[movable_ref, int]  # noqa # type: ignore
    )


def test_reference_type_conversion_new_style_union(
    empty_context: BlueskyContext,
):
    movable_ref: type = empty_context._reference(Movable)
    assert empty_context._convert_type(Movable) == movable_ref
    assert empty_context._convert_type(Movable | int) == movable_ref | int


def test_reference_type_conversion_new_style_optional(
    empty_context: BlueskyContext,
):
    movable_ref: type = empty_context._reference(Movable)
    assert empty_context._convert_type(Movable) == movable_ref
    assert empty_context._convert_type(Movable | None) == movable_ref | None
    assert (
        empty_context._convert_type(Movable | None, no_default=False)
        == movable_ref | SkipJsonSchema[NoneType]
    )


def test_default_device_reference(empty_context: BlueskyContext):
    def default_movable(mov: Movable = inject("demo")) -> MsgGenerator:
        yield from ()

    spec = empty_context._type_spec_for_function(default_movable)
    movable_ref = empty_context._reference(Movable)
    assert spec["mov"][0] == movable_ref
    assert spec["mov"][1].default == "demo"


def test_generic_default_device_reference(empty_context: BlueskyContext):
    def default_movable(mov: Movable[float] = inject("demo")) -> MsgGenerator:
        yield from ()

    spec = empty_context._type_spec_for_function(default_movable)
    motor_ref = empty_context._reference(Movable[float])
    assert spec["mov"][0] == motor_ref
    assert spec["mov"][1].default == "demo"


class ConcreteStoppable(Stoppable):
    """Concrete implementation of a Bluesky protocol"""

    @property
    def name(self) -> str:
        return "Concrete"

    def stop(self, *, success: bool = True):
        pass


def test_concrete_type_conversion(empty_context: BlueskyContext):
    stoppable_ref = empty_context._reference(ConcreteStoppable)
    assert empty_context._convert_type(ConcreteStoppable) == stoppable_ref


def test_concrete_method_annotation(empty_context: BlueskyContext):
    stoppable_ref = empty_context._reference(ConcreteStoppable)

    def demo(named: ConcreteStoppable): ...

    spec = empty_context._type_spec_for_function(demo)
    assert spec["named"][0] is stoppable_ref
    assert spec["named"][1].default_factory is None


class PlainDevice(Device):
    """Class that extends Device without any additional protocols"""


def test_device_without_protocol_annotation(empty_context: BlueskyContext):
    dev_ref = empty_context._reference(PlainDevice)

    def demo_plan(dev: PlainDevice) -> MsgGenerator:
        yield from []

    spec = empty_context._type_spec_for_function(demo_plan)
    assert spec["dev"][0] is dev_ref


def test_str_default(empty_context: BlueskyContext, sim_motor: Motor, alt_motor: Motor):
    movable_ref = empty_context._reference(Movable)
    empty_context.register_device(sim_motor)
    empty_context.register_plan(has_default_reference)

    spec = empty_context._type_spec_for_function(has_default_reference)
    assert spec["m"][0] is movable_ref
    assert spec["m"][1].default == SIM_MOTOR_NAME

    assert has_default_reference.__name__ in empty_context.plans
    model = empty_context.plans[has_default_reference.__name__].model
    adapter = TypeAdapter(model)
    assert adapter.validate_python({}).m is sim_motor  # type: ignore
    empty_context.register_device(alt_motor)
    assert adapter.validate_python({"m": ALT_MOTOR_NAME}).m is alt_motor  # type: ignore


def test_nested_str_default(
    empty_context: BlueskyContext, sim_motor: Motor, alt_motor: Motor
):
    movable_ref = empty_context._reference(Movable)
    empty_context.register_device(sim_motor)
    empty_context.register_plan(has_default_nested_reference)

    spec = empty_context._type_spec_for_function(has_default_nested_reference)
    assert spec["m"][0] == list[movable_ref]
    assert spec["m"][1].default == [SIM_MOTOR_NAME]

    assert has_default_nested_reference.__name__ in empty_context.plans
    model = empty_context.plans[has_default_nested_reference.__name__].model
    adapter = TypeAdapter(model)

    assert adapter.validate_python({}).m == [sim_motor]  # type: ignore
    empty_context.register_device(alt_motor)
    assert adapter.validate_python({"m": [ALT_MOTOR_NAME]}).m == [alt_motor]  # type: ignore


def test_plan_models_not_auto_camelcased(empty_context: BlueskyContext):
    def a_plan(foo_bar: int, baz: str) -> MsgGenerator:
        if False:
            yield

    empty_context.register_plan(a_plan)
    with pytest.raises(ValidationError):
        empty_context.plans[a_plan.__name__].model(fooBar=1, baz="test")


def test_generic_bounds_with_generic_base():
    class Base[T]:
        pass

    class Derived(Base[int]):
        pass

    derived_instance = Derived()
    assert generic_bounds(derived_instance, Base) == (int,)  # type: ignore


def test_generic_bounds_with_multiple_bases():
    class Base1[T]:
        pass

    class Base2:
        pass

    class Derived(Base1[int], Base2):
        pass

    derived_instance = Derived()
    assert generic_bounds(derived_instance, Base1) == (int,)  # type: ignore
    assert generic_bounds(derived_instance, Base2) == ()  #  type: ignore


def test_generic_bounds_with_no_bases():
    class Base:
        pass

    class Derived:
        pass

    derived_instance = Derived()
    assert generic_bounds(derived_instance, Base) == ()  # type: ignore


class CustomClass: ...


class GenericClass[T]: ...


@dataclass
class OuterClass:
    class InnerClass: ...


qualified_name_test_data = [
    (int, "int"),
    (float, "float"),
    (str, "str"),
    (list[GenericClass], "list"),
    (list[int], "list"),
    (dict[str, int], "dict"),
    (CustomClass, "core.test_context.CustomClass"),
    (TypeVar("T"), "Any"),
    (GenericClass, "core.test_context.GenericClass"),
    (OuterClass.InnerClass, "core.test_context.OuterClass.InnerClass"),
]


@pytest.mark.parametrize("type,expected", qualified_name_test_data)
def test_qualified_name_with_types(type: type, expected: str):
    assert qualified_name(type) == expected


def test_optional_arg_generated_schema(
    empty_context: BlueskyContext,
):
    def demo_plan(foo: int | None = None) -> MsgGenerator:
        yield from ()

    empty_context.register_plan(demo_plan)
    schema = empty_context.plans["demo_plan"].model.model_json_schema()
    assert schema["properties"] == {
        "foo": {"title": "Foo", "type": "integer"},
    }
    assert "foo" not in schema.get("required", [])


def test_overloaded_arg_generated_schema(
    empty_context: BlueskyContext,
):
    def demo_plan(foo: int | str) -> MsgGenerator:
        yield from ()

    empty_context.register_plan(demo_plan)
    schema = empty_context.plans["demo_plan"].model.model_json_schema()
    assert schema["properties"] == {
        "foo": {"title": "Foo", "anyOf": [{"type": "integer"}, {"type": "string"}]}
    }
    assert "foo" in schema.get("required", [])


def test_optional_overloaded_arg_generated_schema(
    empty_context: BlueskyContext,
):
    def demo_plan(foo: int | str | None = None) -> MsgGenerator:
        yield from ()

    empty_context.register_plan(demo_plan)
    schema = empty_context.plans["demo_plan"].model.model_json_schema()
    assert schema["properties"] == {
        "foo": {"title": "Foo", "anyOf": [{"type": "integer"}, {"type": "string"}]}
    }
    assert "foo" not in schema.get("required", [])


def test_explicit_none_arg_generated_schema(
    empty_context: BlueskyContext,
):
    def demo_plan(foo: int | None) -> MsgGenerator:
        yield from ()

    empty_context.register_plan(demo_plan)
    schema = empty_context.plans["demo_plan"].model.model_json_schema()
    assert schema["properties"] == {
        "foo": {
            "title": "Foo",
            "anyOf": [{"type": "integer"}, {"type": "null"}],
        }
    }
    assert "foo" in schema.get("required", [])


@dataclass
class StaticDeviceManager:
    devices: dict[str, Any] = field(default_factory=dict)
    build_errors: dict[str, Exception] = field(default_factory=dict)
    connection_errors: dict[str, Exception] = field(default_factory=dict)

    def build_and_connect(
        self,
        *,
        mock: bool = False,
        timeout: float | None = None,
        fixtures: dict[str, Any] | None = None,
    ) -> DeviceConnectResult:
        return self


def test_empty_device_manager(empty_context: BlueskyContext):
    sdm = StaticDeviceManager()
    empty_context.with_device_manager(sdm)

    assert empty_context.devices == {}


def test_single_device_manager(empty_context: BlueskyContext):
    foo = Device(name="foo")
    sdm = StaticDeviceManager(devices={"foo": foo})
    empty_context.with_device_manager(sdm)

    assert empty_context.devices == {"foo": BlueapiDevice("foo", foo)}


def test_device_manager_build_error(empty_context: BlueskyContext):
    exc = ValueError("broken foo")
    sdm = StaticDeviceManager(build_errors={"foo": exc})
    res = empty_context.with_device_manager(sdm)

    assert empty_context.devices == {}
    assert res[1] == {"foo": exc}


def test_device_manager_connection_error(empty_context: BlueskyContext):
    exc = ValueError("broken foo")
    sdm = StaticDeviceManager(connection_errors={"foo": exc})
    res = empty_context.with_device_manager(sdm)

    assert empty_context.devices == {}
    assert res[1] == {"foo": exc}


def test_device_manager_errors_are_combined(empty_context: BlueskyContext):
    exc1 = ValueError("broken foo")
    exc2 = ValueError("disconnected bar")
    sdm = StaticDeviceManager(
        build_errors={"foo": exc1}, connection_errors={"bar": exc2}
    )
    res = empty_context.with_device_manager(sdm)

    assert empty_context.devices == {}
    assert res[1] == {"foo": exc1, "bar": exc2}


def test_mock_passed_to_device_manager(empty_context: BlueskyContext):
    dm = MagicMock(spec=DeviceManager)
    bc = dm.build_and_connect.return_value
    bc.devices = {}
    bc.build_errors = {}
    bc.connection_errors = {}
    empty_context.with_device_manager(dm, mock=True)

    dm.build_and_connect.assert_called_once_with(mock=True, fixtures={})


def test_path_provider_passed_to_device_manager(empty_context: BlueskyContext):
    dm = MagicMock(spec=DeviceManager)
    bc = dm.build_and_connect.return_value
    bc.devices = {}
    bc.build_errors = {}
    bc.connection_errors = {}
    pp = Mock(spec=PathProvider)
    empty_context.path_provider = pp
    empty_context.with_device_manager(dm)

    dm.build_and_connect.assert_called_once_with(
        mock=False, fixtures={"path_provider": pp}
    )


def test_device_manager_environment_source(empty_context: BlueskyContext):
    foo = Device(name="foo")
    stm = StaticDeviceManager(devices={"foo": foo})
    dev_mod = Mock(spec=ModuleType)
    dev_mod.devices = stm
    env = Mock(spec=EnvironmentConfig)
    env.metadata = None
    env.models = []
    env.sources = [DeviceManagerSource(module="foo.bar", mock=True)]
    with patch("blueapi.core.context.import_module") as imp_mod:
        imp_mod.side_effect = lambda mod: dev_mod if mod == "foo.bar" else None
        empty_context.with_config(env)
    assert empty_context.devices == {"foo": BlueapiDevice("foo", foo)}


def test_non_device_manager_errors(empty_context: BlueskyContext):
    dev_mod = Mock(spec=ModuleType, name="dev_mod")
    dev_mod.devices = "not-a-device-manager"
    env = Mock(spec=EnvironmentConfig)
    env.metadata = None
    env.models = []
    env.sources = [DeviceManagerSource(module="foo.bar", mock=True)]
    with patch("blueapi.core.context.import_module") as imp_mod:
        imp_mod.side_effect = lambda mod: dev_mod if mod == "foo.bar" else None
        with pytest.raises(ValueError, match="not a device manager"):
            empty_context.with_config(env)


def test_setup_without_tiled_not_makes_tiled_inserter():
    config = TiledConfig(enabled=False)
    context = BlueskyContext(
        ApplicationConfig(
            tiled=config,
            env=EnvironmentConfig(metadata=MetadataConfig(instrument="ixx")),
        )
    )
    assert context.tiled_conf is None


def test_setup_default_not_makes_tiled_inserter():
    context = BlueskyContext(ApplicationConfig())
    assert context.tiled_conf is None


@pytest.mark.parametrize("api_key", [None, "foo"])
def test_setup_with_tiled_makes_tiled_inserter(api_key: str | None):
    config = TiledConfig(enabled=True, authentication=api_key)
    context = BlueskyContext(
        ApplicationConfig(
            tiled=config,
            env=EnvironmentConfig(metadata=MetadataConfig(instrument="ixx")),
        )
    )
    assert context.tiled_conf == config


@pytest.mark.parametrize("api_key", [None, "foo"])
def test_must_have_instrument_set_for_tiled(api_key: str | None):
    config = TiledConfig(enabled=True, authentication=api_key)
    with pytest.raises(InvalidConfigError):
        BlueskyContext(
            ApplicationConfig(tiled=config, env=EnvironmentConfig(metadata=None))
        )


def test_must_have_oidc_config_for_tiled():
    config = TiledConfig(enabled=True, authentication=ServiceAccount())
    with pytest.raises(
        InvalidConfigError,
        match="Tiled has been configured but oidc configuration is missing",
    ):
        BlueskyContext(
            ApplicationConfig(
                tiled=config,
                env=EnvironmentConfig(metadata=MetadataConfig(instrument="ixx")),
                oidc=None,
            )
        )


def test_token_url_set_for_tiled(
    mock_authn_server: responses.RequestsMock, oidc_config: OIDCConfig
):
    config = TiledConfig(enabled=True, authentication=ServiceAccount())

    context = BlueskyContext(
        ApplicationConfig(
            tiled=config,
            env=EnvironmentConfig(metadata=MetadataConfig(instrument="ixx")),
            oidc=oidc_config,
        )
    )
    assert context.tiled_conf.authentication.token_url == oidc_config.token_endpoint  # type:ignore


class SomeModel(BaseModel):
    value: int


def test_models_are_not_allowed_by_default(empty_context: BlueskyContext):
    from ophyd_async.core import TriggerInfo

    empty_context.with_config(
        EnvironmentConfig(sources=[PlanSource(module="dodal.plans")])
    )
    empty_context.register_plan(has_no_params)

    assert not empty_context.is_allowed_model(SomeModel)
    assert not empty_context.is_allowed_model(TriggerInfo)


def test_allowing_a_module_allows_models_in_submodules(
    empty_context: BlueskyContext,
):
    from ophyd_async.core import TriggerInfo

    # TriggerInfo is defined in ophyd_async.core._detector
    empty_context.allow_models("ophyd_async.core")

    assert empty_context.is_allowed_model(TriggerInfo)


def test_allowing_a_module_does_not_allow_sibling_modules(
    empty_context: BlueskyContext,
):
    from ophyd_async.core import TriggerInfo

    empty_context.allow_models("ophyd_async.core._signal")
    empty_context.allow_models("ophyd_async.core._device")

    assert not empty_context.is_allowed_model(TriggerInfo)


@dataclass
class SomeDataclass:
    value: int


def test_dataclasses_can_be_allowed(empty_context: BlueskyContext):
    assert not empty_context.is_allowed_model(SomeDataclass)
    empty_context.allow_models(f"{__name__}.SomeDataclass")
    assert empty_context.is_allowed_model(SomeDataclass)
    assert not empty_context.is_allowed_model(SomeModel)


def test_dataclasses_in_allowed_modules_are_allowed(empty_context: BlueskyContext):
    empty_context.allow_models(__name__)
    assert empty_context.is_allowed_model(SomeDataclass)


def test_allowing_a_class_allows_only_that_class(empty_context: BlueskyContext):
    from ophyd_async.core import TriggerInfo

    class SubTriggerInfo(TriggerInfo):
        pass

    empty_context.allow_models("ophyd_async.core.TriggerInfo")

    assert empty_context.is_allowed_model(TriggerInfo)
    assert not empty_context.is_allowed_model(SubTriggerInfo)
    assert not empty_context.is_allowed_model(SomeModel)


def test_models_can_be_allowed_from_config(empty_context: BlueskyContext):
    from ophyd_async.core import TriggerInfo

    empty_context.with_config(EnvironmentConfig(models=[__name__]))

    assert empty_context.is_allowed_model(SomeModel)
    assert not empty_context.is_allowed_model(TriggerInfo)


@pytest.mark.parametrize(
    "path",
    [
        f"{__name__}.has_no_params",  # not a model
        f"{__name__}.DoesNotExist",
        "ophyd_async.core.SignalR",  # not a model
        "not_a_real_module",  # no parent module to look a class up in
    ],
)
def test_allowing_something_that_is_not_a_model_fails(
    empty_context: BlueskyContext, path: str
):
    with pytest.raises(ValueError, match="neither a module nor a pydantic model"):
        empty_context.allow_models(path)


def test_allowing_a_missing_module_fails(empty_context: BlueskyContext):
    with pytest.raises(ModuleNotFoundError):
        empty_context.allow_models("not_a_real_package.models")


def test_non_models_are_not_allowed(empty_context: BlueskyContext):
    empty_context.allow_models(__name__)
    assert not empty_context.is_allowed_model(SomeConfigurable)
    assert not empty_context.is_allowed_model(int)
    assert not empty_context.is_allowed_model("not a type")  # type: ignore[arg-type]


def test_settings_models_are_not_allowed(empty_context: BlueskyContext):
    from pydantic_settings import BaseSettings

    class Settings(BaseSettings):
        pass

    empty_context.allow_models(__name__)
    empty_context.allow_models("pydantic_settings")

    assert not empty_context.is_allowed_model(Settings)
