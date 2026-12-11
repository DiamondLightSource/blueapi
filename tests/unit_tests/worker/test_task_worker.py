import dataclasses
import itertools
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from queue import Full
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pydantic
import pytest
from bluesky.protocols import Movable, Readable, Status
from bluesky.utils import MsgGenerator
from dodal.common import inject
from observability_utils.tracing import (
    JsonObjectSpanExporter,
    asserting_span_exporter,
)
from ophyd_async.core import AsyncStatus, TriggerInfo

from blueapi.config import DeviceManagerSource, EnvironmentConfig, PlanSource
from blueapi.core import BlueskyContext, EventStream
from blueapi.core.bluesky_types import DataEvent
from blueapi.service.model import PlanModel
from blueapi.utils.base_model import BlueapiBaseModel
from blueapi.utils.type_tagging import encode_value
from blueapi.worker import (
    Task,
    TaskStatus,
    TaskWorker,
    TrackableTask,
    WorkerAlreadyStartedError,
    WorkerBusyError,
    WorkerEvent,
    WorkerState,
)
from blueapi.worker.event import TaskResult, TaskStatusEnum
from blueapi.worker.task import TaskParameterError

_SIMPLE_TASK = Task(name="sleep", params={"time": 0.0})
_LONG_TASK = Task(name="sleep", params={"time": 1.0})
_INDEFINITE_TASK = Task(
    name="set_absolute",
    params={"movable": "fake_device", "value": 4.0},
)
_FAILING_TASK = Task(name="failing_plan", params={})
_TASK_WITH_METADATA = Task(
    name="sleep",
    params={"time": 0.0},
    metadata={
        "foo": "bar",
        "baz": 0,
    },
)


class FakeDevice(Movable[float]):
    event: threading.Event

    def __init__(self, name: str = "fake_device") -> None:
        self.event = threading.Event()
        self.name = name

    def set(self, value: float) -> Status:
        def when_done(_: Status):
            self.event.clear()

        async def wait_for_event():
            self.event.wait()

        stat = AsyncStatus(wait_for_event())

        stat.add_callback(when_done)

        return stat


def failing_plan() -> MsgGenerator:
    raise KeyError("I failed")


@dataclasses.dataclass
class ComplexReturn:
    foo: int
    bar: list[str]


class ModelReturn(pydantic.BaseModel):
    foo: int
    bar: list[str]


class Unreturnable:
    def __init__(self, foo: int, bar: list[str]):
        self.foo = foo
        self.bar = bar


@pytest.fixture
def fake_device() -> FakeDevice:
    return FakeDevice()


@pytest.fixture
def second_fake_device() -> FakeDevice:
    return FakeDevice("second_fake_device")


@pytest.fixture
def context(fake_device: FakeDevice, second_fake_device: FakeDevice) -> BlueskyContext:
    ctx = BlueskyContext()
    ctx_config = EnvironmentConfig(
        sources=[
            PlanSource(module="dodal.plans"),
            PlanSource(module="dodal.plan_stubs.wrapped"),
        ]
    )
    ctx_config.sources.append(DeviceManagerSource(module="devices"))
    ctx.register_plan(failing_plan)
    ctx.register_device(fake_device)
    ctx.register_device(second_fake_device)
    ctx.with_config(ctx_config)
    return ctx


@pytest.fixture
def context_without_devices() -> BlueskyContext:
    ctx = BlueskyContext()
    ctx_config = EnvironmentConfig(
        sources=[
            PlanSource(module="dodal.plans"),
            PlanSource(module="dodal.plan_stubs.wrapped"),
        ]
    )
    ctx_config.sources.append(DeviceManagerSource(module="devices"))
    ctx.with_config(ctx_config)
    return ctx


@pytest.fixture
def inert_worker(context: BlueskyContext) -> TaskWorker:
    return TaskWorker(context, start_stop_timeout=2.0)


@pytest.fixture
def worker(inert_worker: TaskWorker) -> Iterable[TaskWorker]:
    inert_worker.start()
    yield inert_worker
    inert_worker.stop()


def test_stop_doesnt_hang(inert_worker: TaskWorker) -> None:
    inert_worker.start()
    inert_worker.stop()


def test_stop_is_idempotent_if_worker_not_started(inert_worker: TaskWorker) -> None:
    inert_worker.stop()


def test_multi_stop(inert_worker: TaskWorker) -> None:
    inert_worker.start()
    inert_worker.stop()
    inert_worker.stop()


def test_restart(inert_worker: TaskWorker) -> None:
    inert_worker.start()
    inert_worker.stop()
    inert_worker.start()
    inert_worker.stop()


def test_multi_start(inert_worker: TaskWorker) -> None:
    inert_worker.start()
    with pytest.raises(WorkerAlreadyStartedError):
        inert_worker.start()
    inert_worker.stop()


def test_submit_task(
    worker: TaskWorker,
) -> None:
    assert worker.get_tasks() == []
    task_id = worker.submit_task(_SIMPLE_TASK)
    assert worker.get_tasks() == [
        TrackableTask.model_construct(task_id=task_id, task=_SIMPLE_TASK)
    ]


