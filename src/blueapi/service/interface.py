import json
import logging
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from functools import cache
from multiprocessing.connection import Connection
from typing import Any

from bluesky_stomp.messaging import StompClient
from bluesky_stomp.models import Broker, DestinationBase, MessageTopic
from bluesky_tiled_plugins import TiledWriter
from fastapi import status
from tiled.client import from_uri
from tiled.client.utils import ClientError

from blueapi.config import (
    ApplicationConfig,
    OIDCConfig,
    ServiceAccount,
    StompConfig,
    TiledConfig,
)
from blueapi.core.bluesky_types import DataEvent
from blueapi.core.context import BlueskyContext
from blueapi.core.event import EventStream
from blueapi.log import set_up_logging
from blueapi.service.authentication import TiledAuth
from blueapi.service.environment import get_python_environment
from blueapi.service.model import (
    DeviceModel,
    PlanModel,
    PythonEnvironmentResponse,
    SourceInfo,
    TaskRequest,
    TaskResponse,
    WorkerTask,
)
from blueapi.service.numtracker import NumtrackerClient
from blueapi.utils.serialization import access_blob
from blueapi.worker.event import ProgressEvent, TaskStatusEnum, WorkerEvent, WorkerState
from blueapi.worker.task import Task
from blueapi.worker.task_worker import TaskWorker, TrackableTask

"""This module provides interface between web application and underlying Bluesky
context and worker"""

LOGGER = logging.getLogger(__name__)
_CONFIG: ApplicationConfig = ApplicationConfig()


class TiledContainerError(Exception):
    """The Tiled container for a task could not be created.

    Raised in place of tiled's own ClientError, which can't be unpickled and so
    would never make it back from the worker subprocess."""


def config() -> ApplicationConfig:
    return _CONFIG


def set_config(new_config: ApplicationConfig):
    global _CONFIG

    _CONFIG = new_config


@cache
def numtracker() -> NumtrackerClient | None:
    if (nt_conf := config().numtracker) is None:
        return None
    return NumtrackerClient(url=nt_conf.url)


@cache
def context() -> BlueskyContext:
    ctx = BlueskyContext(config())
    if (nt_conf := config().numtracker) is not None and (nt := numtracker()):

        async def _update_scan_num(md: MutableMapping[str, Any]) -> int:
            scan = await nt.create_scan(md["instrument_session"], md["instrument"])
            md["data_session_directory"] = str(scan.scan.directory.path)
            md["detector_file_template"] = nt_conf.detector_file_template
            md["scan_file"] = scan.scan.scan_file
            return scan.scan.scan_number

        ctx.run_engine.scan_id_source = _update_scan_num
    return ctx


@cache
def worker() -> TaskWorker:
    worker = TaskWorker(
        context(),
        broadcast_statuses=config().env.events.broadcast_status_events,
    )
    worker.start()
    return worker


@cache
def stomp_client() -> StompClient | None:
    stomp_config: StompConfig = config().stomp
    if stomp_config.enabled:
        assert stomp_config.url.host is not None, "Stomp URL missing host"
        assert stomp_config.url.port is not None, "Stomp URL missing port"
        client = StompClient.for_broker(
            broker=Broker(
                host=stomp_config.url.host,
                port=stomp_config.url.port,
                auth=stomp_config.auth,
            )
        )

        task_worker = worker()
        event_topic = MessageTopic(name="public.worker.event")

        _publish_event_streams(
            {
                task_worker.worker_events: event_topic,
                task_worker.progress_events: event_topic,
                task_worker.data_events: event_topic,
            }
        )
        client.connect()
        return client
    else:
        return None


def setup(config: ApplicationConfig) -> None:
    """Creates and starts a worker with supplied config"""
    set_config(config)
    set_up_logging(config.logging)

    # Eagerly initialize worker and messaging connection
    worker()
    stomp_client()


@cache
def service_account_tiled_client():
    """One client for every task: its auth refreshes its own token, so unlike a
    client carrying a caller's pass-through headers it can be reused, which saves
    the server-info and token requests from_uri makes on every task."""
    tiled_config = context().tiled_conf
    assert tiled_config is not None and isinstance(
        tiled_config.authentication, ServiceAccount
    )
    return from_uri(
        str(tiled_config.url), auth=TiledAuth(tiled_auth=tiled_config.authentication)
    )


