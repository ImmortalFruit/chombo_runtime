"""Exact-origin broker; education and provider cookies never substitute each other."""
from engine.search_http import _reply,_body,_token
from engine.conversation_http import _binding
from engine.education_explanation_contract import PATH,check_request,envelope
from engine.conversation_search import SearchFailure
from engine.conversation_session import ConversationFailure
from engine.education_registry import EducationFailure
from engine.session_credentials import CredentialError

def handle(handler,*,mutation):
    handler.close_connection=True;services=handler.server.services;runtime=services.runtime
    if handler.headers.get_all('Host')!=[f'127.0.0.1:{runtime.port}']:return _reply(handler,403,{'code':'HOST_DENIED'})
    if not mutation:return _reply(handler,405,{'code':'METHOD_NOT_ALLOWED'})
    if handler.headers.get_all('Origin')!=[runtime.url.rstrip('/')]:return _reply(handler,403,{'code':'ORIGIN_DENIED'})
    if handler.path!=PATH:return _reply(handler,404,{'code':'NOT_FOUND'})
    dispatcher=services.education_explanation_dispatch
    if not dispatcher.available():
        dispatcher.expire_unavailable();return _reply(handler,503,{'code':'HOST_GUARD_UNAVAILABLE'})
    request=None
    try:
        body=_body(handler);check_request(body);request=body
        binding=_binding(handler,runtime);token=_token(handler,'chombo_education_'+runtime.instance_id.replace('-',''))
        if token is None:raise SearchFailure('OWNER_REQUIRED')
        value=services.education_explanation_dispatch.invoke(request,binding,token)
        return _reply(handler,200,envelope(request,value))
    except (SearchFailure,EducationFailure,ConversationFailure,CredentialError) as error:
        code=error.code;status=503 if code=='HOST_GUARD_UNAVAILABLE' else 400 if code=='INVALID_REQUEST' else 413 if code=='RESOURCE_LIMIT' else 403 if code in ('OWNER_REQUIRED','OWNER_UNAVAILABLE','BROWSER_SESSION_EXPIRED') else 409
        return _reply(handler,status,envelope(request,code=code) if request else {'code':code})
    except (ValueError,TypeError,KeyError,UnicodeError,RecursionError):return _reply(handler,400,{'code':'INVALID_REQUEST'})
    except Exception:return _reply(handler,503,{'code':'CAPABILITY_UNAVAILABLE'})