def test_submit_multiple_tasks(worker: TaskWorker) -> None:
    assert worker.get_tasks() == []
    task_id_1 = worker.submit_task(_SIMPLE_TASK)
    assert worker.get_tasks() == [
        TrackableTask.model_construct(task_id=task_id_1, task=_SIMPLE_TASK)
    ]
    task_id_2 = worker.submit_task(_LONG_TASK)
    assert worker.get_tasks() == [
        TrackableTask.model_construct(task_id=task_id_1, task=_SIMPLE_TASK),
        TrackableTask.model_construct(task_id=task_id_2, task=_LONG_TASK),
    ]


def test_stop_with_task_pending(inert_worker: TaskWorker) -> None:
    inert_worker.start()
    inert_worker.submit_task(_SIMPLE_TASK)
    inert_worker.stop()


def test_restart_leaves_task_pending(worker: TaskWorker) -> None:
    task_id = worker.submit_task(_SIMPLE_TASK)
    assert worker.get_tasks() == [
        TrackableTask.model_construct(task_id=task_id, task=_SIMPLE_TASK)
    ]
    worker.stop()
    worker.start()
    assert worker.get_tasks() == [
        TrackableTask.model_construct(task_id=task_id, task=_SIMPLE_TASK)
    ]


def test_submit_before_start_pending(inert_worker: TaskWorker) -> None:
    task_id = inert_worker.submit_task(_SIMPLE_TASK)
    inert_worker.start()
    assert inert_worker.get_tasks() == [
        TrackableTask.model_construct(task_id=task_id, task=_SIMPLE_TASK)
    ]
    inert_worker.stop()
    assert inert_worker.get_tasks() == [
        TrackableTask.model_construct(task_id=task_id, task=_SIMPLE_TASK)
    ]


def test_clear_task(worker: TaskWorker) -> None:
    task_id = worker.submit_task(_SIMPLE_TASK)
    assert worker.get_tasks() == [
        TrackableTask.model_construct(task_id=task_id, task=_SIMPLE_TASK)
    ]
    assert worker.clear_task(task_id)
    assert worker.get_tasks() == []


def test_clear_nonexistent_task(worker: TaskWorker) -> None:
    with pytest.raises(KeyError):
        worker.clear_task("foo")


def test_does_not_allow_simultaneous_running_tasks(
    worker: TaskWorker,
    fake_device: FakeDevice,
) -> None:
    task_ids = [
        worker.submit_task(_INDEFINITE_TASK),
        worker.submit_task(_INDEFINITE_TASK),
    ]
    with pytest.raises(WorkerBusyError):
        for task_id in task_ids:
            worker.begin_task(task_id)
    fake_device.event.set()


def test_begin_task_blocks_until_current_task_set(worker: TaskWorker) -> None:
    task_id = worker.submit_task(_SIMPLE_TASK)
    assert worker.get_active_task() is None
    worker.begin_task(task_id)
    active_task = worker.get_active_task()
    assert active_task is not None
    assert active_task.task == _SIMPLE_TASK


@patch("blueapi.worker.task_worker.plan_tag_filter_context")
@patch("blueapi.worker.task_worker.TaskWorker._submit_trackable_task")
def test_begin_task_uses_plan_name_filter(
    submit_trackable_task_mock: Mock, filter_mock: Mock, inert_worker: TaskWorker
) -> None:
    task_id = inert_worker.submit_task(_SIMPLE_TASK)
    inert_worker.begin_task(task_id)
    filter_mock.assert_called_once()


@pytest.mark.parametrize(
    "result,serial,type_name",
    [
        (None, None, "NoneType"),
        (42, 42, "int"),
        ("helloWorld", "helloWorld", "str"),
        (ComplexReturn(34, ["foo"]), {"foo": 34, "bar": ["foo"]}, "ComplexReturn"),
        (
            ModelReturn(foo=42, bar=["helloWorld"]),
            {"foo": 42, "bar": ["helloWorld"]},
            "ModelReturn",
        ),
        (Unreturnable(17, ["fizzbuzz"]), None, "Unreturnable"),
    ],
)
def test_plan_result_serialized(
    worker: TaskWorker, result: Any, serial: Any, type_name: str
):
    def result_plan() -> MsgGenerator:
        yield from []
        return result

    worker._ctx.register_plan(result_plan)
    task_id = worker.submit_task(Task(name="result_plan"))
    events = begin_task_and_wait_until_complete(worker, task_id)
    ts = events[-1].task_status
    assert ts is not None
    assert ts.result == TaskResult(result=serial, type=type_name)

    assert ts.model_dump()["result"] == {
        "outcome": "success",
        "result": serial,
        "type": type_name,
    }


def test_plan_failure_recorded_in_active_task(worker: TaskWorker) -> None:
    task_id = worker.submit_task(_FAILING_TASK)
    events_future: Future[list[WorkerEvent]] = take_events(
        worker.worker_events,
        lambda event: event.task_status is not None and event.task_status.task_failed,
    )
    worker.begin_task(task_id)
    events = events_future.result(timeout=5.0)
    assert events[-1].task_status is not None
    assert events[-1].task_status.task_failed
    assert events[-1].errors == ["'I failed'"]

    active_task = worker.get_active_task()
    assert active_task is not None
    assert active_task.errors == ["'I failed'"]


