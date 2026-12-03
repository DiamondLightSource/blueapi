from typing import Any

import pytest

from blueapi.service.model import TaskRequest
from blueapi.service.protocol import (
    Abort,
    ArgumentError,
    ControlRequest,
    ControlResponse,
    InvalidArgs,
    Pause,
    Resume,
    Submit,
)
from blueapi.worker.task import InvalidTaskParameter, TaskParameterError


@pytest.mark.parametrize(
    "src,res",
    [
        (
            """{
                "kind": "submit",
                "task": {
                    "name": "foo",
                    "instrument_session": "cm12345-1"
                }
            }""",
            Submit(
                task=TaskRequest(name="foo", kwargs={}, instrument_session="cm12345-1")
            ),
        ),
        ('{"kind": "pause"}', Pause()),
        ('{"kind": "resume"}', Resume()),
        ('{"kind": "abort"}', Abort()),
    ],
)
def test_request_deserialization(src: str, res: Any):
    req = ControlRequest.validate_json(src)
    assert req == res


@pytest.mark.parametrize(
    "src,res",
    [
        (
            """{
                "kind": "invalid_args",
                "errors":[{
                    "loc":["body", "kwargs","spec"],
                     "msg":"error_message",
                     "type":"error_type",
                     "input":"original input"
                 }]}""",
            InvalidArgs(
                errors=[
                    ArgumentError(
                        loc=["body", "kwargs", "spec"],
                        msg="error_message",
                        type="error_type",
                        input="original input",
                    )
                ]
            ),
        ),
    ],
)
def test_response_deserialization(src: str, res: Any):
    req = ControlResponse.validate_json(src)
    assert req == res


def test_from_empty_parameter_error():
    err = InvalidArgs.from_parameter_error(
        TaskParameterError("Error validating request", [])
    )
    assert err == InvalidArgs(errors=[])


def test_from_parameter_error():
    err = InvalidArgs.from_parameter_error(
        TaskParameterError(
            "Error validating request",
            [
                InvalidTaskParameter(
                    msg="foo.bar is missing",
                    loc=("foo", "bar"),
                    type="missing",
                    input={"foo": {"no": "bar"}},
                )
            ],
        ),
    )
    assert err == InvalidArgs(
        errors=[
            ArgumentError(
                loc=["body", "kwargs", "foo", "bar"],
                msg="foo.bar is missing",
                type="missing",
                input={"foo": {"no": "bar"}},
            )
        ]
    )


@pytest.mark.parametrize("field", ["kwargs", "params"])
def test_task_request_accepts_params_alias_for_kwargs(field: str):
    request = TaskRequest.model_validate(
        {"name": "foo", field: {"bar": 1}, "instrument_session": "cm12345-1"}
    )
    assert request.kwargs == {"bar": 1}
    dumped = request.model_dump()
    assert dumped["kwargs"] == {"bar": 1}
    assert "params" not in dumped
