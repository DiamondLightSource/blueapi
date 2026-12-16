import logging
from collections.abc import Callable, Mapping
from inspect import Parameter, signature
from typing import Any, Self, TypedDict, get_type_hints

from pydantic import Field, ValidationError

from blueapi.core import BlueskyContext
from blueapi.utils import BlueapiBaseModel
from blueapi.utils.typevar_inference import validate_with_inferred_types

LOGGER = logging.getLogger(__name__)


def _plain_parameter_annotations(function: Callable[..., Any]) -> dict[str, Any]:
    """
    Annotations of parameters taking a single value, for TypeVar inference.

    *args and **kwargs are left out because their annotations describe each
    element, while the value passed is the whole tuple or dict. For example, in
    ``f(movable: Movable[T], *values: T)``, ``T`` is inferred as ``float`` from
    the device, so ``(1.0, 2.0)`` would be validated as a single ``float`` and
    rejected. Left out, they keep the values pydantic has already validated.
    """
    try:
        hints = get_type_hints(function)
    except Exception:  # e.g. unresolvable forward references
        return {}
    return {
        name: hints[name]
        for name, parameter in signature(function).parameters.items()
        if name in hints
        and parameter.kind not in (Parameter.VAR_POSITIONAL, Parameter.VAR_KEYWORD)
    }


class Task(BlueapiBaseModel):
    """
    Task that will run a plan
    """

    name: str = Field(description="Name of plan to run")
    args: list[Any] = Field(
        description="Positional arguments to plan",
        default_factory=list,
        exclude_if=lambda args: not args,
    )
    params: Mapping[str, Any] = Field(
        description="Keyword arguments to plan, if any",
        default_factory=dict,
    )
    metadata: dict[str, Any] = Field(
        description="Any metadata to apply to all runs within this task",
        default_factory=dict,
    )

    def prepare_params(
        self, ctx: BlueskyContext
    ) -> tuple[list[Any], Mapping[str, Any]]:
        """
        Checks the configured plan parameters against context

        Args:
            ctx: Context holding plans and devices

        Returns:
            tuple[list[Any], Mapping[str, Any]]: The prepared *args and **kwargs
                                                 parameters for the plan.
        """
        try:
            return self._inner_prepare_params(ctx)
        except ValidationError as ve:
            raise TaskParameterError.from_validation_error(ve) from None
        except TypeError as te:
            raise TaskParameterError(
                "Invalid arguments to plan",
                [
                    InvalidTaskParameter(
                        loc=(), msg=str(te), type="TypeError", input=None
                    )
                ],
            ) from None

    def _inner_prepare_params(
        self, ctx: BlueskyContext
    ) -> tuple[list[Any], Mapping[str, Any]]:
        """Prepare positional and keyword arguments for a plan invocation.

        Bind the task's supplied arguments to the plan's signature, then validate
        them using the plan's Pydantic model. This also resolves injected device
        names to the corresponding devices in the context and applies parameter
        defaults defined by the model. TypeVars in the plan's annotations are then
        inferred from the devices passed (see blueapi.utils.typevar_inference), so
        e.g. ``value: T`` is validated against the type ``movable: Movable[T]``
        accepts.

        Construct the positional and keyword arguments according to the plan's
        parameter kinds, ensuring that positional-only, variadic, and
        keyword-only parameters are handled correctly.

        Args:
            ctx: The context containing the registered plan and its associated
                parameter model.

        Returns:
            A tuple containing the prepared positional and keyword arguments
            to pass to the plan.
        """
        plan = ctx.plans[self.name]

        sig = signature(plan.plan_function)
        bound = sig.bind_partial(*self.args, **self.params)

        validated = plan.model.model_validate(bound.arguments)
        values = {name: getattr(validated, name) for name in sig.parameters}
        # e.g. set_absolute(movable: Movable[T], value: T): bind T from the device
        values |= validate_with_inferred_types(
            _plain_parameter_annotations(plan.plan_function), values
        )

        args: list[Any] = []
        kwargs: dict[str, Any] = {}

        for name, parameter in sig.parameters.items():
            value = values[name]

            match parameter.kind:
                case Parameter.POSITIONAL_ONLY:
                    args.append(value)
                case Parameter.VAR_POSITIONAL:
                    args.extend(value)
                case Parameter.VAR_KEYWORD:
                    kwargs.update(value)
                case Parameter.POSITIONAL_OR_KEYWORD:
                    if name in bound.arguments and name not in self.params:
                        args.append(value)
                    else:
                        kwargs[name] = value
                case Parameter.KEYWORD_ONLY:
                    kwargs[name] = value

        return args, kwargs

    def do_task(self, ctx: BlueskyContext) -> None:
        LOGGER.info(
            f"Asked to run plan {self.name} with {self.params} and "
            f"metadata {self.metadata} for all runs"
        )
        plan = ctx.plans[self.name].plan_function
        prepared_args, prepared_kwargs = self.prepare_params(ctx)
        ctx.run_engine.md.update(self.metadata)
        result = ctx.run_engine(plan(*prepared_args, **prepared_kwargs))
        if isinstance(result, tuple):  # pragma: no cover
            # this is never true if the run_engine is configured correctly
            return None
        return result.plan_result


class InvalidTaskParameter(TypedDict):
    loc: tuple[str | int, ...]
    msg: str | None
    type: str | None
    input: Any | None


class TaskParameterError(ValueError):
    errors: list[InvalidTaskParameter]

    def __init__(self, message: str, errors: list[InvalidTaskParameter]):
        super().__init__(message)
        self.errors = errors

    @classmethod
    def from_validation_error(cls, error: ValidationError) -> Self:
        errors = [
            InvalidTaskParameter(
                loc=e.get("loc", []),
                msg=e.get("msg", None),
                type=e.get("type", None),
                input=e.get("input", None),
            )
            for e in error.errors()
        ]
        return cls(str(error), errors)

    def __reduce__(self):
        return (self.__class__, (*self.args, self.errors))