def test_task_not_run_twice(worker: TaskWorker) -> None:
    task_id = worker.submit_task(_SIMPLE_TASK)
    events_future: Future[list[WorkerEvent]] = take_events(
        worker.worker_events,
        lambda event: event.task_status is not None and event.task_status.task_complete,
    )
    worker.begin_task(task_id)
    events_future.result(timeout=5.0)

    with pytest.raises(KeyError):
        worker.begin_task(task_id)


@pytest.mark.parametrize("num_runs", [0, 1, 2])
def test_produces_worker_events(worker: TaskWorker, num_runs: int) -> None:
    task_ids = [worker.submit_task(_SIMPLE_TASK) for _ in range(num_runs)]
    event_sequences = [_sleep_events(task_id) for task_id in task_ids]

    for task_id, events in zip(task_ids, event_sequences, strict=False):
        assert_run_produces_worker_events(events, worker, task_id)


def _sleep_events(task_id: str) -> list[WorkerEvent]:
    return [
        WorkerEvent(
            state=WorkerState.RUNNING,
            task_status=TaskStatus(
                task_id=task_id,
                task_complete=False,
                task_failed=False,
                result=None,
            ),
            errors=[],
            warnings=[],
        ),
        WorkerEvent(
            state=WorkerState.IDLE,
            task_status=TaskStatus(
                task_id=task_id,
                task_complete=False,
                task_failed=False,
                result=None,
            ),
            errors=[],
            warnings=[],
        ),
        WorkerEvent(
            state=WorkerState.IDLE,
            task_status=TaskStatus(
                task_id=task_id,
                task_complete=True,
                task_failed=False,
                result=TaskResult.from_result(None),
            ),
            errors=[],
            warnings=[],
        ),
    ]


@patch("queue.Queue.put_nowait")
def test_full_queue_raises(put_nowait: MagicMock, worker: TaskWorker):
    def raise_full(item):
        raise Full()

    put_nowait.side_effect = raise_full
    task = worker.submit_task(_SIMPLE_TASK)
    with pytest.raises(WorkerBusyError):
        worker.begin_task(task)


def test_metadata_passed_to_context(context: BlueskyContext):
    context.run_engine = Mock()
    context.run_engine.md = {}
    _TASK_WITH_METADATA.do_task(context)
    for metadata in [("foo", "bar"), ("baz", 0)]:
        assert metadata in context.run_engine.md.items()


#
# Worker helpers
#


def assert_run_produces_worker_events(
    expected_events: list[WorkerEvent],
    worker: TaskWorker,
    task_id: str,
) -> None:
    assert begin_task_and_wait_until_complete(worker, task_id) == expected_events


def begin_task_and_wait_until_complete(
    worker: TaskWorker,
    task_id: str,
    timeout: float = 5.0,
) -> list[WorkerEvent]:
    events: Future[list[WorkerEvent]] = take_events(
        worker.worker_events,
        lambda event: event.is_complete(),
    )

    worker.begin_task(task_id)
    return events.result(timeout=timeout)


#
# Event stream helpers
#


def test_worker_and_data_events_produce_in_order(worker: TaskWorker) -> None:
    assert_running_count_plan_produces_ordered_worker_and_data_events(
        [
            WorkerEvent(
                state=WorkerState.RUNNING,
                task_status=TaskStatus(
                    task_id="count",
                    task_complete=False,
                    task_failed=False,
                    result=None,
                ),
                errors=[],
                warnings=[],
            ),
            DataEvent(name="start", doc={}, task_id="0000-1111"),
            DataEvent(name="descriptor", doc={}, task_id="0000-1111"),
            DataEvent(name="event", doc={}, task_id="0000-1111"),
            DataEvent(name="stop", doc={}, task_id="0000-1111"),
            WorkerEvent(
                state=WorkerState.IDLE,
                task_status=TaskStatus(
                    task_id="count",
                    task_complete=False,
                    task_failed=False,
                    result=None,
                ),
                errors=[],
                warnings=[],
            ),
            WorkerEvent(
                state=WorkerState.IDLE,
                task_status=TaskStatus(
                    task_id="count",
                    task_complete=True,
                    task_failed=False,
                    result=TaskResult.from_result(None),
                ),
                errors=[],
                warnings=[],
            ),
        ],
        worker,
    )


def assert_running_count_plan_produces_ordered_worker_and_data_events(
    expected_events: list[WorkerEvent | DataEvent],
    worker: TaskWorker,
    task: Task | None = None,
    timeout: float = 5.0,
) -> None:
    default_task = Task(name="count", params={"detectors": ["motor"], "num": 1})
    task = task or default_task

    event_streams: list[EventStream[Any, int]] = [
        worker.data_events,
        worker.worker_events,
    ]

    count = itertools.count()
    events: Future[list[Any]] = take_events_from_streams(
        event_streams,
        lambda _: next(count) >= len(expected_events) - 1,
    )

    task_id = worker.submit_task(task)
    worker.begin_task(task_id)
    results = events.result(timeout=timeout)

    for actual, expected in itertools.zip_longest(results, expected_events):
        if isinstance(expected, WorkerEvent):
            if expected.task_status:
                expected.task_status.task_id = task_id
            assert actual == expected
        elif isinstance(expected, DataEvent):
            assert isinstance(actual, DataEvent)
            assert actual.name == expected.name


