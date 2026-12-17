"""Exact-origin, cookie-bound transport for the disabled-by-default conversation slice."""
from http.cookies import SimpleCookie, CookieError
import json
import re
from engine.conversation_contract import envelope
from engine.conversation_dispatch import validate
from engine.conversation_session import ConversationFailure
from engine.rule_drafts import strict_json

PATH='/api/v1/credentials/conversation/invoke'


def _reply(handler,status,value):
    raw=json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()
    if len(raw)>262144:status,raw=413,b'{"code":"RESOURCE_LIMIT"}'
    handler.send_response(status)
    for name,value in (('Content-Type','application/json'),('Content-Length',str(len(raw))),
                       ('Cache-Control','no-store'),('X-Content-Type-Options','nosniff')):
        handler.send_header(name,value)
    handler.end_headers();handler.wfile.write(raw)


def _binding(handler,runtime):
    providers=handler.headers.get_all('X-Chombo-Provider')
    if not providers or len(providers)!=1 or providers[0] not in ('openai','anthropic','google'):
        raise ConversationFailure('OWNER_REQUIRED')
    provider=providers[0]
    values=handler.headers.get_all('Cookie') or []
    if len(values)!=1 or len(values[0])>8192:raise ConversationFailure('OWNER_REQUIRED')
    raw=values[0];names=re.findall(r'(?:^|;)\s*([^=;\s]+)\s*=',raw)
    if len(names)!=len(set(names)):raise ConversationFailure('OWNER_REQUIRED')
    try:
        cookies=SimpleCookie();cookies.load(raw)
    except CookieError:raise ConversationFailure('OWNER_REQUIRED') from None
    name='chombo_byok_'+runtime.instance_id.replace('-','')+('_'+provider if provider!='openai' else '')
    token=cookies[name].value if name in cookies else None
    if token is None or name not in names or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',token):
        raise ConversationFailure('OWNER_REQUIRED')
    return provider,token


def handle(handler,*,mutation):
    handler.close_connection=True
    runtime=handler.server.services.runtime
    if handler.headers.get_all('Host')!=[f'127.0.0.1:{runtime.port}']:
        return _reply(handler,403,{'code':'HOST_DENIED'})
    if not mutation:return _reply(handler,405,{'code':'METHOD_NOT_ALLOWED'})
    if handler.headers.get_all('Origin')!=[runtime.url.rstrip('/')]:
        return _reply(handler,403,{'code':'ORIGIN_DENIED'})
    if handler.path!=PATH:return _reply(handler,404,{'code':'RESOURCE_NOT_FOUND'})
    dispatcher=handler.server.services.conversation_dispatch
    if not dispatcher.available():return _reply(handler,503,{'code':'HOST_GUARD_UNAVAILABLE'})
    request=None
    try:
        lengths=handler.headers.get_all('Content-Length')
        if (handler.headers.get_all('Content-Type')!=['application/json'] or
                handler.headers.get_all('Transfer-Encoding') or handler.headers.get_all('Content-Encoding') or
                not lengths or len(lengths)!=1 or not re.fullmatch(r'0|[1-9][0-9]{0,5}',lengths[0])):
            raise ConversationFailure('INVALID_REQUEST')
        size=int(lengths[0])
        if size>65536:raise ConversationFailure('RESOURCE_LIMIT')
        handler.connection.settimeout(10);raw=handler.rfile.read(size)
        if len(raw)!=size:raise ConversationFailure('INVALID_REQUEST')
        body=strict_json(raw)
        validate(body)
        # Validate against the same closed schema delivered to clients.
        from engine.application_schema import validate as check
        from engine.conversation_contract import schemas
        definitions=schemas();check(body,definitions['conversation12.Request'],definitions)
        request=body
        binding=_binding(handler,runtime)
        value=dispatcher.invoke(request,binding)
        return _reply(handler,200,envelope(request,value))
    except ConversationFailure as error:
        status=403 if error.code in ('OWNER_REQUIRED','OWNER_UNAVAILABLE') else 404 if error.code=='CONTEXT_NOT_FOUND' else 413 if error.code=='RESOURCE_LIMIT' else 503 if error.code in ('HOST_GUARD_UNAVAILABLE','RUNTIME_STOPPING') else 409
        if error.code in ('INVALID_REQUEST','CAPABILITY_UNAVAILABLE'):status=400
        return _reply(handler,status,envelope(request,code=error.code) if request else {'code':error.code})
    except (ValueError,TypeError,KeyError,UnicodeError,RecursionError,OSError):
        return _reply(handler,400,{'code':'INVALID_REQUEST'})
    except Exception:
        return _reply(handler,503,{'code':'CAPABILITY_UNAVAILABLE'})
