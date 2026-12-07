import contextlib
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any, cast
from unittest.mock import MagicMock, Mock, patch

import jwt
import pytest
from bluesky._vendor.super_state_machine.errors import TransitionError
from bluesky.protocols import Stoppable
from fastapi import FastAPI, HTTPException, WebSocketDisconnect, status
from fastapi.testclient import TestClient
from httpx2 import Headers
from pydantic import BaseModel
from starlette.testclient import WebSocketDenialResponse
from starlette.types import Message, Receive, Scope, Send

from blueapi.config import (
    ApplicationConfig,
    CORSConfig,
    OIDCConfig,
    RestConfig,
)
from blueapi.service import interface, main
from blueapi.service.authorization import OpaUserClient, opa
from blueapi.service.interface import (
    cancel_active_task,
    get_device,
    get_plan,
    pause_worker,
    resume_worker,
    submit_task,
)
from blueapi.service.model import (
    DeviceModel,
    EnvironmentResponse,
    PackageInfo,
    PlanModel,
    PythonEnvironmentResponse,
    SourceInfo,
    StateChangeRequest,
    TaskRequest,
    TaskResponse,
    WorkerTask,
)
from blueapi.service.runner import WorkerDispatcher
from blueapi.worker.event import TaskStatus, WorkerEvent, WorkerState
from blueapi.worker.task import InvalidTaskParameter, Task, TaskParameterError
from blueapi.worker.task_worker import TrackableTask


class MockCountModel(BaseModel): ...


FAKE_INSTRUMENT_SESSION = "cm12345-1"


SUBMIT_REQUEST = {
    "kind": "submit",
    "task": {
        "name": "foo",
        "params": {"one": "two"},
        "instrument_session": "cm12345-1",
    },
}


@pytest.fixture
def mock_runner() -> Mock:
    return MagicMock(spec=WorkerDispatcher)


@pytest.fixture
def mock_opa_client() -> Mock:
    return Mock(spec=OpaUserClient)


@pytest.fixture
def client(mock_runner: Mock) -> Iterator[TestClient]:
    with patch("blueapi.service.interface.worker"):
        main.setup_runner(runner=mock_runner)
        yield TestClient(main.get_app(ApplicationConfig()))
        main.teardown_runner()


@pytest.fixture
def client_with_auth(
    mock_runner: Mock,
    oidc_config: OIDCConfig,
    valid_token_with_jwt: dict[str, Any],
    mock_authn_server,
) -> Iterator[TestClient]:
    with patch("blueapi.service.interface.worker"):
        main.setup_runner(runner=mock_runner)
        access_token = valid_token_with_jwt.get("access_token")
        assert access_token is not None
        client = TestClient(main.get_app(ApplicationConfig(oidc=oidc_config)))
        client.headers = Headers(headers={"Authorization": f"Bearer {access_token}"})
        yield client
        main.teardown_runner()


@pytest.fixture
def access_token(valid_token_with_jwt: dict[str, Any]) -> str:
    return valid_token_with_jwt["access_token"]


@pytest.fixture
def client_with_opa(
    mock_runner: Mock,
    oidc_config: OIDCConfig,
    mock_opa_client: Mock,
    mock_authn_server,
):
    with patch("blueapi.service.interface.worker"):
        main.setup_runner(runner=mock_runner)
        app = main.get_app(ApplicationConfig(oidc=oidc_config))
        app.dependency_overrides[opa] = lambda: mock_opa_client
        client = TestClient(app)
        yield client
        main.teardown_runner()


@pytest.fixture
def rest_config_with_cors() -> RestConfig:
    cors_config = CORSConfig(
        origins=["http://testhost:8080"],
        allow_credentials=True,
        allow_methods=["*"],
    )
    return RestConfig(cors=cors_config)


@pytest.fixture
def client_with_cors(
    mock_runner: Mock, rest_config_with_cors: RestConfig
) -> Iterator[TestClient]:
    with patch("blueapi.service.interface.worker"):
        main.setup_runner(runner=mock_runner)
        yield TestClient(main.get_app(ApplicationConfig(api=rest_config_with_cors)))
        main.teardown_runner()


# magic pytest method name to modify collected tests
def pytest_generate_tests(metafunc: pytest.Metafunc):
    """
    Parametrize v1_api_base tests

    While we're maintaining backwards compatability with the pre-/api/v1
    version of the API, all tests should be run against both.
    """
    if "v1_api_base" in metafunc.fixturenames:
        metafunc.parametrize("v1_api_base", ["", "/api/v1"])


@dataclass
class MinimalDevice(Stoppable):
    name: str

    def stop(self, *, success: bool = True):
        pass


