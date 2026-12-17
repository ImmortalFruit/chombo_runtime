"""Private, one-attempt OpenAI transport broker for the macOS test host.

No HTTP proxy, URL, method, arbitrary headers, retries or browser interface.
The Runtime has only a fixed loopback capability; this separate process owns
TLS. Credentials exist only in dedicated request memory, never in logs/files.
"""
import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import select
import secrets
import socket
import socketserver
import ssl
import struct
import threading
import time
from contextlib import closing

from engine.byok_contract import Attempt,ProviderFailure,canonical
from engine.byok_provider import ProviderAdapter,MODELS,INSTRUCTION as LEGACY_INSTRUCTION,PUBLIC_QUESTION
from engine.conversation_provider import INSTRUCTION as PLAN_INSTRUCTION
from engine.conversation_interpretation import INSTRUCTION as INTENT_INSTRUCTION,inspect_question
from engine.conversation_operation_intent import INSTRUCTION as OPERATION_INSTRUCTION
from engine.conversation_grounded import WRITE as STUDY_WRITE, REVIEW as STUDY_REVIEW
from engine.conversation_models import LIVE_OPENAI_MODEL,LIVE_OPENAI_REASONING,LIVE_OPENAI_OUTPUT_TOKENS
from engine.rule_drafts import strict_json

LIMIT=2*1048576

def receive(sock,limit=LIMIT,*,deadline=None,cancelled=None):
    def exact(size):
        result=bytearray()
        while len(result)<size:
            if cancelled is not None and cancelled.is_set():raise OSError('BROKER_CANCELLED')
            if deadline is not None:
                remaining=deadline-time.monotonic()
                if remaining<=0:raise OSError('BROKER_TIMEOUT')
                sock.settimeout(min(.2,remaining))
            try:chunk=sock.recv(size-len(result))
            except socket.timeout:
                if deadline is not None:continue
                raise
            if not chunk:raise OSError('BROKER_CLOSED')
            result.extend(chunk)
        return bytes(result)
    size=struct.unpack('!I',exact(4))[0]
    if size>limit:raise ValueError('BROKER_LIMIT')
    return exact(size)

def send(sock,value):
    raw=canonical(value)
    if len(raw)>LIMIT:raise ValueError('BROKER_LIMIT')
    sock.sendall(struct.pack('!I',len(raw))+raw)

