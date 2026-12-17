"""One-file JSON read for trusted profile-loader callers, not a request grant."""
import os
from pathlib import Path
import stat

from engine.runtime_config import parse_json,startup_path

MAX_BYTES=1048576


def read_profile_json(selected):
    files=None
    try:
        path=Path(selected)
        if '..' in path.parts:raise ValueError()
        path=startup_path(path)
        if os.name=='posix':
            from engine.knowledge_files import KnowledgeFiles
            standard=path.parent.name=='profiles' and path.parent.parent.name=='engine'
            root=path.parents[2] if standard else path.parent
            logical='engine/profiles/'+path.name if standard else path.name
            def allowed(name):
                if name!=logical:raise ValueError()
            files=KnowledgeFiles(root,allowed,**({} if standard else {'root_names':(path.name,)}))
            raw=files.read(logical,MAX_BYTES)
        else:
            # Legacy non-POSIX access is not certified by this POSIX port.
            info=path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size>MAX_BYTES:raise ValueError()
            with path.open('rb') as stream:raw=stream.read(MAX_BYTES+1)
            if len(raw)>MAX_BYTES:raise ValueError()
        document=parse_json(raw)
        if type(document) is not dict:raise ValueError()
        return document
    except (OSError,ValueError,TypeError,RecursionError):
        raise ValueError('PROFILE_FILE_UNAVAILABLE') from None
    finally:
        if files is not None:files.close()