def take_n_events[E](
    stream: EventStream[E, Any],
    num: int,
) -> Future[list[E]]:
    count = itertools.count()
    return take_events(stream, lambda _: next(count) >= num)


def take_events[E](
    stream: EventStream[E, Any],
    cutoff_predicate: Callable[[E], bool],
) -> Future[list[E]]:
    events: list[E] = []
    future: Future[list[E]] = Future()

    def on_event(event: E) -> None:
        events.append(event)
        if cutoff_predicate(event):
            future.set_result(events)

    sub = stream.subscribe(on_event)
    future.add_done_callback(lambda _: stream.unsubscribe(sub))
    return future


def take_events_from_streams(
    streams: list[EventStream[Any, int]],
    cutoff_predicate: Callable[[Any], bool],
) -> Future[list[Any]]:
    """Returns a collated list of futures for events in numerous event streams.

    The support for generic and algebraic types doesn't appear to extend to
    taking an arbitrary list of concrete types with single but differing
    generic arguments while also maintaining the generality of the argument
    types.

    The type for streams will be any combination of event streams each of a
    given event type, where the event type is generic:

    List[
        Union[
            EventStream[WorkerEvent, int],
            EventStream[DataEvent, int],
            EventStream[ProgressEvent, int]
        ]
    ]

    """
    events: list[Any] = []
    future: Future[list[Any]] = Future()

    def on_event(event: Any) -> None:
        print(event)
        events.append(event)
        if cutoff_predicate(event):
            future.set_result(events)

    for stream in streams:
        sub = stream.subscribe(on_event)

        def callback(unused: Future[list[Any]], stream=stream, sub=sub):
            stream.unsubscribe(sub)

        future.add_done_callback(callback)
    return future


@pytest.mark.parametrize(
    "status, expected_task_ids",
    [
        (TaskStatusEnum.RUNNING, ["task1"]),
        (TaskStatusEnum.PENDING, ["task2"]),
        (TaskStatusEnum.COMPLETE, ["task3"]),
    ],
)
def test_get_tasks(worker: TaskWorker, status, expected_task_ids):
    worker._pending_tasks = {
        "task1": TrackableTask(
            task_id="task1",
            task=Task(
                name="set_absolute", params={"movable": "fake_device", "value": 4.0}
            ),
            is_complete=False,
            is_pending=False,
        ),
        "task2": TrackableTask(
            task_id="task2",
            task=Task(
                name="set_absolute", params={"movable": "fake_device", "value": 4.0}
            ),
            is_complete=False,
            is_pending=True,
        ),
    }
    worker._completed_tasks = {
        "task3": TrackableTask(
            task_id="task3",
            task=Task(
                name="set_absolute", params={"movable": "fake_device", "value": 4.0}
            ),
            is_complete=True,
            is_pending=False,
        ),
    }

    result = worker.get_tasks(status)
    result_ids = [task.task_id for task in result]

    assert result_ids == expected_task_ids


def test_submitting_completed_task_fails(worker: TaskWorker):
    with pytest.raises(ValueError):
        worker._submit_trackable_task(
            TrackableTask(
                task_id="task1", task=_SIMPLE_TASK, is_complete=True, is_pending=False
            )
        )


def test_start_span_ok(
    exporter: JsonObjectSpanExporter, inert_worker: TaskWorker
) -> None:
    with asserting_span_exporter(exporter, "start"):
        inert_worker.start()
    inert_worker.stop()


def test_stop_span_ok(
    exporter: JsonObjectSpanExporter, inert_worker: TaskWorker
) -> None:
    inert_worker.start()
    with asserting_span_exporter(exporter, "stop"):
        inert_worker.stop()


def test_submit_task_span_ok(
    exporter: JsonObjectSpanExporter,
    worker: TaskWorker,
) -> None:
    assert worker.get_tasks() == []
    with asserting_span_exporter(exporter, "submit_task", "task.name", "task.params"):
        worker.submit_task(_SIMPLE_TASK)


def test_clear_task_span_ok(
    exporter: JsonObjectSpanExporter, worker: TaskWorker
) -> None:
    with pytest.raises(KeyError):
        with asserting_span_exporter(exporter, "clear_task", "task_id"):
            worker.clear_task("foo")


def test_begin_task_span_ok(
    exporter: JsonObjectSpanExporter, worker: TaskWorker
) -> None:
    task_id = worker.submit_task(_SIMPLE_TASK)
    with asserting_span_exporter(exporter, "begin_task", "task_id"):
        worker.begin_task(task_id)


