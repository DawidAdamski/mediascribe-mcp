"""Jinja environment shared by config validation and note rendering."""

import json
from typing import Any

from jinja2.sandbox import SandboxedEnvironment


def _yaml_str(value: Any) -> str:
    # JSON strings are valid YAML double-quoted scalars.
    return json.dumps(value, ensure_ascii=False)


def make_environment() -> SandboxedEnvironment:
    env = SandboxedEnvironment(autoescape=False)
    env.filters["yaml_str"] = _yaml_str
    return env
