import logging
from dataclasses import dataclass
from inspect import cleandoc
from pathlib import Path
from textwrap import dedent
from typing import Any, Self, TextIO

from jinja2 import Environment, PackageLoader

from blueapi.client.device_cache import DeviceRef
from blueapi.client.plan_cache import Plan
from blueapi.core import context
from blueapi.core.bluesky_types import BLUESKY_PROTOCOLS

log = logging.getLogger(__name__)

PLAN_TMPL = "plan_cache_template.pyi.jinja"
DEV_TMPL = "device_cache_template.pyi.jinja"


@dataclass
class ArgSpec:
    name: str
    type: str
    optional: bool


@dataclass
class PlanSpec:
    name: str
    docs: str
    args: list[ArgSpec]

    @classmethod
    def from_plan(cls, plan: Plan) -> Self:
        req = set(plan.required)
        args = [
            ArgSpec(arg, _type_string(spec), arg not in req)
            for arg, spec in plan.model.parameter_schema.get("properties", {}).items()
        ]
        return cls(plan.name, plan.help_text, args)


BLUESKY_PROTOCOL_NAMES = {context.qualified_name(proto) for proto in BLUESKY_PROTOCOLS}


def _type_string(spec) -> str:
    """Best effort attempt at making useful type hints for plans"""
    match spec.get("type"):
        case "array" if "items" in spec:
            return f"list[{_type_string(spec.get('items'))}]"
        case "array" if "prefixItems" in spec:
            items = spec.get("prefixItems")
            return f"tuple[{', '.join(_type_string(item) for item in items)}]"
        case "integer":
            return "int"
        case "number":
            return "float"
        case proto if proto in BLUESKY_PROTOCOL_NAMES:
            return "DeviceRef"
        case "object":
            return "dict[str, Any]"
        case "string":
            return "str"
        case "boolean":
            return "bool"
        case None if opts := spec.get("anyOf"):
            return " | ".join(_type_string(opt) for opt in opts)
        case _:
            return "Any"


def generate_stubs(target: Path, plans: list[Plan], devices: list[DeviceRef]):
    log.info("Generating stubs for %d plans and %d devices", len(plans), len(devices))
    target.mkdir(parents=True, exist_ok=True)
    client_dir = target / "src" / "blueapi-stubs" / "client"

    log.debug("Making project structure: %s", client_dir)
    client_dir.mkdir(parents=True, exist_ok=True)

    project_file = target / "pyproject.toml"
    py_typed = target / "src" / "blueapi-stubs" / "py.typed"

    log.debug("Writing pyproject.toml to %s", project_file)
    with open(project_file, "w") as out:
        out.write(
            dedent("""
                [project]
                name = "blueapi-stubs"
                version = "0.1.0"
                description = "Generated client stubs for a running server"
                readme = "README.md"
                requires-python = ">=3.11"

                dependencies = [
                    "blueapi"
                ]
                """)
        )

    log.debug("Writing py.typed file to %s", py_typed)
    with open(py_typed, "w") as out:
        out.write("partial\n")

    log.debug("Writing stub files to %s", client_dir)

    plan_model = [PlanSpec.from_plan(p) for p in plans]
    with open(client_dir / "plan_cache.pyi", "w") as out:
        render_stub_file(out, PLAN_TMPL, plans=plan_model)

    dev_tree = device_tree({dev.name: dev for dev in devices})

    with open(client_dir / "device_cache.pyi", "w") as out:
        render_stub_file(out, DEV_TMPL, devices=dev_tree)


type DeviceTree = dict[str, DeviceTree]


def device_tree(devices: dict[str, DeviceRef]) -> DeviceTree:
    """Build device tree out of map of name to device"""
    tree = {}
    for name, dev in devices.items():
        tree[name] = device_tree(dev.children)
    return tree


def _docstring(text: str) -> str:
    """Convert a docstring to a format that can be inserted into the template"""
    return cleandoc(text).replace('"""', '\\"""')


def _pascal_case(name: str) -> str:
    """Convert snake_case into PascalCase"""
    return "".join(seg.title() for seg in name.split("_"))


def render_stub_file(stub_file: TextIO, template: str, **model: Any):
    env = Environment(loader=PackageLoader("blueapi", package_path="stubs/templates"))
    env.filters["docstring"] = _docstring
    env.filters["pascalcase"] = _pascal_case
    tmpl = env.get_template(template)
    stub_file.write(tmpl.render(**model))
