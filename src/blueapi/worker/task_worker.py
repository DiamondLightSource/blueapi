import logging
import uuid
from collections.abc import Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from queue import Full, Queue
from threading import Condition, Event, Lock, RLock
from typing import Any

from bluesky._vendor.super_state_machine.errors import TransitionError
from bluesky.protocols import Status
from bluesky.run_engine import RunEngineResult
from bluesky.utils import RunEngineInterrupted
from observability_utils.tracing import (
    add_span_attributes,
    get_tracer,
    setup_tracing,
    start_as_current_span,
)
from opentelemetry.context import Context, get_current
from opentelemetry.trace import SpanKind
from pydantic import Field, computed_field, model_validator

from blueapi.core import (
    OTLP_EXPORT_ENABLED,
    BlueskyContext,
    DataEvent,
    EventPublisher,
    EventStream,
    WatchableStatus,
)
from blueapi.core.bluesky_event_loop import configure_bluesky_event_loop
from blueapi.log import plan_tag_filter_context
from blueapi.utils.base_model import BlueapiBaseModel
from blueapi.utils.thread_exception import handle_all_exceptions

from .event import (
    ProgressEvent,
    RawRunEngineState,
    StatusView,
    TaskError,
    TaskResult,
    TaskStatus,
    TaskStatusEnum,
    WorkerEvent,
    WorkerState,
)
from .task import Task
from .worker_errors import WorkerAlreadyStartedError, WorkerBusyError

LOGGER = logging.getLogger(__name__)

TRACER = get_tracer("task_worker")
""" Initialise a Tracer for this module provided by the app's global TracerProvider. """

DEFAULT_START_STOP_TIMEOUT: float = 30.0
WORKER_THREAD_STATE = "worker thread state"
STOPPED_WHILE_PAUSED = "Worker is stopping while the task was paused"


class TrackableTask(BlueapiBaseModel):
    """
    A representation of a task that the worker recognizes
    """

    task_id: str
    task: Task
    is_pending: bool = True
    errors: list[str] = Field(default_factory=list)
    outcome: TaskResult | TaskError | None = None

    @computed_field
    @property
    def is_complete(self) -> bool:
        """Whether the task has finished: a paused task has no outcome yet"""
        return self.outcome is not None

    @model_validator(mode="before")
    @classmethod
    def remove_complete(cls, values: Any) -> Any:
        # is_complete is derived from outcome but is included when a task is
        # serialized, so ignore it when one is read back in
        if isinstance(values, dict) and "is_complete" in values:
            values = {k: v for k, v in values.items() if k != "is_complete"}
        return values

    def set_result(self, result: Any):
        self.outcome = TaskResult.from_result(result)

    def set_exception(self, err: Exception):
        self.outcome = TaskError.from_exception(err)


