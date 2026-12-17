"""Staged education transport. Host acceptance still controls every operation.

No request flag enables the coordinator, creates a trusted host, or grants
provider/ExplanationGrant authority. Public Application versions stay unchanged.
"""
from http.cookies import SimpleCookie, CookieError
import json
import re

from engine.education_contract import validate
from engine.education_coordinator import EducationContext
from engine.education_registry import EducationFailure
from engine.rule_drafts import strict_json

PREFIX='/api/v1/credentials/education'


def _reply(handler, status, body, cookie=None):
    raw=json.dumps(body,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')
    if len(raw)>65536:
        status,raw,cookie=413,b'{"code":"PAYLOAD_TOO_LARGE"}',None
    handler.send_response(status)
    handler.send_header('Content-Type','application/json')
    handler.send_header('Content-Length',str(len(raw)))
    handler.send_header('Cache-Control','no-store')
    handler.send_header('X-Content-Type-Options','nosniff')
    if cookie is not None:handler.send_header('Set-Cookie',cookie)
    handler.end_headers();handler.wfile.write(raw)


def _token(handler,name):
    values=handler.headers.get_all('Cookie') or []
    if len(values)>1:raise EducationFailure('OWNER_REQUIRED',403)
    if not values:return None
    raw=values[0]
    if len(raw)>8192:raise EducationFailure('OWNER_REQUIRED',403)
    names=re.findall(r'(?:^|;)\s*([^=;\s]+)\s*=',raw)
    if len(names)!=len(set(names)):raise EducationFailure('OWNER_REQUIRED',403)
    try:
        cookies=SimpleCookie();cookies.load(raw)
    except CookieError:raise EducationFailure('OWNER_REQUIRED',403) from None
    token=cookies[name].value if name in cookies else None
    if (name in names)!=(token is not None):raise EducationFailure('OWNER_REQUIRED',403)
    if token is not None and not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',token):
        raise EducationFailure('OWNER_REQUIRED',403)
    return token


def _body(handler):
    lengths=handler.headers.get_all('Content-Length')
    if (handler.headers.get_all('Content-Type')!=['application/json'] or
            handler.headers.get_all('Transfer-Encoding') or handler.headers.get_all('Content-Encoding') or
            not lengths or len(lengths)!=1 or not re.fullmatch(r'0|[1-9][0-9]{0,5}',lengths[0])):
        raise EducationFailure('INVALID_INPUT',400)
    size=int(lengths[0])
    if size>8192:raise EducationFailure('PAYLOAD_TOO_LARGE',413)
    handler.connection.settimeout(10)
    raw=handler.rfile.read(size)
    if len(raw)!=size:raise EducationFailure('INVALID_INPUT',400)
    try:return strict_json(raw)
    except (ValueError,UnicodeError,RecursionError):raise EducationFailure('INVALID_INPUT',400) from None


def _envelope(request,data=None,code=None):
    return {'contract_id':'chombo.application','contract_version':'1.2.0',
            'request_id':request['request_id'],'operation':request['operation'],
            'status':'REJECTED' if code else 'SUCCEEDED','data':None if code else data,
            'error':{'code':code,'source_code':None,'retryable':False,'details':{}} if code else None,
            'meta':{'engine_version':None,'rule_ref':None,'applied_concept_ids':[],'position_ref':None}}


def handle(handler, *, mutation):
    handler.close_connection=True
    runtime=handler.server.services.runtime
    if handler.headers.get_all('Host')!=[f'127.0.0.1:{runtime.port}']:
        return _reply(handler,403,{'code':'HOST_DENIED'})
    if not mutation:return _reply(handler,405,{'code':'METHOD_NOT_ALLOWED'})
    if handler.headers.get_all('Origin')!=[runtime.url.rstrip('/')]:
        return _reply(handler,403,{'code':'ORIGIN_DENIED'})
    if handler.path not in (PREFIX+'/session',PREFIX+'/invoke'):
        return _reply(handler,404,{'code':'NOT_FOUND'})
    coordinator=handler.server.services.education
    if not coordinator._accepted():return _reply(handler,503,{'code':'HOST_GUARD_UNAVAILABLE'})
    request=None
    try:
        body=_body(handler)
        name='chombo_education_'+runtime.instance_id.replace('-','')
        token=_token(handler,name)
        context=EducationContext(token,runtime.instance_id) if token else None
        if handler.path.endswith('/session'):
            if body!={}:raise EducationFailure('INVALID_INPUT',400)
            if context is not None:
                try:context=coordinator.open_owner(context)
                except EducationFailure as error:
                    if error.code!='OWNER_REQUIRED':raise
                    context=None
            if context is None:context=coordinator.open_owner()
            cookie=f'{name}={context.owner_token}; Path=/api/v1/credentials; HttpOnly; SameSite=Strict'
            return _reply(handler,200,{'owner_ready':True,'runtime_instance_id':runtime.instance_id},cookie)
        validate(body)
        request=body  # Echo only the validated UUID and closed operation name.
        if context is None:raise EducationFailure('OWNER_REQUIRED',403)
        view=coordinator.invoke(request,context)
        return _reply(handler,200,_envelope(request,view))
    except EducationFailure as error:
        return _reply(handler,error.status,_envelope(request,code=error.code) if request else {'code':error.code})
    except (ValueError,TypeError,KeyError,UnicodeError,RecursionError,OSError):
        return _reply(handler,400,{'code':'INVALID_INPUT'})
    except Exception:
        return _reply(handler,503,{'code':'CAPABILITY_UNAVAILABLE'})
