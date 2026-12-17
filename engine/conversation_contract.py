"""Host-gated 1.2 conversation and private legacy-delegation wire contract.

The generic Application endpoint retains its existing 1.0/1.1 contracts.
"""
from copy import deepcopy
from engine.application_schema import STRING, INTEGER, obj, enum, nullable, ref, validate, INPUTS_V11
from engine.conversation_dispatch import INPUTS, OPERATIONS
from engine.conversation_topics import TOPICS

ID={'type':'string','pattern':'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$','minLength':36,'maxLength':36}
TEXT={'type':'string','maxLength':65536}

def many(schema, maximum=128):
    return {'type':'array','items':schema,'maxItems':maximum}


def schemas():
    context=obj({'context_ref_id':ID,'revision':INTEGER,'expires_in_seconds':INTEGER,'topics':many(STRING,64)})
    block=obj({'kind':enum('EXPLAIN','COMPARE','TEACH','GUIDE','CLARIFY','NOTICE'),
        'format':enum('plain_text'),'text':TEXT,'claim_ids':many(ID,64),
        'choices':many(obj({'choice_id':ID,'label':STRING}),64)},['kind','format','text'])
    answer=obj({'answer_version':enum('chombo.answer/1'),'domain':nullable(enum('KNOWLEDGE','POSITION','SKILL','PRODUCT','SUPPORT','EDUCATION')),
        'locale':enum('ja-JP'),'validated_blocks':many(block,64),'cards':many(obj({}),0),
        'citations':many(obj({'evidence_id':ID,'title':STRING,'version':STRING,
            'url':nullable({'type':'string','pattern':'^https://[^\\s]+$','maxLength':2048})}),128),
        'context_ref':nullable(context),'unavailable_reason':nullable(STRING),
        'education_offer':obj({'capability_id':enum('education.tile-category','education.shanten-integer'),
                              'capability_version':enum('1.0.0')})},
        ['answer_version','domain','locale','validated_blocks','cards','citations','context_ref','unavailable_reason'])
    interaction=obj({'interaction_id':ID,'state':enum('VALIDATING','WAITING_CONFIRMATION','WAITING_SEND_PERMISSION',
        'RUNNING','COMPLETED','FAILED','CANCELLED','EXPIRED'),'revision':INTEGER,'stage':STRING,
        'continuation_id':nullable(ID),'context_ref':context,'send_preview':nullable(obj({
            'send_preview_id':ID,'provider':enum('openai','anthropic','google'),'model':STRING,
            'endpoint':{'type':'string','pattern':'^https://[^\\s]+$','maxLength':2048},
            'payload_digest':{'type':'string','pattern':'^[0-9a-f]{64}$','minLength':64,'maxLength':64},
            'config_revision':INTEGER})), 'result':nullable(answer),'reason_code':nullable(STRING)})
    from engine.runtime_application import INTERACTION_V11
    interaction['properties']['question_display_allowed']={'type':'boolean'}
    interaction['properties']['failure_stage']=enum('SOURCE_CHECK','INTERPRET_TRANSPORT','INTERPRET_VALIDATE','OPERATION','QUALIFIED_ANSWER','ANSWER_GENERATION')
    interaction['properties']['failure_detail']=enum('SHAPE','PARAMS_JSON','PARAMS_TYPE','ACTION_FIELDS','TOPIC_COUNT')
    interaction['properties']['send_preview']['anyOf'][0]['properties']['permission_scope']=enum('SESSION_FIRST_USE','SESSION_ACTIVE')
    answer['properties']['operation_result']=obj({'operation':enum('hand.analyze','hand.win','hand.score','score.calculate',
        'condition.query','condition.points_query','condition.calculate','hand.render'),
        'data':{'type':'object'},'input':{'type':'object'},'meta':{'type':'object'}})
    legacy=deepcopy(INTERACTION_V11)
    legacy['properties']['knowledge_ref']={'type':'null'}
    result={'conversation12.interaction':interaction,
            'conversation12.legacy_interaction':legacy,
            'conversation12.any_interaction':{'anyOf':[ref('conversation12.interaction'),ref('conversation12.legacy_interaction')]}}
    from engine.education_contract import request_schema
    result['education12.Request']=request_schema()
    target=obj({'kind':enum('CONVERSATION'),'topic_hint':nullable(enum(*TOPICS)),'context_ref_id':nullable(ID),
                'search_request':obj({'kind':enum('NONE')})})
    input_properties={'runtime_instance_id':STRING,'channel':enum('LOCAL_TEMPLATE','STANDALONE_BYOK'),
        'question':STRING,'target':target,'interaction_id':ID,'expected_revision':INTEGER,'choice_id':ID,
        'continuation_id':ID,'send_preview_id':ID,'decision':enum('ALLOW','DENY'),'failure_id':STRING}
    requests=[];responses=[]
    for operation in OPERATIONS:
        inp=obj({key:deepcopy(input_properties[key]) for key in sorted(INPUTS[operation])})
        if operation=='interaction.create':inp={'oneOf':[inp,*deepcopy(INPUTS_V11[operation]['oneOf'])]}
        elif operation=='interaction.confirm':inp={'oneOf':[inp,deepcopy(INPUTS_V11[operation])]}
        result['conversation12.'+operation+'.input']=inp
        req=obj({'contract_id':enum('chombo.application'),'contract_version':enum('1.2.0'),'request_id':ID,
            'operation':enum(operation),'input':inp})
        result['conversation12.'+operation+'.request']=req;requests.append(deepcopy(req))
        data=obj({'interactions':many(ref('conversation12.any_interaction'),256)}) if operation=='interaction.list' else ref('conversation12.any_interaction')
        result['conversation12.'+operation+'.result']=data
        common={'contract_id':enum('chombo.application'),'contract_version':enum('1.2.0'),
            'request_id':ID,'operation':enum(operation),'meta':obj({'engine_version':{'type':'null'},
            'rule_ref':{'type':'null'},'applied_concept_ids':many(STRING,0),'position_ref':{'type':'null'}})}
        success=obj({**common,'status':enum('SUCCEEDED'),'data':data,'error':{'type':'null'}})
        failure=obj({**common,'status':enum('REJECTED'),'data':{'type':'null'},'error':obj({
            'code':STRING,'source_code':{'type':'null'},'retryable':{'const':False},'details':obj({})})})
        responses.extend((success,failure))
    result['conversation12.Request']={'oneOf':requests}
    result['conversation12.Response']={'oneOf':responses}
    return result


