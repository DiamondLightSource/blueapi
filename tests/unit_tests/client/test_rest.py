import json
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest
import requests
import responses
from packaging.version import Version
from pydantic import BaseModel
from pydantic_core import PydanticSerializationError
from responses import DELETE, GET, PUT, matchers
from websockets import Headers, InvalidStatus, Response

from blueapi import __version__
from blueapi.client.device_cache import DeviceRef
from blueapi.client.rest import (
    USER_AGENT,
    BlueapiRestClient,
    BlueskyRemoteControlError,
    BlueskyRequestError,
    InvalidParametersError,
    NotFoundError,
    ParameterError,
    ServiceUnavailableError,
    UnauthorisedAccessError,
    UnknownPlanError,
    _create_task_exceptions,
    _exception,
)
from blueapi.client.session import SessionCacheManager, SessionManager
from blueapi.config import OIDCConfig
from blueapi.service.model import (
    DeviceModel,
    EnvironmentResponse,
    PlanModel,
    TaskRequest,
    TaskResponse,
    TasksListResponse,
    WorkerTask,
)
from blueapi.worker.event import WorkerState
from blueapi.worker.task import Task
from blueapi.worker.task_worker import TrackableTask

TASK_REQUEST = TaskRequest(
    name="foo", params={"one": "two"}, instrument_session="cm12345-1"
)


@pytest.fixture
def rest() -> BlueapiRestClient:
    return BlueapiRestClient()


@pytest.fixture
def rest_with_auth(
    oidc_config: OIDCConfig, token_cache_file: Path
) -> BlueapiRestClient:
    return BlueapiRestClient(
        token_source=SessionManager(
            server_config=oidc_config,
            cache_manager=SessionCacheManager(token_cache_file),
        )
    )


@pytest.mark.parametrize(
    "code,expected_exception",
    [
        (404, NotFoundError),
        (401, UnauthorisedAccessError),
        (403, UnauthorisedAccessError),
        (450, BlueskyRemoteControlError),
        (500, BlueskyRemoteControlError),
    ],
)
@patch("blueapi.client.rest.requests.Session.request")
def test_rest_error_code(
    mock_request: Mock,
    rest: BlueapiRestClient,
    code: int,
    expected_exception: type[Exception],
):
    response = Mock()
    response.status_code = code
    mock_request.return_value = response
    with pytest.raises(expected_exception):
        rest.get_plans()


def test_create_task_serialization():
    rest = Mock(spec=BlueapiRestClient)
    model = Mock()
    model.name = "foo"
    request = TaskRequest(
        name="demo",
        instrument_session="cm12345-1",
        params={"devices": [DeviceRef(name="foo", cache=Mock(), model=model)]},
    )

    BlueapiRestClient.create_task(rest, request)

    rest._request_v1.assert_called_once_with(
        "/tasks",
        TaskResponse,
        method="POST",
        get_exception=_create_task_exceptions,
        data={
            "name": "demo",
            "instrument_session": "cm12345-1",
            "params": {"devices": ["foo"]},
        },
    )


class _Region(BaseModel):
    energy: float


def test_create_task_serialization_preserves_model_types():
    rest = Mock(spec=BlueapiRestClient)
    request = TaskRequest(
        name="demo",
        instrument_session="cm12345-1",
        args=[_Region(energy=1.0)],
        params={"regions": [_Region(energy=2.0)]},
    )

    BlueapiRestClient.create_task(rest, request)

    region_type = f"{__name__}._Region"
    assert rest._request_v1.call_args.kwargs["data"] == {
        "name": "demo",
        "instrument_session": "cm12345-1",
        "args": [{"__type__": region_type, "energy": 1.0}],
        "params": {"regions": [{"__type__": region_type, "energy": 2.0}]},
    }


@patch("blueapi.client.rest.connect")
def test_run_blocking_preserves_model_types(
    mock_connect: Mock, rest: BlueapiRestClient
):
    ws = mock_connect.return_value.__enter__.return_value
    ws.__iter__.return_value = iter(
        ['{"kind": "update", "data": {"name": "start", "doc":{}, "task_id":"t_uid"}}']
    )
    request = TaskRequest(
        name="demo",
        instrument_session="cm12345-1",
        params={"region": _Region(energy=1.0)},
    )

    next(iter(rest.run_blocking(request)))

    sent = json.loads(ws.send.call_args.args[0])
    assert sent["task"]["params"] == {
        "region": {"__type__": f"{__name__}._Region", "energy": 1.0}
    }


