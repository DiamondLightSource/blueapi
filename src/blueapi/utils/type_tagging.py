"""
Preserve the concrete type of pydantic models and dataclasses sent as plan
arguments.

The client tags each model with its type, e.g.
``{"__type__": "pkg.Region[pkg.LensMode]", ...fields}``, and the server rebuilds
it before validating the plan's arguments. Otherwise the server can only use the
plan's annotations, which loses the type for ``TypeVar``/``Any`` and subclasses.

Tags are only resolved from modules the server has already imported (a tag can
never cause an import) and must pass the server's ``is_allowed`` check. Anything
else falls back to the plain dictionary.
"""

import ast
import dataclasses
import logging
import sys
from collections.abc import Callable, Mapping
from functools import lru_cache
from typing import Any, TypeGuard, get_origin

from pydantic import BaseModel, TypeAdapter

LOGGER = logging.getLogger(__name__)

TYPE_KEY = "__type__"


def is_model_type(cls: Any) -> TypeGuard[type]:
    """Whether a type is a pydantic model or a (standard or pydantic) dataclass."""
    return isinstance(cls, type) and (
        issubclass(cls, BaseModel) or dataclasses.is_dataclass(cls)
    )


def _is_model(value: Any) -> bool:
    return isinstance(value, BaseModel) or (
        dataclasses.is_dataclass(value) and not isinstance(value, type)
    )


# lru_cache stores the TypeAdapter created for each type and returns the stored
# one on later calls with the same type, instead of creating a new one each time.
# This matters for dataclasses: every new TypeAdapter rebuilds the dataclass's
# validation schema (~250x slower than reusing one), which adds up for e.g. lists
# of dataclasses. Pydantic models are cheap either way, as their schema is stored
# on the class. maxsize bounds memory, as every parametrized generic is a
# separate key; the least recently used adapter is dropped first.
@lru_cache(maxsize=256)
def _adapter(cls: Any) -> TypeAdapter:
    return TypeAdapter(cls)


def qualified_type_name(cls: type) -> str | None:
    """
    Name a type, including the parameters of generic pydantic models,
    e.g. ``pkg.Region[pkg.LensMode, builtins.str]``. Generic dataclasses do not
    keep their parameters at runtime, so only the class is named.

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
    """Recursively replace models and dataclasses with dicts tagged with their type."""
    if _is_model(value):
        return _encode_model(value)
    match value:
        case list() | tuple():
            return [encode_value(v) for v in value]
        case Mapping():
            return {k: encode_value(v) for k, v in value.items()}
        case _:
            return value


def _encode_model(model: Any) -> dict[str, Any]:
    model_type = type(model)
    # Computed fields cannot be passed back in when the model is rebuilt
    decorators = getattr(model_type, "__pydantic_decorators__", None)
    computed = set(decorators.computed_fields) if decorators else set()
    data = _adapter(model_type).dump_python(
        model, mode="json", by_alias=True, exclude=computed
    )
    # Dumping drops the types of nested models, so encode those separately
    for name, key in _field_keys(model_type).items():
        if key in data and _contains_model(nested := getattr(model, name)):
            data[key] = encode_value(nested)
    if type_name := qualified_type_name(model_type):
        data[TYPE_KEY] = type_name
    return data


def _field_keys(cls: type) -> dict[str, str]:
    """Map field names to the keys they are dumped as."""
    # Set on pydantic models and pydantic dataclasses, not standard dataclasses
    if fields := getattr(cls, "__pydantic_fields__", None):
        return {
            name: field.serialization_alias or field.alias or name
            for name, field in fields.items()
        }
    return {field.name: field.name for field in dataclasses.fields(cls)}  # type: ignore[arg-type]


def _contains_model(value: Any) -> bool:
    if _is_model(value):
        return True
    match value:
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
                return _adapter(model).validate_python(data)
            LOGGER.warning(
                "Ignoring type %r: not an allowed, already imported model",
                value[TYPE_KEY],
            )
            return data
        case _:
            return value


def resolve_type_name(type_name: Any, is_allowed: Callable[[type], bool]) -> Any:
    """
    Resolve a name from `qualified_type_name` to an allowed model or dataclass
    (possibly parametrized), without importing anything. Returns None if that is
    not possible.
    """
    if not isinstance(type_name, str):
        return None
    try:
        # Only parses the name, nothing is evaluated
        node = ast.parse(type_name.strip(), mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        return None
    model = _resolve_node(node, is_allowed)
    return model if is_model_type(get_origin(model) or model) else None


def _resolve_node(node: ast.expr, is_allowed: Callable[[type], bool]) -> Any:
    match node:
        case ast.Attribute():
            cls = _find_imported(ast.unparse(node))
            if not isinstance(cls, type):
                return None
            if is_model_type(cls) and not is_allowed(cls):
                return None
            return cls
        case ast.Subscript(value=origin_node, slice=params):
            origin = _resolve_node(origin_node, is_allowed)
            if not is_model_type(origin):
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
