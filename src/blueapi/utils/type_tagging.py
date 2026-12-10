"""
Preserve the concrete type of pydantic models sent as plan arguments.

When a client sends a pydantic model as a plan argument, it is serialized to
JSON and the server only receives a plain dictionary. The server then relies
on the plan's type annotations to rebuild the model, which fails when the
annotation is a ``TypeVar``/``Any`` (the dict is passed through as-is) or a
base class (the model is rebuilt as the base class, losing subclass fields).

To avoid this, the client tags each model with its fully qualified type name::

    {"__type__": "my_pkg.regions.Region[my_pkg.lens.LensMode]", "name": ...}

and the server rebuilds the model from the tag before the plan's own
parameter validation runs.

Rebuilding a type named by a client is a deserialization risk, so the server
only resolves tags that:

- name a class in a module that is **already imported** (modules are never
  imported because of a tag, so no new code can be executed), and
- pass the ``is_allowed`` check supplied by the server (by default: a pydantic
  model defined in one of the packages the server loads plans/devices from).

Tags that cannot be resolved or are not allowed are dropped with a warning and
the value falls back to the plain dictionary, i.e. the previous behaviour.
"""

import logging
import sys
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel

LOGGER = logging.getLogger(__name__)

TYPE_KEY = "__type__"


def qualified_type_name(cls: type) -> str | None:
    """
    Get a name for a type that can be resolved by `resolve_type_name`.

    Parametrized pydantic generic models include their parameters, e.g.
    ``pkg.Region[pkg.LensMode, builtins.str]``.

    Args:
        cls: The type to name

    Returns:
        str | None: The name, or None if the type cannot be named in a way that
            can be resolved (e.g. locally defined classes)
    """
    if isinstance(cls, type) and issubclass(cls, BaseModel):
        metadata = cls.__pydantic_generic_metadata__
        if (origin := metadata["origin"]) is not None:
            origin_name = qualified_type_name(origin)
            arg_names = [qualified_type_name(arg) for arg in metadata["args"]]
            if origin_name is None:
                return None
            if any(name is None for name in arg_names):
                # e.g. still parametrized by a TypeVar - the unparametrized
                # model is the best we can do
                return origin_name
            return f"{origin_name}[{', '.join(arg_names)}]"  # type: ignore[arg-type]
    if not isinstance(cls, type) or "<locals>" in cls.__qualname__:
        return None
    return f"{cls.__module__}.{cls.__qualname__}"


def encode_value(value: Any) -> Any:
    """
    Recursively tag pydantic models in a value with their type so the server
    can rebuild them. Other values are returned unchanged.

    Args:
        value: Plan argument to encode

    Returns:
        Any: The value with models replaced by tagged dictionaries
    """
    match value:
        case BaseModel():
            return _encode_model(value)
        case list() | tuple():
            return [encode_value(v) for v in value]
        case Mapping():
            return {k: encode_value(v) for k, v in value.items()}
        case _:
            return value


def _encode_model(model: BaseModel) -> dict[str, Any]:
    data = model.model_dump(mode="json", by_alias=True)
    # Computed fields are derived from the other fields and cannot be passed back
    # in when the model is rebuilt (fails for models that forbid extra fields)
    for name, computed in type(model).model_computed_fields.items():
        data.pop(computed.alias or name, None)
    # Nested models are dumped as plain dicts - replace them with tagged
    # versions so their concrete types are preserved too
    for name, field in type(model).model_fields.items():
        key = field.serialization_alias or field.alias or name
        if key in data:
            nested = getattr(model, name)
            if _contains_model(nested):
                data[key] = encode_value(nested)
    if (type_name := qualified_type_name(type(model))) is not None:
        data[TYPE_KEY] = type_name
    return data


def _contains_model(value: Any) -> bool:
    match value:
        case BaseModel():
            return True
        case list() | tuple():
            return any(_contains_model(v) for v in value)
        case Mapping():
            return any(_contains_model(v) for v in value.values())
        case _:
            return False