def validate_request(value,token):
    if (type(value) is not dict or set(value)!={'token','provider','body','headers','timeout'}
            or type(value['token']) is not str or not hmac.compare_digest(value['token'],token)
            or value['provider']!='openai' or type(value['timeout']) not in (int,float)
            or not 0<value['timeout']<=60):raise ValueError('BROKER_REJECTED')
    headers=value['headers']
    if (type(headers) is not dict or set(headers)!={'Content-Type','Authorization'}
            or headers['Content-Type']!='application/json' or type(headers['Authorization']) is not str
            or not headers['Authorization'].startswith('Bearer ')
            or not 7<len(headers['Authorization'])<=8192
            or any(ord(c)<32 or ord(c)>126 for c in headers['Authorization'])):raise ValueError('BROKER_REJECTED')
    body=base64.b64decode(value['body'],validate=True)
    if len(body)>524288:raise ValueError('BROKER_REJECTED')
    payload=strict_json(body)
    if type(payload) is not dict:raise ValueError('BROKER_REJECTED')
    live=payload.get('model')==LIVE_OPENAI_MODEL and payload.get('instructions') in (OPERATION_INSTRUCTION,STUDY_WRITE,STUDY_REVIEW)
    keys={'model','instructions','input','store','stream','background','max_output_tokens','text'}|({'reasoning'} if live else set())
    tokens=LIVE_OPENAI_OUTPUT_TOKENS if live else (4096 if payload.get('instructions')==OPERATION_INSTRUCTION else 2048)
    if (set(payload)!=keys or payload['model']!=(LIVE_OPENAI_MODEL if live else MODELS['openai'])
            or payload['instructions'] not in (LEGACY_INSTRUCTION,PLAN_INSTRUCTION,INTENT_INSTRUCTION,OPERATION_INSTRUCTION,STUDY_WRITE,STUDY_REVIEW)
            or any(payload[k] is not False for k in ('store','stream','background'))
            or type(payload['max_output_tokens']) is not int or payload['max_output_tokens']!=tokens
            or live and payload['reasoning']!=LIVE_OPENAI_REASONING
            or payload['instructions'] in (STUDY_WRITE,STUDY_REVIEW) and not live):raise ValueError('BROKER_REJECTED')
    content=strict_json(payload['input'])
    if payload['instructions']==LEGACY_INSTRUCTION:
        if type(content) is not dict or set(content)!={'question','facts'} or content['question']!=PUBLIC_QUESTION:raise ValueError('BROKER_REJECTED')
        name='chombo_answer'
    elif payload['instructions']==INTENT_INSTRUCTION:
        if type(content) is not dict or set(content)!={'question','allowed_topics','previous_topics'}:raise ValueError('BROKER_REJECTED')
        inspect_question(content['question'],credential=headers['Authorization'][7:])
        from engine.conversation_topics import TOPICS
        expected=[{'topic_id':t.topic_id,'label':t.label,'aliases':list(t.aliases)} for t in TOPICS.values() if t.sources]
        if (content['allowed_topics']!=expected or type(content['previous_topics']) is not list
                or len(content['previous_topics'])>2 or any(t not in TOPICS for t in content['previous_topics'])):raise ValueError('BROKER_REJECTED')
        name='chombo_intent'
    elif payload['instructions']==OPERATION_INSTRUCTION:
        if type(content) is not dict or set(content)!={'question','allowed_topics','previous_topics','operations','dialogue_context','previous_focus'}:raise ValueError('BROKER_REJECTED')
        inspect_question(content['question'],credential=headers['Authorization'][7:])
        from pathlib import Path
        from engine.conversation_operation_intent import OperationIntentAdapter
        from engine.conversation_study import StudyKnowledge
        from engine.conversation_operations import public_operations,validate_dialogue_context
        adapter=OperationIntentAdapter(None,study=StudyKnowledge(Path(__file__).resolve().parents[1]))
        try:topics=adapter.public_topics()
        finally:adapter.close()
        if (content['allowed_topics']!=topics or content['operations']!=public_operations()
                or type(content['previous_topics']) is not list or len(content['previous_topics'])>2
                or any(t not in {entry['topic_id'] for entry in topics} for t in content['previous_topics'])
                or type(content['dialogue_context']) is not dict):raise ValueError('BROKER_REJECTED')
        validate_dialogue_context(content['dialogue_context'],{entry['topic_id'] for entry in topics})
        from engine.conversation_grounded import public_focus
        focus=content['previous_focus']
        if (type(focus) is not list or len(focus)>32
                or any(type(f) is not dict or set(f)!={'source_id','label'} or type(f['source_id']) is not str for f in focus)):
            raise ValueError('BROKER_REJECTED')
        if focus!=public_focus(adapter.study,content['previous_topics'],[f['source_id'] for f in focus]):raise ValueError('BROKER_REJECTED')
        # Registered enum metadata is already closed and cannot carry free
        # text. Its version date is not a phone number in a user question.
        from copy import deepcopy
        state=deepcopy(content['dialogue_context'])
        if headers['Authorization'][7:] in canonical(state).decode():raise ValueError('BROKER_REJECTED')
        for key in ('pending_operation','last_operation'):
            operation=state.get(key,{})
            params=operation.get('params',{})
            params.pop('rule_alias',None)
            # The closed typed hand field is not arbitrary prose or a phone.
            # Inspect the original state for the credential above, and leave
            # every invalid/incomplete notation and all other fields screened.
            if operation.get('operation') in ('hand.analyze','hand.win','hand.score') and type(params.get('notation')) is str:
                from engine.hand_completion import parse_tiles
                try:parse_tiles(params['notation'])
                except ValueError:pass
                else:params.pop('notation')
        inspect_question(canonical(state).decode(),credential=headers['Authorization'][7:])
        name='chombo_operation_intent'
    elif payload['instructions'] in (STUDY_WRITE,STUDY_REVIEW):
        from pathlib import Path
        from engine.conversation_grounded import validate_content,schema,primary_sections,scope_answer
        from engine.conversation_study import StudyKnowledge
        review=payload['instructions']==STUDY_REVIEW
        validate_content(content,StudyKnowledge(Path(__file__).resolve().parents[1]),review=review,credential=headers['Authorization'][7:])
        name='chombo_study_review' if review else 'chombo_study_answer'
        if payload['text']!={'format':dict(type='json_schema',name=name,strict=True,schema=schema(review,[s['source_id'] for s in content['evidence']],
                primary_sections(content['evidence']),scope=scope_answer(content['question'],content['evidence'])))}:raise ValueError('BROKER_REJECTED')
    else:
        if type(content) is not dict or set(content)!={'purpose','claims','required_claims','allowed_relations'}:raise ValueError('BROKER_REJECTED')
        purpose=content['purpose']
        if type(purpose) is not dict or set(purpose)!={'question_id','domain','action','locale','topics'} or purpose['locale']!='ja-JP':raise ValueError('BROKER_REJECTED')
        name='chombo_answer_plan'
    text=payload['text']
    if type(text) is not dict or set(text)!={'format'}:raise ValueError('BROKER_REJECTED')
    form=text['format']
    if (type(form) is not dict or set(form)!={'type','name','strict','schema'} or form['type']!='json_schema'
            or form['name']!=name or form['strict'] is not True or type(form['schema']) is not dict):raise ValueError('BROKER_REJECTED')
    return body,headers,float(value['timeout'])

