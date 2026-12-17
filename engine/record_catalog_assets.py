"""Read-only fixed grants for canonical-record compatibility evidence."""
import os
from pathlib import Path

CODE='engine/profiles/record_engine_code_compatibility.v1.json'
METADATA='engine/profiles/record_concept_metadata_compatibility.v1.json'
APPROVAL='engine/profiles/custom_rule_approval.v1.json'
NAMES=frozenset((CODE,METADATA,APPROVAL))
MAX_BYTES=1048576


class RecordCatalogError(ValueError):
    def __init__(self):super().__init__('RECORD_CATALOG_UNAVAILABLE')


class RecordCatalogAssets:
    def __init__(self,root):
        self.root=Path(root);self.files=None;self.closed=False
        if os.name=='posix':
            from engine.knowledge_files import KnowledgeFiles
            try:self.files=KnowledgeFiles(root,self._allowed)
            except (OSError,ValueError):raise RecordCatalogError() from None

    @staticmethod
    def _allowed(path):
        if type(path) is not str or path not in NAMES:raise RecordCatalogError()

    def read(self,path,*,optional=False):
        self._allowed(path)
        if self.closed:raise RecordCatalogError()
        try:
            if self.files is not None:
                if optional and not self.files.exists(path):return None
                return self.files.read(path,MAX_BYTES)
            # Legacy non-POSIX access is outside this port's certification.
            target=self.root/path
            if target.is_symlink():raise RecordCatalogError()
            if optional and not target.exists():return None
            if target.stat().st_size>MAX_BYTES:raise RecordCatalogError()
            with target.open('rb') as stream:raw=stream.read(MAX_BYTES+1)
            if len(raw)>MAX_BYTES:raise RecordCatalogError()
            return raw
        except (OSError,ValueError):raise RecordCatalogError() from None

    def close(self):
        self.closed=True
        if self.files is not None:self.files.close()

    def __enter__(self):return self
    def __exit__(self,*args):self.close()
