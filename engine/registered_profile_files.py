"""Registered-profile grants are installed policy, never registry-supplied paths."""
import os
from pathlib import Path

from engine.direct_profile_file import read_profile_json
from engine.rule_catalog_assets import PROFILE_NAMES
from engine.runtime_config import parse_json,startup_path

MAX_BYTES=1048576


class RegisteredProfileFiles:
    def __init__(self,registry_path,profiles_dir):
        self.files=None;self.closed=False
        try:
            if '..' in Path(registry_path).parts or '..' in Path(profiles_dir).parts:raise ValueError()
            self.registry_path=startup_path(registry_path);self.directory=startup_path(profiles_dir)
            standard=self.directory.name=='profiles' and self.directory.parent.name=='engine'
            self.prefix='engine/profiles/' if standard else ''
            self.names=frozenset(self.prefix+name for name in PROFILE_NAMES)
            if os.name=='posix':
                from engine.knowledge_files import KnowledgeFiles
                root=self.directory.parents[1] if standard else self.directory
                self.files=KnowledgeFiles(root,self._allowed,**({} if standard else {'root_names':PROFILE_NAMES}))
        except (OSError,ValueError,TypeError):raise ValueError('REGISTERED_PROFILE_FILE_UNAVAILABLE') from None

    def _allowed(self,path):
        if self.closed or type(path) is not str or path not in self.names:raise ValueError('REGISTERED_PROFILE_FILE_UNAVAILABLE')

    def registry(self):
        if self.closed:raise ValueError('REGISTERED_PROFILE_FILE_UNAVAILABLE')
        return read_profile_json(self.registry_path)

    def profile(self,name):
        if type(name) is not str or name not in PROFILE_NAMES:raise ValueError('REGISTERED_PROFILE_FILE_UNAVAILABLE')
        self._allowed(self.prefix+name)
        try:
            if self.files is not None:document=parse_json(self.files.read(self.prefix+name,MAX_BYTES))
            else:document=read_profile_json(self.directory/name)
            if type(document) is not dict:raise ValueError()
            return self.directory/name,document
        except (OSError,ValueError,TypeError,RecursionError):raise ValueError('REGISTERED_PROFILE_FILE_UNAVAILABLE') from None

    def close(self):
        self.closed=True
        if self.files is not None:self.files.close()

    def __enter__(self):return self
    def __exit__(self,*args):self.close()
