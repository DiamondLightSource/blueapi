from typing import Any

from pydantic import BaseModel

from blueapi import utils


def serialize(obj: Any) -> Any:
    """
    Pydantic-aware serialization routine that can also be
    used on primitives. So serialize(4) is 4, but
    serialize(<model>) is a dictionary.

    Args:
        obj: The object to serialize

    Returns:
        Any: The serialized object
    """

    if isinstance(obj, BaseModel):
        # Serialize by alias so that our camelCase models leave the service
        # with camelCase field names
        return obj.model_dump(by_alias=True)
    elif hasattr(obj, "__pydantic_model__"):
        return serialize(obj.__pydantic_model__)
    else:
        return obj


def access_blob(instrument_session: str, beamline: str) -> dict[str, Any]:
    """The access tag asking tiled to tag a node as raw data of this session
    on this instrument (see dls_tiled.tags): the runs blueapi writes go under
    <instrument>/<instrument session>/raw."""
    if utils.INSTRUMENT_SESSION_RE.match(instrument_session) is None:
        raise ValueError(
            "Unable to extract proposal and visit from "
            f"instrument session {instrument_session}"
        )
    return {"instrument": beamline, "session": instrument_session, "kind": "raw"}