class TaskWorker:
    """
    Worker wrapping BlueskyContext that can work in its own thread/process

    Args:
        ctx: Context to work with
        stop_timeout: If the worker is told to stop, number of seconds to wait for
            graceful shutdown before raising an exception. Defaults to 30.0.
    """

    _ctx: BlueskyContext
    _start_stop_timeout: float

    _pending_tasks: dict[str, TrackableTask]
    _completed_tasks: dict[str, TrackableTask]

    _state: WorkerState
    _errors: list[str]
    _warnings: list[str]

    # The queue is actually a channel between 2 threads
    # most programming languages have a separate abstraction for this
    # but Python reuses Queue
    # So it's not used as a standard queue,
    # but as a box in which to put the "current" task and nothing else
    # So the calling thread can only ever submit one plan at a time.
    # Requests to resume or cancel a paused task go through the same box, so the
    # worker thread is the only thread that ever runs a plan.

    _task_channel: Queue  # type: ignore
    _current: TrackableTask | None
    _status_lock: RLock
    # Notified when a task finishes, for callers waiting on that to happen
    _task_finished: Condition
    # Held while a caller records a request to cancel the task (and asks the
    # RunEngine to pause so it can be cancelled), and while the worker thread
    # decides whether a task has paused or finished, so neither acts on the
    # other's half-finished work. Never taken in _on_state_change: the RunEngine
    # calls that from inside request_pause, abort and stop.
    _interrupt_lock: Lock
    _abort_request: "AbortSignal | None"
    _resume_request: "ResumeSignal | None"
    _status_snapshot: dict[str, StatusView]
    _completed_statuses: set[str]
    _worker_events: EventPublisher[WorkerEvent]
    _progress_events: EventPublisher[ProgressEvent]
    _data_events: EventPublisher[DataEvent]
    _started: Event
    _stopping: Event
    _stopped: Event
    _current_task_otel_context: Context | None

    def __init__(
        self,
        ctx: BlueskyContext,
        start_stop_timeout: float = DEFAULT_START_STOP_TIMEOUT,
        broadcast_statuses: bool = True,
    ) -> None:
        self._ctx = ctx
        self._start_stop_timeout = start_stop_timeout

        self._pending_tasks = {}
        self._completed_tasks = {}

        assert ctx.run_engine.state is not None, "RunEngine state is not set"
        state: RawRunEngineState = str(ctx.run_engine.state)
        self._state = WorkerState.from_bluesky_state(state)
        self._errors = []
        self._warnings = []
        self._task_channel = Queue(maxsize=1)
        self._current = None
        self._worker_events = EventPublisher()
        self._progress_events = EventPublisher()
        self._data_events = EventPublisher()
        self._status_lock = RLock()
        self._task_finished = Condition()
        self._interrupt_lock = Lock()
        self._abort_request = None
        self._resume_request = None
        self._status_snapshot = {}
        self._completed_statuses = set()
        self._started = Event()
        self._stopping = Event()
        self._stopped = Event()
        self._stopped.set()
        self._broadcast_statuses = broadcast_statuses
        self._current_task_otel_context = None
        setup_tracing("BlueAPIWorker", OTLP_EXPORT_ENABLED)

    @start_as_current_span(TRACER, "task_id")
    def clear_task(self, task_id: str) -> str:
        """
        Remove a task from the worker
        Args:
            task_id: The ID of the task to be removed
        Returns:
            task_id of the removed task
        """
        pending = self._pending_tasks.pop(task_id, None)
        task = pending or self._completed_tasks.pop(task_id)
        return task.task_id

    @start_as_current_span(TRACER)
    def cancel_active_task(
        self,
        failure: bool = False,
        reason: str | None = None,
    ) -> str:
        """
        Remove the currently active task from the worker if there is one.
        Blocks until the task has finished and its outcome has been recorded.
        Args:
            failure: Flag cancellation as error
            reason: Reason for cancellation
        Returns:
            The task_id of the active task
        """
        current = self._active_task()
        if current is None:
            # We only allow this method to be called if a Plan is active
            raise TransitionError("Attempted to cancel while no active Task")

        reason = reason or ("Task aborted" if failure else "Task stopped")
        add_span_attributes({"Task aborted" if failure else "Task stopped": reason})

        with self._interrupt_lock:
            request = self._abort_request_for(current)
            if request is None:
                request = AbortSignal(current.task_id, failure, reason)
                self._abort_request = request
            # else it is already being cancelled: the first request decides how
            paused = self._ctx.run_engine.state == "paused"
            if not paused:
                # The worker thread is busy running the plan: pause it, and the
                # worker thread aborts or stops it once it has. Aborting a running
                # plan from this thread instead can leave the RunEngine stuck if it
                # is part way through pausing.
                self._pause_to_cancel()

        if paused:
            # The worker thread is idle (or about to be): tell it to cancel the task
            self._current_task_otel_context = get_current()
            self._send_to_worker(request)

        self._wait_until_finished(current)
        return current.task_id

    def _pause_to_cancel(self) -> None:
        try:
            self._ctx.run_engine.request_pause(defer=False)
        except TransitionError:
            # Already pausing, or idle because the plan has just finished: either
            # way the worker thread acts on the request when the RunEngine returns
            LOGGER.debug("RunEngine could not be paused to cancel the task")

    def _interrupt_run_engine(self, request: "AbortSignal") -> None:
        # Only ever called on the worker thread, with the RunEngine paused: the
        # RunEngine runs the plan's clean up on the thread that aborts or stops it
        try:
            if request.failure:
                self._ctx.run_engine.abort(reason=request.reason)
            else:
                self._ctx.run_engine.stop()
        except TransitionError:
            LOGGER.info("RunEngine was no longer paused, nothing to interrupt")

    def _send_to_worker(self, signal: "ResumeSignal | AbortSignal") -> None:
        # Must not hold a lock: the worker thread may need it to empty the channel
        try:
            self._task_channel.put(signal, timeout=self._start_stop_timeout)
        except Full as f:
            raise TimeoutError(
                f"Worker did not accept {type(signal).__name__} within "
                f"{self._start_stop_timeout} seconds"
            ) from f

    def _wait_until_finished(self, task: TrackableTask) -> None:
        # Wait for the worker thread to record the outcome, not just for the
        # RunEngine to go idle, so the caller sees the task's final state
        with self._task_finished:
            if not self._task_finished.wait_for(
                lambda: task.is_complete, timeout=self._start_stop_timeout
            ):
                raise TimeoutError(
                    f"Task {task.task_id} did not finish within "
                    f"{self._start_stop_timeout} seconds"
                )

    def _active_task(self) -> TrackableTask | None:
        """The task that has started but not finished: running or paused"""
        current = self._current
        if current is not None and not current.is_complete:
            return current
        return None

    def _abort_request_for(self, task: TrackableTask) -> "AbortSignal | None":
        # Call with _interrupt_lock held
        request = self._abort_request
        if request is not None and request.task_id == task.task_id:
            return request
        return None

    @start_as_current_span(TRACER, "task_id")
    def get_task_by_id(self, task_id: str) -> TrackableTask | None:
        """
        Returns a task matching the task ID supplied,
        if the worker knows of it.
        Args:
            task_id: The ID of the task
        Returns:
            Optional[TrackableTask[T]]: The task matching the ID,
                None if the task ID is unknown to the worker.
        """
        current = self._current
        if current is not None and current.task_id == task_id:
            return current
        return self._pending_tasks.get(task_id, None) or self._completed_tasks[task_id]

    @start_as_current_span(TRACER)
    def get_tasks(self, status: TaskStatusEnum | None = None) -> list[TrackableTask]:
        """
        Retrieve a list of tasks based on their status.
        Args:
           status Optional[TaskStatusEnum]: The status to filter tasks by.
           If status is None return all tasks.
        Returns:
          list[TrackableTask]: A list of tasks that match the given status.
        """
        # A task leaves _pending_tasks when it starts, and is only in
        # _completed_tasks once it has an outcome. In between it is only _current.
        active = self._active_task()
        running = [active] if active is not None else []
        if status == TaskStatusEnum.RUNNING:
            # Includes a paused task: it has started and not yet finished
            return running
        elif status == TaskStatusEnum.PENDING:
            return [task for task in self._pending_tasks.values() if task.is_pending]
        elif status == TaskStatusEnum.COMPLETE:
            return list(self._completed_tasks.values())
        elif status is None:
            return (
                list(self._pending_tasks.values())
                + running
                + list(self._completed_tasks.values())
            )
        return []

    @start_as_current_span(TRACER)
    def get_active_task(self) -> TrackableTask | None:
        """
        Returns the task the worker is currently running
        Returns:
            Optional[TrackableTask[Task]]: The current task,
                None if the worker is idle.
        """
        current = self._current
        if current is not None:
            add_span_attributes({"Active Task": current.task_id})
        return current

    @start_as_current_span(TRACER, "task_id")
    def begin_task(self, task_id: str) -> None:
        """
        Trigger a pending task. Will fail if the worker is busy.
        Args:
            task_id: The ID of the task to be triggered
        Throws:
            KeyError: If the task ID does not exist
        """
        task = self._pending_tasks.get(task_id)
        if task is None:
            raise KeyError(f"No pending task with ID {task_id}")
        else:
            with plan_tag_filter_context(task.task.name, LOGGER):
                self._submit_trackable_task(task)

    @start_as_current_span(TRACER, "task.name", "task.params")
    def submit_task(self, task: Task) -> str:
        """
        Submit a task to be run on begin_task
        Args:
            task: A description of the task
        Returns:
            str: A unique ID to refer to this task
        """
        task.prepare_params(self._ctx)  # Will raise if parameters are invalid
        task_id: str = str(uuid.uuid4())
        task.metadata["blueapi_task_id"] = task_id
        add_span_attributes({"TaskId": task_id})
        trackable_task = TrackableTask(task_id=task_id, task=task)
        self._pending_tasks[task_id] = trackable_task
        return task_id

    @start_as_current_span(
        TRACER,
        "trackable_task.task_id",
        "trackable_task.task.name",
        "trackable_task.task.params",
    )
    def _submit_trackable_task(self, trackable_task: TrackableTask) -> None:
        if self.state is not WorkerState.IDLE:
            raise WorkerBusyError(f"Worker is in state {self.state}")

        if trackable_task.is_complete:
            raise ValueError("Task has already been run")

        task_started = Event()

        def mark_task_as_started(event: WorkerEvent) -> None:
            if (
                event.task_status is not None
                and event.task_status.task_id == trackable_task.task_id
            ):
                task_started.set()

        LOGGER.info(f"Submitting: {trackable_task}")
        sub = self.worker_events.subscribe(mark_task_as_started)
        try:
            self._current_task_otel_context = get_current()
            """ Cache the current trace context as the one for this task id """
            self._task_channel.put_nowait(trackable_task)
            task_started.wait(timeout=5.0)
            if not task_started.is_set():
                raise TimeoutError("Failed to start plan within timeout")
        except Full as f:
            LOGGER.error("Cannot submit task while another is running")
            raise WorkerBusyError("Cannot submit task while another is running") from f
        finally:
            self.worker_events.unsubscribe(sub)

    @start_as_current_span(TRACER)
    def start(self) -> None:
        """
        Start worker in a new thread. Does not block, configures the bluesky
        event loop in the new thread.
        """
        if self._started.is_set():
            raise WorkerAlreadyStartedError("Worker is already running")
        self._wait_until_stopped()
        run_worker_in_own_thread(self)
        self._wait_until_started()

    @start_as_current_span(TRACER)
    def stop(self) -> None:
        """
        Command the worker to gracefully stop. Blocks until it has shut down.
        """
        LOGGER.info("Attempting to stop worker")

        # If the worker has not yet started there is nothing to do.
        if self._started.is_set():
            self._task_channel.put(KillSignal())
        else:
            LOGGER.info("Stopping worker: nothing to do")
        self._wait_until_stopped()
        add_span_attributes({WORKER_THREAD_STATE: "STOPPED"})
        LOGGER.info("Stopped")

    @start_as_current_span(TRACER)
    def _wait_until_started(self) -> None:
        if not self._started.wait(timeout=self._start_stop_timeout):
            raise TimeoutError(
                f"Worker did not start within {self._start_stop_timeout} seconds"
            )

    @start_as_current_span(TRACER)
    def _wait_until_stopped(self) -> None:
        if not self._stopped.wait(timeout=self._start_stop_timeout):
            raise TimeoutError(
                f"Worker did not stop within {self._start_stop_timeout} seconds"
            )

    @property
    def state(self) -> WorkerState:
        """
        :return: state of the worker
        """
        return self._state

    @start_as_current_span(TRACER)
    def run(self) -> None:
        """
        Run all tasks that are submitted to the worker. Blocks thread.
        """
        LOGGER.info("Worker starting")
        self._ctx.run_engine.state_hook = self._on_state_change  # type: ignore
        subs = self._ctx.run_engine.subscribe(self._on_document)
        if self._broadcast_statuses:
            self._ctx.run_engine.waiting_hook = self._waiting_hook  # type: ignore

        self._stopped.clear()
        self._started.set()
        while not self._stopping.is_set():
            self._cycle_with_error_handling()
        self._started.clear()
        self._stopping.clear()
        self._stopped.set()
        self._ctx.run_engine.unsubscribe(subs)

    @start_as_current_span(TRACER, "defer")
    def pause(self, defer=False):
        """
        Command the worker to pause.

        Args:
            defer: Optional, if true wait till next checkpoint
        """
        LOGGER.info("Requesting to pause the worker")
        self._ctx.run_engine.request_pause(defer)

    @start_as_current_span(TRACER)
    def resume(self):
        """
        Command the worker to resume a paused task. Blocks until the worker has
        resumed it (not until it finishes), or found there is nothing to resume.
        """
        LOGGER.info("Requesting to resume the worker")
        with self._interrupt_lock:
            if self._ctx.run_engine.state != "paused":
                LOGGER.info("Worker is not paused, nothing to resume")
                return
            request = self._resume_request
            if request is None or request.handled.is_set():
                request = ResumeSignal()
                self._resume_request = request
                send = True
            else:
                # Somebody else is already resuming it: wait for that rather than
                # send a second resume, which would resume the plan's next pause
                send = False
        if send:
            # Trace the resumed part of the plan as part of this request
            self._current_task_otel_context = get_current()
            self._send_to_worker(request)
        if not request.handled.wait(timeout=self._start_stop_timeout):
            raise TimeoutError(
                f"Worker did not resume within {self._start_stop_timeout} seconds"
            )

    @start_as_current_span(TRACER)
    def _cycle_with_error_handling(self) -> None:
        try:
            self._cycle()
        except Exception as ex:
            self._report_error(ex)

    @start_as_current_span(TRACER)
    def _cycle(self) -> None:
        next_task: TrackableTask | ResumeSignal | AbortSignal | KillSignal | None = None
        ignored = False
        try:
            LOGGER.info("Awaiting task")
            next_task = self._task_channel.get()
            if isinstance(next_task, TrackableTask):
                self._current = next_task
                self._pending_tasks.pop(next_task.task_id, None)
                self._process_task(next_task)
            elif isinstance(next_task, ResumeSignal | AbortSignal):
                # Resuming or cancelling a paused task means running it again,
                # so it goes the same way as starting it
                paused = self._paused_task_for(next_task)
                if paused is None:
                    LOGGER.info("Ignoring %s: no paused task", next_task)
                    ignored = True
                else:
                    self._process_task(paused)
            elif isinstance(next_task, KillSignal):
                # If we receive a kill signal we begin to shut the worker down.
                # Note that the kill signal is explicitly not a type of task as we don't
                # want it to be part of the worker's public API
                try:
                    if (paused := self._active_task()) is not None:
                        # Nothing can resume a paused task once the worker stops
                        with self._interrupt_lock:
                            if self._abort_request_for(paused) is None:
                                self._abort_request = AbortSignal(
                                    paused.task_id,
                                    failure=True,
                                    reason=STOPPED_WHILE_PAUSED,
                                )
                        self._process_task(paused)
                finally:
                    self._stopping.set()
                    add_span_attributes({"server shutting down": "true"})
            else:
                raise KeyError(f"Unknown command: {next_task}")
        except Exception as err:
            self._report_error(err)
        finally:
            if isinstance(next_task, ResumeSignal):
                # Whatever happened, the worker has finished with this request
                next_task.handled.set()
            if self._active_task() is None:
                # A paused task keeps its trace context for whatever happens next
                self._current_task_otel_context = None

        if not ignored and self._active_task() is None:
            # A paused task has not finished: a later cycle will report that
            self._report_status()
        self._errors.clear()
        self._warnings.clear()
        self._completed_statuses.clear()

    def _paused_task_for(
        self, signal: "ResumeSignal | AbortSignal"
    ) -> TrackableTask | None:
        task = self._active_task()
        if task is None:
            return None
        if isinstance(signal, AbortSignal):
            return task if signal.task_id == task.task_id else None
        # Resuming a RunEngine that is not paused would fail the task
        return task if self._ctx.run_engine.state == "paused" else None

    def _process_task(self, task: TrackableTask) -> None:
        """
        Start, resume or cancel the task in its logging and tracing context.
        Only ever called on the worker thread.
        """
        with plan_tag_filter_context(task.task.name, LOGGER):
            if self._current_task_otel_context is not None:
                with TRACER.start_as_current_span(
                    "_cycle",
                    context=self._current_task_otel_context,
                    kind=SpanKind.SERVER,
                ):
                    self._current_task_otel_context = get_current()
                    add_span_attributes({"next_task.task_id": task.task_id})
                    outcome = self._run_until_paused_or_finished(task)
            else:
                outcome = self._run_until_paused_or_finished(task)
        if outcome is not None:
            self._finish_task(task, outcome)

    def _run_until_paused_or_finished(
        self, task: TrackableTask
    ) -> TaskResult | TaskError | None:
        """
        Start the task, resume it, or cancel it if that has been requested.
        Returns its outcome, or None if it has paused.
        """
        meta = {"task_id": task.task_id}
        starting = task.is_pending
        task.is_pending = False
        with self._interrupt_lock:
            abort = self._abort_request_for(task)
        try:
            if abort is not None:
                # Cancelled while paused (or before the plan could start)
                if self._ctx.run_engine.state == "paused":
                    self._interrupt_run_engine(abort)
                return self._cancelled_outcome(abort, meta)
            if starting:
                LOGGER.info(f"Got new task: {task}")
                result = task.task.do_task(self._ctx)
            else:
                LOGGER.info("Resuming task", extra=meta)
                result = self._ctx.run_engine.resume()
        except RunEngineInterrupted:
            return self._interrupted_outcome(task, meta)
        except Exception as e:
            LOGGER.error("Task failed", extra=meta)
            self._report_error(e)
            return TaskError.from_exception(e)

        if not isinstance(result, RunEngineResult):  # pragma: no cover
            # Only possible if the RunEngine was not made with call_returns_result
            err = RuntimeError(
                "RunEngine did not return a RunEngineResult - is "
                "call_returns_result set on this RunEngine instance?"
            )
            self._report_error(err)
            return TaskError.from_exception(err)
        LOGGER.info(
            "Task ran successfully - returned: %s", result.plan_result, extra=meta
        )
        return TaskResult.from_result(result.plan_result)

    def _interrupted_outcome(
        self, task: TrackableTask, meta: dict[str, str]
    ) -> TaskResult | TaskError | None:
        # The RunEngine raises RunEngineInterrupted when the plan pauses (including
        # when cancel_active_task() pauses it to cancel it) or is aborted.
        with self._interrupt_lock:
            # cancel_active_task() records its request under this lock, so it has
            # either been recorded already or will be sent to this thread later
            paused = self._ctx.run_engine.state == "paused"
            abort = self._abort_request_for(task)
        if paused and abort is None:
            LOGGER.info("Task paused", extra=meta)
            return None
        if abort is not None:
            if paused:
                try:
                    self._interrupt_run_engine(abort)
                except Exception as e:
                    LOGGER.error("Task failed while being cancelled", extra=meta)
                    self._report_error(e)
                    return TaskError.from_exception(e)
            return self._cancelled_outcome(abort, meta)
        # Nobody asked for this: e.g. the RunEngine aborts a plan that has no
        # checkpoint to rewind to when it is asked to pause.
        message = "Task was interrupted and cannot be resumed"
        LOGGER.error(message, extra=meta)
        self._record_error(message)
        return TaskError(type="RunEngineInterrupted", message=message)

    def _cancelled_outcome(
        self, abort: "AbortSignal", meta: dict[str, str]
    ) -> TaskResult | TaskError:
        if abort.failure:
            LOGGER.error("Task aborted: %s", abort.reason, extra=meta)
            self._record_error(abort.reason)
            return TaskError(type="Abort", message=abort.reason)
        LOGGER.info("Task stopped: %s", abort.reason, extra=meta)
        return TaskResult.from_result(None)

    def _finish_task(
        self, task: TrackableTask, outcome: TaskResult | TaskError
    ) -> None:
        with self._task_finished:
            if task.outcome is None:
                # Otherwise an outcome was recorded first: it stands
                task.outcome = outcome
            self._completed_tasks[task.task_id] = task
            self._task_finished.notify_all()
        with self._interrupt_lock:
            if self._abort_request_for(task) is not None:
                self._abort_request = None

    @property
    def worker_events(self) -> EventStream[WorkerEvent, int]:
        """
        Events representing changes/errors in worker state
        Returns:
            EventStream[WorkerEvent, int]: Subscribable stream of events
        """
        return self._worker_events

    @property
    def progress_events(self) -> EventStream[ProgressEvent, int]:
        """
        Events representing progress in running a task
        Returns:
            EventStream[ProgressEvent, int]: Subscribable stream of events
        """
        return self._progress_events

    @property
    def data_events(self) -> EventStream[DataEvent, int]:
        """
        Events representing collection of data
        Returns:
            EventStream[DataEvent, int]: Subscribable stream of events
        """
        return self._data_events

    @start_as_current_span(TRACER, "raw_new_state", "raw_old_state")
    def _on_state_change(
        self,
        raw_new_state: RawRunEngineState,
        raw_old_state: RawRunEngineState | None = None,
    ) -> None:
        new_state = WorkerState.from_bluesky_state(raw_new_state)
        if raw_old_state:
            old_state = WorkerState.from_bluesky_state(raw_old_state)
        else:
            old_state = WorkerState.UNKNOWN
        LOGGER.debug(f"Notifying state change {old_state} -> {new_state}")
        self._state = new_state
        resume = self._resume_request
        if resume is not None and new_state is not WorkerState.PAUSED:
            # The RunEngine has left the paused state, so resume() can return
            resume.handled.set()
        self._report_status()

    def _report_error(self, err: Exception) -> None:
        LOGGER.error(err, exc_info=True)
        self._record_error(str(err))

    def _record_error(self, message: str) -> None:
        if self._current is not None:
            self._current.errors.append(message)
        self._errors.append(message)

    @start_as_current_span(TRACER)
    def _report_status(
        self,
    ) -> None:
        task_status: TaskStatus | None
        errors = self._errors
        warnings = self._warnings
        if self._current is not None:
            task_status = TaskStatus(
                task_id=self._current.task_id,
                task_complete=self._current.is_complete,
                task_failed=bool(self._current.errors),
                result=self._current.outcome,
            )
            add_span_attributes(
                {
                    "task_id": self._current.task_id,
                    "task_complete": self._current.is_complete,
                    "task_failed": self._current.errors,
                }
            )
        else:
            task_status = None

        event = WorkerEvent(
            state=self._state,
            task_status=task_status,
            errors=errors,
            warnings=warnings,
        )
        self._worker_events.publish(event)

    def _on_document(self, name: str, document: Mapping[str, Any]) -> None:
        if self._current is not None:
            if self._current_task_otel_context is not None:
                with TRACER.start_as_current_span(
                    "_on_document",
                    context=self._current_task_otel_context,
                    kind=SpanKind.PRODUCER,
                ):
                    """
                    Start a new span but inject the context cached when the current task
                    was created. This will make the documents received part of the same
                    trace.
                    """
                    add_span_attributes(
                        {
                            "task_id": self._current.task_id,
                            "name": name,
                            "document": str(document),
                        }
                    )

                    self._data_events.publish(
                        DataEvent(
                            name=name, task_id=self._current.task_id, doc=document
                        )
                    )
            else:
                raise ValueError(
                    "There is no context set for tracing despite the fact that a task"
                    " is running, something has gone wrong..."
                )

        else:
            raise KeyError(
                "Trying to emit a document despite the fact that the RunEngine is idle"
            )

    def _waiting_hook(self, statuses: Iterable[Status] | None) -> None:
        if statuses is not None:
            with self._status_lock:
                for status in statuses:
                    self._monitor_status(status)

    def _monitor_status(self, status: Status) -> None:
        status_uuid = str(uuid.uuid4())

        if isinstance(status, WatchableStatus) and not status.done:
            LOGGER.info(f"Watching new status: {status_uuid}")
            self._status_snapshot[status_uuid] = StatusView()
            status.watch(partial(self._on_status_event, status, status_uuid))

            # TODO: Maybe introduce an initial event, in which case move
            # all of this code out of the if statement
            def on_complete(status: Status) -> None:
                self._on_status_event(status, status_uuid)
                del self._status_snapshot[status_uuid]
                self._completed_statuses.add(status_uuid)

            status.add_callback(on_complete)  # type: ignore

    def _on_status_event(
        self,
        status: Status,
        status_uuid: str,
        *,
        name: str | None = None,
        current: float | None = None,
        initial: float | None = None,
        target: float | None = None,
        unit: str | None = None,
        precision: int | None = None,
        fraction: float | None = None,
        time_elapsed: float | None = None,
        time_remaining: float | None = None,
    ) -> None:
        if not status.done:
            percentage = float(1.0 - fraction) if fraction is not None else None
        else:
            percentage = 1.0
        view = StatusView(
            display_name=name or "UNKNOWN",
            current=current,
            initial=initial,
            target=target,
            unit=unit or "units",
            precision=precision,
            done=status.done,
            percentage=percentage,
            time_elapsed=time_elapsed,
            time_remaining=time_remaining,
        )
        # Ensure completed statues are not re-added and published
        if status_uuid not in self._completed_statuses:
            self._status_snapshot[status_uuid] = view
            self._publish_status_snapshot()

    def _publish_status_snapshot(self) -> None:
        if self._current is None:
            raise ValueError("Got a status update without an active task!")
        else:
            self._progress_events.publish(
                ProgressEvent(
                    task_id=self._current.task_id,
                    statuses=self._status_snapshot,
                )
            )


