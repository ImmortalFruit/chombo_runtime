"""Registered read-only Application calls and typed missing-input dialogue."""
from copy import deepcopy
import json
from pathlib import Path
import re
import unicodedata
from uuid import uuid4

from engine.application_schema import INPUTS,validate,json_tree
from engine.rule_inputs import RuleSelection,load_selected_profile
from engine.score_integration import _notation_tiles
from engine.conversation_profile_assets import ProfileAssets,installed_profile

DESCRIPTIONS={
 'hand.analyze':'13枚／14枚の向聴・待ち・13枚の受け入れ。打牌比較はしない。',
 'hand.win':'和了牌・方法・局面条件を指定した和了資格判定。',
 'hand.score':'13枚の和了前手牌＋和了牌から、役・符・翻・全分解・高点法・支払いを計算。',
 'score.calculate':'確定した符・翻／役満単位から点数計算。candidateまたはcandidatesを指定。',
 'condition.query':'四人の持ち点・局・ルール・目標順位から条件計算。',
 'condition.points_query':'四人の累積値・持ち点・局・明示目標ポイントとGT/GTEから条件計算。',
 'hand.render':'承認済み簡易記法をPNGへ描画。牌の成立性は判定しない。'}

def _aliases():
    return installed_profile('conversation-operation-aliases.v1.json')

def public_operations():
    result=[]
    score_profiles=installed_profile('chombo_qualified_snapshot_v1.json')['profiles']
    registry=installed_profile('registry.v1.json')['profiles']
    for name,description in DESCRIPTIONS.items():
        schema=deepcopy(INPUTS[name])
        if name=='hand.score':schema['properties']['profile_id']={'type':'string','enum':list(score_profiles)}
        if name=='score.calculate':
            for branch in schema['oneOf']:
                prop=next(iter(branch['properties'].values()))
                candidate=prop['items'] if prop.get('type')=='array' else prop
                candidate['properties']['profile_id']={'type':'string','enum':list(score_profiles)}
        if name in ('hand.score','score.calculate'):
            description+=' 点数profile: '+'、'.join(key+'='+value['label'] for key,value in _aliases()['score_profiles'].items())+'。'
        if name in ('hand.score','hand.win'):
            schema['properties']['normal_conditions']={'type':'boolean','description':'通常条件を利用者が明示了承した場合だけtrue。門前、立直・ドラ・フリテン・槓・特殊和了なし。場風と自風は別途必須。'}
            for field in ('prevailing_wind','seat_wind'):
                schema['properties']['context']['properties'][field]={'type':'string','enum':['1z','2z','3z','4z'],'description':'東=1z、南=2z、西=3z、北=4z'}
        if name in ('condition.query','condition.points_query'):
            schema['properties'].pop('rule_ref')
            schema['required'].remove('rule_ref')
            schema['required'].append('rule_alias')
            schema['properties']['rule_alias']={'type':'string','enum':[*_aliases()['rule_aliases'],*[alias for entry in registry for alias in entry['aliases']]],'description':'明示された登録済み対局ルール名。rule_refの代わりに指定可能。'}
        result.append({'operation':name,'description':description,'input':schema})
    return result

LABELS={'notation':'牌姿（簡易記法）','win_tile':'和了牌','method':'ロン／ツモ','dealer':'親／子',
 'profile_id':'点数ルール（Mリーグ、一般切上あり／なし、明示指定の青天井）','honba_count':'本場',
 'fu':'符','han':'翻','yakuman_units':'役満単位','context':'和了条件',
 'prevailing_wind':'場風','seat_wind':'自風','concealed':'門前か副露ありか','riichi_established':'立直の有無',
 'rule_ref':'対局ルール','players':'四人の持ち点と座席','target_participant_id':'対象者',
 'target_rank':'目標順位','target_points':'目標ポイント','comparison':'厳密上回り／同点可',
 'round_wind':'場風','hand_number':'局数','dealer_participant_id':'親の対象者ID','honba':'本場',
 'riichi_deposits':'供託','ranking_scope':'一半荘／累積順位','comeback_tie_policy':'同点条件',
 'evaluation_point':'局終了／半荘終了','allowed_result_kinds':'計算対象の和了・流局条件',
 'aggregation_policy':'累積ポイントの加算方法','candidate':'符・翻・和了方法・親子・ルール',
 'request':'検証済みの条件要求文書'}

