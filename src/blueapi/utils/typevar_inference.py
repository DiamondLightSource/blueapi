"""
Infer a plan's TypeVars from the devices passed to it.

For ``set_absolute(movable: Movable[T], value: T)``, the plan's own annotations
cannot say what ``value`` is. But the device passed as ``movable`` declares it,
e.g. ``class InsertionDevicePolarisation(Locatable[Pol])``, so ``T`` is bound to
``Pol`` and ``value`` is validated as a ``Pol``.

For ``move(moves: Mapping[Movable[T], T])``, ``T`` is bound separately for each
entry from its own key, so each value is validated against its own device.
"""

from collections.abc import Mapping
from typing import Any, TypeVar, get_args, get_origin

from pydantic import TypeAdapter, ValidationError, create_model


def validate_with_inferred_types(
    annotations: Mapping[str, Any], values: Mapping[str, Any]
) -> dict[str, Any]:
    """
    Revalidate values whose annotations use a TypeVar that can be inferred from
    the objects passed for other parameters. Returns only the revalidated values.

    Raises:
        pydantic.ValidationError: If a value does not match the inferred type
    """
    per_entry = {
        name: _validate_entries(name, *types, values[name])
        for name, annotation in annotations.items()
        if isinstance(values.get(name), Mapping)
        and (types := _per_entry_types(annotation))
    }
    bindings, sources = infer_typevars(annotations, values)
    fields = {
        name: (narrowed, ...)
        for name, annotation in annotations.items()
        if name in values
        and name not in sources | per_entry.keys()
        and (narrowed := substitute(annotation, bindings)) is not annotation
    }
    if not fields:
        return per_entry
    model = create_model("InferredPlanArguments", **fields)  # type: ignore[call-overload]
    validated = model.model_validate({name: values[name] for name in fields})
    return per_entry | {name: getattr(validated, name) for name in fields}


def _per_entry_types(annotation: Any) -> tuple[Any, TypeVar] | None:
    """
    For a mapping whose value type is given by its own key, e.g.
    ``Mapping[Movable[T], T]``, return the key annotation and the value's TypeVar.
    """
    origin, args = get_origin(annotation), get_args(annotation)
    if not (
        isinstance(origin, type) and issubclass(origin, Mapping) and len(args) == 2
    ):
        return None
    key, value = args
    return (
        (key, value) if isinstance(value, TypeVar) and value in get_args(key) else None
    )


def _validate_entries(
    name: str, key_annotation: Any, value_type: TypeVar, mapping: Mapping[Any, Any]
) -> dict[Any, Any]:
    validated, errors = {}, []
    for key, value in mapping.items():
        bindings, _ = infer_typevars({"key": key_annotation}, {"key": key})
        if value_type not in bindings:
            validated[key] = value
            continue
        try:
            validated[key] = TypeAdapter(bindings[value_type]).validate_python(value)
        except ValidationError as e:
            loc = (name, getattr(key, "name", str(key)))
            errors += [
                {"type": err["type"], "loc": loc + err["loc"], "input": err["input"]}
                | ({"ctx": err["ctx"]} if "ctx" in err else {})
                for err in e.errors()
            ]
    if errors:
        raise ValidationError.from_exception_data("InferredPlanArguments", errors)
    return validated


def infer_typevars(
    annotations: Mapping[str, Any], values: Mapping[str, Any]
) -> tuple[dict[TypeVar, Any], set[str]]:
    """
    Bind TypeVars used as parameters of generic annotations (e.g. ``Movable[T]``)
    to the type the passed object declares for that generic (e.g. ``Pol``).
    TypeVars bound to conflicting types are left unbound.

    Returns:
        The bindings, and the names of the parameters they were inferred from
    """
    bindings: dict[TypeVar, Any] = {}
    conflicts: set[TypeVar] = set()
    sources: set[str] = set()
    for name, annotation in annotations.items():
        origin = get_origin(annotation)
        if origin is None or name not in values:
            continue
        declared = _declared_args_of(values[name], origin)
        if declared is None:
            continue
        for param, arg in zip(get_args(annotation), declared, strict=False):
            if isinstance(param, TypeVar) and not isinstance(arg, TypeVar):
                sources.add(name)
                if bindings.setdefault(param, arg) != arg:
                    conflicts.add(param)
    for param in conflicts:
        del bindings[param]
    return bindings, sources


def _declared_args_of(value: Any, target: Any) -> tuple[Any, ...] | None:
    """
    Find the arguments an object gives the generic ``target``, including ones only
    set when it was created, e.g. ``Detector[LensMode](...)``.
    """
    created_as = getattr(value, "__orig_class__", None)
    if (cls := get_origin(created_as)) is None:
        return _declared_args(type(value), target)
    params = getattr(cls, "__parameters__", ())
    return _declared_args(
        cls, target, dict(zip(params, get_args(created_as), strict=False))
    )


def _declared_args(
    cls: type, target: Any, substitutions: Mapping[Any, Any] | None = None
) -> tuple[Any, ...] | None:
    """
    Find the arguments ``cls`` gives the generic ``target`` anywhere in its bases,
    e.g. ``Motor -> StandardMovable[float] -> ... -> Movable[float]`` gives
    ``(float,)``.
    """
    for base in getattr(cls, "__orig_bases__", ()):
        origin = get_origin(base) or base
        args = tuple(substitute(a, substitutions or {}) for a in get_args(base))
        if origin is target:
            return args
        if isinstance(origin, type) and origin is not cls:
            params = getattr(origin, "__parameters__", ())
            found = _declared_args(
                origin, target, dict(zip(params, args, strict=False))
            )
            if found is not None:
                return found
    return None


def substitute(annotation: Any, bindings: Mapping[TypeVar, Any]) -> Any:
    """Replace bound TypeVars in an annotation, e.g. ``list[T] -> list[Pol]``."""
    if isinstance(annotation, TypeVar):
        return bindings.get(annotation, annotation)
    params = getattr(annotation, "__parameters__", ())
    if params and any(p in bindings for p in params):
        return annotation[tuple(bindings.get(p, p) for p in params)]
    return annotation
