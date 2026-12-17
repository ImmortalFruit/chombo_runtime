"""Six fixed published condition schemas, not a document-selected file grant."""
import os
from pathlib import Path

from engine.runtime_config import parse_json, startup_path

NAMES = frozenset('chombo.' + name + '.v0.4.schema.json' for name in (
    'condition_request', 'condition_response', 'condition_state',
    'aggregate_rank_profile', 'condition_support_ref', 'condition_replay_grant_ref'))
MAX_BYTES = 1048576


class ConditionSchemaAssets:
    def __init__(self, directory):
        self.files = None
        self.closed = False
        try:
            self.directory = startup_path(Path(directory))
            standard = self.directory.name == 'schemas' and self.directory.parent.name == 'engine'
            self.prefix = 'engine/schemas/' if standard else ''
            if os.name == 'posix':
                from engine.knowledge_files import KnowledgeFiles
                root = self.directory.parents[1] if standard else self.directory
                self.files = KnowledgeFiles(root, self._allowed, **({} if standard else {'root_names': tuple(NAMES)}))
        except (OSError, ValueError, TypeError):
            raise ValueError('CONDITION_SCHEMA_UNAVAILABLE') from None

    def _allowed(self, path):
        if path not in {self.prefix + name for name in NAMES}:
            raise ValueError('CONDITION_SCHEMA_UNAVAILABLE')

    def read(self, name):
        try:
            if self.closed or type(name) is not str or name not in NAMES:
                raise ValueError()
            if self.files is not None:
                raw = self.files.read(self.prefix + name, MAX_BYTES)
            else:
                # Non-POSIX legacy access is not certified by this POSIX port.
                target = self.directory / name
                if target.is_symlink() or target.stat().st_size > MAX_BYTES:
                    raise ValueError()
                with target.open('rb') as stream:
                    raw = stream.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES:
                    raise ValueError()
            document = parse_json(raw)
            if type(document) is not dict:
                raise ValueError()
            return document
        except (OSError, ValueError, TypeError, RecursionError):
            raise ValueError('CONDITION_SCHEMA_UNAVAILABLE') from None

    def close(self):
        self.closed = True
        if self.files is not None:
            self.files.close()
