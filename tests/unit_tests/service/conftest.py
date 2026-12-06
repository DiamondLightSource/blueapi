import json
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import patch

import httpx2
import pytest


@pytest.fixture
def numtracker_responds(nt_query: dict[str, str]) -> Iterator[Callable[..., None]]:
    """Set numtracker's response, and check the expected request was sent once"""
    with patch("httpx2.AsyncHTTPTransport.handle_async_request") as handle:

        def respond(body: Any, status_code: int = 200) -> None:
            handle.return_value = httpx2.Response(status_code, json=body)

        yield respond

    [call] = handle.await_args_list
    (request,) = call.args
    assert request.method == "POST"
    assert request.url == "https://numtracker-example.com/graphql"
    assert json.loads(request.content) == nt_query
