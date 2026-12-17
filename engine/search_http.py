"""Exact-origin search-only transport and dedicated credential handling."""
from http.cookies import SimpleCookie, CookieError
import json
import re
from engine.application_schema import validate
from engine.conversation_search import SearchFailure
from engine.session_credentials import CredentialError
from engine.rule_drafts import strict_json
from engine.search_contract import check_request, envelope, schemas

PREFIX='/api/v1/credentials/search'
from engine.conversation_search_contract import PATH as LINK_PATH
from engine.search_grounding_contract import PATH as GROUND_PATH

def _reply(handler,status,value,cookie=None):
    raw=json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()
    if len(raw)>65536:status,raw,cookie=413,b'{"code":"RESOURCE_LIMIT"}',None
    handler.send_response(status)
    for name,value in (('Content-Type','application/json'),('Content-Length',str(len(raw))),
                       ('Cache-Control','no-store'),('X-Content-Type-Options','nosniff')):handler.send_header(name,value)
    if cookie is not None:handler.send_header('Set-Cookie',cookie)
    handler.end_headers();handler.wfile.write(raw)

def _token(handler,name):
    values=handler.headers.get_all('Cookie') or []
    if not values:return None
    if len(values)!=1 or len(values[0])>8192:raise SearchFailure('OWNER_REQUIRED')
    names=re.findall(r'(?:^|;)\s*([^=;\s]+)\s*=',values[0])
    if len(names)!=len(set(names)):raise SearchFailure('OWNER_REQUIRED')
    try:cookies=SimpleCookie();cookies.load(values[0])
    except CookieError:raise SearchFailure('OWNER_REQUIRED') from None
    token=cookies[name].value if name in cookies else None
    if (name in names)!=(token is not None):raise SearchFailure('OWNER_REQUIRED')
    if token is not None and not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',token):raise SearchFailure('OWNER_REQUIRED')
    return token

def _body(handler):
    lengths=handler.headers.get_all('Content-Length')
    if (handler.headers.get_all('Content-Type')!=['application/json'] or handler.headers.get_all('Transfer-Encoding')
            or handler.headers.get_all('Content-Encoding') or not lengths or len(lengths)!=1
            or not re.fullmatch(r'0|[1-9][0-9]{0,5}',lengths[0])):raise SearchFailure('INVALID_REQUEST')
    size=int(lengths[0])
    if size>8192:raise SearchFailure('RESOURCE_LIMIT')
    handler.connection.settimeout(10);raw=handler.rfile.read(size)
    if len(raw)!=size:raise SearchFailure('INVALID_REQUEST')
    try:return strict_json(raw)
    except (ValueError,UnicodeError,RecursionError):raise SearchFailure('INVALID_REQUEST') from None

def handle(handler,*,mutation):
    handler.close_connection=True
    services=handler.server.services;runtime=services.runtime
    if handler.headers.get_all('Host')!=[f'127.0.0.1:{runtime.port}']:return _reply(handler,403,{'code':'HOST_DENIED'})
    if not mutation:return _reply(handler,405,{'code':'METHOD_NOT_ALLOWED'})
    if handler.headers.get_all('Origin')!=[runtime.url.rstrip('/')]:return _reply(handler,403,{'code':'ORIGIN_DENIED'})
    if handler.path not in (*tuple(PREFIX+'/'+a for a in ('session','status','set','delete','end','invoke')),LINK_PATH,GROUND_PATH):return _reply(handler,404,{'code':'SEARCH_NOT_FOUND'})
    if handler.path==GROUND_PATH:services.search_grounding_dispatch.expire_unavailable()
    dispatcher=services.search_dispatch
    if not dispatcher.available():return _reply(handler,503,{'code':'HOST_GUARD_UNAVAILABLE'})
    grounded=handler.path==GROUND_PATH
    linked=handler.path in (LINK_PATH,GROUND_PATH)
    if linked and not services.conversation_search_dispatch.available():return _reply(handler,503,{'code':'HOST_GUARD_UNAVAILABLE'})
    from engine.conversation_search_contract import check_request as link_check,envelope as link_envelope
    if grounded:
        from engine.search_grounding_contract import check_request as link_check,envelope as link_envelope
        if not services.search_grounding_dispatch.available():return _reply(handler,503,{'code':'HOST_GUARD_UNAVAILABLE'})
    reply_envelope=link_envelope if linked else envelope
    request=None
    try:
        body=_body(handler);name='chombo_search_'+runtime.instance_id.replace('-','');token=_token(handler,name)
        action=handler.path.rsplit('/',1)[-1]
        if action=='session':
            if body!={}:raise SearchFailure('INVALID_REQUEST')
            token=dispatcher.owner(token)
            return _reply(handler,200,{'owner_ready':True,'runtime_instance_id':runtime.instance_id},
                f'{name}={token}; Path=/api/v1/credentials; HttpOnly; SameSite=Strict')
        if token is None:raise SearchFailure('OWNER_REQUIRED')
        if action=='invoke':
            if linked:
                from engine.conversation_http import _binding
                from engine.conversation_session import ConversationFailure
                link_check(body);request=body
                try:binding=_binding(handler,runtime)
                except ConversationFailure:raise SearchFailure('OWNER_REQUIRED') from None
                value=(services.search_grounding_dispatch if grounded else services.conversation_search_dispatch).invoke(request,binding,token)
            else:
                check_request(body);request=body;value=dispatcher.invoke(request,token)
            return _reply(handler,200,reply_envelope(request,value))
        if action in ('set','delete'):
            validate(body,schemas()['search12.CredentialSet' if action=='set' else 'search12.CredentialDelete'])
        elif body!={}:raise SearchFailure('INVALID_REQUEST')
        value=dispatcher.credential(token,action,body)
        cookie=f'{name}=; Path=/api/v1/credentials; HttpOnly; SameSite=Strict; Max-Age=0' if action in ('delete','end') else None
        return _reply(handler,200,value,cookie)
    except CredentialError as error:
        if grounded:return _reply(handler,409,reply_envelope(request,code='GROUNDING_PARENT_UNAVAILABLE') if request else {'code':'GROUNDING_PARENT_UNAVAILABLE'})
        expired=error.code=='BROWSER_SESSION_EXPIRED'
        cookie=f'{name}=; Path=/api/v1/credentials; HttpOnly; SameSite=Strict; Max-Age=0' if expired else None
        return _reply(handler,403 if expired else 409,{'code':error.code},cookie)
    except SearchFailure as error:
        status=403 if error.code in ('OWNER_REQUIRED','SEARCH_CREDENTIAL_UNAVAILABLE') else 404 if error.code=='SEARCH_NOT_FOUND' else 413 if error.code=='RESOURCE_LIMIT' else 503 if error.code=='HOST_GUARD_UNAVAILABLE' else 400 if error.code=='INVALID_REQUEST' else 409
        return _reply(handler,status,reply_envelope(request,code=error.code) if request else {'code':error.code})
    except (ValueError,TypeError,KeyError,UnicodeError,RecursionError,OSError):return _reply(handler,400,{'code':'INVALID_REQUEST'})
    except Exception:return _reply(handler,503,{'code':'CAPABILITY_UNAVAILABLE'})
