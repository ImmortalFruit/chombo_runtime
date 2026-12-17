"""Trusted bootstrap for fixed, native-confined Chombo Skill commands.

No executable/module/path override, credential discovery, network egress or
unconfined fallback. Repository maintenance does not use this launcher.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from uuid import uuid4
import zipfile

ROOT=Path(__file__).resolve().parents[1]
CHILD_CODE='import sys;sys.path.insert(0,sys.argv[1]);from engine.cli_worker import run;raise SystemExit(run(*sys.argv[1:4]))'
PICKER_CODE='on run argv\nPOSIX path of (choose file with prompt (item 1 of argv) of type {"public.json"})\nend run'


def choose_file(purpose):
    """Fixed native picker. Its return is host input, never a model-provided path."""
    import subprocess
    from engine.cli_launch_contract import LaunchError
    try:
        prompts={'--point-input':'点数条件の入力','--request':'条件リクエスト','--match-profile':'対局profile',
                 '--state':'条件状態','--support-ref':'条件参照','--aggregate-profile':'累積順位profile',
                 '--replay':'牌譜','RECORD_IMPORT':'牌譜','--rule-ref':'公式規則の明示参照'}
        if purpose not in prompts:raise ValueError()
        selected=subprocess.run(['/usr/bin/osascript','-e',PICKER_CODE,'Chombo: '+prompts[purpose]+' JSONを選択'],check=True,
            capture_output=True,text=True,timeout=300,env={'PATH':'/usr/bin:/bin'})
        path=selected.stdout.rstrip('\n')
        if not path or '\n' in path or '\r' in path:raise ValueError()
        return path
    except (OSError,ValueError,subprocess.SubprocessError):
        raise LaunchError('HOST_FILE_SELECTION_CANCELLED') from None


def _manifest_snapshot(root,destination):
    from engine.knowledge_files import KnowledgeFiles
    from engine.runtime_config import parse_json
    from engine.cli_launch_contract import LaunchError
    files=None
    try:
        names={'release-manifest.json'}
        def allowed(path):
            if path not in names:raise ValueError()
        files=KnowledgeFiles(root,allowed)
        raw=files.read('release-manifest.json',1048576)
        manifest=parse_json(raw)
        entries=manifest['files']
        if type(entries) is not list or not 1<=len(entries)<=8192:raise ValueError()
        payloads={'release-manifest.json':raw};total=len(raw)
        for item in entries:
            path=item['path']
            if (type(path) is not str or not path or PurePosixPath(path).is_absolute()
                    or '\\' in path or ':' in path or any(p in ('','.','..') for p in path.split('/'))
                    or path.split('/')[0] in ('bug-reports','.git','.aws','.ssh')
                    or path in names or type(item['size']) is not int or not 0<=item['size']<=16777216):raise ValueError()
            names.add(path)
        files.close()
        files=KnowledgeFiles(root,allowed,root_names=tuple(name for name in names if '/' not in name))
        for item in entries:
            path=item['path']
            payload=files.read(path,item['size'])
            total+=len(payload)
            if total>134217728 or len(payload)!=item['size'] or hashlib.sha256(payload).hexdigest()!=item['sha256']:raise ValueError()
            payloads[path]=payload
        destination.mkdir(mode=0o700)
        for path,payload in payloads.items():
            target=destination/path
            target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            with target.open('xb') as stream:stream.write(payload)
    except (OSError,ValueError,KeyError,TypeError):
        raise LaunchError('CLI_ASSETS_UNAVAILABLE') from None
    finally:
        if files is not None:files.close()


def prepare(command,arguments,directory,*,root=ROOT,chooser=choose_file):
    """Host-only composition; chooser is not exposed in the CLI request."""
    from engine.cli_launch_contract import LaunchError,validate_arguments
    from engine.runtime_config import startup_path
    from engine.security_ports import FileScope,SelectedFileGrants
    if sys.platform!='darwin':raise LaunchError('HOST_UNSUPPORTED')
    spec,normalized,selections=validate_arguments(command,arguments)
    root=startup_path(root);directory=startup_path(directory)
    # directory is freshly created by trusted main, never taken from argv.
    data=directory/'data';data.mkdir(mode=0o700)
    inputs=data/'inputs';inputs.mkdir(mode=0o700)
    artifacts=data/'artifacts';artifacts.mkdir(mode=0o700)
    owner=str(uuid4());grants=SelectedFileGrants();scope=FileScope(inputs)
    try:
        for number,(_,purpose) in enumerate(selections):
            selected=chooser(purpose)
            purpose='RECORD_IMPORT' if command.startswith('replay-') else 'CONDITION_IMPORT'
            token=grants.issue(owner,purpose,startup_path(selected),maximum=67108864 if purpose=='RECORD_IMPORT' else 1048576)
            try:scope.create(str(number)+'.json',grants.read(owner,purpose,token))
            finally:grants.revoke(owner,token)
    finally:scope.close();grants.close()
    assets=directory/'assets'
    if (root/'release-manifest.json').exists():
        _manifest_snapshot(root,assets)
    else:
        # Development bootstrap uses the existing exact bundle allowlist. It
        # never copies the checkout, user reports, git directory or credentials.
        from scripts.build_release_bundle import build
        archive,_=build('0.5.2',directory/'bundle','preview')
        with zipfile.ZipFile(archive) as source:source.extractall(directory/'unpack')
        (directory/'unpack/chombo-0.5.2').rename(assets)
        shutil.rmtree(directory/'unpack');shutil.rmtree(directory/'bundle')
    canary=directory/'outside-canary';canary.write_bytes(b'CLI_OUTSIDE_CANARY')
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1',0));port=reservation.getsockname()[1]
    request={'command':command,'arguments':arguments,'owner':owner,'deadline':time.monotonic()+300,'port':port}
    scope=FileScope(data,allowed_names=('request.json',))
    try:scope.create('request.json',json.dumps(request).encode())
    finally:scope.close()
    return assets,data,canary


def child_arguments(assets,data,canary):
    return [sys.executable,'-I','-B','-c',CHILD_CODE,str(assets),str(data),str(canary)]


def main():
    from engine.cli_launch_contract import LaunchError
    directory=None;process=None;success=False
    try:
        if len(sys.argv)<2:raise LaunchError()
        # Validation/unsupported-host failure occurs before any picker or IO.
        from engine.cli_launch_contract import validate_arguments
        validate_arguments(sys.argv[1],sys.argv[2:])
        if sys.platform!='darwin':raise LaunchError('HOST_UNSUPPORTED')
        directory=Path(tempfile.mkdtemp(prefix='chombo-cli-',dir='/private/tmp')).resolve()
        assets,data,canary=prepare(sys.argv[1],sys.argv[2:],directory)
        def interrupted(*_):raise KeyboardInterrupt()
        for number in (signal.SIGTERM,signal.SIGINT):signal.signal(number,interrupted)
        process=subprocess.Popen(child_arguments(assets,data,canary),cwd=data,stdin=subprocess.DEVNULL,
            env={'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','PYTHONDONTWRITEBYTECODE':'1'})
        spec,_,_=validate_arguments(sys.argv[1],sys.argv[2:])
        code=process.wait(timeout=None if spec.server else 180)
        success=code==0
        if code<0:
            print(json.dumps({'code':'CLI_OPERATION_TERMINATED'}),file=sys.stderr)
            return 2
        return code
    except KeyboardInterrupt:
        return 130
    except subprocess.TimeoutExpired:
        print(json.dumps({'code':'CLI_OPERATION_TIMEOUT'}),file=sys.stderr)
        return 2
    except (OSError,ValueError):
        # No raw path, selected input, credential, environment or traceback.
        error=sys.exc_info()[1]
        print(json.dumps({'code':error.code if isinstance(error,LaunchError) else 'CLI_STARTUP_FAILED'}),file=sys.stderr)
        return 2
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:process.wait(5)
            except subprocess.TimeoutExpired:process.kill();process.wait(5)
        if directory is not None:
            # Only startup-owned paths. Keep explicitly produced artifacts, not
            # selected input copies, raw argv, source snapshots or failed data.
            if not success and not (directory/'data/artifacts').exists():
                shutil.rmtree(directory,ignore_errors=True)
            else:
                for name in ('assets','bundle','unpack','data/inputs'):
                    shutil.rmtree(directory/name,ignore_errors=True)
                for name in ('outside-canary','data/request.json'):
                    (directory/name).unlink(missing_ok=True)


if __name__=='__main__':
    sys.path.insert(0,str(ROOT))
    raise SystemExit(main())
