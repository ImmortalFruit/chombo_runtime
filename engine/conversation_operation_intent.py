"""Meaning-first operation selection. Model output never grants execution rights."""
import hashlib
from engine.byok_contract import canonical
from engine.byok_provider import MODELS,DESTINATIONS
from engine.conversation_interpretation import IntentAdapter,inspect_question
from engine.conversation_topics import TOPICS
from engine.rule_drafts import strict_json
from engine.application_schema import json_tree
from engine.conversation_operations import _aliases
from engine.conversation_models import LIVE_OPENAI_MODEL,LIVE_OPENAI_REASONING,LIVE_OPENAI_OUTPUT_TOKENS

OPERATIONS=('hand.analyze','hand.win','hand.score','score.calculate','condition.query','condition.points_query','hand.render')
# Navigation spelling approved by the reported question; never rule logic.
STUDY_ALIASES={'game.hand.yaku.tanyao':('タンヤオ',),
               'game.hand.wall.last_draw.action_restrictions':('海底牌',)}
INTENT_FAILURE_DETAILS=('SHAPE','PARAMS_JSON','PARAMS_TYPE','ACTION_FIELDS','TOPIC_COUNT')

class IntentValidationError(ValueError):
    """Fixed classifications only; never include model output or input values."""
    def __init__(self,detail):
        if detail not in INTENT_FAILURE_DETAILS:raise ValueError('INVALID_DIAGNOSTIC')
        super().__init__('OUTPUT_INVALID');self.detail=detail

INSTRUCTION=('Interpret the Japanese question before calling Chombo. Return navigation or one registered read-only operation. '
 'Never answer mahjong facts yourself. EXPLAIN/COMPARE use registered topics. TEACH is conversational tutoring, not practice-bank grading. '
 'If both comparison subjects are covered by one qualified AVAILABLE lesson, select that one topic, including comparisons of representations within one Concept. '
 'Otherwise select two relevant topics; never add an unrelated topic just to make a pair. '
 'Choose the purpose first: a request for a result using supplied numbers or tiles is CALL, not a definition or a usage guide. '
 'decision=RESOLVED means the requested purpose or operation is identified, not that you have calculated an answer or that every input is present. '
 'For an identified calculation use RESOLVED and CALL even when some inputs are missing; Chombo validates and asks for missing inputs. '
 'Use CLARIFY only when the user goal could mean different purposes or operations. Do not use it because a calculation is complex or you cannot calculate it yourself. '
 'An explicit rank target plus a requested win event identifies condition.query: use RESOLVED and CALL, and extract the supplied conditions. '
 'USAGE_GUIDE topics describe how to use Chombo; they never calculate the supplied values. '
 'For a calculation with missing inputs, still choose CALL and omit missing fields so Chombo can ask about those inputs. '
 'params_json is always a string containing a valid JSON object, including for EXPLAIN, COMPARE and TEACH: use "{}" for those actions, never an empty string. '
 'CALL uses operation and params_json with exactly the selected operation input, not the whole intent or a request envelope. '
 'Follow the operation input schema nesting: score.calculate requires {"candidate":{...}} (or candidates), not top-level fu/han; '
 'condition.query takes its fields directly, not inside candidate, request or context. '
 'For OUT_OF_SCOPE or CLARIFY without an identified operation, use EXPLAIN, operation NONE and empty params_json/topics. '
 'Concept questions about deposit mechanics or supplied shanten values are not requests for an unrelated score/shape operation. '
 'For CALL, topics must be empty. Extract all explicitly supplied values into the schema fields; omit unknown fields instead of null, empty strings or guessed defaults. '
 'leave missing values absent, never invent a hand, winning tile, dealer role, rules, scores or context. '
 'Use pending_operation to collect missing values from a follow-up. Do not supply owner, permission, file paths, tools or commands. '
 'Set dialogue_relation=CONTINUE when answering a pending clarification or editing/reusing the current calculation, even without pronouns. '
 'Set dialogue_relation=NEW for an independent question or a change of subject; UNCLEAR when the reference itself is ambiguous. '
 'Read pending_operation.missing_fields as the server question being answered. The operation is the current purpose; params are confirmed conditions. '
 'For CONTINUE return the same CALL operation with only supplied changes in params_json. Do not repeat, recompute or rewrite unchanged inputs. '
 'A reply supplying missing conditions resumes the original purpose; it is not a new explanation or a request to teach the conditions. '
 'Use last_operation only when the question explicitly follows up on that calculation; otherwise collect fresh inputs. '
 'previous_focus is the qualified source-section focus of the previous explanation. It is more specific than a combined lesson title. '
 'Interpret short follow-ups against that subject: after a tanyao explanation, "鳴いても？" asks whether tanyao still applies after calling, '
 'not for an unrelated lesson about concealed hands. Keep the same topic and CONTINUE unless the user explicitly changes subjects. '
 'With pending_operation or last_operation, a short conditional change of role, win method or honba continues that calculation: '
 'return RESOLVED CALL for the same operation with only changed fields; do not replace it with a definition of the changed term. '
 'Unchanged conditions are retained by Chombo. A definition is EXPLAIN only when the question asks what a term means. '
 'For score rules, copy the profile_id from that operation catalog for an explicitly named rule; a match rule_alias is not a scoring profile_id. '
 'Tile-only input means hand.analyze; a hand plus a scoring question means hand.score. '
 'For fourteen tiles scoring, win_tile must be explicit and must occur in the hand; the server removes that one tile. '
 'Copy the literal tile notation, without removing or adding tiles yourself: thirteen tiles plus a separately stated winning tile are supported too. '
 'Numeric fu/han requests for concrete payment or score calculation mean score.calculate. Rank/points goals mean condition.query/condition.points_query. '
 'Knowledge-only questions about limit tiers, fu additions, rounding or hypothetical component counts remain EXPLAIN/COMPARE, even with numeric examples. '
 'Retain that knowledge purpose in follow-ups correcting a tier or example; do not request dealer, fu or win method when no concrete payment is requested. '
 'Example extraction only, not a default: "<score_rule_label>、親のツモ、40符2翻" maps to '
 'score.calculate with params_json={"candidate":{"fu":40,"han":2,"method":"tsumo","dealer":true,"profile_id":"<score_profile_id>"}}. '
 'For rank questions map 東家/南家/西家/北家 to seat east/south/west/north and participant_id p0/p1/p2/p3; these are local labels, not personal identities. '
 '単独トップ means target_rank=1 and comeback_tie_policy=REQUIRE_STRICT_LEAD; この局の終了時 means evaluation_point=HAND_END; '
 'a requested ツモ condition means allowed_result_kinds=["TARGET_TSUMO"]. '
 'Do not discard stated round, seat, scores, target, honba or deposits just because some other field is missing. '
 'Use rule_alias only when a match rule name is explicit; scoring uses an explicit registered profile_id. '
 'normal_conditions=true is allowed only when the user explicitly accepts normal conditions. '
 'If the user asks for discard selection, maximum ukeire by discard, strategy or expected value, use OUT_OF_SCOPE; do not substitute a definition. '
 'A teaching introduction may have no topics. Ask about experience and goals using learner_level UNKNOWN unless stated. '
 'No exercise bank, official grading or curriculum completion. Return only the exact schema.')

