import logging
import re
from typing import Any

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
    """Collection of plans that can be accessed by name or attribute."""

    def __init__(self, client: ClientProtocol, plans: list[PlanModel]):
        self._cache = {
            model.name: Plan(name=model.name, model=model, client=client)
            for model in plans
        }
        for name, plan in self._cache.items():
            if name.startswith("_"):
                continue
            setattr(self, name, plan)

    def __getitem__(self, name: str) -> "Plan":
        return self._cache[name]

    def __getattr__(self, name: str) -> "Plan":
        raise AttributeError(f"No plan named '{name}' available")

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
            match info.get("kind"):
                case "var_positional":
                    return f"*{name}: {_pretty_type(info.get('items', {}))}"
                case "var_keyword":
                    values = info.get("additionalProperties")
                    if not isinstance(values, dict):
                        values = {}
                    return f"**{name}: {_pretty_type(values)}"
            typ = _pretty_type(info)
            if name in required:
                return f"{name}: {typ}"
            if info.get("default") is not None:
                return f"{name}: {typ} = {info['default']!r}"
            return f"{name}: {typ} | None = None"

        args = [_format_arg(name, info) for name, info in self.properties.items()]
        single_line = f"{self.name}({', '.join(args)})"

        if len(single_line) <= _REPR_MAX_LENGTH and len(args) <= _REPR_MAX_ARGS_INLINE:
            return single_line

        indent = "    "
        # Fall back to multiline if too many arguments or too long.
        multiline_args = ",\n".join(f"{indent}{arg}" for arg in args)
        return f"{self.name}(\n{multiline_args}\n)"


def _pretty_type(schema: dict[str, Any]) -> str:
    """Convert a JSON schema type definition into a readable Python type.

    Handles references, arrays, tuples, dicts, devices, unions, and primitive JSON
    schema types. Unknown or unsupported schemas fall back to ``Any`` where no
    useful type information is available.
    """
    if "$ref" in schema:
        return schema["$ref"].split("/")[-1]

    if schema.get("type") == "array":
        # Fixed length tuples give a schema for each position
        if "prefixItems" in schema:
            items = ", ".join(_pretty_type(s) for s in schema["prefixItems"])
            return f"tuple[{items}]"
        # The empty tuple has no prefixItems, only maxItems 0. tuple[()] is how
        # Python writes its type, as tuple[] is a syntax error and a bare tuple
        # means any length
        if schema.get("maxItems") == 0:
            return "tuple[()]"
        return f"list[{_pretty_type(schema.get('items', {}))}]"

    if schema.get("type") == "object" and "additionalProperties" in schema:
        # additionalProperties is true rather than a schema for Any
        values = schema["additionalProperties"]
        return f"dict[str, {_pretty_type(values if isinstance(values, dict) else {})}]"

    if "anyOf" in schema:
        return " | ".join(_pretty_type(s) for s in schema["anyOf"])

    json_type = schema.get("type")
    if isinstance(json_type, str):
        name = _JSON_TYPE_MAP.get(json_type, _short_name(json_type))
        # Devices list the types they are generic over, e.g. Movable[float]
        if types := schema.get("types"):
            return f"{name}[{', '.join(_short_name(t) for t in types)}]"
        return name

    return "Any"


def _short_name(qualified_name: str) -> str:
    """Remove module paths from a type name, e.g. ``ophyd_async.core.Device``."""
    return re.sub(r"\b(?:\w+\.)+(\w+)", r"\1", qualified_name)
