"""Closed answer plans and local Japanese realization from canonical evidence.

No provider prose is rendered. Relations and choices are issued by the caller,
not granted by knowing an ID. This is an internal contract, not a 1.2.0 endpoint.
"""
from copy import deepcopy
import json
from pathlib import Path
from uuid import uuid4

from engine.conversation_topics import TOPICS

PLAN_VERSION = 'chombo.answer.plan/1'
REALIZATIONS = {
    'explain.plain': ('EXPLAIN',),
    'explain.brief': ('EXPLAIN',),
    'explain.guided': ('EXPLAIN',),
    'compare.parallel': ('COMPARE',),
    'guide.spec': ('GUIDE',),
    'teach.basic': ('TEACH',),
    'cite.sources': ('CITE',),
    'clarify.topic': ('CLARIFY',),
    'clarify.experience': ('CLARIFY',),
    'clarify.purpose': ('CLARIFY',),
    'clarify.practice': ('CLARIFY',),
}
FIELDS = {
    'EXPLAIN': {'claim_ids','realization_id'},
    'COMPARE': {'left_claim_ids','right_claim_ids','relation_id','realization_id'},
    'REASON': {'conclusion_claim_id','premise_claim_ids','relation_id','realization_id'},
    'TEACH': {'objective_id','claim_ids','step_id','realization_id'},
    'GUIDE': {'instruction_id','claim_ids','realization_id'},
    'PRACTICE': {'exercise_id','hint_level'},
    'CARD': {'card_ref_id','role'},
    'CITE': {'evidence_ids','realization_id'},
    'CLARIFY': {'choice_ids','realization_id'},
}