def _missing(value,schema,prefix=''):
    if 'oneOf' in schema:
        branches=[branch for branch in schema['oneOf'] if any(k in value for k in branch.get('properties',{}))]
        if not branches:return ['candidate']
        return _missing(value,branches[0],prefix)
    missing=[prefix+k for k in schema.get('required',[]) if k not in value]
    for key,field in schema.get('properties',{}).items():
        if key in value and type(value[key]) is dict and field.get('type')=='object':missing.extend(_missing(value[key],field,prefix+key+'.'))
        elif key in value and type(value[key]) is list and field.get('type')=='array':
            for index,child in enumerate(value[key]):
                if type(child) is dict:missing.extend(_missing(child,field['items'],prefix+key+'.'+str(index)+'.'))
    return missing

def _partial(value,schema):
    """Validate supplied fields before they may become follow-up context."""
    schema=deepcopy(schema)
    def optional(node):
        if type(node) is dict:
            node.pop('required',None)
            if 'oneOf' in node:node['anyOf']=node.pop('oneOf')
            for child in node.values():optional(child)
        elif type(node) is list:
            for child in node:optional(child)
    optional(schema)
    if '$ref' in str(schema):
        # Full condition documents remain validated by their existing loader at
        # the Application boundary; no unresolved path is opened here.
        if type(value) is not dict:raise ValueError('INVALID_REQUEST')
        allowed=set(INPUTS['condition.calculate']['properties'])
        if set(value)-allowed:raise ValueError('INVALID_REQUEST')
        return
    validate(value,schema)

def public_dialogue_context(context):
    value=deepcopy(context)
    registry=installed_profile('registry.v1.json')['profiles']
    for key in ('pending_operation','last_operation'):
        params=value.get(key,{}).get('params',{})
        reference=params.pop('rule_ref',None)
        if reference:
            entry=next((p for p in registry if p['profile_id']==reference.get('profile_id')),None)
            if entry:params['rule_alias']=entry['aliases'][-1]
        if key=='pending_operation' and value.get(key):
            value[key]['missing_fields']=missing_inputs(value[key]['operation'],params,public=True)
            if value[key].get('honba_required'):
                value[key]['missing_fields']=sorted(set(value[key]['missing_fields']+[
                    'honba_count' if value[key]['operation']=='hand.score' else 'candidate.honba_count']))
    return value

def validate_dialogue_context(context,topic_ids):
    """The provider sees bounded typed state, never a hidden chat transcript."""
    if type(context) is not dict or set(context)-{'pending_operation','last_operation','tutor_context'}:
        raise ValueError('BROKER_REJECTED')
    json_tree(context)
    if len(json.dumps(context,ensure_ascii=False).encode())>32768:raise ValueError('BROKER_REJECTED')
    for key in ('pending_operation','last_operation'):
        if key not in context:continue
        value=context[key]
        fields={'operation','params','normal_confirmed'}
        if key=='pending_operation':fields.add('missing_fields')
        if key=='pending_operation' and type(value) is dict and 'honba_required' in value:
            fields.add('honba_required')
            if value['honba_required'] is not True or value.get('operation') not in ('hand.score','score.calculate'):
                raise ValueError('BROKER_REJECTED')
        if (type(value) is not dict or set(value)!=fields
                or type(value['operation']) is not str or value['operation'] not in DESCRIPTIONS
                or type(value['params']) is not dict or type(value['normal_confirmed']) is not bool):
            raise ValueError('BROKER_REJECTED')
        schema=next(item['input'] for item in public_operations() if item['operation']==value['operation'])
        _partial(value['params'],schema)
        expected=missing_inputs(value['operation'],value['params'],public=True)
        if value.get('honba_required'):expected=sorted(set(expected+['honba_count' if value['operation']=='hand.score' else 'candidate.honba_count']))
        if key=='pending_operation' and value['missing_fields']!=expected:
            raise ValueError('BROKER_REJECTED')
    if 'tutor_context' in context:
        value=context['tutor_context']
        if (type(value) is not dict or set(value)-{'level','stage','topics'} or not {'level','stage'}<=set(value)
                or value['level'] not in ('UNKNOWN','BEGINNER','BASICS','REVIEW')
                or value['stage'] not in ('DISCOVER','EXPLAIN') or type(value.get('topics',[])) is not list
                or len(value.get('topics',[]))>2 or any(type(t) is not str or t not in topic_ids for t in value.get('topics',[]))):
            raise ValueError('BROKER_REJECTED')

