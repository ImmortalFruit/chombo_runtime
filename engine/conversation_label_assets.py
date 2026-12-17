"""One fixed locale file for score-answer labels, never a user-file grant."""
import os
from pathlib import Path

from engine.runtime_config import parse_json

LABEL_PATH = 'locales/ja-JP/yaku.json'
MAX_BYTES = 131072


def _allowed(path):
    if path != LABEL_PATH:
        raise ValueError('SCORE_LABELS_UNAVAILABLE')


def score_labels(root):
    files = None
    try:
        if os.name == 'posix':
            from engine.knowledge_files import KnowledgeFiles
            files = KnowledgeFiles(root, _allowed)
            raw = files.read(LABEL_PATH, MAX_BYTES)
        else:
            # Legacy non-POSIX access is not certified by this POSIX boundary.
            target = Path(root) / LABEL_PATH
            if target.is_symlink() or target.stat().st_size > MAX_BYTES:
                raise ValueError()
            with target.open('rb') as stream:
                raw = stream.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError()
        labels = parse_json(raw)
        if (type(labels) is not dict or not 1 <= len(labels) <= 512
                or any(type(key) is not str or not 1 <= len(key) <= 256
                       or type(value) is not str or not 1 <= len(value) <= 256
                       for key, value in labels.items())):
            raise ValueError()
        return labels
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError('SCORE_LABELS_UNAVAILABLE') from None
    finally:
        if files is not None:
            files.close()
