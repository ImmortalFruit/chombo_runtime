"""Trusted maintenance export: one new private directory, never overwrite."""
import json
import os
from pathlib import Path
import re

from engine.runtime_config import startup_path
from engine.runtime_ui_assets import asset_name
from engine.security_ports import FileScope

MAX_VIEW_BYTES = 16777216
MAX_TOTAL_BYTES = 83886080


def write_export(path, view, markup, payloads, *, source_root):
    scopes = []
    try:
        if os.name != 'posix':
            raise ValueError()
        selected = Path(path)
        if '..' in selected.parts:
            raise ValueError()
        selected = startup_path(selected)
        destination = selected.parent
        source = startup_path(source_root)
        if (destination in (Path(destination.anchor), Path.home())
                or destination == source or source in destination.parents or destination in source.parents
                or destination.parent == Path(destination.anchor)
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,117}\.html', selected.name)
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', destination.name)):
            raise ValueError()
        if type(payloads) is not dict or type(markup) is not str:
            raise ValueError()
        view_bytes = json.dumps(view, ensure_ascii=False, allow_nan=False).encode('utf-8')
        if len(view_bytes) > MAX_VIEW_BYTES:
            raise ValueError()
        outputs = {name: raw for name, raw in payloads.items() if name != 'index.html'}
        if (len(payloads) > 4096 or 'index.html' not in payloads
                or any(not asset_name(name) or type(raw) is not bytes or len(raw) > 16777216
                       or any(len(part) > 128 for part in name.split('/'))
                       for name, raw in payloads.items())):
            raise ValueError()
        if markup.encode('utf-8') != payloads['index.html']:
            raise ValueError()
        outputs[selected.with_suffix('.view.json').name] = view_bytes
        outputs[selected.name] = markup.encode('utf-8')
        if sum(map(len, outputs.values())) > MAX_TOTAL_BYTES:
            raise ValueError()
        # Only this selected child directory can be created. Ancestors must exist.
        parent = FileScope(destination.parent, allowed_names=())
        scopes.append(parent)
        file_names = {}
        for name in outputs:
            directory, _, filename = name.rpartition('/')
            file_names.setdefault(directory, []).append(filename)
        root = parent.child(destination.name, create=True, exclusive=True, allowed_names=file_names.get('', ()))
        scopes.append(root)
        directories = {'': root}
        for name, raw in outputs.items():
            parts = name.split('/')
            prefix = ''
            scope = root
            for component in parts[:-1]:
                prefix = prefix + '/' + component
                if prefix not in directories:
                    child = scope.child(component, create=True, exclusive=True,
                                        allowed_names=file_names.get(prefix.lstrip('/'), ()))
                    directories[prefix] = child
                    scopes.append(child)
                scope = directories[prefix]
            scope.create(parts[-1], raw)
            scope.size(parts[-1])
        root._alive()
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise ValueError('UI_EXPORT_DESTINATION_REJECTED') from None
    finally:
        for scope in reversed(scopes):
            scope.close()
