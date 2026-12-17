"""Closed compound-cookie grounding continuation contract."""
from copy import deepcopy
from engine.application_schema import obj,enum,nullable,ref,validate,INTEGER,STRING
from engine.byok_contract import canonical
from engine.search_contract import ID,HASH,schemas as search_schemas
from engine.conversation_search import SearchFailure
from engine.byok_provider import MODELS,DESTINATIONS
PATH='/api/v1/credentials/search/grounding/invoke'
OPS=tuple('search.grounding.'+op for op in ('create','read','advance','authorize','cancel'))

def schemas():
    base={'runtime_instance_id':{'type':'string','minLength':1,'maxLength':80}}
    item={**base,'interaction_id':ID};revision={**item,'expected_revision':INTEGER}
    inputs={OPS[0]:obj({**base,'source_interaction_id':ID}),OPS[1]:obj(item),
        OPS[2]:obj({**revision,'continuation_id':ID}),OPS[3]:obj({**revision,'send_preview_id':ID,'decision':enum('ALLOW','DENY')}),OPS[4]:obj(revision)}
    definitions=search_schemas();source=deepcopy(definitions['search12.View']['properties']['result']['anyOf'][0]['properties']['citations']['items'])
    source['properties'].pop('snippet');source['required'].remove('snippet')
    result=obj({'grounding_version':enum('chombo.search.grounding/1'),'domain':enum('EXTERNAL'),'locale':enum('ja-JP'),'notice':{'type':'string','minLength':1,'maxLength':1000},
        'excerpts':{'type':'array','maxItems':5,'items':obj({'source_id':ID,'quote':{'type':'string','minLength':1,'maxLength':240},'truncated':{'type':'boolean'}})},
        'citations':{'type':'array','maxItems':5,'items':source}})
    preview=obj({'send_preview_id':ID,'provider':enum(*MODELS),'model':enum(*MODELS.values()),
        'endpoint':enum(*('https://'+h+p for h,p in DESTINATIONS.values())),'payload_digest':HASH,'config_revision':INTEGER})
    view=obj({'interaction_id':ID,'source_interaction_id':ID,'revision':INTEGER,
        'state':enum('VALIDATING','WAITING_SEND_PERMISSION','RUNNING','COMPLETED','CANCELLED','EXPIRED','FAILED'),
        'continuation_id':nullable(ID),'send_preview':nullable(preview),'result':nullable(result),'reason_code':nullable(STRING),
        'expires_in_seconds':{'type':'integer','minimum':0,'maximum':900},'delivery_status':enum('NOT_SENT','STARTED','UNKNOWN')})
    output={'grounding12.View':view};requests=[];responses=[]
    for op in OPS:
        req=obj({'contract_id':enum('chombo.application'),'contract_version':enum('1.2.0'),'request_id':ID,'operation':enum(op),'input':inputs[op]});requests.append(req);output['grounding12.'+op+'.input']=inputs[op]
        common={k:deepcopy(req['properties'][k]) for k in ('contract_id','contract_version','request_id','operation')}
        common['meta']=obj({'engine_version':{'type':'null'},'rule_ref':{'type':'null'},'applied_concept_ids':{'type':'array','items':STRING,'maxItems':0},'position_ref':{'type':'null'}})
        responses.extend((obj({**common,'status':enum('SUCCEEDED'),'data':ref('grounding12.View'),'error':{'type':'null'}}),obj({**common,'status':enum('REJECTED'),'data':{'type':'null'},'error':obj({'code':STRING,'source_code':{'type':'null'},'retryable':{'const':False},'details':obj({})})})))
    output['grounding12.Request']={'oneOf':requests};output['grounding12.Response']={'oneOf':responses};return output

def check_request(value):
    try:
        if len(canonical(value))>8192:raise SearchFailure('RESOURCE_LIMIT')
        definitions=schemas();validate(value,definitions['grounding12.Request'],definitions)
    except SearchFailure:raise
    except (ValueError,TypeError,KeyError,RecursionError,UnicodeError):raise SearchFailure('INVALID_REQUEST') from None

def envelope(request,data=None,code=None):
    value={'contract_id':'chombo.application','contract_version':'1.2.0','request_id':request['request_id'],'operation':request['operation'],
        'status':'REJECTED' if code else 'SUCCEEDED','data':None if code else data,'error':{'code':code,'source_code':None,'retryable':False,'details':{}} if code else None,
        'meta':{'engine_version':None,'rule_ref':None,'applied_concept_ids':[],'position_ref':None}}
    definitions=schemas();validate(value,definitions['grounding12.Response'],definitions);return value

def add_openapi(document):
    document['components']['schemas'].update(schemas())
    document['paths'][PATH]={'post':{'operationId':'searchGroundingInvoke','description':'Separate one-attempt permission for bounded external excerpts; compound owners and reviewed GROUNDING policy required. Disabled by default.',
        'security':[{'SearchSession':[],('BrowserSession' if p=='openai' else 'BrowserSession_'+p):[]} for p in MODELS],
        'parameters':[{'name':'X-Chombo-Provider','in':'header','required':True,'schema':enum(*MODELS)}],
        'requestBody':{'required':True,'content':{'application/json':{'schema':ref('grounding12.Request')}}},
        'responses':{'200':{'description':'Validated grounding continuation','content':{'application/json':{'schema':ref('grounding12.Response')}}}}}}
