"""Read grants for rule catalogs come from trusted startup, never file contents."""
from dataclasses import dataclass
import os
from pathlib import Path

from engine.runtime_config import parse_json

APPROVAL='engine/profiles/custom_rule_approval.v1.json'
CAPABILITY='engine/profiles/custom_rule_capability.v1.json'
SCOPE='engine/profiles/four_player_east_south_complete_scope.v1.json'
MAX_BYTES=1048576


class CatalogAssetError(ValueError):
    def __init__(self):super().__init__('CATALOG_ASSET_UNAVAILABLE')


def _profile_name(name):
    return (type(name) is str and name.endswith('.json') and 0<len(name)<=128
            and all(c in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-' for c in name)
            and name not in ('.','..'))


def _code_path(path):
    return (type(path) is str and path.startswith('engine/') and path.endswith('.py')
            and len(path)<=256 and '\\' not in path and ':' not in path
            and all(part not in ('','.','..') and all(c in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-' for c in part)
                    for part in path.split('/')))


def _seed_allowed(path):
    if path not in (APPROVAL,CAPABILITY):raise CatalogAssetError()


def _policy():
    root=Path(__file__).absolute().parents[1]
    if os.name=='posix':
        from engine.knowledge_files import KnowledgeFiles
        files=KnowledgeFiles(root,_seed_allowed)
        try:raw=[files.read(path,MAX_BYTES) for path in (APPROVAL,CAPABILITY)]
        finally:files.close()
    else:raw=[(root/path).read_bytes() for path in (APPROVAL,CAPABILITY)]
    approval,capability=map(parse_json,raw)
    profiles=tuple(entry['path'] for entry in approval['profiles'])
    code=tuple(capability['implementation_files'])
    if (not 1<=len(profiles)<=128 or len(set(profiles))!=len(profiles)
            or not all(_profile_name(name) for name in profiles)
            or not 1<=len(code)<=256 or len(set(code))!=len(code)
            or not all(_code_path(path) for path in code)):raise CatalogAssetError()
    return profiles,code


# Only trusted installed documents establish this immutable path grant set.
PROFILE_NAMES,CODE_PATHS=_policy()
ALLOWED=frozenset((APPROVAL,CAPABILITY,SCOPE,*CODE_PATHS,
    *('engine/profiles/'+name for name in PROFILE_NAMES)))


@dataclass(frozen=True)
class CatalogDocument:
    """Bounded approved bytes for the existing pure scope parser, not an OS path."""
    name:str
    raw:bytes
    def read_text(self,encoding='utf-8'):return self.raw.decode(encoding)
    def __str__(self):return self.name


class CatalogAssets:
    def __init__(self,root):
        self.root=Path(root);self.files=None;self.closed=False
        if os.name=='posix':
            from engine.knowledge_files import KnowledgeFiles
            try:self.files=KnowledgeFiles(root,self._allowed)
            except (OSError,ValueError):raise CatalogAssetError() from None

    @staticmethod
    def _allowed(path):
        if type(path) is not str or path not in ALLOWED:raise CatalogAssetError()

    def read(self,path):
        self._allowed(path)
        if self.closed:raise CatalogAssetError()
        try:
            if self.files is not None:return self.files.read(path,MAX_BYTES)
            target=self.root/path
            if target.is_symlink() or target.stat().st_size>MAX_BYTES:raise CatalogAssetError()
            with target.open('rb') as stream:raw=stream.read(MAX_BYTES+1)
            if len(raw)>MAX_BYTES:raise CatalogAssetError()
            return raw
        except (OSError,ValueError):raise CatalogAssetError() from None

    def profile_path(self,entry):
        name=entry.get('path') if type(entry) is dict else None
        if not _profile_name(name) or name not in PROFILE_NAMES:raise CatalogAssetError()
        return 'engine/profiles/'+name

    def profile_paths(self,entries):
        if type(entries) is not list or len(entries)!=len(PROFILE_NAMES):raise CatalogAssetError()
        paths=tuple(self.profile_path(entry) for entry in entries)
        if paths!=tuple('engine/profiles/'+name for name in PROFILE_NAMES):raise CatalogAssetError()
        return paths

    def check_code_paths(self,paths):
        if type(paths) is not list or tuple(paths)!=CODE_PATHS:raise CatalogAssetError()

    def document(self,path):return CatalogDocument(path,self.read(path))

    def close(self):
        self.closed=True
        if self.files is not None:self.files.close()
