import pytest

from blueapi.utils.serialization import access_tag


@pytest.mark.parametrize(
    "input,output",
    [
        (
            "cm12345-1",
            "cm12345-1:raw",
        ),
        (
            "cm12345-111",
            "cm12345-111:raw",
        ),
        (
            "cv12345-1",
            "cv12345-1:raw",
        ),
        (
            "cm12345678-1",
            "cm12345678-1:raw",
        ),
        (
            "cm12345678-111",
            "cm12345678-111:raw",
        ),
        (
            "cv12345678-111",
            "cv12345678-111:raw",
        ),
    ],
)
def test_access_tag_regex(input: str, output: str):
    assert access_tag(input) == output


@pytest.mark.parametrize(
    "input",
    [
        "abc12345-1",
        "ab12345--1",
        "ab12345--1",
        "ab12345£1",
        "ab12345-1g",
        "ab12345g-1",
        "ab12g345-1",
    ],
)
def test_access_tag_regex_errors(input: str):
    with pytest.raises(
        ValueError,
        match=f"Unable to extract proposal and visit from instrument session {input}",
    ):
        access_tag(input)