_example_id,_example=next(iter(_aliases()['score_profiles'].items()))
INSTRUCTION=INSTRUCTION.replace('<score_rule_label>',_example['label']).replace('<score_profile_id>',_example_id)

class OperationIntentAdapter(IntentAdapter):
    accepts_context=True
    reasoning=None
    def __init__(self,credentials,*,transport=None,study=None):
        super().__init__(credentials,transport);self.study=study

    def public_topics(self):
        result=[{'topic_id':t.topic_id,'label':t.label,'aliases':list(t.aliases),
            'purpose':'KNOWLEDGE' if t.domain=='KNOWLEDGE' else 'USAGE_GUIDE'} for t in TOPICS.values() if t.sources]
        covered={source for t in TOPICS.values() for kind,source in t.sources if kind=='LESSON'}
        if self.study is not None:result.extend({'topic_id':tid,'label':entry['label'],
            'aliases':[alias for cid in entry['entry']['concept_ids'] for alias in STUDY_ALIASES.get(cid,())],'purpose':'KNOWLEDGE'}
            for tid,entry in self.study.catalog().items() if entry['entry']['lesson_id'] not in covered)
        return result

    def prepare_intent(self,provider,question,inherited=(),*,context=None):
        inspect_question(question)
        if provider!='openai':raise ValueError('PROVIDER_UNAVAILABLE')
        topics=self.public_topics()
        schema={'type':'object','properties':{
            'intent_version':{'type':'string','enum':['chombo.intent/2']},
            'decision':{'type':'string','enum':['RESOLVED','CLARIFY','OUT_OF_SCOPE']},
            'action':{'type':'string','enum':['EXPLAIN','COMPARE','CALL','TEACH']},
            'topics':{'type':'array','maxItems':2,'items':{'type':'string','enum':[t['topic_id'] for t in topics]}},
            'style':{'type':'string','enum':['plain','brief','guided']},
            'operation':{'type':'string','enum':['NONE',*OPERATIONS]},
            'params_json':{'type':'string'},
            'learner_level':{'type':'string','enum':['UNKNOWN','BEGINNER','BASICS','REVIEW']}},
            'required':['intent_version','decision','action','topics','style','operation','params_json','learner_level'],
            'additionalProperties':False}
        schema['properties']['dialogue_relation']={'type':'string','enum':['NEW','CONTINUE','UNCLEAR']}
        schema['required'].append('dialogue_relation')
        from engine.conversation_operations import public_operations,public_dialogue_context,validate_dialogue_context
        from engine.conversation_grounded import public_focus
        context=dict(context or {})
        focus=public_focus(self.study,inherited,context.pop('study_focus',[]))
        context=public_dialogue_context(context)
        validate_dialogue_context(context,{item['topic_id'] for item in topics})
        content={'question':question,'allowed_topics':topics,'previous_topics':list(inherited),
                 'operations':public_operations(),'dialogue_context':context,'previous_focus':focus}
        model=self.models[provider]
        payload=dict(model=model,instructions=INSTRUCTION,input=canonical(content).decode(),
            store=False,stream=False,background=False,max_output_tokens=LIVE_OPENAI_OUTPUT_TOKENS if self.reasoning else 4096,
            text={'format':dict(type='json_schema',name='chombo_operation_intent',strict=True,schema=schema)})
        if self.reasoning:payload['reasoning']=dict(self.reasoning)
        host,path=DESTINATIONS[provider]
        return self.seals.register(dict(provider=provider,model=model,endpoint='https://'+host+path,
            payload=payload,payload_digest=hashlib.sha256(canonical(payload)).hexdigest()))

    def validate(self,value):
        fields={'intent_version','decision','action','topics','style','operation','params_json','learner_level','dialogue_relation'}
        if (type(value) is not dict or set(value)!=fields or value['intent_version']!='chombo.intent/2'
                or value['decision'] not in ('RESOLVED','CLARIFY','OUT_OF_SCOPE')
                or value['action'] not in ('EXPLAIN','COMPARE','CALL','TEACH')
                or value['operation'] not in ('NONE',*OPERATIONS) or value['style'] not in ('plain','brief','guided')
                or value['learner_level'] not in ('UNKNOWN','BEGINNER','BASICS','REVIEW')
                or value['dialogue_relation'] not in ('NEW','CONTINUE','UNCLEAR')
                or type(value['topics']) is not list or len(value['topics'])>2
                or any(type(t) is not str for t in value['topics'])
                or len(set(value['topics']))!=len(value['topics'])
                or any(t not in {item['topic_id'] for item in self.public_topics()} for t in value['topics'])
                or type(value['params_json']) is not str or len(value['params_json'].encode())>16384):raise IntentValidationError('SHAPE')
        try:params=strict_json(value['params_json']);json_tree(params)
        except (ValueError,TypeError,RecursionError):raise IntentValidationError('PARAMS_JSON') from None
        if type(params) is not dict:raise IntentValidationError('PARAMS_TYPE')
        # A model can correctly refuse/ask while retaining the CALL label.
        # Normalize only an empty, non-executable shape; never hide arguments.
        if (value['decision'] in ('OUT_OF_SCOPE','CLARIFY') and value['operation']=='NONE'
                and not params and not value['topics']):
            value=dict(value,action='EXPLAIN')
        if value['decision']=='RESOLVED' and value['action']=='CALL' and value['operation']=='NONE' and not params:
            # No operation is identified: ask the purpose instead of guessing
            # a calculator, executing, or substituting an unrelated lesson.
            value=dict(value,decision='CLARIFY',action='EXPLAIN',topics=[])
        if value['action']=='CALL':
            if value['operation']=='NONE':raise IntentValidationError('ACTION_FIELDS')
            # Registered topic metadata cannot grant or alter a typed call.
            # Small models may attach a relevant explanation topic anyway.
            value=dict(value,topics=[])
        elif value['operation']!='NONE' or params:raise IntentValidationError('ACTION_FIELDS')
        if value['decision']=='RESOLVED' and value['action'] in ('EXPLAIN','COMPARE'):
            allowed_counts=(2,) if value['action']=='COMPARE' else (1,2)
            if value['action']=='COMPARE' and self.study is not None and len(value['topics'])==1:
                # A lesson can compare two subjects or two representations of
                # one Concept. Resolve public aliases through the same direct
                # lesson links used by grounded sources, not Concept counts.
                catalog=self.study.catalog();topic=value['topics'][0]
                public=TOPICS.get(topic)
                lessons={ref for kind,ref in public.sources if kind=='LESSON'} if public and public.domain=='KNOWLEDGE' else set()
                if topic in catalog or any(entry['entry']['lesson_id'] in lessons for entry in catalog.values()):
                    allowed_counts=(1,2)
            if len(value['topics']) not in allowed_counts:
                raise IntentValidationError('TOPIC_COUNT')
        guides=[t for t in value['topics'] if t in TOPICS and TOPICS[t].domain!='KNOWLEDGE']
        if guides and value['decision']=='RESOLVED':
            if value['action']!='EXPLAIN' or len(value['topics'])!=1:raise IntentValidationError('ACTION_FIELDS')
            value=dict(value,action='GUIDE')
        domain=TOPICS[guides[0]].domain if guides else 'EDUCATION' if value['action']=='TEACH' else 'KNOWLEDGE'
        return dict(value,params=params,domain=domain)

class LiveOperationIntentAdapter(OperationIntentAdapter):
    models=dict(MODELS,openai=LIVE_OPENAI_MODEL)
    reasoning=LIVE_OPENAI_REASONING
    allow_reasoning_items=True
