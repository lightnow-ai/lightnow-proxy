"""Client-side integrity check for the signed platform wheel."""

from hashlib import file_digest
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
import sys

_ENGINE = Path(__file__).with_name(
    "_inspection_native.pyd"
    if sys.platform == "win32"
    else "_inspection_native.abi3.so"
)
_EXPECTED = "@ENGINE_SHA256@"


def _verified():
    # Reject package shadowing and mismatches before the native loader runs.
    name = f"{__package__}._inspection_native"
    spec = find_spec(name)
    if (
        spec is None
        or spec.origin != str(_ENGINE)
        or _ENGINE.is_symlink()
        or not _ENGINE.is_file()
    ):
        raise RuntimeError("Missing inspection engine")
    with _ENGINE.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != _EXPECTED:
            raise RuntimeError("Invalid inspection engine")
    return import_module(name)


def self_test():
    return _verified().initialize()


def inspect(value, *, version, profile, stage, rules, deadline, is_active=None):
    if type(version) is not int:
        raise ValueError("Invalid engine version")
    return _verified().inspect(
        value,
        version=version,
        profile=profile,
        stage=stage,
        rules=rules,
        deadline=deadline,
        is_active=is_active,
    )
