"""Closed K07 education/explanation composite-owner broker contract."""
from copy import deepcopy
from engine.application_schema import obj,enum,nullable,INTEGER,STRING,ref,validate
from engine.search_grounding_contract import schemas as ground_schemas
from engine.search_contract import ID
from engine.byok_contract import canonical
from engine.conversation_search import SearchFailure
PATH='/api/v1/credentials/education/explain/invoke'
OPS=tuple('education.explain_'+x for x in ('prepare','read','authorize_send','cancel','retry'))
def schemas():
    base={'runtime_instance_id':{'type':'string','minLength':1,'maxLength':80}}
    item={**base,'interaction_id':ID};revision={**item,'expected_revision':INTEGER}
    inputs={OPS[0]:obj({**base,'education_session_id':ID,'question_id':ID,'expected_revision':INTEGER,'provider':enum('openai','anthropic','google'),'expected_config_revision':INTEGER}),
        OPS[1]:obj(item),OPS[2]:obj({**revision,'send_preview_id':ID,'decision':enum('ALLOW','DENY')}),OPS[3]:obj(revision),OPS[4]:obj(revision)}
    facts={'oneOf':[obj({'label_id':enum('tile.numbered','tile.honor')}),obj({'overall_shanten':{'type':'integer','minimum':-1,'maximum':13},'shanten_by_form':obj({k:{'type':'integer','minimum':-1,'maximum':13} for k in ('hand.complete.standard','hand.complete.seven_pairs','hand.complete.thirteen_orphans')})})]}
    result=obj({'explanation_version':enum('chombo.education.explanation/1'),'domain':enum('EDUCATION'),'locale':enum('ja-JP'),
        'validated_blocks':{'type':'array','maxItems':13,'items':obj({'format':enum('plain_text'),'text':{'type':'string','minLength':1,'maxLength':4096}})},
        'facts':facts,'references':{'type':'array','maxItems':32,'items':obj({'kind':STRING,'source_id':STRING,'version':STRING})}})
    view=deepcopy(ground_schemas()['grounding12.View']);view['properties'].pop('source_interaction_id');view['required'].remove('source_interaction_id')
    for k,v in {'education_session_id':ID,'question_id':ID,'education_revision':INTEGER}.items():view['properties'][k]=v;view['required'].append(k)
    view['properties']['state']['enum'].remove('VALIDATING');view['properties']['continuation_id']={'type':'null'}
    view['properties']['result']=nullable(result)
    out={'educationExplain12.View':view};requests=[];responses=[]
    for op in OPS:
        req=obj({'contract_id':enum('chombo.application'),'contract_version':enum('1.2.0'),'request_id':ID,'operation':enum(op),'input':inputs[op]});requests.append(req);out['educationExplain12.'+op+'.input']=inputs[op]
        common={k:deepcopy(req['properties'][k]) for k in ('contract_id','contract_version','request_id','operation')};common['meta']=obj({'engine_version':{'type':'null'},'rule_ref':{'type':'null'},'applied_concept_ids':{'type':'array','items':STRING,'maxItems':0},'position_ref':{'type':'null'}})
        responses.extend((obj({**common,'status':enum('SUCCEEDED'),'data':ref('educationExplain12.View'),'error':{'type':'null'}}),obj({**common,'status':enum('REJECTED'),'data':{'type':'null'},'error':obj({'code':STRING,'source_code':{'type':'null'},'retryable':{'const':False},'details':obj({})})})))
    out['educationExplain12.Request']={'oneOf':requests};out['educationExplain12.Response']={'oneOf':responses};return out
def check_request(value):
    try:
        if len(canonical(value))>8192:raise SearchFailure('RESOURCE_LIMIT')
        defs=schemas();validate(value,defs['educationExplain12.Request'],defs)
    except SearchFailure:raise
    except (ValueError,TypeError,KeyError,RecursionError,UnicodeError):raise SearchFailure('INVALID_REQUEST') from None
def envelope(request,data=None,code=None):
    value={'contract_id':'chombo.application','contract_version':'1.2.0','request_id':request['request_id'],'operation':request['operation'],
        'status':'REJECTED' if code else 'SUCCEEDED','data':None if code else data,'error':{'code':code,'source_code':None,'retryable':False,'details':{}} if code else None,
        'meta':{'engine_version':None,'rule_ref':None,'applied_concept_ids':[],'position_ref':None}}
    defs=schemas();validate(value,defs['educationExplain12.Response'],defs);return value
def add_openapi(document):
    document['components']['schemas'].update(schemas())
    document['components']['securitySchemes']['EducationSession']={'type':'apiKey','in':'cookie','name':'chombo_education_<runtime_instance_id_without_hyphens>'}
    document['paths'][PATH]={'post':{'operationId':'educationExplanationInvoke','description':'K07: revealed public facts only, independent one-attempt permission, both owners required; disabled by default.',
        'security':[{'EducationSession':[],('BrowserSession' if p=='openai' else 'BrowserSession_'+p):[]} for p in ('openai','anthropic','google')],
        'parameters':[{'name':'X-Chombo-Provider','in':'header','required':True,'schema':enum('openai','anthropic','google')}],
        'requestBody':{'required':True,'content':{'application/json':{'schema':ref('educationExplain12.Request')}}},
        'responses':{'200':{'description':'Validated education explanation','content':{'application/json':{'schema':ref('educationExplain12.Response')}}}}}}