def test_injected_devices_are_found(
    fake_device: FakeDevice,
    context: BlueskyContext,
):
    def injected_device_plan(
        dev: FakeDevice = inject(fake_device.name),
    ) -> MsgGenerator:
        yield from ()

    context.register_plan(injected_device_plan)
    _, params = Task(name="injected_device_plan").prepare_params(context)
    assert params["dev"] == fake_device


def test_injected_devices_plan_model(
    fake_device: FakeDevice,
    context: BlueskyContext,
):
    def injected_device_plan(
        dev: FakeDevice = inject(fake_device.name),
    ) -> MsgGenerator:
        yield from ()

    context.register_plan(injected_device_plan)
    plan = context.plans["injected_device_plan"]
    PlanModel.from_plan(plan)


def test_missing_injected_devices_fail_early(
    context: BlueskyContext,
):
    def missing_injection(dev: FakeDevice = inject("does_not_exist")) -> MsgGenerator:
        yield from ()

    context.register_plan(missing_injection)
    with pytest.raises(ValueError, match="Device does_not_exist cannot be found"):
        Task(name="missing_injection").prepare_params(context)


def test_invalid_injected_devices_fail_early(
    context: BlueskyContext,
):
    def invalid_injection(dev: Readable = inject("fake_device")) -> MsgGenerator:
        yield from ()

    context.register_plan(invalid_injection)
    with pytest.raises(
        ValueError,
        match=(
            r"Device fake_device \(test_task_worker.FakeDevice\) "
            "is not of type bluesky.protocols.Readable"
        ),
    ):
        Task(name="invalid_injection").prepare_params(context)


@patch("blueapi.worker.task_worker.plan_tag_filter_context")
def test_worker_uses_plan_tag_filter_context(
    mock_context: Mock, inert_worker: TaskWorker
):
    task = TrackableTask(task_id="0", task=_SIMPLE_TASK)
    inert_worker._task_channel.put_nowait(task)
    inert_worker._pending_tasks["0"] = task
    mock_context.assert_not_called()
    inert_worker._cycle()
    mock_context.assert_called_once()


@patch("blueapi.worker.task_worker.LOGGER")
def test_cycle_without_otel_context(mock_logger: Mock, inert_worker: TaskWorker):
    task = TrackableTask(task_id="0", task=_SIMPLE_TASK)
    inert_worker._task_channel.put_nowait(task)
    inert_worker._pending_tasks["0"] = task

    inert_worker._cycle()
    assert inert_worker._current_task_otel_context is None
    # Bad way to tell that this branch has been run, but I can't think of a better way
    # Have to set these values to match output
    task.is_complete = False
    task.is_pending = True
    mock_logger.info.assert_called_with(
        "Task ran successfully - returned: %s", None, extra={"task_id": "0"}
    )


class MyComposite(BlueapiBaseModel):
    fake_device: FakeDevice
    second_fake_device: FakeDevice

    model_config = {"arbitrary_types_allowed": True}


@pydantic.dataclasses.dataclass(config={"arbitrary_types_allowed": True})
class MyPydanticDataClassComposite:
    fake_device: FakeDevice
    second_fake_device: FakeDevice


@dataclasses.dataclass()
class MyStandardDataClassComposite:
    fake_device: FakeDevice
    second_fake_device: FakeDevice


def injected_device_plan(composite: MyComposite = inject("")) -> MsgGenerator:
    yield from ()


def injected_dataclass_device_plan(
    composite: MyPydanticDataClassComposite = inject(""),
) -> MsgGenerator:
    yield from ()


def injected_standard_dataclass_device_plan(
    composite: MyStandardDataClassComposite = inject(""),
) -> MsgGenerator:
    yield from ()


def test_injected_composite_devices_are_found(
    fake_device: FakeDevice,
    second_fake_device: FakeDevice,
    context: BlueskyContext,
):
    context.register_plan(injected_device_plan)
    _, params = Task(name="injected_device_plan").prepare_params(context)
    assert params["composite"].fake_device == fake_device
    assert params["composite"].second_fake_device == second_fake_device


def test_injected_composite_devices_plan_model(
    fake_device: FakeDevice,
    second_fake_device: FakeDevice,
    context: BlueskyContext,
):
    context.register_plan(injected_device_plan)
    plan = context.plans["injected_device_plan"]
    PlanModel.from_plan(plan)


def test_injected_composite_with_pydantic_dataclass(
    context: BlueskyContext,
    fake_device: FakeDevice,
    second_fake_device: FakeDevice,
):
    context.register_plan(injected_dataclass_device_plan)
    _, params = Task(name="injected_dataclass_device_plan").prepare_params(context)
    assert params["composite"].fake_device == fake_device
    assert params["composite"].second_fake_device == second_fake_device


def test_injected_composite_with_standard_dataclass(
    context: BlueskyContext,
    fake_device: FakeDevice,
    second_fake_device: FakeDevice,
):
    context.register_plan(injected_standard_dataclass_device_plan)
    _, params = Task(name="injected_standard_dataclass_device_plan").prepare_params(
        context
    )
    assert params["composite"].fake_device == fake_device
    assert params["composite"].second_fake_device == second_fake_device