class InvalidAnswer(ValueError):
    def __init__(self, code='OUTPUT_INVALID'):
        self.code=code
        super().__init__(code)


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def materialize(view, topic_ids, question_id, *, action='EXPLAIN', style='plain'):
    """Strip internal source paths/lesson IDs from the provider projection."""
    originals={(c['kind'],c['subject']):c for c in view['claims']}
    claims=[];citations={};by_topic={};instructions={};objectives={}
    for tid in topic_ids:
        topic=TOPICS[tid]
        # Concept sources remain privately bound by I53-01. Japanese lesson
        # quotes are the already-reviewed realization of those properties.
        position=view.get('position_source')
        if position is not None:
            selected=('ENGINE',position['subject'])
            source=position
        else:
            selected=next((source for source in topic.sources if source[0]=='LESSON'),topic.sources[-1])
            source=originals[selected]
        cid,eid=str(uuid4()),str(uuid4())
        kind=selected[0]
        if kind=='ENGINE':
            if tid=='public_table':
                if source['subject']!='PUBLIC_TABLE':raise InvalidAnswer('SUBJECT_REQUIRES_PUBLIC_TABLE')
                value=deepcopy(source['value'])
            else:
                if tid=='wait_copies':raise InvalidAnswer('POSITION_VALUE_UNAVAILABLE')
                if source['subject']=='PUBLIC_TABLE':raise InvalidAnswer('SUBJECT_REQUIRES_SELF')
                allowed={'shanten':('overall_shanten','shanten_by_form'),
                         'tenpai':('overall_shanten','waits'),
                         'waits':('overall_shanten','waits'),
                         'wait_copies':('overall_shanten','waits'),
                         'ukeire':('overall_shanten','ukeire'),
                         'ukeire_copies':('overall_shanten','ukeire')}[tid]
                value={key:deepcopy(source['value'][key]) for key in allowed if key in source['value']}
            predicate='authorized_position_values'
        elif kind=='LESSON':
            value=deepcopy(source['value'])
            from engine.dialogue_knowledge import conversation_text
            value['quotes']=[conversation_text(selected[1],quote) for quote in value['quotes']]
            predicate='approved_quote_group'
        elif kind=='CONCEPT' and tid=='red_name':
            value=source['value']['display_term_ja'];predicate='display_name_only'
        elif kind=='SKILL':
            value=deepcopy(source['value']);predicate='public_skill_specification'
        elif kind=='PRODUCT':
            from engine.conversation_product_assets import product_resource
            resource=product_resource(Path(__file__).resolve().parents[1])
            if resource['source_sha256']!=source['source_sha256'] or resource['source_version']!=source['source_version']:
                raise InvalidAnswer('PRODUCT_LOCALIZATION_STALE')
            value=resource['products'][selected[1]];predicate='versioned_public_guide'
        else:
            raise InvalidAnswer('SOURCE_NOT_RENDERABLE')
        claim={'claim_id':cid,'subject':topic.label,'predicate':predicate,'value':value,
               'value_type':'object' if type(value) is dict else 'string','unit':None,
               'polarity':'AS_RECORDED','conditions':{'retain_full_value':True,
                        'guidance_only':kind in ('SKILL','PRODUCT')},'evidence_id':eid}
        claims.append(claim);by_topic[tid]=cid
        citations[eid]={'evidence_id':eid,'title':topic.label,'version':source['source_version'],'url':None}
        if action=='GUIDE':instructions[tid]={'instruction_id':str(uuid4()),'claim_ids':[cid]}
        if action=='TEACH':objectives[tid]={'objective_id':str(uuid4()),'step_id':str(uuid4()),'claim_ids':[cid]}
    relations={}
    if action=='COMPARE':
        if len(topic_ids)!=2 or TOPICS[topic_ids[0]].group!=TOPICS[topic_ids[1]].group:
            raise InvalidAnswer('COMPARISON_UNSUPPORTED')
        rid=str(uuid4())
        relations[rid]={'kind':'PARALLEL_DEFINITIONS','left':[by_topic[topic_ids[0]]],
                        'right':[by_topic[topic_ids[1]]],'group':TOPICS[topic_ids[0]].group}
    if view.get('position_source') is not None:domain='POSITION'
    elif action=='TEACH':domain='EDUCATION'
    else:domain=TOPICS[topic_ids[0]].domain
    query={'question_id':question_id,'plan_revision':0,'domain':domain,
           'action':action,'topic_ids':list(topic_ids),'required_claims':[c['claim_id'] for c in claims],
           'allowed_relations':list(relations),'subject_ref':None,'context_ref':None,
           'locale':'ja-JP','search_policy':'FORBID'}
    return {'query':query,'claims':claims,'citations':citations,'by_topic':by_topic,
            'relations':relations,'instructions':instructions,'objectives':objectives,
            'choices':{},'cards':{},'exercises':{},'style':style}


def local_plan(material):
    query=material['query'];action=query['action'];ids=query['required_claims']
    if material['choices']:
        block={'kind':'CLARIFY','choice_ids':list(material['choices']), 'realization_id':'clarify.'+material.get('clarification','topic')}
        decision='CLARIFY'
    elif action=='COMPARE':
        rid,relation=next(iter(material['relations'].items()))
        block={'kind':'COMPARE','left_claim_ids':relation['left'],'right_claim_ids':relation['right'],
               'relation_id':rid,'realization_id':'compare.parallel'};decision='ANSWER'
    elif action=='GUIDE':
        instruction=next(iter(material['instructions'].values()))
        block={'kind':'GUIDE',**instruction,'realization_id':'guide.spec'};decision='ANSWER'
    elif action=='TEACH':
        objective=next(iter(material['objectives'].values()))
        block={'kind':'TEACH',**objective,'realization_id':'teach.basic'};decision='ANSWER'
    else:
        block={'kind':'EXPLAIN','claim_ids':ids,'realization_id':'explain.'+material['style']};decision='ANSWER'
    return deepcopy({'plan_version':PLAN_VERSION,'question_id':query['question_id'],'decision':decision,'blocks':[block]})


def _ids(value, allowed, *, maximum=32):
    if (type(value) is not list or not 1<=len(value)<=maximum
            or any(type(item) is not str or item not in allowed for item in value)
            or len(set(value))!=len(value)):
        raise InvalidAnswer()
    return value


