"""Runtime rendering uses trusted startup code, never a requested-root loader."""
import hashlib
import os
from pathlib import Path
import sys
from types import ModuleType

SCRIPT='skills/render-hand/scripts/generate_hand.py'
ASSET_DIR='skills/render-hand/assets/mahjong-tiles/'
ASSETS=frozenset({f'{suit}-{rank}' for suit in ('manzu','pinzu','souzu') for rank in range(1,10)}
    | {f'aka-{suit}-5' for suit in ('manzu','pinzu','souzu')}
    | {'ton','nan','sha','pei','haku','hatsu','chun','facedown'})
MAX_BYTES=1048576


def _allowed(path):
    if path!=SCRIPT and path not in {ASSET_DIR+name+'.png' for name in ASSETS}:raise ValueError('REVIEW_REQUIRED')


_INSTALLED_FILES=None
_MODULE=None
_CODE_HASH=None
_ASSET_HASHES={}
if os.name=='posix':
    from engine.knowledge_files import KnowledgeFiles
    root=Path(__file__).absolute().parents[1]
    _INSTALLED_FILES=KnowledgeFiles(root,_allowed)
    # Trusted bootstrap only. Keep exact code bytes and image fingerprints;
    # a question, requested root, or supplied hash cannot replace this baseline.
    raw=_INSTALLED_FILES.read(SCRIPT,MAX_BYTES)
    _CODE_HASH=hashlib.sha256(raw).digest()
    _ASSET_HASHES={name:hashlib.sha256(_INSTALLED_FILES.read(ASSET_DIR+name+'.png',MAX_BYTES)).digest() for name in ASSETS}
    name='_chombo_installed_hand_renderer'
    _MODULE=ModuleType(name);_MODULE.__file__=str(root/SCRIPT)
    sys.modules[name]=_MODULE
    try:exec(compile(raw,str(root/SCRIPT),'exec'),_MODULE.__dict__)
    except ModuleNotFoundError as error:
        sys.modules.pop(name,None);_INSTALLED_FILES.close()
        _MODULE=None;_INSTALLED_FILES=None
        # Schema and non-image operations do not require Pillow. Keep only
        # rendering unavailable when that exact optional package is absent;
        # other missing dependencies still expose a startup error.
        if error.name!='PIL':raise
    except BaseException:
        sys.modules.pop(name,None);_INSTALLED_FILES.close();raise
    del raw


class RendererResources:
    def __init__(self,root):
        self.files=None;self.closed=False
        if os.name!='posix' or _MODULE is None:raise ValueError('REVIEW_REQUIRED')
        from engine.knowledge_files import KnowledgeFiles
        try:
            self.files=KnowledgeFiles(root,_allowed)
            self.validate()
        except (OSError,ValueError):
            self.close();raise ValueError('REVIEW_REQUIRED') from None

    def validate(self):
        if self.closed:raise ValueError('REVIEW_REQUIRED')
        try:
            for files in (_INSTALLED_FILES,self.files):
                if hashlib.sha256(files.read(SCRIPT,MAX_BYTES)).digest()!=_CODE_HASH:raise ValueError()
        except (OSError,ValueError):raise ValueError('REVIEW_REQUIRED') from None

    def _asset(self,name):
        if type(name) is not str or name not in ASSETS or self.closed:raise ValueError('REVIEW_REQUIRED')
        try:
            raw=self.files.read(ASSET_DIR+name+'.png',MAX_BYTES)
            if hashlib.sha256(raw).digest()!=_ASSET_HASHES[name]:raise ValueError()
            if hashlib.sha256(_INSTALLED_FILES.read(ASSET_DIR+name+'.png',MAX_BYTES)).digest()!=_ASSET_HASHES[name]:raise ValueError()
            return raw
        except (OSError,ValueError):raise ValueError('REVIEW_REQUIRED') from None

    def parse_hand(self,notation):return _MODULE.parse_hand(notation)
    def random_hand(self,notation):return _MODULE.random_hand(notation)

    def render_image(self,hand):
        self.validate()
        image=_MODULE.render_image(hand,read_asset=self._asset)
        try:self.validate()
        except BaseException:image.close();raise
        return image

    def close(self):
        self.closed=True
        if self.files is not None:self.files.close()


def verify_renderer(root):
    resources=RendererResources(root)
    resources.close()
