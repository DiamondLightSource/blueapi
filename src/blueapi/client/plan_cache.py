import functools
import inspect
import logging
import re
from collections.abc import Callable
from types import NoneType, UnionType
from typing import Any, Union, get_args, get_origin

from blueapi.client.rest import InvalidParametersError
from blueapi.service.model import PlanModel, TaskRequest
from blueapi.worker.event import TaskError, TaskResult, TaskStatus

from .protocols import ClientProtocol

_REPR_MAX_LENGTH = 100
_REPR_MAX_ARGS_INLINE = 3
_JSON_TYPE_MAP = {
    "string": "str",
    "integer": "int",
    "boolean": "bool",
    "number": "float",
    "object": "dict",
}

log = logging.getLogger(__name__)


class PlanFailedError(Exception):
    def __init__(self, typ: str, message: str):
        super().__init__(message)
        self._type = typ


class PlanCache:
    """
    Collection of plans that can be accessed by name or attribute.

    It has no public methods, so that any plan name is available as an attribute.
    """

    def __init__(self, client: ClientProtocol, plans: list[PlanModel]):
        self._cache: dict[str, Plan | WrappedPlan] = {}
        for model in plans:
            self[model.name] = Plan(name=model.name, model=model, client=client)
        # Imported here as the default wrappers are written against this module
        from .plan_wrappers import DEFAULT_WRAPPERS

        for plan_name, wrapper, required in DEFAULT_WRAPPERS:
            plan = self._cache.get(plan_name)
            if isinstance(plan, Plan) and required <= plan.properties.keys():
                add_wrapper(self, plan_name, wrapper)

    def __getitem__(self, name: str) -> "Plan | WrappedPlan":
        return self._cache[name]

    def __setitem__(self, name: str, plan: "Plan | WrappedPlan") -> None:
        self._cache[name] = plan
        if not name.startswith("_"):
            setattr(self, name, plan)

    def __getattr__(self, name: str) -> "Plan | WrappedPlan":
        raise AttributeError(f"No plan named '{name}' available")

    def __contains__(self, name: object) -> bool:
        return name in self._cache

    def __iter__(self):
        return iter(self._cache.values())

    def __repr__(self) -> str:
        return f"PlanCache({len(self._cache)} plans)"


class Plan:
    """Callable client-side reference to a registered BlueAPI plan."""

    def __init__(self, name: str, model: PlanModel, client: ClientProtocol):
        self.name = name
        self.model = model
        self._client = client
        self.__doc__ = model.description

    def __call__(self, *args, **kwargs) -> Any:
        """Execute the plan with the supplied arguments.

        Positional arguments are mapped to parameters in the order defined by
        the plan's parameter schema. Keyword arguments are passed by name.

        Returns:
            The result returned by the plan.

        Raises:
            PlanFailedError: If plan execution fails on the server.
            TypeError: If the supplied arguments do not match the plan
                parameter schema.
        """
        req = TaskRequest(
            name=self.name,
            args=list(args),
            params=kwargs,
            instrument_session=self._client.instrument_session,
        )
        try:
            match self._client.run_task(req):
                case TaskStatus(result=TaskResult(result=res)):
                    return res
                case TaskStatus(result=TaskError(type=typ, message=msg)):
                    raise PlanFailedError(typ, msg)
        except InvalidParametersError as ipe:
            raise TypeError(ipe.message()) from None

    @property
    def help_text(self) -> str:
        return self.model.description or f"Plan {self!r}"

    @property
    def properties(self) -> dict[str, Any]:
        return self.model.parameter_schema.get("properties", {})

    @property
    def required(self) -> list[str]:
        return self.model.parameter_schema.get("required", [])

    def __repr__(self) -> str:
        """Return a signature-like representation of the plan.

        The representation includes parameter types and defaults derived from
        the plan's JSON schema. Short signatures are rendered on one line;
        longer signatures are formatted across multiple lines.
        """
        required = set(self.required)

        def _format_arg(name: str, info: dict[str, Any]) -> str:
            typ = _pretty_type(info)
            default = info.get("default")

            if name in required:
                return f"{name}: {typ}"
            if default := info.get("default"):
                return f"{name}: {typ} = {default!r}"
            return f"{name}: {typ} | None = None"

        args = [_format_arg(name, info) for name, info in self.properties.items()]
        return _format_signature(self.name, args)