def _tiled_client(
    tiled_config: TiledConfig, pass_through_headers: Mapping[str, str] | None
):
    # Tiled queries the root node, so must create an authorized client
    if isinstance(tiled_config.authentication, ServiceAccount):
        return service_account_tiled_client()
    return from_uri(
        str(tiled_config.url),
        api_key=tiled_config.authentication,
        headers=pass_through_headers,
    )


def _tiled_session_container(tiled_client, instrument: str, instrument_session: str):
    """The beamline/proposal/visit container task containers are created under.

    It almost always exists already, so it is looked up in one request; only the
    first task for a visit walks the levels and creates what is missing.
    """
    session_blob = access_blob(instrument_session, instrument)
    proposal = session_blob["proposal"]
    try:
        return tiled_client[f"{instrument}/{proposal}/{instrument_session}"]
    except KeyError:
        pass
    # Each level's access blob is the prefix of the full (beamline, proposal,
    # visit) one, matching the beamline/proposal/session tiers the tiled access
    # policy expects a container to be tagged with.
    level_access_blobs = {
        instrument: {"beamline": instrument},
        proposal: {"beamline": instrument, "proposal": proposal},
        instrument_session: session_blob,
    }
    for key, blob in level_access_blobs.items():
        try:
            tiled_client = tiled_client.create_container(
                key=key, access_tags=[json.dumps(blob)]
            )
        except ClientError as e:
            if e.response.status_code != status.HTTP_409_CONFLICT:
                raise
            tiled_client = tiled_client[key]  # created already, e.g. by another task
    return tiled_client


def _create_tiled_task_container(
    tiled_client, instrument: str, instrument_session: str, task_id: str
) -> str:
    """Create the container for a task's runs, returning its path from the client"""
    session_blob = access_blob(instrument_session, instrument)
    _tiled_session_container(
        tiled_client, instrument, instrument_session
    ).create_container(key=task_id, access_tags=[json.dumps(session_blob)])
    return f"{instrument}/{session_blob['proposal']}/{instrument_session}/{task_id}"


def teardown() -> None:
    worker().stop()
    if (stomp_client_ref := stomp_client()) is not None:
        stomp_client_ref.disconnect()
    context.cache_clear()
    numtracker.cache_clear()
    worker.cache_clear()
    stomp_client.cache_clear()
    service_account_tiled_client.cache_clear()


def _publish_event_streams(
    streams_to_destinations: Mapping[EventStream, DestinationBase],
) -> None:
    for stream, destination in streams_to_destinations.items():
        _publish_event_stream(stream, destination)


def _publish_event_stream(stream: EventStream, destination: DestinationBase) -> None:
    def forward_message(event: Any) -> None:
        if (stomp_client_ref := stomp_client()) is not None:
            stomp_client_ref.send(destination, event, None)

    stream.subscribe(forward_message)


def get_plans() -> list[PlanModel]:
    """Get all available plans in the BlueskyContext"""
    return [PlanModel.from_plan(plan) for plan in context().plans.values()]


def get_plan(name: str) -> PlanModel:
    """Get plan by name from the BlueskyContext"""
    return PlanModel.from_plan(context().plans[name])


def get_devices() -> list[DeviceModel]:
    """Get all available devices in the BlueskyContext"""
    return [
        DeviceModel.from_device(entry.device) for entry in context().devices.values()
    ]


def get_device(name: str) -> DeviceModel:
    """Retrieve device by name from the BlueskyContext"""
    if not (device := context().find_device(name)):
        raise KeyError(name)

    return DeviceModel.from_device(device)


def submit_task(
    task_request: TaskRequest,
    metadata: dict[str, Any] | None = None,
    pass_through_headers: Mapping[str, str] | None = None,
) -> TaskResponse:
    """Submit a task to be run on begin_task, creating the Tiled container its runs
    will be written to if Tiled is enabled"""
    # Can't default arg to mutable data structure:
    if metadata is None:
        metadata = {}

    metadata["instrument_session"] = task_request.instrument_session
    tiled_config = context().tiled_conf  # None unless tiled is enabled in config
    md = config().env.metadata
    if tiled_config is not None:
        # We raise an InvalidConfigError on setting tiled_conf if this isn't set
        assert md
        metadata["tiled_access_tags"] = [
            json.dumps(access_blob(task_request.instrument_session, md.instrument))
        ]
    task = Task(
        name=task_request.name,
        args=task_request.args,
        params=task_request.params,
        metadata=metadata,
    )
    # Validates the task, so invalid requests don't leave containers behind
    # See https://github.com/DiamondLightSource/blueapi/issues/1530
    task_id = worker().submit_task(task)
    tiled_path = None
    if tiled_config is not None:
        assert md
        try:
            tiled_path = _create_tiled_task_container(
                _tiled_client(tiled_config, pass_through_headers),
                md.instrument,
                task_request.instrument_session,
                task_id,
            )
        except Exception as e:
            worker().clear_task(task_id)
            LOGGER.exception("Failed to create Tiled container for task %s", task_id)
            raise TiledContainerError(
                f"Failed to create Tiled container for task: {e}"
            ) from None
        trackable_task = worker().get_task_by_id(task_id)
        assert trackable_task
        trackable_task.tiled_path = tiled_path
    return TaskResponse(task_id=task_id, tiled_path=tiled_path)