def _normal_context():
    return {'player':'self','concealed':True,'winning_event':'ordinary','riichi_established':False,
        'double_riichi_established':False,'ippatsu_right_active':False,'quad_count':0,
        'concealed_triplet_or_quad_count':0,'fixed_melds':[],'own_discards':[],
        'same_turn_missed_win':False,'riichi_missed_win':False,'declared':False,
        'dora_indicators':[],'ura_dora_indicators':[],'win_before_first_discard':False,
        'win_on_uninterrupted_first_draw':False}

def _unquoted(text):
    return re.sub(r'「[^」]*」|『[^』]*』|"[^"\n]*"', '', text)


def _normal_withdrawn(text):
    plain=_unquoted(text)
    return bool(re.search(r'取り消|取消|撤回|条件を(?:まだ)?確定しない|通常条件を(?:仮定しない|補わない|使わない)',plain))


def _normal_scenario(text, previous):
    # Only closed affirmative choices authorize defaults. A mention, question,
    # quotation or withholding instruction is not a scenario selection.
    clauses=re.split(r'[、,。;；\n]',_unquoted(text))
    for clause in clauses:
        clause=re.sub(r'\s+','',clause)
        if re.fullmatch(r'(?:通常条件|特別な条件なし|特殊な条件なし|特殊条件なし|特殊なし)'
                r'(?:です|で|でお願いします|でよいです|で計算してください|で計算します|を使います|を適用してください)?',clause):
            return True
        if previous and re.fullmatch(r'通常条件(?:は|も)?同じ(?:です)?',clause):return True
    return False


def _question_context(text, prior):
    # Existing owner-confirmed fields survive; model-supplied full contexts do
    # not become permission to invent new state during a finite correction.
    context=deepcopy(prior)
    decoder=json.JSONDecoder()
    for match in re.finditer(r'\{',text):
        try:value,_=decoder.raw_decode(text[match.start():])
        except ValueError:continue
        if type(value) is dict and type(value.get('context')) is dict:
            context=_merge(context,value['context'])
    plain=_unquoted(text)
    negation=r'ではない|ではなく|じゃない|ではありません|以外|かもしれない|かどうか|か不明'
    for field,suffix in (('prevailing_wind','場'),('seat_wind','家')):
        mentions=list(re.finditer(r'(東|南|西|北)'+suffix,plain))
        if not mentions:continue
        positive={str('東南西北'.index(m[1])+1)+'z' for m in mentions
                  if not re.match(negation,plain[m.end():].lstrip(' 、,'))}
        negative=any(re.match(negation,plain[m.end():].lstrip(' 、,')) for m in mentions)
        if len(positive)==1 and not negative:context[field]=next(iter(positive))
        else:context.pop(field,None)
    for field,label in (('dora_indicators',r'(?<!裏)ドラ表示牌'),('ura_dora_indicators','裏ドラ表示牌')):
        mentions=list(re.finditer(label+r'(?:の指定)?\s*(?:を|は|[:=：])?\s*'
                                  r'((?:[0-9]+[mpsz])(?:\s*(?:[・,、]\s*)?[0-9]+[mpsz])*)(?:が([0-9]+)枚)?',plain))
        if not re.search(label,plain):continue
        if len(mentions)!=1:raise ValueError('INPUT_CONFIRMATION_REQUIRED')
        match=mentions[0]
        if re.match(negation,plain[match.end():].lstrip(' 、,')):
            raise ValueError('INPUT_CONFIRMATION_REQUIRED')
        tokens=re.findall(r'[0-9]+[mpsz]',match[1]);tiles=[]
        for token in tokens:tiles.extend(_notation_tiles(token))
        if any(tile not in {f'{n}{suit}' for suit in 'mps' for n in range(1,10)}
               | {f'{n}z' for n in range(1,8)} for tile in tiles):
            raise ValueError('INPUT_CONFIRMATION_REQUIRED')
        if match[2]:
            if len(tiles)!=1 or not 1<=int(match[2])<=4:raise ValueError('INPUT_CONFIRMATION_REQUIRED')
            tiles*=int(match[2])
        context[field]=tiles
    return context