class WrappedPlan:
    """A plan on the server called through a client-side wrapper, see
    `BlueapiClient.wrap_plan`."""

    def __init__(self, name: str, plan: Plan, wrapper: Callable[..., Any]):
        self.name = name
        self.plan = plan
        self._wrapper = wrapper
        functools.update_wrapper(self, wrapper)
        # Show the wrapper's own arguments, without the plan passed to it
        parameters = list(inspect.signature(wrapper).parameters.values())[1:]
        self.__signature__ = inspect.signature(wrapper).replace(parameters=parameters)

    def __call__(self, *args, **kwargs) -> Any:
        return self._wrapper(self.plan, *args, **kwargs)

    @property
    def model(self) -> PlanModel:
        """The server plan's model, e.g. for its parameter schema."""
        return self.plan.model

    @property
    def help_text(self) -> str:
        return inspect.getdoc(self._wrapper) or self.plan.help_text

    def __repr__(self) -> str:
        """Return a signature-like representation, in the same style as `Plan`."""
        args: list[str] = []
        previous = None
        for parameter in self.__signature__.parameters.values():
            if previous is _POSITIONAL_ONLY and parameter.kind is not _POSITIONAL_ONLY:
                args.append("/")
            if parameter.kind is _KEYWORD_ONLY and previous not in (
                _VAR_POSITIONAL,
                _KEYWORD_ONLY,
            ):
                args.append("*")
            args.append(_format_parameter(parameter))
            previous = parameter.kind
        if previous is _POSITIONAL_ONLY:
            args.append("/")
        return _format_signature(self.name, args)


def add_wrapper(
    plans: PlanCache,
    plan_name: str,
    wrapper: Callable[..., Any],
    name: str | None = None,
) -> None:
    """
    Replace or add a plan in ``plans`` that calls ``wrapper`` with the server plan
    ``plan_name``. Usually used through the `BlueapiClient.wrap_plan` decorator.

    Raises:
        AttributeError: If there is no plan called ``plan_name``
    """
    if plan_name not in plans:
        raise AttributeError(f"No plan named '{plan_name}' available")
    plan = plans[plan_name]
    while isinstance(plan, WrappedPlan):
        plan = plan.plan
    exposed_as = name or plan_name
    plans[exposed_as] = WrappedPlan(exposed_as, plan, wrapper)


_POSITIONAL_ONLY = inspect.Parameter.POSITIONAL_ONLY
_VAR_POSITIONAL = inspect.Parameter.VAR_POSITIONAL
_KEYWORD_ONLY = inspect.Parameter.KEYWORD_ONLY
_VAR_KEYWORD = inspect.Parameter.VAR_KEYWORD


def _format_signature(name: str, args: list[str]) -> str:
    """Render ``name(args)``, across multiple lines if it is long."""
    single_line = f"{name}({', '.join(args)})"
    if len(single_line) <= _REPR_MAX_LENGTH and len(args) <= _REPR_MAX_ARGS_INLINE:
        return single_line
    indent = "    "
    multiline_args = ",\n".join(f"{indent}{arg}" for arg in args)
    return f"{name}(\n{multiline_args}\n)"


def _format_parameter(parameter: inspect.Parameter) -> str:
    typ = _pretty_annotation(parameter.annotation)
    if parameter.kind is _VAR_POSITIONAL:
        return f"*{parameter.name}: {typ}"
    if parameter.kind is _VAR_KEYWORD:
        return f"**{parameter.name}: {typ}"
    if parameter.default is inspect.Parameter.empty:
        return f"{parameter.name}: {typ}"
    return f"{parameter.name}: {typ} = {parameter.default!r}"


def _pretty_annotation(annotation: Any) -> str:
    """Render a Python annotation without module paths, e.g.
    ``Union[bluesky.protocols.Movable[Any], Any]`` as ``Movable[Any] | Any``."""
    if annotation is inspect.Parameter.empty:
        return "Any"
    if annotation is None or annotation is NoneType:
        return "None"
    if annotation is Ellipsis:
        return "..."
    origin, args = get_origin(annotation), get_args(annotation)
    if origin is Union or origin is UnionType:
        return " | ".join(_pretty_annotation(arg) for arg in args)
    if origin is not None:
        name = getattr(origin, "__name__", None) or str(origin).split(".")[-1]
        return f"{name}[{', '.join(_pretty_annotation(arg) for arg in args)}]"
    if isinstance(annotation, type):
        return annotation.__name__
    return re.sub(r"\b(?:\w+\.)+(\w+)", r"\1", str(annotation))


def _pretty_type(schema: dict[str, Any]) -> str:
    """Convert a JSON schema type definition into a readable Python type.

    Handles references, arrays, unions, and primitive JSON schema types.
    Unknown or unsupported schemas fall back to ``Any`` where no useful type
    information is available.
    """
    if "$ref" in schema:
        return schema["$ref"].split("/")[-1]

    if schema.get("type") == "array":
        item_schema = schema.get("items", {})
        inner = _pretty_type(item_schema)
        return f"list[{inner}]"

    if "anyOf" in schema:
        return " | ".join(_pretty_type(s) for s in schema["anyOf"])

    json_type = schema.get("type")
    if isinstance(json_type, str):
        return _JSON_TYPE_MAP.get(json_type, json_type.split(".")[-1])

    return "Any"
