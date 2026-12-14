import logging
import sys
from collections import deque
from collections.abc import Callable
from dataclasses import InitVar, dataclass, field, fields, is_dataclass
from importlib import import_module, metadata
from inspect import Parameter, isclass, signature
from types import ModuleType, NoneType, UnionType
from typing import (
    Any,
    TypeVar,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

from bluesky.protocols import HasName
from bluesky.run_engine import RunEngine
from ophyd_async.core import NotConnectedError, PathProvider
from pydantic import (
    BaseModel,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    create_model,
)
from pydantic.fields import FieldInfo
from pydantic.json_schema import JsonSchemaValue, SkipJsonSchema
from pydantic_core import CoreSchema, core_schema

from blueapi import __version__, utils
from blueapi.config import (
    ApplicationConfig,
    DeviceManagerSource,
    EnvironmentConfig,
    PlanSource,
    ServiceAccount,
    TiledConfig,
)
from blueapi.core.protocols import DeviceManager
from blueapi.utils import (
    BlueapiPlanModelConfig,
    is_function_sourced_from_module,
    load_module_all,
)
from blueapi.utils.invalid_config_error import InvalidConfigError
from blueapi.utils.path_provider import StartDocumentPathProvider
from blueapi.utils.type_tagging import is_model_type

from .bluesky_types import (
    BLUESKY_PROTOCOLS,
    AsyncDevice,
    BlueapiDevice,
    Device,
    Plan,
    PlanGenerator,
    is_bluesky_compatible_device,
    is_bluesky_plan_generator,
)

LOGGER = logging.getLogger(__name__)


if "ophyd" in sys.modules:
    # This is an awful hack/workaround to avoid blueapi hanging on shutdown when
    # EPICS environment variables are set.
    # See https://github.com/DiamondLightSource/blueapi/issues/1147#issuecomment-3242278545
    from ophyd import EpicsSignal

    _ = EpicsSignal("libca bug workaround")


def is_compatible(val: Device, target: type, args: tuple[type, ...] | None):
    return isinstance(val, target) and is_compatible_args(val, target, args)


def generic_bounds(val: Device, target: type) -> tuple[type, ...]:
    for base in getattr(val, "__orig_bases__", ()):
        if (get_origin(base) or base) == target:
            return get_args(base)
    return ()


def is_compatible_args(val: Device, target: type, args: tuple[type, ...] | None):
    return (not args) or all(
        actual is Any
        or type(actual) is TypeVar
        or type(expected) is TypeVar
        or expected == actual
        or issubclass(actual, expected)
        for expected, actual in zip(args, generic_bounds(val, target), strict=False)
    )


def qualified_name(target: type) -> str:
    module_name = f"{target.__module__}." if target.__module__ != "builtins" else ""
    name = target.__qualname__ if hasattr(target, "__qualname__") else target.__name__
    if isinstance(target, TypeVar):
        return "Any"
    return f"{module_name}{name}"


def qualified_generic_name(target: type) -> str:
    args = get_args(target)
    subscript = (
        "[" + ", ".join(qualified_name(arg) for arg in args) + "]" if args else ""
    )
    return f"{qualified_name(target)}{subscript}"


def is_bluesky_type(typ: Any) -> bool:
    return (
        typ in BLUESKY_PROTOCOLS
        or isinstance(typ, BLUESKY_PROTOCOLS)
        or (isinstance(typ, type) and issubclass(typ, AsyncDevice))
    )


@dataclass
class BlueskyContext:
    """
    Context for building a Bluesky application.

    The context holds the RunEngine and any plans/devices that you may want to use.
    """

    configuration: InitVar[ApplicationConfig | None] = None

    run_engine: RunEngine = field(
        default_factory=lambda: RunEngine(context_managers=[], call_returns_result=True)
    )
    tiled_conf: TiledConfig | None = field(default=None, init=False, repr=False)
    path_provider: PathProvider | None = None
    plans: dict[str, Plan] = field(default_factory=dict)
    devices: dict[str, BlueapiDevice] = field(default_factory=dict)

    _reference_cache: dict[type, type] = field(default_factory=dict)
    # Pydantic models that may be rebuilt from the type sent by a client with a
    # plan argument, see blueapi.utils.type_tagging and allow_models
    _allowed_model_modules: set[str] = field(default_factory=set, repr=False)
    _allowed_model_classes: set[type] = field(default_factory=set, repr=False)
    _warned_name_clash: bool = field(default=False, init=False, repr=False)

    def __post_init__(self, configuration: ApplicationConfig | None):
        self.run_engine.md.setdefault("versions", {})["blueapi"] = __version__

        if not configuration:
            return
        if configuration.numtracker is not None:
            # The numtracker client itself is wired up by the service, see
            # blueapi.service.interface.context
            if configuration.env.metadata is None:
                raise InvalidConfigError(
                    "Numtracker url has been configured, but there is no instrument or"
                    " instrument_session in the environment metadata"
                )

            path_provider = StartDocumentPathProvider()

            self.run_engine.subscribe(path_provider.run_start, "start")
            self.run_engine.subscribe(path_provider.run_stop, "stop")
            self.path_provider = path_provider

        self.with_config(configuration.env)

        if (tiled_conf := configuration.tiled) is not None and tiled_conf.enabled:
            if configuration.env.metadata is None:
                raise InvalidConfigError(
                    "Tiled has been configured but `instrument` metadata is not set - "
                    "this field is required to make authorization decisions."
                )
            if isinstance(tiled_conf.authentication, ServiceAccount):
                if configuration.oidc is None:
                    raise InvalidConfigError(
                        "Tiled has been configured but oidc configuration is missing "
                        "this field is required to make authorization decisions."
                    )
                tiled_conf.authentication.token_url = configuration.oidc.token_endpoint
            self.tiled_conf = tiled_conf

    def allow_models(self, path: str) -> None:
        """
        Allow pydantic models and dataclasses to be sent as plan arguments with their
        type preserved, rather than being converted to the type the plan is
        annotated with as this won't wont if it is generic or abstract.

        Args:
            path: Either a module, allowing all models defined in it or its
                submodules (e.g. "ophyd_async.core" allows
                "ophyd_async.core._detector.TriggerInfo"), or a single model class
                (e.g. "ophyd_async.core.TriggerInfo")

        Raises:
            ValueError: If the path is neither a module nor a model or dataclass
        """
        try:
            module = import_module(path)
        except ModuleNotFoundError as e:
            if e.name != path:
                # Either a parent module is missing or the module failed to
                # import one of its own dependencies
                raise
            module_name, _, class_name = path.rpartition(".")
            try:
                model = getattr(import_module(module_name), class_name, None)
            except ValueError:  # path has no parent module, e.g. "missing"
                model = None
            if not is_model_type(model):
                raise ValueError(
                    f"Cannot allow models from '{path}': it is neither a module "
                    "nor a pydantic model or dataclass"
                ) from None
            LOGGER.info("Allowing model %s as a typed plan argument", path)
            self._allowed_model_classes.add(model)
        else:
            LOGGER.info("Allowing models from %s as typed plan arguments", path)
            self._allowed_model_modules.add(module.__name__)

    def is_allowed_model(self, model: type) -> bool:
        """
        Check whether a model or dataclass named by a client may be constructed when
        preparing plan arguments. Only models allowed via `allow_models` (or the
        `models` environment config) may be constructed, so a client cannot
        construct arbitrary types on the server.

        Args:
            model: The type named by the client

        Returns:
            bool: True if the model may be constructed
        """
        if not is_model_type(model):
            return False
        # Settings models read environment variables and files when constructed
        if (settings := sys.modules.get("pydantic_settings")) is not None and (
            issubclass(model, settings.BaseSettings)
        ):
            return False
        if model in self._allowed_model_classes:
            return True
        return any(
            model.__module__ == module or model.__module__.startswith(f"{module}.")
            for module in self._allowed_model_modules
        )

    def find_device(self, addr: str | list[str]) -> Device | None:
        """
        Find a device in this context, allows for recursive search.

        Args:
            addr (Union[str, List[str]]): Address of the device, examples:
                                          "motors", "motors.x"

        Returns:
            Optional[Device]: _description_
        """

        if isinstance(addr, str):
            return self.find_device(addr.split("."))

        head, *tail = addr
        if entry := self.devices.get(head):
            return entry.find_component(tail)
        return None

    def with_config(self, config: EnvironmentConfig) -> None:
        if config.metadata is not None:
            self.run_engine.md.update(config.metadata.model_dump())

        package_map = metadata.packages_distributions()
        packages = {src.module.split(".")[0] for src in config.sources}
        for pkg in packages:
            if root_pkg := package_map.get(pkg):
                version = metadata.version(root_pkg[0])
                LOGGER.info("Using package %s[%s]", root_pkg[0], version)

        for models in config.models:
            self.allow_models(models)

        for source in config.sources:
            mod = import_module(source.module)

            match source:
                case PlanSource():
                    LOGGER.info("Including plans from %s", source.module)
                    self.with_plan_module(mod)
                case DeviceManagerSource(mock=mock, name=name):
                    LOGGER.info(
                        "Including devices from 'deviceManager' source %s:%s",
                        source.module,
                        name,
                    )
                    manager = getattr(mod, name)
                    if not isinstance(manager, DeviceManager):
                        raise ValueError(
                            f"{name} in module {mod} is not a device manager"
                        )
                    self.with_device_manager(manager, mock)

        self._register_children(
            *self.devices.values()
        )  # to deal with multiple device managers, register children after all
        # top level devices from all device managers have been registered

        if not self.devices:
            LOGGER.warning(
                "Context had no devices after loading environment - are all modules "
                "included and marked with the correct 'kind'?"
            )
        if not self.plans:
            LOGGER.warning("Context had no plans registered after loading environment")

    def with_plan_module(self, module: ModuleType) -> None:
        """
        Register all functions in the module supplied as plans.
        Module should take the form:

        def plan_1(...) -> MsgGenerator:
            ...

        def _helper(...):
            ...

        def plan_2(...) -> MsgGenerator:
            ...

        __all__ = ["plan_1", "plan_2"]

        Args:
            module (ModuleType): Module to pass in
        """

        for obj in load_module_all(module):
            # The rule here is that we only inspect objects defined in the module
            # (as opposed to objects imported from other modules) to determine if
            # they are valid plans, unless there is an __all__ defined in the module,
            # in which case we only inspect objects listed there, regardless of their
            # original source module.
            if is_bluesky_plan_generator(obj) and (
                hasattr(module, "__all__")
                or is_function_sourced_from_module(obj, module)
            ):
                self.register_plan(obj)

    def with_device_manager(self, manager: DeviceManager, mock: bool = False):
        fixtures = {"path_provider": self.path_provider} if self.path_provider else {}
        build_result = manager.build_and_connect(mock=mock, fixtures=fixtures)

        for name, device in build_result.devices.items():
            name = getattr(device, "name", name)
            self.register_device(
                device, name, include_children=False
            )  # include_children=False so only register top-level devices not children

        if errs := build_result.build_errors:
            LOGGER.warning(
                f"{errs} errors while building devices",
                exc_info=ExceptionGroup(
                    "Errors while building devices", list(errs.values())
                ),
            )
        if errs := build_result.connection_errors:
            LOGGER.warning(
                f"{len(errs)} errors while connecting devices",
                exc_info=NotConnectedError(errs),
            )
        if not (
            build_result.devices
            or build_result.build_errors
            or build_result.connection_errors
        ):
            LOGGER.warning("Device manager did not build any devices")

        utils.report_successful_devices(build_result.devices, mock, LOGGER)

        return build_result.devices, {
            **build_result.build_errors,
            **build_result.connection_errors,
        }

    def register_plan(self, plan: PlanGenerator) -> PlanGenerator:
        """
        Register the argument as a plan in the context. Can be used as a decorator e.g.
        @ctx.plan
        def my_plan(a: int, b: str):
            ...

        Args:
            plan (PlanGenerator): Plan generator function to register

        Returns:
            PlanGenerator: The plan passed in for chaining/decorating
        """

        if not is_bluesky_plan_generator(plan):
            raise TypeError(f"{plan} is not a valid plan generator function")

        model = create_model(
            plan.__name__,
            __config__=BlueapiPlanModelConfig,
            **self._type_spec_for_function(plan),  # type: ignore
        )
        LOGGER.debug("Registering plan %s from %s", plan.__name__, plan.__module__)
        self.plans[plan.__name__] = Plan(
            name=plan.__name__,
            model=model,
            plan_function=plan,
            description=plan.__doc__,
        )
        return plan

    def register_device(
        self, device: Device, name: str | None = None, include_children: bool = True
    ) -> None:
        """
        Register an device in the context. The device needs to be registered with a
        name. If the device is Readable, Movable or Flyable it has a `name`
        attribute which can be used. The attribute can be overridden with the
        `name` parameter here. If the device conforms to a different protocol then
        the parameter must be used to name it.

        The include_children flag has been set to True so child devices are also
        registered. This function will therefore register for example the top-level
        device 'stage' and its children 'stage-x' 'stage-x-velocity'. If a name is
        already in use, the existing device is kept and the new one and its children
        are not registered.

        Args:
            device (Device): The device to register
            name (Optional[str], optional): A name for the device. Defaults to None.
            include_children: Flag to decide if child devices should be registered

        Raises:
            KeyError: If no name is found/supplied
            ValueError: If something has already been registered to the same name.
                        NB: The device itself might not have been registered.
        """
        if not is_bluesky_compatible_device(device):
            raise TypeError(f"{device} is not a Bluesky compatible device")

        if name is None:
            if isinstance(device, HasName):
                name = device.name
            else:
                raise KeyError(f"Must supply a name for this device: {device}")

        if added_device := self._add_device(name, device):
            if include_children:
                self._register_children(added_device)
        else:
            raise ValueError(f"Device name already registered: {name}")

    def _register_children(self, *devices: BlueapiDevice) -> None:
        """Register the children of every top-level device,
        once they are all registered."""
        buffer = deque(devices)
        while buffer:
            parent = buffer.popleft()
            if not isinstance(
                parent.device, AsyncDevice
            ):  # check for ophyd devices which don't have children
                continue
            parent_registered = self.devices.get(parent.name) is parent
            for attr, device in parent.device.children():
                if not device.name:
                    continue  # unnamed children are skipped and not registered
                child = (
                    self._add_device(device.name, device) if parent_registered else None
                )  # only register child device if its parent has been registered
                if child is None:  # for cases such as motor user_readback
                    # where _add_device would return None, it is still
                    # made into a BlueapiDevice to get added to the tree
                    # but it is not registered
                    child = BlueapiDevice(device.name, device)
                child.parent = parent
                parent.children[attr] = child
                buffer.append(child)

    def _add_device(self, name: str, device: Device) -> BlueapiDevice | None:
        """Add a device unless a different one is already registered as name."""

        wrapped = self.devices.setdefault(name, BlueapiDevice(name, device))
        if wrapped.device is not device:
            # Expected for e.g. a motor's user_readback, which has the motor's name.
            # The caller skips its children too, as their names start with this one
            if not self._warned_name_clash:
                LOGGER.warning(
                    "Some devices were not registered as their names are in use, "
                    "e.g. motor readbacks. Enable debug logging to see which"
                )
                self._warned_name_clash = True
            LOGGER.debug(
                "Not registering %s or its children, name '%s' is in use",
                device,
                name,
            )
            return None
        return wrapped

    def unregister_all_devices(self):
        """Unregister all devices from the context."""
        self.devices.clear()

    def _reference(self, target: type) -> type:
        """
        Create an intermediate reference type for the required ``target`` type that
        will return an existing device during pydantic deserialisation/validation

        Args:
            target: Expected type of the device that is expected for IDs being
                deserialised by the return type
        Returns:
            New type that can be deserialised by pydantic returning an existing device
                for a string device ID
        """
        if target not in self._reference_cache:

            class Reference(target):
                origin = get_origin(target)
                args = get_args(target)

                @classmethod
                def __get_pydantic_core_schema__(
                    cls, source_type: Any, handler: GetCoreSchemaHandler
                ) -> CoreSchema:
                    def valid(value):
                        val = self.find_device(value)
                        if not val:
                            raise ValueError(f"Device {value} cannot be found")
                        elif not is_compatible(val, cls.origin or target, cls.args):
                            actual = qualified_name(type(val))
                            required = qualified_generic_name(target)
                            raise ValueError(
                                f"Device {value} ({actual}) is not of type {required}"
                            )
                        return val

                    return core_schema.no_info_after_validator_function(
                        valid, handler(str)
                    )

                @classmethod
                def __get_pydantic_json_schema__(
                    cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler
                ) -> JsonSchemaValue:
                    json_schema = handler(core_schema)
                    json_schema = handler.resolve_ref_schema(json_schema)
                    json_schema["type"] = qualified_name(target)
                    # devices are wrapped in BlueapiDevice, so check entry.device
                    json_schema["enum"] = sorted(
                        [
                            name
                            for name, entry in self.devices.items()
                            if isinstance(entry.device, cls.origin or target)
                        ]
                    )
                    if cls.args:
                        json_schema["types"] = [qualified_name(arg) for arg in cls.args]
                    return json_schema

            self._reference_cache[target] = Reference

        return self._reference_cache[target]

    def _type_spec_for_function(
        self, func: Callable[..., Any]
    ) -> dict[str, tuple[type, FieldInfo]]:
        """
        Parse a function signature and build map of field types and default
        values that can be used to deserialise arguments from external sources.
        Any references to any of the bluesky protocols are replaced with an
        intermediate reference type that allows existing devices to be returned
        for device ID strings.

        Args:
            func: The function whose signature is being parsed

        Returns:
            Mapping of {name: (type, default)} to be used by pydantic for deserialising
            function arguments
        """
        args = signature(func).parameters
        types = get_type_hints(func)
        new_args: dict[str, tuple[type, FieldInfo]] = {}
        for name, para in args.items():
            arg_type = types.get(name, Parameter.empty)
            if arg_type is Parameter.empty:
                raise ValueError(
                    f"Type annotation is required for '{name}' in '{func.__name__}'"
                )

            match para.kind:
                case Parameter.VAR_POSITIONAL:
                    arg_type = tuple[arg_type, ...]
                case Parameter.VAR_KEYWORD:
                    arg_type = dict[str, arg_type]

            no_default = para.default is Parameter.empty and para.kind not in (
                Parameter.VAR_POSITIONAL,
                Parameter.VAR_KEYWORD,
            )
            if (
                isclass(arg_type)
                and (issubclass(arg_type, BaseModel) or is_dataclass(arg_type))
                and isinstance(para.default, str)
            ):
                default_factory = self._composite_factory(arg_type)
                _type = SkipJsonSchema[self._convert_type(arg_type, no_default)]
                info = FieldInfo(default_factory=default_factory)
            else:
                _type = self._convert_type(arg_type, no_default)

                match para.default:
                    case Parameter.empty:
                        if para.kind is Parameter.VAR_POSITIONAL:
                            info = FieldInfo(default_factory=tuple)
                        elif para.kind is Parameter.VAR_KEYWORD:
                            info = FieldInfo(default_factory=dict)
                        else:
                            info = FieldInfo(default_factory=None)
                    case None:
                        info = FieldInfo(default_factory=lambda: None)
                    case _:
                        info = FieldInfo(default=para.default)

            new_args[name] = (_type, info)

        return new_args

    def _convert_type(self, typ: Any, no_default: bool = True) -> type:
        """
        Recursively convert a type to something that can be deserialised by
        pydantic. Bluesky protocols (and types that extend them) are replaced
        with an intermediate reference types that allows the current context to
        be used to look up an existing device when deserialising device ID
        strings.

        Other types are returned as passed in.

        Args:
            typ: The type that is required - potentially referencing Bluesky protocols

        Returns:
            A Type that can be deserialised by Pydantic
        """
        if typ is NoneType and not no_default:
            return SkipJsonSchema[NoneType]
        root = get_origin(typ)
        if is_bluesky_type(root or typ):
            return self._reference(typ)
        args = get_args(typ)
        if args:
            new_types = tuple(self._convert_type(i, no_default) for i in args)
            if root == UnionType:
                root = Union
            return root[new_types] if root else typ  # type: ignore
        return typ

    def _composite_factory[C](self, composite_class: type[C]) -> Callable[[], C]:
        def _inject_composite():
            if issubclass(composite_class, BaseModel):
                devices = {
                    field_name: self.find_device(field_name)
                    for field_name in composite_class.model_fields.keys()
                }
            else:
                assert is_dataclass(composite_class), (
                    f"Unsupported composite type: {composite_class}, composite must be"
                    " a pydantic BaseModel or a dataclass"
                )
                devices = {
                    field.name: self.find_device(field.name)
                    for field in fields(composite_class)
                }
            return composite_class(**devices)

        return _inject_composite