def validate_plan(plan, material):
    """Schema, purpose, canonical claim bindings and declared relations all matter."""
    try:
        if len(canonical(plan))>262144:raise InvalidAnswer()
        if (type(plan) is not dict or set(plan)!={'plan_version','question_id','decision','blocks'}
                or plan['plan_version']!=PLAN_VERSION or plan['question_id']!=material['query']['question_id']
                or plan['decision'] not in ('ANSWER','OUT_OF_SCOPE','CLARIFY') or type(plan['blocks']) is not list):
            raise InvalidAnswer()
        blocks=plan['blocks'];decision=plan['decision'];query=material['query']
        if decision=='OUT_OF_SCOPE':
            if blocks or query['required_claims']:raise InvalidAnswer()
            return deepcopy(plan)
        if not 1<=len(blocks)<=8:raise InvalidAnswer()
        if (decision=='CLARIFY') != bool(material['choices']):raise InvalidAnswer()
        if decision=='CLARIFY' and len(blocks)!=1:raise InvalidAnswer()
        claims={c['claim_id']:c for c in material['claims']};seen=set()
        for block in blocks:
            if type(block) is not dict or type(block.get('kind')) is not str or block['kind'] not in FIELDS:
                raise InvalidAnswer()
            kind=block['kind']
            if set(block)!={'kind'}|FIELDS[kind]:raise InvalidAnswer()
            if kind in ('PRACTICE','CARD','REASON'):
                # Their capability-specific proof/owner ports must be installed
                # before these blocks can be admitted. An ID alone grants nothing.
                raise InvalidAnswer('CAPABILITY_NOT_CONNECTED')
            rid=block['realization_id']
            if type(rid) is not str or kind not in REALIZATIONS.get(rid,()):raise InvalidAnswer()
            if kind=='CLARIFY':
                if decision!='CLARIFY' or rid!='clarify.'+material.get('clarification','topic'):raise InvalidAnswer()
                _ids(block['choice_ids'],material['choices'],maximum=3);continue
            if decision!='ANSWER':raise InvalidAnswer()
            if kind=='CITE':
                _ids(block['evidence_ids'],material['citations'],maximum=8);continue
            if kind=='COMPARE':
                relation=material['relations'].get(block['relation_id'])
                if (query['action']!='COMPARE' or not relation or relation['kind']!='PARALLEL_DEFINITIONS'
                        or block['relation_id'] not in query['allowed_relations']
                        or block['left_claim_ids']!=relation['left'] or block['right_claim_ids']!=relation['right']):
                    raise InvalidAnswer()
                ids=_ids(block['left_claim_ids'],claims)+_ids(block['right_claim_ids'],claims)
            else:
                ids=_ids(block['claim_ids'],claims)
                if kind=='GUIDE':
                    if query['action']!='GUIDE' or not any(block['instruction_id']==v['instruction_id'] and ids==v['claim_ids'] for v in material['instructions'].values()):raise InvalidAnswer()
                elif kind=='TEACH':
                    if query['action']!='TEACH' or not any(block['objective_id']==v['objective_id'] and block['step_id']==v['step_id'] and ids==v['claim_ids'] for v in material['objectives'].values()):raise InvalidAnswer()
                elif query['action']!='EXPLAIN':
                    raise InvalidAnswer()
            if seen.intersection(ids) or len(set(ids))!=len(ids):raise InvalidAnswer()
            seen.update(ids)
            for cid in ids:
                claim=claims[cid]
                if (claim['polarity']!='AS_RECORDED' or claim['conditions']['retain_full_value'] is not True
                        or claim['unit'] is not None):raise InvalidAnswer()
        if len(seen)>32 or seen!=set(query['required_claims']):raise InvalidAnswer()
        return deepcopy(plan)
    except (TypeError,KeyError,ValueError,OverflowError,RecursionError):
        raise InvalidAnswer() from None