def test_create_task_serialization_error():
    class CustomType:
        pass

    rest = Mock(spec=BlueapiRestClient)
    request = TaskRequest(
        name="demo",
        instrument_session="cm12345-1",
        params={"devices": [CustomType()]},
    )

    with pytest.raises(PydanticSerializationError, match="not serializable"):
        BlueapiRestClient.create_task(rest, request)
    rest._request_v1.assert_not_called()


@pytest.mark.parametrize(
    "code,content,expected_exception",
    [
        (200, None, None),
        (401, "", UnauthorisedAccessError(401, "")),
        (403, "", UnauthorisedAccessError(403, "")),
        (404, "", UnknownPlanError(404, "")),
        (
            422,
            """{
                "detail": [{
                    "loc": ["body", "params", "foo"],
                    "type": "missing",
                    "msg": "missing value for foo",
                    "input": {}
                }]
            }""",
            InvalidParametersError(
                [
                    ParameterError(
                        loc=["body", "params", "foo"],
                        type="missing",
                        msg="missing value for foo",
                        input={},
                    )
                ]
            ),
        ),
        (
            422,
            '{"detail": "not a list"}',
            BlueskyRequestError(422, ""),
        ),
        (450, "non-standard", BlueskyRequestError(450, "non-standard")),
        (500, "internal_error", BlueskyRequestError(500, "internal_error")),
    ],
)
def test_create_task_exceptions(
    code: int, content: str | None, expected_exception: Exception
):
    response = Mock(spec=requests.Response)
    response.status_code = code
    response.text = content

    response.json.side_effect = lambda: json.loads(content) if content else None
    err = _create_task_exceptions(response)
    assert isinstance(err, type(expected_exception))
    if isinstance(expected_exception, InvalidParametersError):
        assert isinstance(err, InvalidParametersError)
        assert err.errors == expected_exception.errors
    elif expected_exception is not None:
        assert err.args[0] == code
        if content is not None:
            assert err.args[1] == content


def test_exception_non_json_body_falls_back_to_text():
    response = Mock(spec=requests.Response)
    response.status_code = 500
    response.text = "Internal Server Error"
    response.json.side_effect = json.JSONDecodeError("Expecting value", "", 0)
    response.request = Mock()
    response.request.url = "http://localhost:8000/test"
    response.content = b"Internal Server Error"
    err = _exception(response)
    assert isinstance(err, BlueskyRemoteControlError)
    assert err.args[1] == "Internal Server Error"


def test_auth_request_functionality(
    rest_with_auth: BlueapiRestClient,
    mock_authn_server: responses.RequestsMock,
    cached_valid_token: Path,
):
    environment_id = uuid.uuid4()
    mock_authn_server.stop()  # Cannot use multiple RequestsMock context manager
    mock_get_env = mock_authn_server.get(
        "http://localhost:8000/api/v1/environment",
        json=EnvironmentResponse(
            environment_id=environment_id, initialized=True
        ).model_dump(mode="json"),
        status=200,
    )
    result = None
    with mock_authn_server:
        result = rest_with_auth.get_environment()
    assert result == EnvironmentResponse(
        environment_id=environment_id, initialized=True
    )
    calls = mock_get_env.calls
    assert len(calls) == 1
    cache_manager = SessionCacheManager(cached_valid_token)
    cache = cache_manager.load_cache()
    assert calls[0].request.headers["Authorization"] == f"Bearer {cache.access_token}"


def test_refresh_if_signature_expired(
    rest_with_auth: BlueapiRestClient,
    mock_authn_server: responses.RequestsMock,
    cached_valid_refresh: Path,
):
    environment_id = uuid.uuid4()
    mock_authn_server.stop()  # Cannot use multiple RequestsMock context manager
    mock_get_env = mock_authn_server.get(
        "http://localhost:8000/api/v1/environment",
        json=EnvironmentResponse(
            environment_id=environment_id, initialized=True
        ).model_dump(mode="json"),
        status=200,
    )
    result = None
    with mock_authn_server:
        result = rest_with_auth.get_environment()
    assert result == EnvironmentResponse(
        environment_id=environment_id, initialized=True
    )
    calls = mock_get_env.calls
    assert len(calls) == 1
    assert calls[0].request.headers["Authorization"] == "Bearer new_token"


def test_parameter_error_field():
    p1 = ParameterError(
        loc=["body", "parameters", "detectors", 0],
        msg="error message",
        type="error_type",
        input="original_input",
    )
    assert p1.field() == "detectors.0"


def test_parameter_error_missing_string():
    p1 = ParameterError(
        loc=["body", "parameters", "field_one", 0],
        msg="error_message",
        type="missing",
        input=None,
    )
    assert str(p1) == "Missing value for 'field_one.0'"