def test_rest_config_with_cors_gets_plan(
    client_with_cors: TestClient,
    mock_runner: Mock,
    v1_api_base: str,
):
    class MyModel(BaseModel):
        id: str

    plan = PlanModel(name="my-plan", schema=MyModel.model_json_schema())
    mock_runner.run.return_value = [plan]

    response_get = client_with_cors.get(v1_api_base + "/plans")
    assert response_get.status_code == status.HTTP_200_OK


def test_rest_config_with_cors(
    client_with_cors: TestClient,
    mock_runner: Mock,
    v1_api_base: str,
):
    task = TaskRequest(
        name="my-plan",
        params={"id": "x"},
        instrument_session=FAKE_INSTRUMENT_SESSION,
    )
    task_id = "f8424be3-203c-494e-b22f-219933b4fa67"
    mock_runner.run.side_effect = [TaskResponse(task_id=task_id)]

    # Allowed method
    response_post = client_with_cors.post(
        v1_api_base + "/tasks",
        json=task.model_dump(),
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    )
    assert response_post.status_code == status.HTTP_201_CREATED
    assert response_post.headers["content-type"] == "application/json"


def test_get_plans(mock_runner: Mock, client: TestClient, v1_api_base: str) -> None:
    class MyModel(BaseModel):
        id: str

    plan = PlanModel(name="my-plan", schema=MyModel.model_json_schema())
    mock_runner.run.return_value = [plan]

    response = client.get(v1_api_base + "/plans")

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {
        "plans": [
            {
                "description": None,
                "name": "my-plan",
                "schema": {
                    "properties": {"id": {"title": "Id", "type": "string"}},
                    "required": ["id"],
                    "title": "MyModel",
                    "type": "object",
                },
            }
        ]
    }