def _explicit_honba(text):
    # Resolve the entire numeric token before any optional zero default. In
    # particular, never match only the trailing 5 in 0.5 or 1/5.
    number=r'[+\-−]?(?:[0-9]+(?:[.,][0-9]+)*(?:/[0-9]+)?(?:[eE][+\-]?[0-9]+)?|半)'
    text=_unquoted(text)
    matches=list(re.finditer(r'(?<![A-Za-z0-9_.+\-−/])('+number+r')\s*本場',text))
    matches.extend(re.finditer(r'本場\s*(?:は|[:=：])?\s*('+number+r')',text))
    for match in matches:
        if re.match(r'\s*(?:ではない|ではなく|ではありません|じゃない|では?\s*なく|ですか|かどうか|か不明|[?？])',text[match.end():]):
            raise ValueError('INPUT_CONFIRMATION_REQUIRED')
    literals=[m[1] for m in matches]
    if not literals:return None
    values=set()
    for literal in literals:
        if not re.fullmatch(r'\+?[0-9]+',literal):raise ValueError('INPUT_CONFIRMATION_REQUIRED')
        values.add(int(literal))
    if len(values)!=1:raise ValueError('INPUT_CONFIRMATION_REQUIRED')
    return next(iter(values))


def missing_inputs(operation,values,*,public=False):
    schema=next(item['input'] for item in public_operations() if item['operation']==operation) if public else INPUTS[operation]
    missing=_missing(values,schema)
    if operation in ('hand.win','hand.score'):
        from engine.winning import REQUIRED_CONTEXT_FIELDS
        missing.extend('context.'+key for key in REQUIRED_CONTEXT_FIELDS if key not in values.get('context',{}))
    if operation=='score.calculate':
        candidates=[values['candidate']] if 'candidate' in values else values.get('candidates',[])
        for candidate in candidates:
            if not candidate.get('yakuman_units'):
                missing.extend('candidate.'+key for key in ('fu','han') if key not in candidate)
    return sorted(set(missing))

def _literal_notation(text):
    # Copy one unambiguous literal, never let the model subtract a winning tile.
    found=re.findall(r'(?<![A-Za-z0-9])(?:[0-9]+[mpsz])+(?![A-Za-z0-9])',text)
    hands=[value for value in found if len(_notation_tiles(value)) in (13,14)]
    return hands[0] if len(hands)==1 else None

def _merge(left,right):
    value=deepcopy(left)
    for key,child in right.items():
        if child is None:continue
        value[key]=_merge(value[key],child) if type(child) is dict and type(value.get(key)) is dict else deepcopy(child)
    return value

def numeric_follow_up(intent,previous,question,*,explanation_allowed=True):
    """Project a closed single-field edit, after external intent validation.

    No calculation, missing-value defaults or general-language classification.
    Only a same-owner typed single candidate can supply unchanged conditions.
    """
    if (intent.get('decision')!='RESOLVED' or not previous
            or previous.get('operation')!='score.calculate'):
        return intent
    params=previous.get('params',{})
    if set(params)!={'candidate'} or type(params['candidate']) is not dict:return intent
    if intent.get('action') in ('EXPLAIN','COMPARE','TEACH','GUIDE'):
        if not explanation_allowed or intent.get('params')!={}:return intent
    elif intent.get('action')=='CALL' and intent.get('operation')=='score.calculate':
        # Do not make an invalid model request valid by discarding its fields.
        _partial(intent['params'],INPUTS['score.calculate'])
    else:return intent
    text=re.sub(r'\s+','',unicodedata.normalize('NFKC',question)).rstrip('。？！!?')
    match=re.fullmatch(r'(?:(?:それ|その条件|同じ条件)(?:で|を|は|が)?[、,]?)?'
        r'(ツモ|ロン|親|子|[0-9]{1,3}本場)(?:なら|だと|だったら|の場合)'
        r'(?:どうなる|どうなりますか|何点|いくら)?',text)
    if not match:return intent
    _partial(params,INPUTS['score.calculate'])
    value=match[1]
    if value in ('ツモ','ロン'):edit={'method':{'ツモ':'tsumo','ロン':'ron'}[value]}
    elif value in ('親','子'):edit={'dealer':value=='親'}
    else:edit={'honba_count':int(value[:-2])}
    projected={'candidate':edit}
    return dict(intent,action='CALL',operation='score.calculate',topics=[],domain='KNOWLEDGE',
        params=projected,params_json=json.dumps(projected,separators=(',',':')))