def test_plan_module_with_composite_devices_can_be_loaded_before_device_module(
    context_without_devices: BlueskyContext,
    fake_device: FakeDevice,
    second_fake_device: FakeDevice,
):
    context_without_devices.register_plan(injected_device_plan)
    context_without_devices.register_device(fake_device)
    context_without_devices.register_device(second_fake_device)
    _, params = Task(name="injected_device_plan").prepare_params(
        context_without_devices
    )
    assert params["composite"].fake_device == fake_device
    assert params["composite"].second_fake_device == second_fake_device


@pytest.mark.parametrize(
    "plan_result,task_result,type_name",
    (
        (Unreturnable(foo=1, bar=[]), None, "Unreturnable"),
        ((Unreturnable(foo=2, bar=[]),), None, "tuple"),
        (ComplexReturn(foo=3, bar=["a"]), {"foo": 3, "bar": ["a"]}, "ComplexReturn"),
        ((ComplexReturn(foo=4, bar=["b"]),), [{"foo": 4, "bar": ["b"]}], "tuple"),
        (ModelReturn(foo=5, bar=["c"]), {"foo": 5, "bar": ["c"]}, "ModelReturn"),
        ((ModelReturn(foo=6, bar=["d"]),), [{"foo": 6, "bar": ["d"]}], "tuple"),
        (42, 42, "int"),
        ((1, 2), [1, 2], "tuple"),
    ),
)
def test_task_result_serialization(plan_result, task_result, type_name):
    res = TaskResult.from_result(plan_result)
    assert res.result == task_result
    assert res.type == type_name


@pytest.mark.parametrize(
    "status,complete",
    [
        (None, False),
        (
            TaskStatus(
                task_id="foo", result=None, task_complete=False, task_failed=False
            ),
            False,
        ),
        (
            TaskStatus(
                task_id="foo", result=None, task_complete=True, task_failed=False
            ),
            True,
        ),
    ],
)
def test_worker_event_complete(status: TaskStatus | None, complete: bool):
    event = WorkerEvent(
        state=WorkerState.IDLE, task_status=status
    )  # state is not used in check
    assert event.is_complete() == complete


def test_worker_event_task_id():
    event = WorkerEvent(
        state=WorkerState.RUNNING,
        task_status=TaskStatus(
            task_id="foo", result=None, task_complete=False, task_failed=False
        ),
    )
    assert event.task_id == "foo"


def test_worker_event_no_task_id():
    event = WorkerEvent(state=WorkerState.IDLE, task_status=None)
    assert event.task_id is None


def test_task_worker_passes_positional_args(
    context: BlueskyContext,
) -> None:
    def positional_plan(value: int) -> MsgGenerator:
        yield from ()

    context.register_plan(positional_plan)

    task = Task(name="positional_plan", args=[42])
    args, kwargs = task.prepare_params(context)

    assert args == [42]
    assert kwargs == {}


def test_task_worker_passes_multiple_positional_args(
    context: BlueskyContext,
) -> None:
    def positional_plan(first: int, second: int) -> MsgGenerator:
        yield from ()

    context.register_plan(positional_plan)
    task = Task(name="positional_plan", args=[1, 2])
    args, kwargs = task.prepare_params(context)

    assert args == [1, 2]
    assert kwargs == {}


def test_task_worker_passes_positional_and_keyword_args(
    context: BlueskyContext,
) -> None:
    def mixed_plan(
        first: int,
        second: int,
        *,
        third: int,
    ) -> MsgGenerator:
        yield from ()

    context.register_plan(mixed_plan)
    task = Task(
        name="mixed_plan",
        args=[1, 2],
        params={"third": 3},
    )
    args, kwargs = task.prepare_params(context)
    assert args == [1, 2]
    assert kwargs == {"third": 3}


def test_task_worker_resolves_positional_device(
    context: BlueskyContext,
    fake_device: FakeDevice,
) -> None:
    def positional_device_plan(device: FakeDevice) -> MsgGenerator:
        yield from ()

    context.register_plan(positional_device_plan)

    task = Task(name="positional_device_plan", args=[fake_device.name])
    args, kwargs = task.prepare_params(context)
    assert args == [fake_device]
    assert kwargs == {}


def test_positional_only_plan(fake_device: FakeDevice) -> None:
    def positional_only_plan(val: int, /, device: FakeDevice) -> MsgGenerator:
        yield from ()

    context = BlueskyContext()
    context.register_device(fake_device)
    context.register_plan(positional_only_plan)

    task = Task(
        name="positional_only_plan",
        args=[1],
        params={"device": fake_device.name},
    )

    args, kwargs = task.prepare_params(context)
    assert args == [1]
    assert kwargs == {"device": fake_device}


def test_var_positional_plan(fake_device: FakeDevice) -> None:
    def positional_device_plan(val: int, *device: FakeDevice) -> MsgGenerator:
        yield from ()

    context = BlueskyContext()
    context.register_device(fake_device)
    context.register_plan(positional_device_plan)

    task = Task(
        name="positional_device_plan",
        args=[1, fake_device.name, fake_device.name],
    )
    args, kwargs = task.prepare_params(context)
    assert args == [1, fake_device, fake_device]
    assert kwargs == {}


