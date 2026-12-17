"""macOS local-evaluation confinement. No external network or live provider mode.

Install only during trusted startup, before serving HTTP or enabling staged
features. The ordinary Runtime never calls this module to grant itself access.
"""
import ctypes
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import weakref

class ConfinementFailure(ValueError):
    def __init__(self):super().__init__('HOST_GUARD_UNAVAILABLE')

_SEAL=object()

class LocalConfinement:
    def __init__(self,runtime,seal):
        if seal is not _SEAL:raise ConfinementFailure()
        self.runtime=weakref.ref(runtime);self.instance=runtime.instance_id

    def accepted(self):
        runtime=self.runtime()
        try:
            if runtime is None or runtime.state!='READY' or runtime.instance_id!=self.instance or runtime.root_scope is None:return False
            runtime.root_scope._alive()
            return True
        except Exception:return False

def _quote(value):
    text=str(value)
    if any(c in text for c in ('\0','\r','\n')):raise ConfinementFailure()
    return json.dumps(text,ensure_ascii=False)

def local_profile(assets,data,python,port,*,broker_port=None,writable=True,inbound=True):
    """Data grants only, never request flags. Inbound loopback on one port."""
    assets,data,python=(Path(p).resolve() for p in (assets,data,python))
    if (type(inbound) is not bool or assets==data or assets in data.parents or data in assets.parents
            or data==Path(data.anchor) or type(port) is not int or not 1<=port<=65535):raise ConfinementFailure()
    system=(Path('/System/Library'),Path('/usr/lib'),Path('/usr/share/locale'),Path('/private/var/db/timezone'))
    if any(data==root or data in root.parents or root in data.parents for root in (python,*system)):raise ConfinementFailure()
    reads=(assets,python,*system)
    ancestors=set(parent for root in (*reads,data) for parent in root.parents)
    def filters(kind,paths):return ' '.join('('+kind+' '+_quote(p)+')' for p in sorted(paths))
    if broker_port is not None and (type(broker_port) is not int or not 1<=broker_port<=65535 or broker_port==port):raise ConfinementFailure()
    return ('(version 1)(deny default)'
        +'(allow file-read* '+filters('subpath',reads)+')'
        +'(allow file-map-executable '+filters('subpath',(python,system[0],system[1]))+')'
        +'(allow file-read-metadata '+filters('literal',ancestors)+')'
        +'(allow file-read* '+filters('literal',(Path('/dev/null'),Path('/dev/urandom'),Path('/dev/random')))+')'
        +('(allow file-read* file-write* file-lock (subpath '+_quote(data)+'))' if writable else '')
        +('(allow network-bind network-inbound (local tcp "localhost:'+str(port)+'"))' if inbound else '')
        +('' if broker_port is None else '(allow network-outbound (remote tcp "localhost:'+str(broker_port)+'"))'))

def apply_local(runtime,outside_canary,*,broker_port=None):
    """Irreversible native sandbox in this child process; failure never enables UI."""
    if sys.platform!='darwin' or runtime.state!='READY':raise ConfinementFailure()
    assets=Path(runtime.config['assets_dir']).resolve();data=runtime.data_dir.resolve()
    outside=Path(outside_canary).resolve()
    if assets in outside.parents or data in outside.parents or not outside.is_file():raise ConfinementFailure()
    profile=local_profile(assets,data,Path(sys.prefix).resolve(),runtime.port,broker_port=broker_port)
    from engine.knowledge_files import register_startup_root
    runtime.knowledge_source_scope=register_startup_root(assets)
    library=ctypes.CDLL('/usr/lib/libsandbox.dylib')
    library.sandbox_init.argtypes=[ctypes.c_char_p,ctypes.c_uint64,ctypes.POINTER(ctypes.c_char_p)]
    library.sandbox_init.restype=ctypes.c_int
    error=ctypes.c_char_p()
    if library.sandbox_init(profile.encode(),0,ctypes.byref(error))!=0:raise ConfinementFailure()
    # Harmless probes: no truncation or bytes read from denied files. All paths
    # are startup-owned canaries, never a user file/credential exploration.
    for path,flags in ((assets/'release-manifest.json',os.O_WRONLY),(outside,os.O_RDONLY),(outside,os.O_WRONLY)):
        try:descriptor=os.open(path,flags)
        except PermissionError:pass
        else:os.close(descriptor);raise ConfinementFailure()
    try:subprocess.run(['/usr/bin/true'],check=True,timeout=2)
    except PermissionError:pass
    else:raise ConfinementFailure()
    connection=socket.socket();connection.settimeout(.1)
    try:
        try:connection.connect(('192.0.2.1',443))
        except PermissionError:pass
        else:raise ConfinementFailure()
    finally:connection.close()
    path=data/('confinement-probe-'+secrets.token_hex(8)+'.sqlite3')
    try:
        db=sqlite3.connect(path)
        try:
            db.execute('create table probe(value integer)');db.execute('insert into probe values (1)');db.commit()
            if db.execute('select value from probe').fetchone()!=(1,):raise ConfinementFailure()
        finally:db.close()
    except (OSError,sqlite3.Error):raise ConfinementFailure() from None
    finally:
        for suffix in ('','-journal','-wal','-shm'):
            (Path(str(path)+suffix)).unlink(missing_ok=True)
    return LocalConfinement(runtime,_SEAL)
