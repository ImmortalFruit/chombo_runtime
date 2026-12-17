"""Fixed legacy bridge logo asset, also reachable from Runtime fallback."""
from engine.knowledge_files import KnowledgeFiles

PATHS = ('assets/chombo-icon.png', 'docs/assets/chombo-icon.png')


def logo_bytes(root):
    files = None
    try:
        def allowed(path):
            if path not in PATHS:
                raise ValueError()
        files = KnowledgeFiles(root, allowed)
        path = PATHS[0] if files.exists(PATHS[0]) else PATHS[1]
        return files.read(path, 1048576)
    except (OSError, ValueError, TypeError):
        raise ValueError('LOGO_ASSET_UNAVAILABLE') from None
    finally:
        if files is not None:
            files.close()
