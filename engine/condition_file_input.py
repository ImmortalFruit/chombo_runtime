"""Bounded one-file reads for trusted CLI composition, never a host grant.

Callers must obtain file-selection authority separately. This helper does not
make an independent Codex shell a confined or certified Chombo host.
"""
from pathlib import Path

from engine.runtime_config import startup_path
from engine.security_ports import FileScope

MAX_BYTES = 1048576


def read_condition_input(selected):
    scope = None
    try:
        path = Path(selected)
        if '..' in path.parts:
            raise ValueError()
        path = startup_path(path)
        scope = FileScope(path.parent, allowed_names=(path.name,))
        return scope.read(path.name, MAX_BYTES)
    except (OSError, ValueError, TypeError):
        raise ValueError('CONDITION_FILE_UNAVAILABLE') from None
    finally:
        if scope is not None:
            scope.close()
