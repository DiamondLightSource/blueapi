"""
Client-side wrappers registered by default for common plans, see
`BlueapiClient.wrap_plan`.
"""

import inspect
from collections.abc import Callable
from typing import Any

import bluesky.plan_stubs as bps

from .plan_cache import Plan
from .protocols import ClientObjectRef


def _like_bluesky(bluesky_plan: Callable[..., Any]) -> Callable[..., Any]:
    """
    Make a wrapper for a ``moves: Mapping[Movable[T], T]`` plan on the server
    (e.g. dodal's ``move``) that is called exactly like ``bluesky_plan`` (e.g.
    ``bps.mv``), with its arguments, signature and docstring.
    """

    def wrapper(
        plan: Plan,
        *args: Any,
        group: Any = None,
        timeout: float | None = None,
        **kwargs: Any,
    ) -> Any:
        moves: dict[Any, Any] = {}
        # Pairs up arguments like bps.mv (toolz.partition), dropping an odd last one
        for device, value in zip(args[::2], args[1::2], strict=False):
            if (name := device_name(device)) in moves:
                # bluesky's mv raises this for the same device given twice
                raise ValueError("Can not compose overlapping cycles")
            moves[name] = value
        # Only send what was given, so plans without e.g. timeout still work
        optional = {"group": group, "timeout": timeout}
        params = {k: v for k, v in optional.items() if v is not None}
        return plan(moves=moves, **params, **kwargs)

    wrapper.__name__ = bluesky_plan.__name__
    wrapper.__qualname__ = bluesky_plan.__qualname__
    wrapper.__doc__ = bluesky_plan.__doc__
    signature = inspect.signature(bluesky_plan)
    plan_parameter = inspect.Parameter(
        "plan", inspect.Parameter.POSITIONAL_ONLY, annotation=Plan
    )
    wrapper.__signature__ = signature.replace(  # type: ignore[attr-defined]
        parameters=[plan_parameter, *signature.parameters.values()]
    )
    return wrapper


mv = _like_bluesky(bps.mv)
mvr = _like_bluesky(bps.mvr)


def device_name(device: Any) -> Any:
    """The name of a device from ``bc.devices``, or the value unchanged."""
    return device.name if isinstance(device, ClientObjectRef) else device


#: Wrappers applied to plans with these names, if the plan takes the given
#: parameters: (plan name, wrapper, required parameters)
DEFAULT_WRAPPERS: list[tuple[str, Callable[..., Any], set[str]]] = [
    ("move", mv, {"moves"}),
    ("move_relative", mvr, {"moves"}),
]