def test_positional_only_and_var_positional_plan(
    fake_device: FakeDevice,
) -> None:
    def positional_device_plan(val: int, /, *device: FakeDevice) -> MsgGenerator:
        yield from ()

    context = BlueskyContext()
    context.register_device(fake_device)
    context.register_plan(positional_device_plan)

    task = Task(
        name="positional_device_plan",
        args=[1, fake_device.name, fake_device.name],
    )

    args, kwargs = task.prepare_params(context)
    assert args == [1, fake_device, fake_device]
    assert kwargs == {}


def test_var_keyword_plan(fake_device: FakeDevice) -> None:
    def keyword_device_plan(val: int, **devices: FakeDevice) -> MsgGenerator:
        yield from ()

    context = BlueskyContext()
    context.register_device(fake_device)
    context.register_plan(keyword_device_plan)

    task = Task(
        name="keyword_device_plan",
        args=[1],
        params={"first": fake_device.name, "second": fake_device.name},
    )
    args, kwargs = task.prepare_params(context)
    assert args == [1]
    assert kwargs == {"first": fake_device, "second": fake_device}


def test_positional_only_and_var_keyword_plan(
    fake_device: FakeDevice,
) -> None:
    def positional_only_plan(val: int, /, **devices: FakeDevice) -> MsgGenerator:
        yield from ()

    context = BlueskyContext()
    context.register_device(fake_device)
    context.register_plan(positional_only_plan)

    task = Task(
        name="positional_only_plan",
        args=[1],
        params={"first": fake_device.name, "second": fake_device.name},
    )
    args, kwargs = task.prepare_params(context)
    assert args == [1]
    assert kwargs == {"first": fake_device, "second": fake_device}


def test_arg_in_args_and_kwargs():
    def positionals(one: int, two: int) -> MsgGenerator:
        yield from []

    context = BlueskyContext()
    context.register_plan(positionals)

    task = Task(name="positionals", args=[1], params={"one": 2})
    with pytest.raises(TaskParameterError, match="Invalid arguments to plan") as tpe:
        task.prepare_params(context)

    assert tpe.value.errors[0]["msg"] == "multiple values for argument 'one'"


@pytest.mark.parametrize(
    "extra_args",
    [[], [2], [2, 3]],
    ids=["no_extra_args", "one_extra_arg", "two_extra_args"],
)
@pytest.mark.parametrize(
    "keyword_only_params",
    [{}, {"group": "test"}, {"wait": True}, {"group": "test", "wait": True}],
    ids=["no_keyword_only_params", "with_group", "with_wait", "with_group_and_wait"],
)
@pytest.mark.parametrize(
    "variadic_kwargs",
    [{}, {"custom": "value"}, {"custom": "value", "another": 42}],
    ids=["no_variadic_kwargs", "one_variadic_kwarg", "two_variadic_kwargs"],
)
def test_plan_args_with_keyword_only_params_and_variadic_kwargs(
    fake_device: FakeDevice,
    extra_args: list[int],
    keyword_only_params: dict[str, Any],
    variadic_kwargs: dict[str, Any],
):
    def args_with_keyword_only_params_and_variadic_kwargs(
        obj: FakeDevice,
        *args: Any,
        group: str | None = None,
        wait: bool = False,
        **kwargs: Any,
    ) -> MsgGenerator:
        yield from []

    context = BlueskyContext()
    context.register_plan(args_with_keyword_only_params_and_variadic_kwargs)
    context.register_device(fake_device)

    task = Task(
        name="args_with_keyword_only_params_and_variadic_kwargs",
        args=[fake_device.name, 1, *extra_args],
        params={**keyword_only_params, **variadic_kwargs},
    )
    prepared_args, prepared_kwargs = task.prepare_params(context)

    expected_args = [fake_device, 1, *extra_args]
    expected_kwargs = {
        "group": None,  # Defaults supplied by schema from registering plan.
        "wait": False,  # Defaults supplied by schema from registering plan.
        **keyword_only_params,
        **variadic_kwargs,
    }
    assert prepared_args == expected_args
    assert prepared_kwargs == expected_kwargs


def test_string_default_is_not_treated_as_device_injection():
    def plan_with_default_str(arg: str = "primary") -> MsgGenerator:
        yield from []

    primary = FakeDevice("primary")
    context = BlueskyContext()
    context.register_device(primary)
    context.register_plan(plan_with_default_str)

    task = Task(name="plan_with_default_str")

    args, kwargs = task.prepare_params(context)
    assert args == []
    # Defaults provided by plan. Checking that device with same name is not added
    # by mistake as the default plan value. The kwargs is provided by pydantic model
    # from schema.
    assert kwargs == {"arg": "primary"}


class GenericPlanArgs(pydantic.BaseModel):
    value1: int


class SpecialisedPlanArgs[T](GenericPlanArgs):
    value2: T


def plan_with_model(val: SpecialisedPlanArgs) -> MsgGenerator:
    yield from ()


def plan_using_base_model(val: GenericPlanArgs) -> MsgGenerator:
    yield from ()