def decode_value(value: Any, is_allowed: Callable[[type], bool]) -> Any:
    """
    Recursively rebuild tagged models in a value received from a client.

    Values are rebuilt from the innermost outwards so that nested models keep
    their concrete types when the outer model is validated.

    Args:
        value: Plan argument received from a client
        is_allowed: Check whether a resolved type may be constructed

    Returns:
        Any: The value with tagged dictionaries replaced by models where
            possible
    """
    match value:
        case list():
            return [decode_value(v, is_allowed) for v in value]
        case Mapping() if TYPE_KEY in value:
            data = {
                k: decode_value(v, is_allowed)
                for k, v in value.items()
                if k != TYPE_KEY
            }
            type_name = value[TYPE_KEY]
            model = (
                resolve_type_name(type_name, is_allowed)
                if isinstance(type_name, str)
                else None
            )
            if model is None:
                LOGGER.warning(
                    "Ignoring type %r - it is not an allowed, already imported "
                    "pydantic model. Falling back to the plan's type annotations.",
                    type_name,
                )
                return data
            return model.model_validate(data)
        case Mapping():
            return {k: decode_value(v, is_allowed) for k, v in value.items()}
        case _:
            return value


def resolve_type_name(
    type_name: str, is_allowed: Callable[[type], bool]
) -> type[BaseModel] | None:
    """
    Resolve a name created by `qualified_type_name` to a pydantic model.

    Only modules that are already imported are searched. The model (and any
    pydantic models used as generic parameters) must pass ``is_allowed``.

    Args:
        type_name: Name of the type, e.g. ``pkg.Region[pkg.LensMode]``
        is_allowed: Check whether a resolved model may be constructed

    Returns:
        type[BaseModel] | None: The model, or None if it cannot be resolved or
            is not allowed
    """
    try:
        origin_name, arg_names = _split_generic(type_name)
    except ValueError:
        return None
    origin = _resolve_class(origin_name)
    if not (
        isinstance(origin, type)
        and issubclass(origin, BaseModel)
        and is_allowed(origin)
    ):
        return None
    if not arg_names:
        return origin

    args = []
    for arg_name in arg_names:
        if "[" in arg_name:
            arg = resolve_type_name(arg_name, is_allowed)
        else:
            arg = _resolve_class(arg_name)
            if isinstance(arg, type) and issubclass(arg, BaseModel):
                arg = arg if is_allowed(arg) else None
        if not isinstance(arg, type):
            return None
        args.append(arg)
    try:
        return origin[tuple(args)]  # type: ignore[index]
    except TypeError:
        return None


def _resolve_class(path: str) -> Any:
    parts = path.split(".")
    # Find the longest prefix that is an imported module. Never import
    # anything: a tag must not be able to cause new code to run.
    for i in range(len(parts) - 1, 0, -1):
        if (module := sys.modules.get(".".join(parts[:i]))) is not None:
            obj: Any = module
            for attr in parts[i:]:
                obj = getattr(obj, attr, None)
            return obj
    return None


def _split_generic(type_name: str) -> tuple[str, list[str]]:
    """Split ``a.B[c.D, e.F[g.H]]`` into ``("a.B", ["c.D", "e.F[g.H]"])``"""
    type_name = type_name.strip()
    if "[" not in type_name:
        return type_name, []
    if not type_name.endswith("]"):
        raise ValueError(f"Malformed type name {type_name}")
    start = type_name.index("[")
    inner = type_name[start + 1 : -1]
    args: list[str] = []
    depth = 0
    current = ""
    for char in inner:
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth < 0:
                raise ValueError(f"Malformed type name {type_name}")
        if char == "," and depth == 0:
            args.append(current.strip())
            current = ""
        else:
            current += char
    if depth != 0:
        raise ValueError(f"Malformed type name {type_name}")
    args.append(current.strip())
    return type_name[:start], args