def _explicit_score_profile(text):
    """Resolve only a unique positive mention from the registered alias data."""
    plain=_unquoted(text)
    if re.search(r'未登録(?:の|ルール|規則)',plain) and re.search(r'規則|ルール',plain):return True,None
    mentioned=set();positive=set();negative=set()
    negation=(r'ではない|ではなく|じゃない|じゃなく|ではありません|でなく|以外|を除く|'
              r'(?:は|を)?(?:使わない|選ばない|指定しない)|かもしれない|かどうか|か不明|とは|って何|の意味')
    for profile,entry in _aliases()['score_profiles'].items():
        pattern='(?:'+entry['question_pattern']+')|'+re.escape(profile)
        for match in re.finditer(pattern,text,re.I):
            mentioned.add(profile)
            tail=text[match.end():].lstrip(' 、,')
            if re.search(negation,match[0]) or re.match(negation,tail):negative.add(profile)
            else:positive.add(profile)
    if not mentioned:
        if re.search(r'(?:規則|ルール).{0,40}(?:変更|変え|切り替え)|未登録.{0,24}(?:規則|ルール)',_unquoted(text)):
            return True,None
        return False,None
    if len(positive)==1 and not positive&negative:return True,next(iter(positive))
    return True,None

def _score_provenance(values,text,previous):
    # Project explicit finite choices after purpose selection, independently
    # of whether the model included the corresponding fields in its delta.
    negation=r'ではない|ではなく|じゃない|じゃなく|ではありません|でなく|以外|かもしれない|かどうか|か不明|とは|って何|の意味'
    for field,entries in _aliases()['score_input_aliases'].items():
        mentioned=False;positive=set();negative=set()
        for entry in entries:
            for match in re.finditer(entry['question_pattern'],text,re.I):
                mentioned=True
                (negative if re.match(negation,text[match.end():].lstrip(' 、,')) else positive).add(entry['value'])
        if mentioned:
            if len(positive)==1 and not positive&negative:values[field]=next(iter(positive))
            else:values.pop(field,None)
    mentioned,profile=_explicit_score_profile(text)
    if mentioned:
        if profile is None:values.pop('profile_id',None)
        else:values['profile_id']=profile
    for field in ('method','dealer','profile_id'):
        if field not in values or values[field]==previous.get(field):continue
        if field=='method':allowed=re.search('ロン|ron' if values[field]=='ron' else 'ツモ|tsumo',text,re.I)
        elif field=='dealer':allowed=re.search(r'親|東家|"dealer"\s*:\s*true' if values[field] else r'子|南家|西家|北家|non.dealer|"dealer"\s*:\s*false',text,re.I)
        else:
            pattern=_aliases()['score_profiles'].get(values[field],{}).get('question_pattern',r'(?!)')
            allowed=values[field] in text or re.search(pattern,text,re.I)
        if not allowed:values.pop(field,None)

