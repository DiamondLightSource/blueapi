"""
Preserve the concrete type of pydantic models sent as plan arguments.

The client tags each model with its type, e.g.
``{"__type__": "pkg.Region[pkg.LensMode]", ...fields}``, and the server rebuilds
it before validating the plan's arguments. Otherwise the server can only use the
plan's annotations, which loses the type for ``TypeVar``/``Any`` and subclasses.

Tags are only resolved from modules the server has already imported (a tag can
never cause an import) and must pass the server's ``is_allowed`` check. Anything
else falls back to the plain dictionary.
"""

import ast
import logging
import sys
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel

LOGGER = logging.getLogger(__name__)

TYPE_KEY = "__type__"


def qualified_type_name(cls: type) -> str | None:
    """
    Name a type, including the parameters of generic pydantic models,
    e.g. ``pkg.Region[pkg.LensMode, builtins.str]``.

    Returns None if the type cannot be named, e.g. a class defined in a function.
    """
    if not isinstance(cls, type):
        return None
    metadata = getattr(cls, "__pydantic_generic_metadata__", None)
    if metadata and metadata["origin"]:
        origin = qualified_type_name(metadata["origin"])
        args = [qualified_type_name(arg) for arg in metadata["args"]]
        if origin is None or None in args:
            # e.g. still parametrized by a TypeVar, so fall back to the origin
            return origin
        return f"{origin}[{', '.join(args)}]"  # type: ignore[arg-type]
    if "<locals>" in cls.__qualname__:
        return None
    return f"{cls.__module__}.{cls.__qualname__}"


def encode_value(value: Any) -> Any:
    """Recursively replace pydantic models with dicts tagged with their type."""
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
    model_type = type(model)
    # Computed fields cannot be passed back in when the model is rebuilt
    data = model.model_dump(
        mode="json", by_alias=True, exclude=set(model_type.model_computed_fields)
    )
    # model_dump drops the types of nested models, so encode those separately
    for name, field in model_type.model_fields.items():
        key = field.serialization_alias or field.alias or name
        if key in data and _contains_model(nested := getattr(model, name)):
            data[key] = encode_value(nested)
    if type_name := qualified_type_name(model_type):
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
    Recursively rebuild tagged models, innermost first, so nested models keep
    their types. Tags that are not allowed or cannot be resolved are dropped.
    """
    match value:
        case list():
            return [decode_value(v, is_allowed) for v in value]
        case Mapping():
            data = {
                k: decode_value(v, is_allowed)
                for k, v in value.items()
                if k != TYPE_KEY
            }
            if TYPE_KEY not in value:
                return data
            if model := resolve_type_name(value[TYPE_KEY], is_allowed):
                return model.model_validate(data)
            LOGGER.warning(
                "Ignoring type %r: not an allowed, already imported pydantic model",
                value[TYPE_KEY],
            )
            return data
        case _:
            return value


def resolve_type_name(
    type_name: Any, is_allowed: Callable[[type], bool]
) -> type[BaseModel] | None:
    """
    Resolve a name from `qualified_type_name` to an allowed pydantic model,
    without importing anything. Returns None if that is not possible.
    """
    if not isinstance(type_name, str):
        return None
    try:
        # Only parses the name, nothing is evaluated
        node = ast.parse(type_name.strip(), mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        return None
    model = _resolve_node(node, is_allowed)
    return model if isinstance(model, type) and issubclass(model, BaseModel) else None


def _resolve_node(node: ast.expr, is_allowed: Callable[[type], bool]) -> type | None:
    match node:
        case ast.Attribute():
            cls = _find_imported(ast.unparse(node))
            if not isinstance(cls, type):
                return None
            if issubclass(cls, BaseModel) and not is_allowed(cls):
                return None
            return cls
        case ast.Subscript(value=origin_node, slice=params):
            origin = _resolve_node(origin_node, is_allowed)
            if origin is None or not issubclass(origin, BaseModel):
                return None
            arg_nodes = params.elts if isinstance(params, ast.Tuple) else [params]
            args = [_resolve_node(arg, is_allowed) for arg in arg_nodes]
            if None in args:
                return None
            try:
                return origin[tuple(args)]  # type: ignore[index]
            except Exception:  # e.g. not generic, or a parameter pydantic rejects
                return None
        case _:
            return None


def _find_imported(path: str) -> Any:
    """Look up ``module.attr...`` using the longest already imported module."""
    parts = path.split(".")
    if any(part.startswith("__") for part in parts):
        return None  # e.g. mod.__class__ could reach arbitrary types
    for i in range(len(parts) - 1, 0, -1):
        if (module := sys.modules.get(".".join(parts[:i]))) is not None:
            obj: Any = module
            for attr in parts[i:]:
                obj = getattr(obj, attr, None)
            return obj
    return None
