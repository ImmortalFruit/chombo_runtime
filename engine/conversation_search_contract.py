"""Closed compound-owner search transport; never an explanation send grant."""
from copy import deepcopy
from engine.application_schema import obj,enum,nullable,ref,validate,INTEGER,STRING
from engine.byok_contract import canonical
from engine.search_contract import ID,schemas as search_schemas
from engine.conversation_search import TOPICS,SearchFailure

PATH='/api/v1/credentials/search/conversation/invoke'
OPS=('conversation.search.prepare','conversation.search.read','conversation.search.authorize','conversation.search.cancel')

def schemas():
    base={'runtime_instance_id':{'type':'string','minLength':1,'maxLength':80}}
    revision={**base,'interaction_id':ID,'expected_revision':INTEGER}
    inputs={OPS[0]:obj({**base,'parent_interaction_id':ID,'question':{'type':'string','minLength':1,'maxLength':4096},'topic_id':nullable(enum(*TOPICS))}),
            OPS[1]:obj({**base,'interaction_id':ID}),
            OPS[2]:obj({**revision,'send_preview_id':ID,'decision':enum('ALLOW','DENY')}),OPS[3]:obj(revision)}
    result={'linkedSearch12.View':obj({'state':enum('PREVIEW','NEEDS_CLARIFICATION','UNAVAILABLE','SEARCH'),
        'choices':{'type':'array','maxItems':10,'items':obj({'topic_id':enum(*TOPICS),'label':{'type':'string','minLength':1,'maxLength':300}})},
        'search':nullable(ref('search12.View'))})}
    requests=[];responses=[]
    for op in OPS:
        req=obj({'contract_id':enum('chombo.application'),'contract_version':enum('1.2.0'),'request_id':ID,'operation':enum(op),'input':inputs[op]})
        result['linkedSearch12.'+op+'.input']=inputs[op];requests.append(req)
        common={k:deepcopy(req['properties'][k]) for k in ('contract_id','contract_version','request_id','operation')}
        common['meta']=obj({'engine_version':{'type':'null'},'rule_ref':{'type':'null'},'applied_concept_ids':{'type':'array','items':STRING,'maxItems':0},'position_ref':{'type':'null'}})
        responses.extend((obj({**common,'status':enum('SUCCEEDED'),'data':ref('linkedSearch12.View'),'error':{'type':'null'}}),
            obj({**common,'status':enum('REJECTED'),'data':{'type':'null'},'error':obj({'code':STRING,'source_code':{'type':'null'},'retryable':{'const':False},'details':obj({})})})))
    result['linkedSearch12.Request']={'oneOf':requests};result['linkedSearch12.Response']={'oneOf':responses}
    return result

def check_request(value):
    try:
        if len(canonical(value))>8192:raise SearchFailure('RESOURCE_LIMIT')
        definitions={**search_schemas(),**schemas()};validate(value,definitions['linkedSearch12.Request'],definitions)
    except SearchFailure:raise
    except (ValueError,TypeError,KeyError,RecursionError,UnicodeError):raise SearchFailure('INVALID_REQUEST') from None

def envelope(request,data=None,code=None):
    # Same envelope metadata as the dedicated search contract; a separate closed namespace.
    result={'contract_id':'chombo.application','contract_version':'1.2.0','request_id':request['request_id'],
        'operation':request['operation'],'status':'REJECTED' if code else 'SUCCEEDED','data':None if code else data,
        'error':{'code':code,'source_code':None,'retryable':False,'details':{}} if code else None,
        'meta':{'engine_version':None,'rule_ref':None,'applied_concept_ids':[],'position_ref':None}}
    definitions={**search_schemas(),**schemas()};validate(result,definitions['linkedSearch12.Response'],definitions)
    return result

def add_openapi(document):
    document['components']['schemas'].update(schemas())
    document['paths'][PATH]={'post':{'operationId':'conversationSearchInvoke',
        'description':'Host-gated compound conversation and search owners. Fixed-topic preview and one-use search permission only; no LLM explanation send.',
        'security':[{'SearchSession':[],('BrowserSession' if provider=='openai' else 'BrowserSession_'+provider):[]} for provider in ('openai','anthropic','google')],
        'parameters':[{'name':'X-Chombo-Provider','in':'header','required':True,'schema':enum('openai','anthropic','google')}],
        'requestBody':{'required':True,'content':{'application/json':{'schema':ref('linkedSearch12.Request')}}},
        'responses':{'200':{'description':'Validated compound search result','content':{'application/json':{'schema':ref('linkedSearch12.Response')}}}}}}