@dataclass
class KillSignal:
    """
    Object put in the worker's task queue to tell it to shut down.
    """

    ...


@dataclass
class ResumeSignal:
    """
    Object put in the worker's task queue to tell it to resume the paused task.

    handled is set once the RunEngine has left the paused state, or the worker
    has found there is nothing to resume. Callers wait for this rather than for
    the worker's state to change, so a plan that pauses again straight away
    cannot make them miss the moment it was resumed.
    """

    handled: Event = field(default_factory=Event)


@dataclass
class AbortSignal:
    """
    Object put in the worker's task queue to tell it to cancel the paused task.
    A failure aborts the task (it fails), otherwise it is stopped (it succeeds).
    """

    task_id: str
    failure: bool
    reason: str


def run_worker_in_own_thread(
    worker: TaskWorker, executor: ThreadPoolExecutor | None = None
) -> Future:
    """
    Helper function, make a worker run in a new thread managed by a ThreadPoolExecutor

    Args:
        worker (TaskWorker): The worker to run
        executor (Optional[ThreadPoolExecutor], optional): The executor to manage the
                                                           thread, defaults to None in
                                                           which case a new one is
                                                           created

    Returns:
        Future: Future representing worker stopping
    """

    if executor is None:
        executor = ThreadPoolExecutor(1, "run-engine-worker")
    return executor.submit(_run_worker_thread, worker)


@handle_all_exceptions
def _run_worker_thread(worker: TaskWorker) -> None:
    """
    Helper function, run a worker forever, includes support for
    printing exceptions to stdout from a non-main thread.

    Args:
        worker (TaskWorker): The worker to run
    """

    LOGGER.info("Setting up event loop")
    configure_bluesky_event_loop()
    LOGGER.info("Worker starting")
    worker.run()
