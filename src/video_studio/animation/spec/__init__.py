"""The production spec: JSON + JSON Schema as the master format, XML as export only. See docs/PRODUCTION_SPEC.md."""

from .models import SPEC_VERSION, Production  # noqa: F401
from .templates import SpecError  # noqa: F401
