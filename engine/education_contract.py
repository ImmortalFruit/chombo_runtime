"""Staged 1.2.0 education inputs, separate from advertised Application versions."""
from uuid import UUID
import re
from engine.byok_contract import canonical
from engine.education_registry import EducationFailure, CATEGORY, SHANTEN

OPERATIONS=('education.start','education.read','education.configure','education.submit_answer',
            'education.hint','education.reveal','education.retry','education.next','education.end')
BASE={'runtime_instance_id','education_session_id','expected_revision','action_id'}
INPUT_KEYS={
 'education.start':{'runtime_instance_id','capability_id','locale'},
 'education.read':{'runtime_instance_id','education_session_id'},
 'education.configure':BASE|{'question_count'},
 **{op:BASE|{'question_id'} for op in ('education.hint','education.reveal','education.retry','education.next')},
 'education.submit_answer':BASE|{'question_id','answer'},'education.end':BASE,
}


def is_id(value):
    if type(value) is not str:return False
    try:return UUID(value).version==4 and str(UUID(value))==value.lower()
    except ValueError:return False


def validate(request):
    try:
        if len(canonical(request))>8192:raise EducationFailure('PAYLOAD_TOO_LARGE',413)
        if (type(request) is not dict or set(request)!={'contract_id','contract_version','request_id','operation','input'}
                or request['contract_id']!='chombo.application' or request['contract_version']!='1.2.0'
                or not is_id(request['request_id'])):raise EducationFailure('INVALID_INPUT',400)
        op=request['operation'];data=request['input']
        if type(op) is not str or op not in INPUT_KEYS:raise EducationFailure('UNKNOWN_OPERATION',400)
        if type(data) is not dict or set(data)!=INPUT_KEYS[op]:raise EducationFailure('INVALID_INPUT',400)
        if not (is_id(data['runtime_instance_id']) or type(data['runtime_instance_id']) is str and re.fullmatch(r'[a-f0-9]{32}',data['runtime_instance_id'])):
            raise EducationFailure('INVALID_INPUT',400)
        for key in ('education_session_id','question_id','action_id'):
            if key in data and not is_id(data[key]):raise EducationFailure('INVALID_INPUT',400)
        if 'expected_revision' in data and (type(data['expected_revision']) is not int or not 0<=data['expected_revision']<=9007199254740991):
            raise EducationFailure('INVALID_INPUT',400)
        if op=='education.start' and (data['capability_id'] not in (CATEGORY,SHANTEN) or data['locale']!='ja-JP'):
            raise EducationFailure('CAPABILITY_UNAVAILABLE')
        if op=='education.configure' and (type(data['question_count']) is not int or not 1<=data['question_count']<=5):
            raise EducationFailure('INVALID_INPUT',400)
        if op=='education.submit_answer':
            answer=data['answer']
            if type(answer) is not dict:raise EducationFailure('INVALID_INPUT',400)
            if answer.get('kind')=='INTEGER':
                if set(answer)!={'kind','value'} or type(answer['value']) is not int or not 0<=answer['value']<=13:
                    raise EducationFailure('INVALID_INPUT',400)
            elif answer.get('kind')=='SINGLE_CHOICE':
                if set(answer)!={'kind','choice_id'} or not is_id(answer['choice_id']):raise EducationFailure('INVALID_INPUT',400)
            else:raise EducationFailure('INVALID_INPUT',400)
        return op,data
    except EducationFailure:raise
    except (ValueError,TypeError,KeyError,RecursionError,UnicodeError):raise EducationFailure('INVALID_INPUT',400) from None


def request_schema():
    """Unpublished schema for the internal coordinator contract, not a capability."""
    ident={'type':'string','pattern':'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$'}
    answer={'oneOf':[
        {'type':'object','properties':{'kind':{'const':'INTEGER'},'value':{'type':'integer','minimum':0,'maximum':13}},'required':['kind','value'],'additionalProperties':False},
        {'type':'object','properties':{'kind':{'const':'SINGLE_CHOICE'},'choice_id':ident},'required':['kind','choice_id'],'additionalProperties':False}]}
    variants=[]
    for op,keys in INPUT_KEYS.items():
        fields={}
        for key in sorted(keys):
            if key=='runtime_instance_id':fields[key]={'oneOf':[ident,{'type':'string','pattern':'^[a-f0-9]{32}$'}]}
            elif key.endswith('_id'):fields[key]=ident
            elif key=='expected_revision':fields[key]={'type':'integer','minimum':0,'maximum':9007199254740991}
            elif key=='question_count':fields[key]={'type':'integer','minimum':1,'maximum':5}
            elif key=='locale':fields[key]={'const':'ja-JP'}
            elif key=='answer':fields[key]=answer
            elif key=='capability_id':fields[key]={'enum':[CATEGORY,SHANTEN]}
        # Capability IDs are stable names, not UUID resource IDs.
        if 'capability_id' in fields:fields['capability_id']={'enum':[CATEGORY,SHANTEN]}
        properties={'contract_id':{'const':'chombo.application'},'contract_version':{'const':'1.2.0'},
                    'request_id':ident,'operation':{'const':op},'input':{'type':'object','properties':fields,'required':sorted(fields),'additionalProperties':False}}
        variants.append({'type':'object','properties':properties,'required':list(properties),'additionalProperties':False})
    return {'$schema':'https://json-schema.org/draft/2020-12/schema',
            '$id':'chombo.education.request.internal.v1.2','title':'Staged education requests; disabled in public Runtime',
            'oneOf':variants,'x-max-bytes':8192,'x-publicly-enabled':False}