def envelope(request, data=None, code=None):
    value={'contract_id':'chombo.application','contract_version':'1.2.0','request_id':request['request_id'],
        'operation':request['operation'],'status':'REJECTED' if code else 'SUCCEEDED',
        'data':None if code else data,'error':{'code':code,'source_code':None,'retryable':False,'details':{}} if code else None,
        'meta':{'engine_version':None,'rule_ref':None,'applied_concept_ids':[],'position_ref':None}}
    definitions=schemas()
    validate(value,definitions['conversation12.Response'],definitions)
    return value


def add_openapi(document):
    document['components']['schemas'].update(schemas())
    document['paths']['/api/v1/credentials/conversation/invoke']={'post':{
        'operationId':'conversationInvoke','description':'Host-gated conversation and delegated-legacy 1.2 slice; unavailable by default. Exact Host/Origin, one provider selector and its existing HttpOnly cookie required. Legacy targets retain 1.1 execution and explicit retry; no search permission is granted.',
        'security':[{'BrowserSession':[]}],
        'parameters':[{'name':'X-Chombo-Provider','in':'header','required':True,'schema':enum('openai','anthropic','google')}],
        'requestBody':{'required':True,'content':{'application/json':{'schema':ref('conversation12.Request')}}},
        'responses':{'200':{'description':'Validated conversation response','content':{'application/json':{'schema':ref('conversation12.Response')}}},
            **{str(code):{'description':'Safe rejection; validated requests use the conversation envelope','content':{'application/json':{
                'schema':{'anyOf':[ref('conversation12.Response'),obj({'code':STRING})]}}}} for code in (400,403,404,405,409,413,503)}}}}
