"""Fixed conversation/calculation metadata, not arbitrary rule-file grants."""
import os
from pathlib import Path

from engine.runtime_config import parse_json

NAMES=frozenset(('conversation-operation-aliases.v1.json','chombo_qualified_snapshot_v1.json',
                 'registry.v1.json','multiple_ron_profiles.v1.json'))
MAX_BYTES=1048576


class ProfileAssets:
    def __init__(self,root):
        self.root=Path(root);self.files=None;self.closed=False
        if os.name=='posix':
            from engine.knowledge_files import KnowledgeFiles
            try:self.files=KnowledgeFiles(root,self._allowed)
            except (OSError,ValueError):raise ValueError('PROFILE_ASSET_UNAVAILABLE') from None

    @staticmethod
    def _allowed(path):
        if path not in {'engine/profiles/'+name for name in NAMES}:raise ValueError('PROFILE_ASSET_UNAVAILABLE')

    def read(self,name):
        if type(name) is not str or name not in NAMES or self.closed:raise ValueError('PROFILE_ASSET_UNAVAILABLE')
        path='engine/profiles/'+name
        try:
            if self.files is not None:raw=self.files.read(path,MAX_BYTES)
            else:
                # Non-POSIX legacy access is not certified by this POSIX port.
                target=self.root/path
                if target.is_symlink() or target.stat().st_size>MAX_BYTES:raise ValueError()
                with target.open('rb') as stream:raw=stream.read(MAX_BYTES+1)
                if len(raw)>MAX_BYTES:raise ValueError()
            return parse_json(raw)
        except (OSError,ValueError,TypeError,RecursionError):raise ValueError('PROFILE_ASSET_UNAVAILABLE') from None

    def close(self):
        self.closed=True
        if self.files is not None:self.files.close()


# Installed code metadata has process lifetime, like the code that consumes it.
# Retain this handle at trusted import/startup, before native confinement; do not
# reopen ancestors or cache decoded profile values after failed reads.
_INSTALLED=ProfileAssets(Path(__file__).absolute().parents[1])


def installed_profile(name):return _INSTALLED.read(name)
