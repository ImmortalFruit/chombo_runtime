"""POSIX SQLite snapshots: SQLite uses RAM; FileScope owns all file I/O."""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import sys
from threading import RLock, local
import time
if os.name=='posix':import fcntl

from engine.security_ports import FileScope, SecurityFailure

DATABASE='custom-rules.sqlite3'
LOCK='custom-rules.lock'
SIDECARS=tuple(DATABASE+suffix for suffix in ('-journal','-wal','-shm'))
MAX_DATABASE_BYTES=90*1024*1024
LOCK_TIMEOUT=30

def _schema(connection):
    return [(kind,name,table,' '.join(sql.split()) if sql else None)
            for kind,name,table,sql in connection.execute('SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY name')]

def scoped_root(directory):
    root=Path(directory).absolute()
    # Only trusted OS aliases; never resolve a user-controlled component.
    if sys.platform=='darwin' and len(root.parts)>1 and root.parts[1] in ('var','tmp'):
        root=Path('/private').joinpath(*root.parts[1:])
    return root

class SqliteFilePort:
    def __init__(self,directory,schema):
        if (os.name!='posix' or not all(hasattr(sqlite3.Connection,name) for name in
                ('serialize','deserialize','enable_load_extension','set_authorizer','set_progress_handler','setlimit'))):
            raise SecurityFailure('HOST_UNSUPPORTED')
        root=scoped_root(directory)
        self.scope=FileScope.private_root(root,allowed_names={DATABASE,LOCK,*SIDECARS})
        self.lock=RLock();self.local=local();self.closed=False
        connection=sqlite3.connect(':memory:')
        try:
            connection.executescript(schema);self.empty=connection.serialize();self.expected_schema=_schema(connection)
        finally:connection.close()
        # Validate/initialize under the same cross-process lock as later writes.
        with self.connection():pass

    def _sidecars(self):
        if any(self.scope.exists(name) for name in SIDECARS):raise SecurityFailure('DATABASE_RECOVERY_REQUIRED')

    @contextmanager
    def _writer(self):
        deadline=time.monotonic()+LOCK_TIMEOUT
        if not self.lock.acquire(timeout=LOCK_TIMEOUT):raise SecurityFailure('DATABASE_BUSY')
        descriptor=None
        try:
            if self.closed:raise SecurityFailure()
            while descriptor is None:
                try:descriptor=self.scope.lock_handle(LOCK)
                except SecurityFailure as error:
                    if error.code!='LOCK_CREATION_RACED' or time.monotonic()>=deadline:raise
                    time.sleep(.01)
            while True:
                try:fcntl.flock(descriptor,fcntl.LOCK_EX|fcntl.LOCK_NB);break
                except BlockingIOError:
                    if time.monotonic()>=deadline:raise SecurityFailure('DATABASE_BUSY')
                    time.sleep(.01)
            self.scope.verify_handle(LOCK,descriptor)
            yield descriptor
        finally:
            if descriptor is not None:os.close(descriptor)
            self.lock.release()

    def _read(self):
        self._sidecars()
        return self.scope.read(DATABASE,MAX_DATABASE_BYTES) if self.scope.exists(DATABASE) else None

    def _memory(self,raw):
        connection=sqlite3.connect(':memory:')
        try:
            # Python 3.11 exposes serialize/deserialize but not setconfig.
            # Keep optional native defense in depth on newer wrappers; the
            # schema gate and authorizer are mandatory on every supported host.
            if hasattr(connection,'setconfig'):
                for name,value in (('SQLITE_DBCONFIG_DEFENSIVE',True),('SQLITE_DBCONFIG_TRUSTED_SCHEMA',False),('SQLITE_DBCONFIG_ENABLE_TRIGGER',False)):
                    if hasattr(sqlite3,name):connection.setconfig(getattr(sqlite3,name),value)
            connection.enable_load_extension(False)
            connection.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED,0)
            deadline=time.monotonic()+LOCK_TIMEOUT
            connection.set_progress_handler(lambda:time.monotonic()>deadline,1000)
            validated=False
            def authorize(action,arg1,arg2,database,source):
                if action in (sqlite3.SQLITE_SELECT,sqlite3.SQLITE_TRANSACTION,sqlite3.SQLITE_SAVEPOINT):return sqlite3.SQLITE_OK
                if action in (sqlite3.SQLITE_READ,sqlite3.SQLITE_INSERT,sqlite3.SQLITE_UPDATE,sqlite3.SQLITE_DELETE):
                    tables=('drafts','confirmed') if validated else ('sqlite_master','sqlite_schema','drafts','confirmed')
                    return sqlite3.SQLITE_OK if database=='main' and arg1 in tables and source is None and (validated or action==sqlite3.SQLITE_READ) else sqlite3.SQLITE_DENY
                if not validated and action==sqlite3.SQLITE_PRAGMA and arg1 in ('trusted_schema','temp_store','quick_check'):return sqlite3.SQLITE_OK
                if action==sqlite3.SQLITE_FUNCTION and arg2 in ('count','max'):return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY
            connection.execute('PRAGMA trusted_schema=OFF')
            if connection.execute('PRAGMA trusted_schema').fetchone()!=(0,):raise SecurityFailure('HOST_UNSUPPORTED')
            connection.deserialize(raw)
            # deserialize performs its own internal in-memory ATTACH. Install
            # the SQL authorizer immediately afterwards, before schema reads.
            connection.set_authorizer(authorize)
            connection.execute('PRAGMA temp_store=MEMORY')
            if (connection.execute('PRAGMA trusted_schema').fetchone()!=(0,)
                    or connection.execute('PRAGMA temp_store').fetchone()!=(2,)):raise SecurityFailure('HOST_UNSUPPORTED')
            if _schema(connection)!=self.expected_schema:raise SecurityFailure('DATABASE_SCHEMA_UNSUPPORTED')
            if connection.execute('PRAGMA quick_check').fetchone()!=('ok',):raise SecurityFailure('DATABASE_INVALID')
            validated=True
            # Expire statements prepared under the temporary validation policy.
            connection.set_authorizer(authorize)
            return connection
        except sqlite3.DatabaseError:
            connection.close();raise SecurityFailure('DATABASE_INVALID') from None
        except BaseException:
            connection.close();raise

    @contextmanager
    def connection(self):
        active=getattr(self.local,'connection',None)
        if active is not None:
            yield active;return
        with self._writer() as descriptor:
            original=self._read();raw=original or self.empty
            # A zero-byte legacy initialization is allowed; a live WAL or
            # incomplete image must be recovered separately, never truncated.
            if (not raw.startswith(b'SQLite format 3\x00') or len(raw)<100 or raw[18:20]!=b'\x01\x01'):
                raise SecurityFailure('DATABASE_INVALID')
            page_size=int.from_bytes(raw[16:18],'big');page_size=65536 if page_size==1 else page_size
            if (page_size<512 or page_size>65536 or page_size&(page_size-1)
                    or len(raw)%page_size or int.from_bytes(raw[28:32],'big')!=len(raw)//page_size):
                raise SecurityFailure('DATABASE_INVALID')
            connection=self._memory(raw);self.local.connection=connection
            try:
                with connection:yield connection
                payload=connection.serialize()
                if original is None or payload!=original:
                    if len(payload)>MAX_DATABASE_BYTES:raise SecurityFailure('RESOURCE_LIMIT')
                    self.scope.verify_handle(LOCK,descriptor);current=self._read()
                    if current!=original:raise SecurityFailure('DATABASE_CHANGED')
                    self.scope.replace(DATABASE,payload)
            finally:
                self.local.connection=None;connection.close()

    def close(self):
        with self.lock:
            self.closed=True;self.scope.close()