def clear_task(task_id: str) -> str:
    """Remove a task from the worker"""
    return worker().clear_task(task_id)


def begin_task(
    task: WorkerTask, pass_through_headers: Mapping[str, str] | None = None
) -> WorkerTask:
    """Trigger a task. Will fail if the worker is busy"""

    active_worker = worker()
    active_context = context()
    if nt := numtracker():
        nt.set_headers(pass_through_headers or {})

    if task.task_id is None:
        return task

    subscribers = []
    if tiled_config := active_context.tiled_conf:
        tiled_client = _tiled_client(tiled_config, pass_through_headers)
        if (task_ := get_task_by_id(task_id=task.task_id)) is not None:
            assert task_.tiled_path, "Task has no Tiled container"
            tiled_client = tiled_client[task_.tiled_path]
        tiled_writer_token = active_context.run_engine.subscribe(
            TiledWriter(tiled_client, batch_size=1)
        )
        subscribers.append((active_context.run_engine, tiled_writer_token))

        def remove_callback_when_task_finished(event: WorkerEvent) -> None:
            if (
                event.task_status
                and event.task_status.task_id == task.task_id
                and event.task_status.task_complete
            ):
                for channel, token in subscribers:
                    channel.unsubscribe(token)

        remove_callback = active_worker.worker_events.subscribe(
            remove_callback_when_task_finished
        )
        subscribers.append((active_worker.worker_events, remove_callback))

    try:
        active_worker.begin_task(task.task_id)
    except Exception:
        for channel, token in subscribers:
            channel.unsubscribe(token)
        raise
    return task


def get_active_task() -> TrackableTask | None:
    """Task the worker is currently running"""
    return worker().get_active_task()


def get_worker_state() -> WorkerState:
    """State of the worker"""
    return worker().state


def pause_worker(defer: bool | None) -> None:
    """Command the worker to pause"""
    worker().pause(defer or False)


def resume_worker() -> None:
    """Command the worker to resume"""
    worker().resume()


def cancel_active_task(failure: bool, reason: str | None) -> str:
    """Remove the currently active task from the worker if there is one
    Returns the task_id of the active task"""
    return worker().cancel_active_task(failure, reason)


def get_tasks(status: TaskStatusEnum | None = None) -> list[TrackableTask]:
    """Retrieve a list of tasks based on their status.
    Return a list of all tasks on the worker if status is None"""
    return worker().get_tasks(status)


def get_task_by_id(task_id: str) -> TrackableTask | None:
    """Returns a task matching the task ID supplied,
    if the worker knows of it"""
    return worker().get_task_by_id(task_id)


def get_oidc_config() -> OIDCConfig | None:
    return config().oidc


def get_python_env(
    name: str | None = None, source: SourceInfo | None = None
) -> PythonEnvironmentResponse:
    """Retrieve information about the Python environment"""
    scratch = config().scratch
    return get_python_environment(config=scratch, name=name, source=source)


@dataclass
class SubHandles:
    worker: int
    progress: int
    data: int


def pipe_events(sender: Connection) -> SubHandles:
    tw = worker()

    def handler(worker_event: WorkerEvent | DataEvent | ProgressEvent) -> None:
        try:
            sender.send(worker_event)
        except BrokenPipeError:
            LOGGER.warning("Sending event to broken pipe")

    w = tw.worker_events.subscribe(handler)
    d = tw.data_events.subscribe(handler)
    p = tw.progress_events.subscribe(handler)
    return SubHandles(worker=w, data=d, progress=p)


def unpipe_events(handles: SubHandles) -> None:
    tw = worker()
    tw.worker_events.unsubscribe(handles.worker)
    tw.data_events.unsubscribe(handles.data)
    tw.progress_events.unsubscribe(handles.progress)
