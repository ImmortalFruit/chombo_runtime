"""One bounded startup manifest read; never a user-selected path grant."""
import os
from pathlib import Path
import stat

from engine.runtime_config import parse_json

MANIFEST='release-manifest.json'
MAX_BYTES=1048576


def _allowed(path):
    if path!=MANIFEST:raise ValueError('PRODUCER_MANIFEST_UNAVAILABLE')


def manifest_revision(root):
    files=None
    try:
        if os.name=='posix':
            from engine.knowledge_files import KnowledgeFiles
            files=KnowledgeFiles(root,_allowed)
            raw=files.read(MANIFEST,MAX_BYTES)
        else:
            # Legacy non-POSIX reads are outside this POSIX certification.
            path=Path(root)/MANIFEST
            info=path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size>MAX_BYTES:raise ValueError()
            with path.open('rb') as stream:raw=stream.read(MAX_BYTES+1)
            if len(raw)>MAX_BYTES:raise ValueError()
        document=parse_json(raw)
        revision=document['source_revision']
        if type(revision) is not str:raise ValueError()
        return revision
    except (OSError,ValueError,TypeError,KeyError,RecursionError):
        raise ValueError('PRODUCER_MANIFEST_UNAVAILABLE') from None
    finally:
        if files is not None:files.close()
