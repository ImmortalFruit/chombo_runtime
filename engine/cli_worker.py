"""Fixed Skill worker: native denial precedes imports and operation execution."""
import contextlib
import io
import json
import os
from pathlib import Path
import resource
import runpy
import sys
import time

from engine.cli_launch_contract import LaunchError,validate_arguments
from engine.runtime_config import parse_json
from engine.security_ports import FileScope


class BoundedOutput(io.StringIO):
    def write(self,text):
        if self.tell()+len(text)>4194304:raise LaunchError('RESOURCE_LIMIT')
        return super().write(text)


class ServerOutput:
    def __init__(self,port,output,discard):self.port=port;self.output=output;self.ready=False;self.discard=discard
    def write(self,text):
        if not self.ready and text.startswith('Chombo ') and 'http://127.0.0.1:' in text:
            self.discard()
            self.output.write(json.dumps({'status':'READY','url':f'http://127.0.0.1:{self.port}/','mode':'CONFINED_CLI'})+'\n')
            self.output.flush();self.ready=True
        return len(text)
    def flush(self):pass


def run(assets,data,canary):
    source=None;output=sys.stdout
    try:
        assets,data=Path(assets),Path(data)
        with contextlib.closing(FileScope(data,allowed_names=('request.json',))) as scope:
            request=parse_json(scope.read('request.json',65536))
        if (type(request) is not dict or set(request)!={'command','arguments','owner','deadline','port'}
                or type(request['deadline']) not in (int,float) or not time.monotonic()<request['deadline']<=time.monotonic()+300
                or type(request['owner']) is not str or len(request['owner'])!=36):raise LaunchError()
        spec,arguments,selections=validate_arguments(request['command'],request['arguments'])
        for number,(index,_) in enumerate(selections):arguments[index]=str(data/'inputs'/f'{number}.json')
        artifact=data/'artifacts'/('hand.png' if request['command']=='render-hand' else 'record.json')
        if spec.output:arguments.extend((spec.output,str(artifact)))
        if spec.server:arguments.extend(('--port',str(request['port'])))
        arguments=[*spec.prefix,*arguments]
        def discard_inputs():
            for number in range(len(selections)):
                (data/'inputs'/f'{number}.json').unlink(missing_ok=True)
        resource.setrlimit(resource.RLIMIT_CORE,(0,0))
        resource.setrlimit(resource.RLIMIT_FSIZE,(67108864,67108864))
        if not spec.server:resource.setrlimit(resource.RLIMIT_CPU,(120,120))
        from engine.cli_confinement import apply_cli
        source=apply_cli(assets,data,canary,request['port'],server=spec.server)
        os.chdir(data)
        os.umask(0o077)
        if spec.server:
            from engine.cli_http_guard import install
            install(request['port'])
        captured=ServerOutput(request['port'],output,discard_inputs) if spec.server else BoundedOutput()
        with contextlib.redirect_stdout(captured),contextlib.redirect_stderr(BoundedOutput()):
            sys.argv=[spec.script or spec.module,*arguments]
            try:
                if spec.script:runpy.run_path(str(assets/spec.script),run_name='__main__')
                else:runpy.run_module(spec.module,run_name='__main__',alter_sys=True)
            except SystemExit as exit:
                if exit.code not in (None,0):raise LaunchError('CLI_OPERATION_REJECTED') from None
        if not spec.server:
            discard_inputs()
            if request['command']=='render-hand':
                if not artifact.is_file():raise LaunchError('CLI_OPERATION_REJECTED')
                result={'status':'GENERATED','path':str(artifact)}
            else:
                result=parse_json(captured.getvalue())
                if type(result) not in (dict,list):raise LaunchError('CLI_OPERATION_REJECTED')
            output.write(json.dumps(result,ensure_ascii=False)+'\n');output.flush()
        return 0
    except Exception as error:
        code=error.code if isinstance(error,LaunchError) else 'CLI_OPERATION_FAILED'
        print(json.dumps({'code':code}),file=sys.stderr)
        return 2
    finally:
        if source is not None:
            for scope in reversed(source):scope.close()