def test_parameter_error_extra_string():
    p1 = ParameterError(
        loc=["body", "parameters", "foo"],
        msg="error_message",
        type="extra_forbidden",
        input={"foo": "bar"},
    )
    assert str(p1) == "Unexpected field 'foo'"


def test_parameter_error_unknown_general_error():
    p1 = ParameterError(
        loc=["body", "params"],
        msg="Something else is wrong",
        type="TypeError",
        input=None,
    )
    assert str(p1) == "Something else is wrong"


def test_parameter_error_other_string():
    p1 = ParameterError(
        loc=["body", "parameters", "field_one", 0],
        msg="error_message",
        type="string_value",
        input=34,
    )
    assert str(p1) == "Invalid value 34 for field field_one.0: error_message"


@pytest.mark.parametrize(
    "server_version,logging_warning_present",
    [(__version__, False), ("0.0.1", True), (None, False)],
)
@patch("blueapi.client.rest.TypeAdapter")
@patch("blueapi.client.rest.requests.Session.request")
@patch("blueapi.client.rest.LOGGER")
def test_server_and_client_versions(
    mock_logger: MagicMock,
    mock_request: Mock,
    mock_type_adapter: Mock,
    rest: BlueapiRestClient,
    server_version: str,
    logging_warning_present: bool,
):
    response = Mock(spec=requests.Response)
    response.status_code = 200
    response.headers = {"x-blueapi-version": server_version}
    mock_request.return_value = response

    rest.get_plans()

    if logging_warning_present:
        mock_logger.warning.assert_called_once_with(
            f"Version mismatch: Blueapi server version is "
            f"{Version(server_version).base_version} "
            f"but client version is {Version(__version__).base_version}. "
            f"Some features may not work as expected."
        )
    else:
        mock_logger.assert_not_called()


@pytest.mark.parametrize(
    "method_name,args,http_method,path,response,result",
    [
        (
            "get_plan",
            ("foo",),
            GET,
            "/plans/foo",
            '{"name": "foo"}',
            PlanModel(name="foo"),
        ),
        (
            "get_device",
            ("foo",),
            GET,
            "/devices/foo",
            '{"name": "foo", "protocols": []}',
            DeviceModel(name="foo", protocols=[]),
        ),
        (
            "get_task",
            ("foo",),
            GET,
            "/tasks/foo",
            '{"task_id": "foo", "task": {"name": "bar"}}',
            TrackableTask(task_id="foo", task=Task(name="bar")),
        ),
        (
            "get_all_tasks",
            (),
            GET,
            "/tasks",
            '{"tasks": [{"task_id": "foo", "task": {"name": "bar"}}]}',
            TasksListResponse(
                tasks=[TrackableTask(task_id="foo", task=Task(name="bar"))]
            ),
        ),
        (
            "get_active_task",
            (),
            GET,
            "/worker/task",
            '{"task_id": "foo"}',
            WorkerTask(task_id="foo"),
        ),
        (
            "clear_task",
            ("foo",),
            DELETE,
            "/tasks/foo",
            '{"task_id": "foo"}',
            TaskResponse(task_id="foo"),
        ),
    ],
)
@responses.activate
def test_individual_endpoints(
    rest: BlueapiRestClient,
    # input args
    method_name: str,
    args: tuple[Any],
    # setup args
    http_method: str,
    path: str,
    response: str,
    result: Any,
):
    responses.add(http_method, "http://localhost:8000/api/v1" + path, body=response)

    method = getattr(rest, method_name)
    actual = method(*args)
    assert actual == result


@pytest.mark.parametrize(
    "method_name,args,data,response,result",
    [
        (
            "set_state",
            (WorkerState.PAUSED,),
            {"new_state": "PAUSED", "defer": False},
            "PAUSED",
            WorkerState.PAUSED,
        ),
        (
            "cancel_current_task",
            (WorkerState.ABORTING, "no reason"),
            {"new_state": "ABORTING", "reason": "no reason"},
            "ABORTING",
            WorkerState.ABORTING,
        ),
    ],
)
@responses.activate
def test_set_state(
    rest: BlueapiRestClient,
    method_name: str,
    args: tuple[Any],
    data: Any,
    response: str,
    result: Any,
):
    responses.add(
        PUT,
        "http://localhost:8000/api/v1/worker/state",
        match=[matchers.json_params_matcher(data)],
        json=response,
    )
    method = getattr(rest, method_name)
    res = method(*args)
    assert res == result


