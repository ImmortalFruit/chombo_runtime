"""Closed search-only staged 1.2 transport; no conversation/composite grants."""
from copy import deepcopy
from engine.application_schema import STRING, INTEGER, obj, enum, nullable, ref, validate
from engine.byok_contract import canonical
from engine.conversation_search import TOPICS, SearchFailure, PRICE_URL, RETENTION_URL
from engine.conversation_search_provider import ENDPOINT

ID={'type':'string','pattern':'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'}
HASH={'type':'string','pattern':'^[a-f0-9]{64}$','minLength':64,'maxLength':64}
OPS=('search.create','search.read','search.authorize','search.cancel')

def schemas():
    preview=obj({'send_preview_id':ID,'provider':enum('BRAVE_WEB'),'endpoint':enum(ENDPOINT),
        'query':{'type':'string','minLength':1,'maxLength':200},'purpose':STRING,'payload_digest':HASH,
        'config_revision':INTEGER,'price_notice_url':enum(PRICE_URL),'retention_notice_url':enum(RETENTION_URL),
        'local_ttl_seconds':{'type':'integer','minimum':1,'maximum':900}})
    citation=obj({'source_id':ID,'url':{'type':'string','pattern':'^https://[^\\s]+$','maxLength':2048},
        'title':{'type':'string','minLength':1,'maxLength':300},'snippet':{'type':'string','maxLength':2000},
        'published_at':{'type':'null'},'retrieved_at':STRING,'content_digest':HASH,'verification_level':enum('SEARCH_SNIPPET')})
    view=obj({'interaction_id':ID,'revision':INTEGER,'state':enum('WAITING_SEND_PERMISSION','RUNNING','COMPLETED','CANCELLED','EXPIRED','FAILED'),
        'expires_in_seconds':{'type':'integer','minimum':0,'maximum':900},'search_preview':nullable(preview),
        'result':nullable(obj({'locale':enum('ja-JP'),'domain':enum('EXTERNAL'),'notice':STRING,
            'citations':{'type':'array','items':citation,'maxItems':5}})),
        'reason_code':nullable(STRING),'delivery_status':enum('NOT_SENT','STARTED','UNKNOWN')})
    base={'runtime_instance_id':{'type':'string','minLength':1,'maxLength':80}}
    revision={**base,'interaction_id':ID,'expected_revision':INTEGER}
    inputs={'search.create':obj({**base,'topic_id':enum(*TOPICS)}),
        'search.read':obj({**base,'interaction_id':ID}),
        'search.authorize':obj({**revision,'send_preview_id':ID,'decision':enum('ALLOW','DENY')}),
        'search.cancel':obj(revision)}
    result={'search12.View':view,'search12.CredentialSet':obj({'secret':{'type':'string','minLength':1,'maxLength':2048},'expected_config_revision':INTEGER}),
            'search12.CredentialDelete':obj({'expected_config_revision':INTEGER})}
    requests=[];responses=[]
    for op in OPS:
        req=obj({'contract_id':enum('chombo.application'),'contract_version':enum('1.2.0'),'request_id':ID,'operation':enum(op),'input':inputs[op]})
        result['search12.'+op+'.input']=inputs[op];requests.append(req)
        common={k:deepcopy(req['properties'][k]) for k in ('contract_id','contract_version','request_id','operation')}
        common['meta']=obj({'engine_version':{'type':'null'},'rule_ref':{'type':'null'},'applied_concept_ids':{'type':'array','items':STRING,'maxItems':0},'position_ref':{'type':'null'}})
        responses.extend((obj({**common,'status':enum('SUCCEEDED'),'data':ref('search12.View'),'error':{'type':'null'}}),
            obj({**common,'status':enum('REJECTED'),'data':{'type':'null'},'error':obj({'code':STRING,'source_code':{'type':'null'},'retryable':{'const':False},'details':obj({})})})))
    result['search12.Request']={'oneOf':requests};result['search12.Response']={'oneOf':responses}
    return result

def check_request(value):
    try:
        if len(canonical(value))>8192:raise SearchFailure('RESOURCE_LIMIT')
        defs=schemas();validate(value,defs['search12.Request'],defs)
    except SearchFailure:raise
    except (ValueError,TypeError,KeyError,RecursionError,UnicodeError):raise SearchFailure('INVALID_REQUEST') from None

def envelope(request,data=None,code=None):
    result={'contract_id':'chombo.application','contract_version':'1.2.0','request_id':request['request_id'],
        'operation':request['operation'],'status':'REJECTED' if code else 'SUCCEEDED','data':None if code else data,
        'error':{'code':code,'source_code':None,'retryable':False,'details':{}} if code else None,
        'meta':{'engine_version':None,'rule_ref':None,'applied_concept_ids':[],'position_ref':None}}
    defs=schemas();validate(result,defs['search12.Response'],defs)
    return result

def add_openapi(document):
    document['components']['schemas'].update(schemas())
    document['components']['securitySchemes']['SearchSession']={'type':'apiKey','in':'cookie',
        'name':'chombo_search_<runtime_instance_id_without_hyphens>',
        'description':'Dedicated volatile search owner; never an explanation-provider cookie.'}
    document['paths']['/api/v1/credentials/search/invoke']={'post':{
        'operationId':'searchInvoke','description':'Disabled-by-default, search-only cookie owner. Fixed public topics and one-attempt permission; no LLM grounding or composite owner.',
        'security':[{'SearchSession':[]}],
        'requestBody':{'required':True,'content':{'application/json':{'schema':ref('search12.Request')}}},
        'responses':{'200':{'description':'Validated search view','content':{'application/json':{'schema':ref('search12.Response')}}}}}}
    status=obj({'configured':{'type':'boolean'},'available':{'const':True},'reason_code':{'type':'null'},'config_revision':INTEGER})
    for action in ('session','status','set','delete','end'):
        inp=ref('search12.CredentialSet') if action=='set' else ref('search12.CredentialDelete') if action=='delete' else obj({})
        output=obj({'owner_ready':{'const':True},'runtime_instance_id':STRING}) if action=='session' else obj({'ended':{'const':True}}) if action=='end' else status
        document['paths']['/api/v1/credentials/search/'+action]={'post':{
            'operationId':'searchCredential_'+action,'description':'Dedicated credential handling, no search send. Host-reviewed policy required; disabled by default.',
            'security':[] if action=='session' else [{'SearchSession':[]}],
            'requestBody':{'required':True,'content':{'application/json':{'schema':inp}}},
            'responses':{'200':{'description':'Safe credential status','content':{'application/json':{'schema':output}}}}}}