class _Connection:
    def __init__(self,sock):self.sock=sock
    def close(self):self.sock.close()

class BrokerTransport:
    def __init__(self,port,token):self.port=port;self.token=token
    def __call__(self,provider,body,headers,attempt,timeout):
        if provider!='openai':raise ProviderFailure('PROVIDER_UNAVAILABLE')
        sock=socket.create_connection(('127.0.0.1',self.port),timeout=min(timeout,10));connection=_Connection(sock)
        timer=threading.Timer(timeout,attempt.cancel);timer.daemon=True
        with attempt.lock:
            if attempt.cancelled.is_set():connection.close();raise ProviderFailure('USER_CANCELLED')
            attempt.connection=connection
        timer.start()
        try:
            deadline=time.monotonic()+timeout
            def read(limit=LIMIT):return receive(sock,limit,deadline=deadline,cancelled=attempt.cancelled)
            sock.settimeout(timeout)
            nonce=secrets.token_hex(32)
            send(sock,{'hello':nonce})
            proof=strict_json(read(1024))
            expected=hmac.new(self.token.encode(),('broker:'+nonce).encode(),hashlib.sha256).hexdigest()
            if (type(proof) is not dict or set(proof)!={'proof'} or type(proof['proof']) is not str
                    or not hmac.compare_digest(proof['proof'],expected)):raise ProviderFailure('TRANSPORT_FAILED')
            send(sock,{'token':self.token,'provider':provider,'body':base64.b64encode(body).decode('ascii'),'headers':headers,'timeout':timeout})
            ready=strict_json(read(1024))
            if ready!={'state':'TLS_READY','digest':hashlib.sha256(body).hexdigest()}:
                raise ProviderFailure('TRANSPORT_FAILED')
            # Broker has connected TLS but cannot write provider HTTP until this
            # exact runtime attempt has passed its existing final claim.
            attempt.claim()
            with attempt.lock:
                if attempt.cancelled.is_set():raise ProviderFailure('USER_CANCELLED')
                attempt.started=True
                send(sock,{'state':'COMMIT','digest':ready['digest']})
            result=strict_json(read())
            if type(result) is not dict:raise ValueError()
            if set(result)=={'body'}:return base64.b64decode(result['body'],validate=True)
            if set(result)=={'failure','delivery','retryable','retry_after'}:
                raise ProviderFailure(result['failure'],result['delivery'],result['retryable'],result['retry_after'])
            raise ValueError()
        finally:
            timer.cancel();connection.close()
            with attempt.lock:attempt.connection=None

class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self,host,timeout,address,context):
        super().__init__(host,timeout=timeout,context=context);self.address=address
    def connect(self):
        # Numeric public address is resolved once by trusted startup. TLS still
        # validates api.openai.com/SNI; no DNS, proxy or redirect after isolation.
        raw=socket.create_connection((self.address,443),timeout=self.timeout)
        try:self.sock=self._context.wrap_socket(raw,server_hostname=self.host)
        except BaseException:raw.close();raise

class Broker(socketserver.ThreadingTCPServer):
    allow_reuse_address=False
    daemon_threads=True
    block_on_close=False
    def __init__(self,token,transport):
        self.token=token;self.transport=transport;self.slots=threading.BoundedSemaphore(4)
        super().__init__(('127.0.0.1',0),Handler)
    def handle_error(self,*args):pass # Never print exceptions/request/credentials.

