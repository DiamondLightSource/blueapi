from pathlib import Path

import httpx2
import pytest
from pydantic import HttpUrl

from blueapi.service.numtracker import (
    DirectoryPath,
    NumtrackerClient,
    NumtrackerScanMutationResponse,
    ScanPaths,
)


@pytest.fixture
def numtracker() -> NumtrackerClient:
    return NumtrackerClient(HttpUrl("https://numtracker-example.com/graphql"))


EMPTY = {}

ERRORS = {
    "data": None,
    "errors": [
        {
            "message": "No configuration available for instrument p46",
            "locations": [{"line": 3, "column": 5}],
            "path": ["scan"],
        }
    ],
}


async def test_create_scan(
    numtracker: NumtrackerClient, numtracker_responds, nt_response
):
    numtracker_responds(nt_response)
    scan = await numtracker.create_scan("ab123", "p46")
    assert scan == NumtrackerScanMutationResponse(
        scan=ScanPaths(
            scanFile="p46-11",
            scanNumber=11,
            directory=DirectoryPath(
                instrument="p46",
                instrumentSession="ab123",
                path=Path("/exports/mybeamline/data/2025"),
            ),
        )
    )


async def test_create_scan_raises_400_error(
    numtracker: NumtrackerClient, numtracker_responds
):
    numtracker_responds(EMPTY, status_code=400)
    with pytest.raises(
        httpx2.HTTPStatusError,
        match="Client error '400 Bad Request' for url 'https://numtracker-example.com/graphql'",
    ):
        await numtracker.create_scan("ab123", "p46")


async def test_create_scan_raises_500_error(
    numtracker: NumtrackerClient, numtracker_responds
):
    numtracker_responds(EMPTY, status_code=500)
    with pytest.raises(
        httpx2.HTTPStatusError,
        match="Server error '500 Internal Server Error' for url 'https://numtracker-example.com/graphql'",
    ):
        await numtracker.create_scan("ab123", "p46")


async def test_create_scan_raises_key_error_on_incorrectly_formatted_responses(
    numtracker: NumtrackerClient, numtracker_responds
):
    numtracker_responds(EMPTY)
    with pytest.raises(
        KeyError,
        match="data",
    ):
        await numtracker.create_scan("ab123", "p46")


async def test_create_scan_raises_runtime_error_on_graphql_error(
    numtracker: NumtrackerClient, numtracker_responds
):
    numtracker_responds(ERRORS)
    with pytest.raises(RuntimeError, match="Numtracker error:"):
        await numtracker.create_scan("ab123", "p46")


@pytest.mark.parametrize(
    ("auth_error_code", "expected_message"),
    [
        ("AUTH_FAILED", "Not authorised to create a scan number for p46 and ab123"),
        ("AUTH_MISSING", "Numtracker authentication missing"),
        ("AUTH_SERVER_ERROR", "Numtracker server authentication error"),
        ("UNKNOWN_ERROR", "Numtracker error:"),
    ],
)
async def test_numtracker_auth_error_types(
    numtracker: NumtrackerClient,
    numtracker_responds,
    auth_error_code,
    expected_message,
):
    error_response = {
        "data": None,
        "errors": [
            {
                "message": "xyz",
                "locations": [{"line": 3, "column": 5}],
                "path": ["scan"],
                "extensions": {"code": auth_error_code},
            }
        ],
    }
    numtracker_responds(error_response)
    with pytest.raises(RuntimeError, match=expected_message):
        await numtracker.create_scan("ab123", "p46")
