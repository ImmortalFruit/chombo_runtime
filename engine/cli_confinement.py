"""Native macOS worker confinement for fixed Skill commands."""
import ctypes
import os
from pathlib import Path
import socket
import subprocess
import sys

from engine.runtime_confinement import ConfinementFailure, local_profile


def apply_cli(assets, data, canary, port, *, server=False):
    if sys.platform!='darwin':raise ConfinementFailure()
    assets,data,canary=(Path(p).resolve() for p in (assets,data,canary))
    if assets in canary.parents or data in canary.parents or not canary.is_file():raise ConfinementFailure()
    # Reuse the reviewed deny-default profile, without egress permission.
    profile=local_profile(assets,data,Path(sys.prefix).resolve(),port,inbound=server)
    from engine.knowledge_files import register_startup_root
    from engine.security_ports import register_file_scope
    source=register_startup_root(assets)
    data_scope=register_file_scope(data)
    library=ctypes.CDLL('/usr/lib/libsandbox.dylib')
    library.sandbox_init.argtypes=[ctypes.c_char_p,ctypes.c_uint64,ctypes.POINTER(ctypes.c_char_p)]
    library.sandbox_init.restype=ctypes.c_int
    error=ctypes.c_char_p()
    if library.sandbox_init(profile.encode(),0,ctypes.byref(error))!=0:
        source.close();data_scope.close();raise ConfinementFailure()
    # Only bootstrap-created harmless canaries are probed; no credential lookup.
    for path,flags in ((assets/'release-manifest.json',os.O_WRONLY),(canary,os.O_RDONLY),(canary,os.O_WRONLY)):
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
    return source,data_scope