class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        if not self.server.slots.acquire(False):return
        attempt=Attempt();done=threading.Event();headers={}
        try:
            self.request.settimeout(10)
            hello=strict_json(receive(self.request,1024))
            if (type(hello) is not dict or set(hello)!={'hello'} or type(hello['hello']) is not str
                    or len(hello['hello'])!=64 or any(c not in '0123456789abcdef' for c in hello['hello'])):return
            send(self.request,{'proof':hmac.new(self.server.token.encode(),('broker:'+hello['hello']).encode(),hashlib.sha256).hexdigest()})
            value=strict_json(receive(self.request))
            body,headers,timeout=validate_request(value,self.server.token)
            self.request.settimeout(timeout)
            digest=hashlib.sha256(body).hexdigest()
            def claim():
                send(self.request,{'state':'TLS_READY','digest':digest})
                if strict_json(receive(self.request,1024))!={'state':'COMMIT','digest':digest}:raise ProviderFailure('USER_CANCELLED')
                def disconnect():
                    while not done.wait(.05):
                        try:
                            readable,_,_=select.select([self.request],[],[],0)
                            if readable:attempt.cancel();return # EOF or extra protocol bytes
                        except OSError:attempt.cancel();return
                threading.Thread(target=disconnect,daemon=True).start()
            attempt.claim=claim
            raw=self.server.transport('openai',body,headers,attempt,timeout)
            if type(raw) is not bytes or len(raw)>1048576:raise ProviderFailure('OUTPUT_INVALID','STARTED')
            done.set();send(self.request,{'body':base64.b64encode(raw).decode('ascii')})
        except ProviderFailure as error:
            done.set()
            try:send(self.request,{'failure':error.code,'delivery':error.delivery,'retryable':error.retryable,'retry_after':error.retry_after})
            except (OSError,ValueError):pass
        except Exception:pass # Invalid/unauthorized requests get no response or outbound.
        finally:
            done.set();attempt.cancel();headers.clear();self.server.slots.release()


def check_broker_sources(assets):
    """Recheck the actual intent catalog after confinement, before READY.

    No credential, provider call, cached qualification, or expanded file grant.
    Requests still rebuild and validate their source projection independently.
    """
    from pathlib import Path
    from engine.conversation_operation_intent import OperationIntentAdapter
    from engine.conversation_study import StudyKnowledge
    from engine.runtime_confinement import ConfinementFailure
    adapter=OperationIntentAdapter(None,study=StudyKnowledge(Path(assets)))
    try:
        if not adapter.public_topics():raise ConfinementFailure()
    finally:adapter.close()

def serve(assets,data,config_fd,ready_fd):
    """Trusted bootstrap only; inherited pipe carries the private capability."""
    import ctypes
    import os
    from pathlib import Path
    import sys
    from engine.runtime_confinement import local_profile,ConfinementFailure
    from engine.knowledge_files import register_startup_root
    with os.fdopen(int(config_fd)) as stream:token=json.load(stream)['token']
    addresses=socket.getaddrinfo('api.openai.com',443,type=socket.SOCK_STREAM,family=socket.AF_INET)
    address=addresses[0][4][0]
    if not ipaddress.ip_address(address).is_global:raise ConfinementFailure()
    context=ssl.create_default_context()
    transport=lambda provider,body,headers,attempt,timeout:ProviderAdapter._https(provider,body,headers,attempt,timeout,
        connection_factory=lambda host,seconds:PinnedHTTPS(host,seconds,address,context))
    # Open only the trusted source owner before irreversible isolation. Keep it
    # alive until the server closes; late validators borrow its retained handle.
    with closing(register_startup_root(assets)), Broker(token,transport) as server:
        # The broker has no Runtime data or user files. OS egress is TCP443;
        # fixed destination/SNI/path and closed protocol are enforced above.
        Path(data).mkdir(mode=0o700)
        profile=local_profile(assets,data,sys.prefix,server.server_address[1],writable=False)+'(allow network-outbound (remote tcp "*:443"))'
        library=ctypes.CDLL('/usr/lib/libsandbox.dylib');library.sandbox_init.argtypes=[ctypes.c_char_p,ctypes.c_uint64,ctypes.POINTER(ctypes.c_char_p)]
        error=ctypes.c_char_p()
        if library.sandbox_init(profile.encode(),0,ctypes.byref(error))!=0:raise ConfinementFailure()
        # Startup-owned probes only. The broker needs no writable filesystem.
        for path,flags in ((Path(assets)/'release-manifest.json',os.O_WRONLY),
                (Path(data)/'write-canary',os.O_CREAT|os.O_WRONLY),
                (Path(data).parent/'outside-canary',os.O_RDONLY)):
            try:descriptor=os.open(path,flags,0o600)
            except PermissionError:pass
            else:os.close(descriptor);raise ConfinementFailure()
        import subprocess
        try:subprocess.run(['/usr/bin/true'],check=True,timeout=2)
        except PermissionError:pass
        else:raise ConfinementFailure()
        probe=socket.socket();probe.settimeout(.1)
        try:
            try:probe.connect(('192.0.2.1',80))
            except PermissionError:pass
            else:raise ConfinementFailure()
        finally:probe.close()
        check_broker_sources(assets)
        with os.fdopen(int(ready_fd),'w') as stream:json.dump({'port':server.server_address[1]},stream);stream.flush()
        server.serve_forever()