def test_get_plan_by_name(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    class MyModel(BaseModel):
        id: str

    plan = PlanModel(name="my-plan", schema=MyModel.model_json_schema())
    mock_runner.run.return_value = plan

    response = client.get(v1_api_base + "/plans/my-plan")

    mock_runner.run.assert_called_once_with(get_plan, "my-plan")
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {
        "description": None,
        "name": "my-plan",
        "schema": {
            "properties": {"id": {"title": "Id", "type": "string"}},
            "required": ["id"],
            "title": "MyModel",
            "type": "object",
        },
    }


def test_get_non_existent_plan_by_name(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    mock_runner.run.side_effect = KeyError("my-plan")
    response = client.get(v1_api_base + "/plans/my-plan")

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json() == {"detail": "Item not found"}


def test_get_devices(mock_runner: Mock, client: TestClient, v1_api_base: str) -> None:
    device = MinimalDevice("my-device")
    mock_runner.run.return_value = [DeviceModel.from_device(device)]

    response = client.get(v1_api_base + "/devices")

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {
        "devices": [
            {
                "name": "my-device",
                "protocols": [{"name": "Stoppable", "types": []}],
            }
        ]
    }


def test_get_device_by_name(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    device = MinimalDevice("my-device")

    mock_runner.run.return_value = DeviceModel.from_device(device)
    response = client.get(v1_api_base + "/devices/my-device")

    mock_runner.run.assert_called_once_with(get_device, "my-device")
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {
        "name": "my-device",
        "protocols": [{"name": "Stoppable", "types": []}],
    }


def test_get_non_existent_device_by_name(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    mock_runner.run.side_effect = KeyError("my-device")
    response = client.get(v1_api_base + "/devices/my-device")

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json() == {"detail": "Item not found"}


def test_create_task(mock_runner: Mock, client: TestClient, v1_api_base: str) -> None:
    task = TaskRequest(
        name="count",
        params={"detectors": ["x"]},
        instrument_session=FAKE_INSTRUMENT_SESSION,
    )
    task_id = str(uuid.uuid4())

    mock_runner.run.side_effect = [TaskResponse(task_id=task_id)]

    response = client.post(v1_api_base + "/tasks", json=task.model_dump())

    mock_runner.run.assert_called_with(
        submit_task, task, {"user": None}, pass_through_headers={}
    )
    assert response.json() == {"task_id": task_id}


def test_create_task_returns_tiled_path(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    expected = {"task_id": "foo", "tiled_path": "p46/cm12345/cm12345-1/foo"}
    mock_runner.run.return_value = TaskResponse(**expected)

    response = client.post(
        v1_api_base + "/tasks",
        json={"name": "count", "instrument_session": FAKE_INSTRUMENT_SESSION},
    )

    assert response.status_code == status.HTTP_201_CREATED
    assert response.json() == expected


def test_create_task_tiled_failure_is_bad_gateway(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    mock_runner.run.side_effect = interface.TiledContainerError("tiled is down")

    response = client.post(
        v1_api_base + "/tasks",
        json={"name": "count", "instrument_session": FAKE_INSTRUMENT_SESSION},
    )

    assert response.status_code == status.HTTP_502_BAD_GATEWAY
    assert response.json() == {"detail": "tiled is down"}


def test_submit_task_requires_permission(
    mock_runner: Mock,
    client_with_opa: TestClient,
    mock_opa_client: Mock,
    access_token: str,
    v1_api_base: str,
):
    task = TaskRequest(name="sleep", params={"time": 2}, instrument_session="cm12345-2")
    client_with_opa.headers["Authorization"] = f"Bearer {access_token}"
    mock_opa_client.can_submit_task.side_effect = HTTPException(status_code=403)
    mock_runner.run.side_effect = RuntimeError("Task should not be submitted")

    resp = client_with_opa.post(v1_api_base + "/tasks", json=task.model_dump())

    assert resp.status_code == 403
    mock_runner.run.assert_not_called()


def test_create_task_inserts_auth_metadata(
    mock_runner: Mock, client_with_auth: TestClient, v1_api_base: str
) -> None:
    task = TaskRequest(
        name="count",
        params={"detectors": ["x"]},
        instrument_session=FAKE_INSTRUMENT_SESSION,
    )
    client_with_auth.follow_redirects = False
    task_id = str(uuid.uuid4())

    mock_runner.run.return_value = TaskResponse(task_id=task_id)

    client_with_auth.post(v1_api_base + "/tasks", json=task.model_dump())

    mock_runner.run.assert_called_with(
        submit_task,
        task,
        {"user": "jd1"},
        pass_through_headers={
            "authorization": client_with_auth.headers["Authorization"]
        },
    )


def test_create_task_parameter_error(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    mock_runner.run.side_effect = [
        TaskParameterError(
            "ValueError",
            [
                InvalidTaskParameter(
                    type="missing",
                    loc=("id",),
                    msg="Field required",
                    input=None,
                )
            ],
        ),
    ]

    response = client.post(
        v1_api_base + "/tasks",
        json={
            "name": "my-plan",
            "instrument_session": FAKE_INSTRUMENT_SESSION,
        },
    )
    assert response.status_code == 422
    assert response.json() == {
        "detail": [
            {
                "input": None,
                "loc": ["body", "params", "id"],
                "msg": "Field required",
                "type": "missing",
            }
        ]
    }


def test_create_task_parameter_type_error(
    mock_runner: Mock,
    client: TestClient,
    v1_api_base: str,
) -> None:
    mock_runner.run.side_effect = [TypeError("Some other error")]

    response = client.post(
        v1_api_base + "/tasks",
        json={
            "name": "my-plan",
            "instrument_session": FAKE_INSTRUMENT_SESSION,
        },
    )
    assert response.status_code == 422
    assert response.json() == {
        "detail": [
            {
                "input": None,
                "loc": ["body", "params"],
                "msg": "Some other error",
                "type": "invalid",
            }
        ]
    }


def test_put_plan_begins_task(client: TestClient, v1_api_base: str) -> None:
    task_id = "04cd9aa6-b902-414b-ae4b-49ea4200e957"

    resp = client.put(v1_api_base + "/worker/task", json={"task_id": task_id})

    assert resp.status_code == status.HTTP_200_OK
    assert resp.json() == {"task_id": task_id}


def test_put_plan_fails_if_not_idle(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    task_id_current = "260f7de3-b608-4cdc-a66c-257e95809792"
    task_id_new = "07e98d68-21b5-4ad7-ac34-08b2cb992d42"

    # Set to non idle
    mock_runner.run.return_value = TrackableTask(
        task=Task(name="none"), task_id=task_id_current, is_complete=False
    )

    resp = client.put(v1_api_base + "/worker/task", json={"task_id": task_id_new})

    assert resp.status_code == status.HTTP_409_CONFLICT
    assert resp.json() == {"detail": "Worker already active"}


def test_get_tasks(mock_runner: Mock, client: TestClient, v1_api_base: str) -> None:
    tasks = [
        TrackableTask(task_id="0", task=Task(name="sleep", params={"time": 0.0})),
        TrackableTask(
            task_id="1",
            task=Task(name="first_task"),
            is_complete=False,
            is_pending=True,
        ),
    ]

    mock_runner.run.return_value = tasks

    response = client.get(v1_api_base + "/tasks")
    assert response.status_code == status.HTTP_200_OK

    assert response.json() == {
        "tasks": [
            {
                "errors": [],
                "is_complete": False,
                "is_pending": True,
                "task": {
                    "name": "sleep",
                    "params": {"time": 0.0},
                    "metadata": {},
                },
                "outcome": None,
                "task_id": "0",
            },
            {
                "errors": [],
                "is_complete": False,
                "is_pending": True,
                "task": {
                    "name": "first_task",
                    "params": {},
                    "metadata": {},
                },
                "outcome": None,
                "task_id": "1",
            },
        ]
    }


def test_get_tasks_by_status(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    tasks = [
        TrackableTask(
            task_id="3",
            task=Task(name="third_task"),
            is_complete=True,
            is_pending=False,
        ),
    ]

    mock_runner.run.return_value = tasks

    response = client.get(v1_api_base + "/tasks", params={"task_status": "PENDING"})
    assert response.json() == {
        "tasks": [
            {
                "errors": [],
                "is_complete": True,
                "is_pending": False,
                "task": {
                    "name": "third_task",
                    "params": {},
                    "metadata": {},
                },
                "outcome": None,
                "task_id": "3",
            }
        ]
    }


def test_get_tasks_by_invalid_status(client: TestClient, v1_api_base: str) -> None:
    response = client.get(
        v1_api_base + "/tasks", params={"task_status": "AN_INVALID_STATUS"}
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


@pytest.mark.parametrize("admin,task_ids", [(True, ["foo", "bar"]), (False, ["foo"])])
def test_get_tasks_filters_by_user(
    mock_runner: Mock,
    client_with_opa: TestClient,
    access_token: str,
    mock_opa_client: Mock,
    admin: bool,
    task_ids: list[str],
    v1_api_base: str,
):

    mock_runner.run.return_value = [
        TrackableTask(task_id="foo", task=Task(name="f1", metadata={"user": "jd1"})),
        TrackableTask(task_id="bar", task=Task(name="f2", metadata={"user": "jd2"})),
    ]
    mock_opa_client.admin.return_value = admin
    client_with_opa.headers["Authorization"] = f"Bearer {access_token}"
    tasks = client_with_opa.get(v1_api_base + "/tasks").json().get("tasks")

    assert [t["task_id"] for t in tasks] == task_ids


def test_delete_submitted_task(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    task_id = str(uuid.uuid4())
    mock_runner.run.return_value = task_id
    response = client.delete(v1_api_base + f"/tasks/{task_id}")
    assert response.json() == {"task_id": task_id}


def test_cant_delete_other_users_task(
    mock_runner: Mock,
    client_with_opa: TestClient,
    access_token: str,
    mock_opa_client: Mock,
    v1_api_base: str,
):
    mock_opa_client.admin.return_value = False
    mock_runner.run.side_effect = lambda mth, *args: {
        interface.get_task_by_id: TrackableTask(
            task_id="bar", task=Task(name="t2", metadata={"user": "jd2"})
        ),
    }[mth]
    client_with_opa.headers["Authorization"] = f"Bearer {access_token}"

    resp = client_with_opa.delete(v1_api_base + "/tasks/bar")

    # 404 to obfuscate whether task exists when inaccessible
    assert resp.status_code == 404

    mock_runner.run.assert_called_once()


def test_set_active_task(client: TestClient, v1_api_base: str) -> None:
    task_id = str(uuid.uuid4())
    task = WorkerTask(task_id=task_id)

    response = client.put(v1_api_base + "/worker/task", json=task.model_dump())

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"task_id": f"{task_id}"}


def test_set_active_task_active_task_complete(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    task_id = str(uuid.uuid4())
    task = WorkerTask(task_id=task_id)

    mock_runner.run.return_value = TrackableTask(
        task_id="1",
        task=Task(name="a_completed_task"),
        is_complete=True,
        is_pending=False,
    )

    response = client.put(v1_api_base + "/worker/task", json=task.model_dump())

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"task_id": f"{task_id}"}


def test_set_active_task_worker_already_running(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    task_id = str(uuid.uuid4())
    task = WorkerTask(task_id=task_id)

    mock_runner.run.return_value = TrackableTask(
        task_id="1",
        task=Task(name="a_running_task"),
        is_complete=False,
        is_pending=False,
    )

    response = client.put(v1_api_base + "/worker/task", json=task.model_dump())

    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json() == {"detail": "Worker already active"}


@pytest.mark.parametrize("admin,status", [(True, 200), (False, 404)])
def test_set_other_users_task_active(
    mock_runner: Mock,
    client_with_opa: TestClient,
    mock_opa_client: Mock,
    access_token: str,
    admin: bool,
    status: int,
    v1_api_base: str,
):

    task_id = "foo"
    task = WorkerTask(task_id=task_id)
    mock_opa_client.admin.return_value = admin

    client_with_opa.headers["Authorization"] = f"Bearer {access_token}"

    mock_runner.run.side_effect = lambda mth, *a, **kw: {
        interface.get_task_by_id: TrackableTask(
            task_id="foo", task=Task(name="bar", metadata={"user": "jd2"})
        ),
        interface.get_active_task: None,
        interface.begin_task: None,
    }[mth]

    resp = client_with_opa.put(v1_api_base + "/worker/task", json=task.model_dump())

    assert resp.status_code == status


def test_get_task(mock_runner: Mock, client: TestClient, v1_api_base: str):
    task_id = str(uuid.uuid4())
    task = TrackableTask(
        task_id=task_id,
        task=Task(
            name="third_task",
            metadata={
                "foo": "bar",
            },
        ),
    )

    mock_runner.run.return_value = task

    response = client.get(v1_api_base + f"/tasks/{task_id}")
    assert response.json() == {
        "errors": [],
        "is_complete": False,
        "is_pending": True,
        "task": {
            "name": "third_task",
            "params": {},
            "metadata": {
                "foo": "bar",
            },
        },
        "outcome": None,
        "task_id": f"{task_id}",
    }


@pytest.mark.parametrize("admin,status", [(True, 200), (False, 404)])
def test_get_other_users_task(
    mock_runner: Mock,
    client_with_opa: TestClient,
    mock_opa_client: Mock,
    access_token: str,
    admin: bool,
    status: int,
    v1_api_base: str,
):
    client_with_opa.headers["Authorization"] = f"Bearer {access_token}"
    mock_runner.run.return_value = TrackableTask(
        task_id="foo", task=Task(name="bar", metadata={"user": "jd2"})
    )
    mock_opa_client.admin.return_value = admin

    resp = client_with_opa.get(v1_api_base + "/tasks/foo")
    assert resp.status_code == status


def test_get_all_tasks(mock_runner: Mock, client: TestClient, v1_api_base: str):
    task_id = str(uuid.uuid4())
    tasks = [
        TrackableTask(
            task_id=task_id,
            task=Task(name="third_task"),
        )
    ]

    mock_runner.run.return_value = tasks
    response = client.get(v1_api_base + "/tasks")
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {
        "tasks": [
            {
                "task_id": task_id,
                "task": {
                    "name": "third_task",
                    "params": {},
                    "metadata": {},
                },
                "is_complete": False,
                "is_pending": True,
                "outcome": None,
                "errors": [],
            }
        ]
    }


def test_get_task_error(mock_runner: Mock, client: TestClient, v1_api_base: str):
    task_id = 567
    mock_runner.run.return_value = None

    response = client.get(v1_api_base + f"/tasks/{task_id}")
    assert response.json() == {"detail": "Item not found"}


def test_get_active_task(mock_runner: Mock, client: TestClient, v1_api_base: str):
    task_id = str(uuid.uuid4())
    task = TrackableTask(
        task_id=task_id,
        task=Task(name="third_task"),
    )
    mock_runner.run.return_value = task

    response = client.get(v1_api_base + "/worker/task")

    assert response.json() == {"task_id": f"{task_id}"}


def test_get_active_task_none(mock_runner: Mock, client: TestClient, v1_api_base: str):
    mock_runner.run.return_value = None

    response = client.get(v1_api_base + "/worker/task")

    assert response.json() == {"task_id": None}


def test_get_state(mock_runner: Mock, client: TestClient, v1_api_base: str):
    state = WorkerState.SUSPENDING
    mock_runner.run.return_value = state

    response = client.get(v1_api_base + "/worker/state")
    assert response.json() == state


def test_set_state_running_to_paused(
    mock_runner: Mock, client: TestClient, v1_api_base: str
):
    current_state = WorkerState.RUNNING
    final_state = WorkerState.PAUSED
    mock_runner.run.side_effect = [
        current_state,
        TrackableTask(task_id="foobar", task=Task(name="foo")),
        None,
        final_state,
    ]

    response = client.put(
        v1_api_base + "/worker/state",
        json=StateChangeRequest(new_state=final_state).model_dump(),
    )

    mock_runner.run.assert_any_call(pause_worker, False)
    assert response.status_code == status.HTTP_202_ACCEPTED
    assert response.json() == final_state


def test_set_state_paused_to_running(
    mock_runner: Mock, client: TestClient, v1_api_base: str
):
    current_state = WorkerState.PAUSED
    final_state = WorkerState.RUNNING
    mock_runner.run.side_effect = [
        current_state,
        TrackableTask(task_id="foobar", task=Task(name="foo")),
        None,
        final_state,
    ]

    response = client.put(
        v1_api_base + "/worker/state",
        json=StateChangeRequest(new_state=final_state).model_dump(),
    )

    mock_runner.run.assert_any_call(resume_worker)
    assert response.status_code == status.HTTP_202_ACCEPTED
    assert response.json() == final_state


def test_set_state_running_to_aborting(
    mock_runner: Mock, client: TestClient, v1_api_base: str
):
    current_state = WorkerState.RUNNING
    final_state = WorkerState.ABORTING
    mock_runner.run.side_effect = [
        current_state,
        TrackableTask(task_id="foobar", task=Task(name="foo")),
        None,
        final_state,
    ]

    response = client.put(
        v1_api_base + "/worker/state",
        json=StateChangeRequest(new_state=final_state).model_dump(),
    )

    mock_runner.run.assert_any_call(cancel_active_task, True, None)
    assert response.status_code == status.HTTP_202_ACCEPTED
    assert response.json() == final_state


def test_set_state_running_to_stopping_including_reason(
    mock_runner: Mock, client: TestClient, v1_api_base: str
):
    current_state = WorkerState.RUNNING
    final_state = WorkerState.STOPPING
    reason = "blueapi is being stopped"
    mock_runner.run.side_effect = [
        current_state,
        TrackableTask(task_id="foobar", task=Task(name="foo")),
        None,
        final_state,
    ]

    response = client.put(
        v1_api_base + "/worker/state",
        json=StateChangeRequest(new_state=final_state, reason=reason).model_dump(),
    )

    mock_runner.run.assert_any_call(cancel_active_task, False, reason)
    assert response.status_code == status.HTTP_202_ACCEPTED
    assert response.json() == final_state


def test_set_state_transition_error(
    mock_runner: Mock, client: TestClient, v1_api_base: str
):
    current_state = WorkerState.RUNNING
    final_state = WorkerState.STOPPING

    mock_runner.run.side_effect = [
        current_state,
        TrackableTask(task_id="foobar", task=Task(name="foo")),
        TransitionError(),
    ]

    response = client.put(
        v1_api_base + "/worker/state",
        json=StateChangeRequest(new_state=final_state).model_dump(),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.json() == {
        "detail": f"Error while transitioning from {current_state} to {final_state}"
    }


def test_set_state_invalid_transition(
    mock_runner: Mock, client: TestClient, v1_api_base: str
):
    current_state = WorkerState.STOPPING
    requested_state = WorkerState.PAUSED
    final_state = WorkerState.STOPPING

    mock_runner.run.side_effect = [current_state, final_state]

    response = client.put(
        v1_api_base + "/worker/state",
        json=StateChangeRequest(new_state=requested_state).model_dump(),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.json() == {
        "detail": f"Cannot transition from {current_state} to {requested_state}"
    }


@pytest.mark.parametrize("admin,status", [(True, 202), (False, 403)])
def test_set_state_of_other_users_task(
    mock_runner: Mock,
    client_with_opa: TestClient,
    mock_opa_client: Mock,
    access_token: str,
    admin: bool,
    status: int,
    v1_api_base: str,
):

    mock_opa_client.admin.return_value = admin
    mock_runner.run.side_effect = lambda mth, *a, **kw: {
        interface.get_active_task: TrackableTask(
            task_id="foo", task=Task(name="bar", metadata={"user": "jd2"})
        ),
        interface.get_worker_state: WorkerState.RUNNING,
        interface.cancel_active_task: WorkerState.ABORTING,
    }[mth]

    client_with_opa.headers["Authorization"] = f"Bearer {access_token}"

    resp = client_with_opa.put(
        v1_api_base + "/worker/state",
        json=StateChangeRequest(new_state=WorkerState.ABORTING).model_dump(),
    )

    assert resp.status_code == status


def test_get_environment_idle(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    environment_id = uuid.uuid4()
    mock_runner.state = EnvironmentResponse(
        environment_id=environment_id,
        initialized=True,
        error_message=None,
    )

    assert client.get(v1_api_base + "/environment").json() == {
        "environment_id": str(environment_id),
        "initialized": True,
        "error_message": None,
    }


def test_delete_environment(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    environment_id = uuid.uuid4()
    mock_runner.state = EnvironmentResponse(
        environment_id=environment_id,
        initialized=True,
        error_message=None,
    )
    response = client.delete(v1_api_base + "/environment")
    assert response.status_code is status.HTTP_200_OK
    assert response.json() == {
        "environment_id": str(environment_id),
        "initialized": False,
        "error_message": None,
    }


@patch("blueapi.service.runner.Pool")
def test_subprocess_enabled_by_default(mp_pool_mock: MagicMock):
    """Ensure that in the default rest app a subprocess runner is used"""
    main.setup_runner()
    mp_pool_mock.assert_called_once()
    main.teardown_runner()


def test_get_without_authentication(
    mock_runner: Mock, client: TestClient, v1_api_base: str
) -> None:
    mock_runner.run.side_effect = jwt.PyJWTError
    response = client.get(v1_api_base + "/devices/my-device")

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert response.json() == {"detail": "Not authenticated"}


def test_oidc_config_not_found_when_auth_is_disabled(
    mock_runner: Mock, client: TestClient
):
    mock_runner.run.return_value = None
    response = client.get("/config/oidc")
    assert response.status_code == status.HTTP_204_NO_CONTENT
    assert response.text == ""


def test_get_oidc_config(
    mock_runner: Mock,
    oidc_config: OIDCConfig,
    mock_authn_server,
    client_with_auth: TestClient,
):
    mock_runner.run.return_value = oidc_config
    response = client_with_auth.get("/config/oidc")
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == oidc_config.model_dump()


def test_get_python_environment(
    mock_runner: Mock, client: TestClient, v1_api_base: str
):
    packages = PythonEnvironmentResponse(
        installed_packages=[
            PackageInfo(
                name="pydantic",
                version="2.10.6",
                source=SourceInfo.PYPI,
                is_dirty=False,
                location="/venv/site-packages/pydantic",
            )
        ]
    )
    mock_runner.run.return_value = packages
    response = client.get(v1_api_base + "/python_environment")
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == packages.model_dump()


def test_health_probe(client: TestClient):
    response = client.get("/healthz")

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"status": "ok"}


def test_logout(
    mock_runner: Mock,
    mock_authn_server,
    oidc_config: OIDCConfig,
    client_with_auth: TestClient,
    v1_api_base: str,
):
    oidc_config.logout_redirect_endpoint = "/oauth2/sign_out/"
    mock_runner.run.return_value = oidc_config
    client_with_auth.follow_redirects = False
    response = client_with_auth.get(v1_api_base + "/logout")
    assert response.status_code == status.HTTP_308_PERMANENT_REDIRECT
    assert (
        response.headers.get("location")
        == "/oauth2/sign_out?rd=https%3A%2F%2Fexample.com%2Fend_session"
    )


def test_docs_redirect(
    mock_authn_server,
    client_with_auth: TestClient,
):
    client_with_auth.follow_redirects = False
    response = client_with_auth.get("/")
    assert response.headers.get("location") == ApplicationConfig.DOCS_ENDPOINT
    assert response.status_code == status.HTTP_307_TEMPORARY_REDIRECT


@pytest.mark.parametrize("has_oidc_config", [True, False])
def test_logout_when_oidc_config_invalid(
    has_oidc_config: bool,
    mock_runner: Mock,
    oidc_config: OIDCConfig,
    mock_authn_server,
    client_with_auth: TestClient,
    v1_api_base: str,
):
    if has_oidc_config:
        oidc_config.logout_redirect_endpoint = ""
        mock_runner.run.return_value = oidc_config
    else:
        mock_runner.run.return_value = None

    response = client_with_auth.get(v1_api_base + "/logout")
    assert response.status_code == status.HTTP_205_RESET_CONTENT


async def test_websocket_run_plan(mock_runner: Mock, client: TestClient):
    mock_runner.run.side_effect = lambda req, *a, **kw: {
        interface.get_active_task: None,
        interface.submit_task: TaskResponse(task_id="task_id"),
        interface.begin_task: None,
    }.get(req)
    mock_runner.event_pipe.return_value = contextlib.nullcontext(
        _aiter(
            WorkerEvent(
                state=WorkerState.RUNNING,
                task_status=TaskStatus(
                    task_id="task_id",
                    result=None,
                    task_complete=False,
                    task_failed=False,
                ),
            ),
            WorkerEvent(
                state=WorkerState.IDLE,
                task_status=TaskStatus(
                    task_id="task_id",
                    result=None,
                    task_complete=True,
                    task_failed=False,
                ),
            ),
        )
    )

    with client.websocket_connect("/api/v2/run_plan") as ws:
        ws.send_json(SUBMIT_REQUEST)
        assert ws.receive_json() == {
            "kind": "update",
            "data": {
                "state": "RUNNING",
                "task_status": {
                    "task_id": "task_id",
                    "result": None,
                    "task_complete": False,
                    "task_failed": False,
                },
                "errors": [],
                "warnings": [],
            },
        }
        assert ws.receive_json() == {
            "kind": "update",
            "data": {
                "state": "IDLE",
                "task_status": {
                    "task_id": "task_id",
                    "result": None,
                    "task_complete": True,
                    "task_failed": False,
                },
                "errors": [],
                "warnings": [],
            },
        }
        with pytest.raises(WebSocketDisconnect) as discon:
            ws.receive_text()

        # Check it's a 'normal' end of stream disconnect
        assert discon.value.code == 1000
        assert discon.value.reason == ""


@pytest.mark.parametrize("req", ["not a json object", "[]", '{"invalid": "keys"}'])
def test_websocket_run_plan_invalid_request(
    req: str, mock_runner: Mock, client: TestClient
):
    with client.websocket_connect("/api/v2/run_plan") as ws:
        ws.send_text(req)
        with pytest.raises(WebSocketDisconnect) as disco:
            ws.receive_text()
        assert disco.value.code == 1007
        assert disco.value.reason == "Invalid Request"


@pytest.mark.parametrize(
    "exc,err_message,code,reason",
    [
        (
            KeyError("foo"),
            {"kind": "plan_not_found", "plan_name": "foo"},
            4001,
            "Unknown Plan",
        ),
        (
            TaskParameterError("Not valid", []),
            {"kind": "invalid_args", "errors": []},
            4002,
            "Invalid Args",
        ),
    ],
)
def test_websocket_run_plan_submit_error(
    exc: Exception,
    err_message: str,
    code: int,
    reason,
    mock_runner: Mock,
    client: TestClient,
):
    mock_runner.run.side_effect = exc
    with client.websocket_connect("/api/v2/run_plan") as ws:
        ws.send_json(SUBMIT_REQUEST)
        assert ws.receive_json() == err_message
        with pytest.raises(WebSocketDisconnect) as disco:
            ws.receive_text()
        assert disco.value.code == code
        assert disco.value.reason == reason


def test_websocket_run_plan_server_busy(mock_runner: Mock, client: TestClient):
    mock_runner.run.side_effect = [
        TaskResponse(task_id="task_id"),  # submit_task
        Mock(name="active_task", is_complete=False),
    ]
    with client.websocket_connect("/api/v2/run_plan") as ws:
        ws.send_json(SUBMIT_REQUEST)
        assert ws.receive_json() == {"kind": "busy"}
        with pytest.raises(WebSocketDisconnect) as disco:
            ws.receive_text()
        assert disco.value.code == 1013
        assert disco.value.reason == "Worker busy"
    pass


def test_websocket_run_plan_unrelated_events(mock_runner: Mock, client: TestClient):
    mock_runner.run.side_effect = lambda req, *a, **kw: {
        interface.get_active_task: None,
        interface.submit_task: TaskResponse(task_id="task_id"),
        interface.begin_task: None,
    }.get(req)
    mock_runner.event_pipe.return_value = contextlib.nullcontext(
        _aiter(
            WorkerEvent(
                state=WorkerState.RUNNING,
                task_status=TaskStatus(
                    task_id="other_task_id",
                    result=None,
                    task_complete=False,
                    task_failed=False,
                ),
            ),
            WorkerEvent(
                state=WorkerState.IDLE,
                task_status=TaskStatus(
                    task_id="task_id",
                    result=None,
                    task_complete=True,
                    task_failed=False,
                ),
            ),
        )
    )

    with client.websocket_connect("/api/v2/run_plan") as ws:
        ws.send_json(SUBMIT_REQUEST)
        # first event is not sent
        assert ws.receive_json() == {
            "kind": "update",
            "data": {
                "state": "IDLE",
                "task_status": {
                    "task_id": "task_id",
                    "result": None,
                    "task_complete": True,
                    "task_failed": False,
                },
                "errors": [],
                "warnings": [],
            },
        }
        with pytest.raises(WebSocketDisconnect) as discon:
            ws.receive_text()

        # Check it's a 'normal' end of stream disconnect
        assert discon.value.code == 1000
        assert discon.value.reason == ""
    pass


def test_websocket_run_plan_client_disconnect_cancels(
    mock_runner: Mock, client: TestClient
):
    mock_runner.run.side_effect = [TaskResponse(task_id="task_id"), None, None, None]
    mock_runner.event_pipe.return_value = contextlib.nullcontext(
        _aiter(
            WorkerEvent(
                state=WorkerState.IDLE,
                task_status=TaskStatus(
                    task_id="task_id",
                    result=None,
                    task_complete=False,
                    task_failed=False,
                ),
            ),
        )
    )

    class Disconnector:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope: Scope, receive: Receive, send: Send):
            async def local_send(message: Message):
                if message.get("type") == "websocket.send":
                    # Simulate the connection being closed
                    raise OSError()
                await send(message)

            return await self.app(scope, receive, local_send)

    cast(FastAPI, client.app).add_middleware(Disconnector)
    with client.websocket_connect("/api/v2/run_plan") as ws:
        ws.send_json(SUBMIT_REQUEST)
    mock_runner.run.assert_called_with(
        interface.cancel_active_task, failure=True, reason="Client disconnected"
    )


@pytest.mark.parametrize("token", ["Bearer invalid", None])
def test_websocket_run_plan_needs_auth_token(
    client_with_auth: TestClient, token: str | None
):
    del client_with_auth.headers["Authorization"]
    if token:
        client_with_auth.headers["Authorization"] = token
    with pytest.raises(WebSocketDenialResponse) as wsdr:
        with client_with_auth.websocket_connect("/api/v2/run_plan"):
            pass
    assert wsdr.value.status_code == 401


def test_websocket_run_plan_needs_permission(
    mock_runner: Mock,
    client_with_opa: TestClient,
    mock_opa_client: Mock,
    access_token: str,
):
    client_with_opa.headers["Authorization"] = f"Bearer {access_token}"
    mock_opa_client.can_submit_task.side_effect = HTTPException(status_code=403)
    mock_runner.run.side_effect = RuntimeError("Task should not be submitted")
    with client_with_opa.websocket_connect("/api/v2/run_plan") as ws:
        ws.send_json(SUBMIT_REQUEST)
        assert ws.receive_json() == {"kind": "unauthorized"}
        with pytest.raises(WebSocketDisconnect) as discon:
            ws.receive_text()

        assert discon.value.code == 4003
        assert discon.value.reason == "Unauthorized"


async def _aiter(*values: Any) -> AsyncIterator:
    for value in values:
        yield value