@responses.activate
def test_get_missing_plan(rest: BlueapiRestClient):
    responses.add(GET, "http://localhost:8000/api/v1/plans/foo", status=404)
    with pytest.raises(UnknownPlanError):
        rest.get_plan("foo")


@patch("blueapi.client.rest.connect")
def test_run_blocking(mock_connect: Mock, rest: BlueapiRestClient):
    ws = MagicMock()
    ws.__enter__.return_value.__iter__.return_value = iter(
        ['{"kind": "update", "data": {"name": "start", "doc":{}, "task_id":"t_uid"}}']
    )
    mock_connect.return_value = ws
    conn = rest.run_blocking(TASK_REQUEST)
    next(iter(conn))
    mock_connect.assert_called_once_with(
        "ws://localhost:8000/api/v2/run_plan",
        additional_headers={},
        user_agent_header=USER_AGENT,
    )


@patch("blueapi.client.rest.connect")
def test_run_blocking_auth(
    mock_connect: Mock,
    rest_with_auth: BlueapiRestClient,
    mock_authn_server: responses.RequestsMock,
    cached_valid_token: Path,  # creates the cache file
    cached_valid_token_value: str,  # the value from the file
):
    ws = MagicMock()
    ws.__enter__.return_value.__iter__.return_value = iter(
        ['{"kind": "update", "data": {"name": "start", "doc":{}, "task_id":"t_uid"}}']
    )
    mock_connect.return_value = ws
    conn = rest_with_auth.run_blocking(TASK_REQUEST)
    next(iter(conn))
    mock_connect.assert_called_once_with(
        "ws://localhost:8000/api/v2/run_plan",
        additional_headers={"Authorization": f"Bearer {cached_valid_token_value}"},
        user_agent_header=USER_AGENT,
    )


@pytest.mark.parametrize(
    "event,error,message",
    [
        (
            """{
                "kind":"invalid_args",
                "errors": [{
                    "loc": ["bar"],
                    "msg": "Field required",
                    "type": "missing",
                    "input": {}
                }]
            }""",
            InvalidParametersError,
            "ParameterError",
        ),
        ('{"kind": "busy"}', BlueskyRemoteControlError, "Server is busy"),
        ('{"kind": "plan_not_found", "plan_name": "foo"}', UnknownPlanError, "foo"),
    ],
)
@patch("blueapi.client.rest.connect")
def test_run_blocking_errors(
    mock_connect: Mock,
    rest: BlueapiRestClient,
    event: str,
    error: type[Exception],
    message: str,
):
    ws = MagicMock()
    ws.__enter__.return_value.__iter__.return_value = iter([event])
    mock_connect.return_value = ws
    conn = rest.run_blocking(TASK_REQUEST)
    with pytest.raises(error, match=message):
        next(iter(conn))
    mock_connect.assert_called_once_with(
        "ws://localhost:8000/api/v2/run_plan",
        additional_headers={},
        user_agent_header=USER_AGENT,
    )


@pytest.mark.parametrize("status_code", [401, 403])
@patch("blueapi.client.rest.connect")
def test_run_blocking_ws_failures(
    mock_connect: Mock, rest: BlueapiRestClient, status_code: int
):
    mock_connect.side_effect = InvalidStatus(
        response=Response(
            status_code=status_code, reason_phrase="test_error", headers=Headers()
        )
    )
    conn = rest.run_blocking(TASK_REQUEST)
    with pytest.raises(UnauthorisedAccessError):
        next(iter(conn))


@patch("blueapi.client.rest.connect")
def test_run_blocking_unauthorised(mock_connect: Mock, rest: BlueapiRestClient):
    ws = MagicMock()
    event = """{
            "kind":"unauthorized"
            }"""
    ws.__enter__.return_value.__iter__.return_value = iter([event])
    mock_connect.return_value = ws

    conn = rest.run_blocking(TASK_REQUEST)
    with pytest.raises(UnauthorisedAccessError):
        next(iter(conn))


@pytest.mark.parametrize(
    "conn_err,exp_err",
    [
        (
            InvalidStatus(
                response=Response(
                    status_code=1234, reason_phrase="test_error", headers=Headers()
                )
            ),
            BlueskyRemoteControlError,
        ),
        (
            ConnectionRefusedError(),
            ServiceUnavailableError,
        ),
    ],
)
@patch("blueapi.client.rest.connect")
def test_run_blocking_connect_error(
    mock_connect: Mock,
    rest: BlueapiRestClient,
    conn_err: Exception,
    exp_err: type[Exception],
):
    mock_connect.side_effect = conn_err
    conn = rest.run_blocking(TASK_REQUEST)
    with pytest.raises(exp_err):
        next(iter(conn))