class ConversationOperations:
    def __init__(self,root,application):
        self.root=Path(root);self.application=application;self.profile_assets=ProfileAssets(root)

    def close(self):self.profile_assets.close()

    def recheck(self,result):
        if self.profile_assets.closed:raise ValueError('PROFILE_ASSET_UNAVAILABLE')
        from engine.knowledge_store import KnowledgeStore
        store=KnowledgeStore(self.root)
        qualified={c['concept_id'] for _,doc in store.concept_documents() if doc.get('status')=='QUALIFIED'
                   for c in doc.get('concepts',[]) if c.get('status','QUALIFIED')=='QUALIFIED'}
        if not set(result['meta'].get('applied_concept_ids',[]))<=qualified:raise ValueError('REVIEW_REQUIRED')
        if result['operation'] in ('hand.win','hand.score','score.calculate','hand.render'):
            from engine.qualified_operations import qualify
            qualify(self.root,result['operation'])
        if result['operation'].startswith('condition.'):
            reference=result.get('input',{}).get('rule_ref')
            if not reference:raise ValueError('REVIEW_REQUIRED')
            if reference['kind']=='OFFICIAL':load_selected_profile(RuleSelection(reference=reference),route='match')
            else:self.application.services.rules.execution_profile(reference,route='match')

    def prepare(self,operation,params,question,previous=None):
        if self.profile_assets.closed:raise ValueError('PROFILE_ASSET_UNAVAILABLE')
        if operation not in DESCRIPTIONS:raise ValueError('CAPABILITY_UNAVAILABLE')
        if (previous or {}).get('operation')!=operation:previous=None
        json_tree(params)
        # Reject unknown fields before normalization can discard them.
        schema=next(item['input'] for item in public_operations() if item['operation']==operation)
        if 'rule_ref' in INPUTS[operation].get('properties',{}):
            schema['properties']['rule_ref']=INPUTS[operation]['properties']['rule_ref']
        _partial(params,schema)
        values=_merge((previous or {}).get('params',{}) if (previous or {}).get('operation')==operation else {},params)
        text=unicodedata.normalize('NFKC',question)
        prior_values=(previous or {}).get('params',{})
        if operation in ('hand.score','score.calculate'):
            if operation=='hand.score':_score_provenance(values,text,prior_values)
            elif 'candidate' in values:_score_provenance(values['candidate'],text,prior_values.get('candidate',{}))
            elif 'candidates' in values:
                for index,candidate in enumerate(values['candidates']):
                    old=prior_values.get('candidates',[])
                    _score_provenance(candidate,text,old[index] if index<len(old) else {})
        if operation in ('hand.win','hand.score'):
            tile=values.get('win_tile')
            if tile is not None and tile!=prior_values.get('win_tile'):
                pattern=re.escape(tile)
                if not (re.search(pattern+r'\s*(?:で|を|の)?\s*(?:ロン|ツモ|和了|あがり)',text)
                        or re.search(r'(?:和了牌|あがり牌)\s*(?:は|:|=)?\s*'+pattern,text)):
                    values.pop('win_tile',None)
            if 'method' in values and values['method']!=prior_values.get('method'):
                if not re.search('ロン|ツモ|ron|tsumo',text,re.I):values.pop('method',None)
        withdrawn=_normal_withdrawn(text)
        normal_text=not withdrawn and _normal_scenario(text,(previous or {}).get('normal_confirmed',False))
        requested_normal=values.pop('normal_conditions',False)
        normal=bool(not withdrawn and operation in ('hand.win','hand.score') and (normal_text or requested_normal and (previous or {}).get('normal_confirmed')))
        if operation in ('hand.win','hand.score'):
            if normal_text:
                context=_merge(prior_values.get('context',{}),params.get('context',{}))
            else:
                context=deepcopy(prior_values.get('context',{}))
            context=_question_context(text,context)
            if withdrawn:context={key:value for key,value in context.items() if key in ('prevailing_wind','seat_wind')}
            if normal:context=_merge(_normal_context(),context)
            values['context']=context
        honba_missing=False
        if operation in ('hand.score','score.calculate'):
            honba=_explicit_honba(text)
            if honba is None and (previous or {}).get('honba_required') and re.fullmatch(r'\s*\+?[0-9]+\s*',text):
                honba=int(text)
            withheld=bool(re.search(r'本場[^。;；\n]{0,24}(?:未指定|未確定|不明|指定しない|確定しない)',_unquoted(text)))
            pairs=([(values,prior_values)] if operation=='hand.score' else
                   [(values['candidate'],prior_values.get('candidate',{}))] if 'candidate' in values else
                   [(candidate,(prior_values.get('candidates',[])[index] if index<len(prior_values.get('candidates',[])) else {}))
                    for index,candidate in enumerate(values.get('candidates',[]))])
            for candidate,old in pairs:
                if withheld:candidate.pop('honba_count',None)
                elif honba is not None:candidate['honba_count']=honba
                elif 'honba_count' in old:candidate['honba_count']=old['honba_count']
                else:candidate.pop('honba_count',None)
                if withheld or honba is None and ('本場' in text or (previous or {}).get('honba_required')) and 'honba_count' not in candidate:
                    honba_missing=True
        alias=values.pop('rule_alias',None)
        if operation in ('condition.query','condition.points_query') and values.get('rule_ref')!=prior_values.get('rule_ref'):
            # A registered reference identifies rules, not the user's choice.
            # Accept a literal structured reference or resolve an explicit name.
            if '"rule_ref"' not in text:values.pop('rule_ref',None)
        if alias is not None:
            registry=self.profile_assets.read('registry.v1.json')['profiles']
            requested_alias=alias;alias=_aliases()['rule_aliases'].get(alias,alias)
            selected=[entry for entry in registry if alias in entry['aliases'] or alias==entry['profile_id']]
            if selected:
                entry=selected[0]
                if any(name in text for name in (*entry['aliases'],entry['profile_id'],requested_alias)):
                    profile=load_selected_profile(RuleSelection(alias=entry['aliases'][0]),route='match')
                    values['rule_ref']={'kind':'OFFICIAL','ruleset_id':entry['ruleset_id'],'ruleset_version':entry['ruleset_version'],
                        'profile_id':profile.profile_id,'snapshot_id':profile.snapshot_id}
        # A model-selected hand must be supplied by the user or retained from
        # the same owner's previous validated request. It is never generated.
        notation=values.get('notation')
        prior=(previous or {}).get('params',{}).get('notation')
        if notation is not None and notation!=prior:
            compact=re.sub(r'\s+','',text)
            if re.sub(r'\s+','',notation) not in compact:
                literal=_literal_notation(text) if operation in ('hand.win','hand.score','hand.analyze') else None
                if literal is None:raise ValueError('INPUT_CONFIRMATION_REQUIRED')
                values['notation']=literal
        elif notation is None and operation in ('hand.win','hand.score','hand.analyze'):
            literal=_literal_notation(text)
            if literal is not None:values['notation']=literal
        if operation in ('hand.win','hand.score'):
            if 'context' in values:
                context=values['context']
                if context.get('seat_wind') in ('1z','2z','3z','4z') and operation=='hand.score':
                    dealer=context['seat_wind']=='1z'
                    if 'dealer' in values and values['dealer']!=dealer:raise ValueError('INPUT_CONFIRMATION_REQUIRED')
                    values['dealer']=dealer
            if operation=='hand.score' and not honba_missing:values.setdefault('honba_count',0)
        if operation in ('condition.query','condition.points_query') and type(values.get('players')) is list:
            for player in values['players']:
                if operation=='condition.query' and values.get('ranking_scope')=='SINGLE_MATCH_RANK':player.setdefault('aggregate_points',None)
        _partial(values,INPUTS[operation])
        missing=missing_inputs(operation,values)
        if honba_missing:missing.append('honba_count' if operation=='hand.score' else 'candidate.honba_count')
        pending={'operation':operation,'params':values,'normal_confirmed':False if withdrawn else normal or (previous or {}).get('normal_confirmed',False)}
        if honba_missing:pending['honba_required']=True
        if missing:
            names=[]
            for key in missing:
                label=LABELS.get(key.split('.')[-1],'和了時の状況' if key.startswith('context.') else key)
                if label not in names:names.append(label)
            prompt='計算に必要な条件を教えてください：'+'、'.join(names)+'。'
            if any(key.startswith('context.') or key=='context' for key in missing):
                prompt+=' 通常条件（門前、立直・ドラ・フリテン・槓・特殊和了なし）でよければ「通常条件」と、場風・自風を指定してください。'
            return pending,prompt,None
        if operation in ('hand.win','hand.score'):
            tiles=_notation_tiles(values['notation'])
            if len(tiles)==14:
                if values['win_tile'] not in tiles:raise ValueError('INVALID_REQUEST')
                tiles.remove(values['win_tile']);values['notation']=''.join(tiles)
        if operation!='condition.calculate':validate(values,INPUTS[operation])
        return None,None,values

    def invoke(self,operation,values,context):
        request={'contract_id':'chombo.application','contract_version':'1.1.0','request_id':str(uuid4()),'operation':operation,'input':values}
        result=self.application.invoke(request,context.application)
        if result['status']!='SUCCEEDED':raise ValueError(result['error']['code'])
        public={'operation':operation,'data':result['data'],'meta':result['meta'],'input':deepcopy(values)}
        self.recheck(public)
        return public
