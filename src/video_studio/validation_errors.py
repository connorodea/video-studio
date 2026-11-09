"""The client-facing shape of a 422 error list: each item carries `loc`, `msg` and `type` and nothing else.

`input` and `ctx` can hold the submitted value (a secret, a token, a URL with credentials), and `url` points at
library docs, so none of them is sent. Every 422 that lists field errors goes through here.
"""

from collections.abc import Iterable, Mapping
from typing import Any

ERROR_FIELDS = ("loc", "msg", "type")


def public_errors(errors: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{k: e[k] for k in ERROR_FIELDS if k in e} for e in errors]
