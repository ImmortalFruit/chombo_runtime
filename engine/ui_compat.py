"""Static Nuxt delivery and projected JSON for historical CLI entry points.

No HTML or browser JavaScript is generated here. Exported pages need an HTTP
server (for example ``python -m http.server --bind 127.0.0.1`` in the export directory).
"""
from pathlib import Path
import json
import shutil
import hashlib

from engine.runtime_ui import RuntimeUI
from engine.runtime_ui_assets import RuntimeUIAssets
from engine.ui_export_destination import write_export

ROOT = Path(__file__).resolve().parents[1]
MAX_EXPORT_BYTES = 67108864


def ui_document() -> str:
    result = RuntimeUI(ROOT).read('/')
    if result is None or result[0] != 200:
        raise ValueError('UI_BUILD_UNAVAILABLE')
    return result[1].decode('utf-8')


def serve_ui(handler) -> bool:
    from urllib.parse import urlparse
    result = RuntimeUI(ROOT).read(urlparse(handler.path).path)
    if result is None:
        return False
    status, raw, media, cache = result
    handler.send_response(status)
    handler.send_header('Content-Type', media)
    handler.send_header('Content-Length', str(len(raw)))
    handler.send_header('Cache-Control', cache)
    handler.send_header('X-Content-Type-Options', 'nosniff')
    handler.end_headers()
    try:
        handler.wfile.write(raw)
    except (BrokenPipeError, ConnectionResetError):
        pass  # A browser may abandon an asset while navigating.
    return True


def _export_assets():
    """Pin bounded verified bytes before writing; never reopen source for copying."""
    assets = None
    try:
        assets = RuntimeUIAssets(ROOT)
        spec = assets.manifest()
        payloads = {}
        total = 0
        for name, digest in spec['files'].items():
            raw = assets.read(name)
            total += len(raw)
            if total > MAX_EXPORT_BYTES or hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError()
            payloads[name] = raw
        markup = payloads['index.html'].decode('utf-8')
        return markup, payloads
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise ValueError('UI_BUILD_UNAVAILABLE') from None
    finally:
        if assets is not None:
            assets.close()


def export_view(path, view):
    """Copy the verified SPA and write only observer-projected display data."""
    path = Path(path)
    markup, payloads = _export_assets()
    write_export(path, view, markup, payloads, source_root=ROOT)