def _text(claim):
    value=claim['value'];predicate=claim['predicate']
    if predicate=='authorized_position_values':
        return '固定された許可済み局面の値です。\n'+json.dumps(value,ensure_ascii=False,indent=2)
    if predicate=='approved_quote_group':return '\n\n'.join(value['quotes'])
    if predicate=='display_name_only':return '呼称：'+value+'。'
    if predicate=='versioned_public_guide':return value
    if predicate=='public_skill_specification':
        parts=[value['description']]
        for role,label in (('input','入力'),('output','出力'),('constraints','制約')):
            if value['specification'][role]:parts.append(label+'：\n'+'\n'.join(value['specification'][role]))
        return '\n\n'.join(parts)
    raise InvalidAnswer()


def realize(plan, material):
    plan=validate_plan(plan,material)
    claims={c['claim_id']:c for c in material['claims']};result=[];cited=[]
    for block in plan['blocks']:
        kind=block['kind']
        if kind=='CLARIFY':
            choices=[{'choice_id':cid,'label':material['choices'][cid]['label']} for cid in block['choice_ids']]
            prompt={'clarify.topic':'何を確認しましょうか。対象を選んでください。',
                    'clarify.experience':'麻雀の学習経験を教えてください。近いものを選んでください。',
                    'clarify.purpose':'今回は何を確認したいですか。目的を選んでください。',
                    'clarify.practice':'取り組む練習を選んでください。APIキーは不要です。'}[block['realization_id']]
            result.append({'kind':'CLARIFY','format':'plain_text','text':prompt,'choices':choices});continue
        if kind=='CITE':
            cited.extend(block['evidence_ids']);continue
        ids=(block['left_claim_ids']+block['right_claim_ids']) if kind=='COMPARE' else block['claim_ids']
        texts=[]
        for cid in ids:
            text=_text(claims[cid])
            if text not in texts:texts.append(text)
            cited.append(claims[cid]['evidence_id'])
        prefix=''
        if block['realization_id']=='explain.guided':prefix='順に確認しましょう。\n\n'
        if block['realization_id']=='explain.brief':prefix='要点を確認します。\n\n'
        if kind=='COMPARE':prefix='・'.join(claims[cid]['subject'] for cid in ids)+'を同じ範囲で確認します。\n\n'
        if kind=='TEACH':prefix='今回確認する内容：'+claims[ids[0]]['subject']+'。\n\n'
        text=prefix+'\n\n'.join(texts)
        if kind=='TEACH':text+='\n\nこの説明で確認したい点を教えてください。'
        result.append({'kind':kind,'format':'plain_text','text':text,'claim_ids':list(ids)})
    return {'answer_version':'chombo.answer/1','domain':material['query']['domain'],'locale':'ja-JP',
            'validated_blocks':result,'cards':[],
            'citations':[deepcopy(material['citations'][eid]) for eid in dict.fromkeys(cited)],
            'context_ref':None,'unavailable_reason':None}


def plan_schema(material):
    """Provider-side aid; server validation remains authoritative."""
    kinds=[];claim_ids=[c['claim_id'] for c in material['claims']]
    def id_list(values):return {'type':'array','items':{'type':'string','enum':values},'minItems':1,'maxItems':32}
    options=[local_plan(material)['blocks'][0]]
    # Plans can reorder approved explanations, but cannot add prose/values.
    for block in options:
        properties={'kind':{'const':block['kind']}}
        for key,value in block.items():
            if key=='kind':continue
            properties[key]=id_list(value) if type(value) is list else {'type':'string','enum':[value]}
        kinds.append({'type':'object','properties':properties,'required':list(properties),'additionalProperties':False})
    return {'type':'object','properties':{'plan_version':{'const':PLAN_VERSION},
            'question_id':{'const':material['query']['question_id']},'decision':{'enum':['ANSWER','CLARIFY','OUT_OF_SCOPE']},
            'blocks':{'type':'array','items':{'oneOf':kinds},'maxItems':8}},
            'required':['plan_version','question_id','decision','blocks'],'additionalProperties':False}