def plan_with_generic_model[T](val: T) -> MsgGenerator:
    yield from ()


@pytest.fixture
def allowed_models_context(context: BlueskyContext) -> BlueskyContext:
    context.allow_models(__name__)
    return context


@pytest.mark.parametrize(
    "plan", [plan_with_model, plan_using_base_model, plan_with_generic_model]
)
def test_tagged_plan_args_are_converted_back_to_specialised_model(
    allowed_models_context: BlueskyContext, plan: Callable[..., MsgGenerator]
) -> None:
    allowed_models_context.register_plan(plan)
    model = SpecialisedPlanArgs[str](value1=1, value2="test")

    task = Task(name=plan.__name__, params={"val": encode_value(model)})
    _, kwargs = task.prepare_params(allowed_models_context)

    assert type(kwargs["val"]) is SpecialisedPlanArgs[str]
    assert kwargs["val"] == model


def test_tagged_positional_plan_args_are_converted_back_to_specialised_model(
    allowed_models_context: BlueskyContext,
) -> None:
    allowed_models_context.register_plan(plan_using_base_model)
    model = SpecialisedPlanArgs[str](value1=1, value2="test")

    task = Task(name="plan_using_base_model", args=[encode_value(model)])
    args, _ = task.prepare_params(allowed_models_context)

    assert type(args[0]) is SpecialisedPlanArgs[str]


def test_untagged_plan_args_still_use_plan_annotations(
    allowed_models_context: BlueskyContext,
) -> None:
    allowed_models_context.register_plan(plan_using_base_model)
    allowed_models_context.register_plan(plan_with_generic_model)

    base_task = Task(name="plan_using_base_model", params={"val": {"value1": 1}})
    generic_task = Task(name="plan_with_generic_model", params={"val": {"value1": 1}})

    assert base_task.prepare_params(allowed_models_context)[1] == {
        "val": GenericPlanArgs(value1=1)
    }
    assert generic_task.prepare_params(allowed_models_context)[1] == {
        "val": {"value1": 1}
    }


def test_tagged_model_must_still_match_plan_annotation(
    allowed_models_context: BlueskyContext,
) -> None:
    allowed_models_context.register_plan(plan_using_base_model)
    task = Task(
        name="plan_using_base_model",
        params={"val": encode_value(ModelReturn(foo=1, bar=[]))},
    )

    with pytest.raises(TaskParameterError):
        task.prepare_params(allowed_models_context)


def test_tagged_model_that_is_not_allowed_is_not_rebuilt(
    context: BlueskyContext,
) -> None:
    context.register_plan(plan_with_generic_model)
    model = SpecialisedPlanArgs[str](value1=1, value2="test")

    task = Task(name="plan_with_generic_model", params={"val": encode_value(model)})

    assert task.prepare_params(context)[1] == {"val": {"value1": 1, "value2": "test"}}


class ModelDevice(Movable[GenericPlanArgs]):
    def __init__(self) -> None:
        self.name = "model_device"
        self.value: GenericPlanArgs | None = None

    def set(self, value: GenericPlanArgs) -> Status:
        async def set_value():
            self.value = value

        return AsyncStatus(set_value())


def test_generic_set_plan_passes_model_to_device(
    allowed_models_context: BlueskyContext,
) -> None:
    device = ModelDevice()
    allowed_models_context.register_device(device)
    model = SpecialisedPlanArgs[str](value1=1, value2="test")

    task = Task(
        name="set_absolute",
        params={"movable": "model_device", "value": encode_value(model)},
    )
    task.do_task(allowed_models_context)

    assert type(device.value) is SpecialisedPlanArgs[str]
    assert device.value == model


def plan_with_any(val: Any) -> MsgGenerator:
    yield from ()


def test_tagged_models_from_allowed_third_party_module_are_rebuilt(
    context: BlueskyContext,
) -> None:
    context.allow_models("ophyd_async.core")
    context.register_plan(plan_with_any)
    trigger_info = TriggerInfo(number_of_events=3, livetime=0.1)

    task = Task(name="plan_with_any", params={"val": encode_value(trigger_info)})
    _, kwargs = task.prepare_params(context)

    assert kwargs["val"] == trigger_info


@dataclasses.dataclass
class BaseDataclassArgs:
    value1: int


@dataclasses.dataclass
class SpecialisedDataclassArgs(BaseDataclassArgs):
    value2: str


def plan_using_base_dataclass(val: BaseDataclassArgs) -> MsgGenerator:
    yield from ()


@pytest.mark.parametrize("plan", [plan_using_base_dataclass, plan_with_any])
def test_tagged_dataclass_plan_args_are_converted_back_to_specialised_dataclass(
    allowed_models_context: BlueskyContext, plan: Callable[..., MsgGenerator]
) -> None:
    allowed_models_context.register_plan(plan)
    value = SpecialisedDataclassArgs(value1=1, value2="test")

    task = Task(name=plan.__name__, params={"val": encode_value(value)})
    _, kwargs = task.prepare_params(allowed_models_context)

    assert type(kwargs["val"]) is SpecialisedDataclassArgs
    assert kwargs["val"] == value
