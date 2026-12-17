"""Meaning-first calls, qualified study and an independent conversational tutor."""
from copy import deepcopy
import json
from pathlib import Path
from uuid import uuid4
from engine.conversation_study import ConversationTutor
from engine.conversation_label_assets import score_labels

def notice(text,*,domain=None):
    return {'answer_version':'chombo.answer/1','domain':domain,'locale':'ja-JP',
        'validated_blocks':[{'kind':'NOTICE','format':'plain_text','text':text}],
        'cards':[],'citations':[],'context_ref':None,'unavailable_reason':None}

def _score_text(score):
    values=score['input']
    label=(str(values['yakuman_units'])+'倍役満' if values['yakuman_units'] else str(values['fu'])+'符・'+str(values['han'])+'翻')
    return label+'、'+('親' if values['dealer'] else '子')+'の'+('ロン' if values['method']=='ron' else 'ツモ')+'：'+score['score_declaration']+'。受取総額 '+str(score['winner_total_receipt'])+'点。'

def operation_answer(operation,result,root):
    data=result['data']
    if operation in ('score.calculate','hand.score'):
        if data.get('judgment_status')!='SCORED':
            text={'NOT_QUALIFIED':'この条件では和了資格を満たしません。','INSUFFICIENT_INPUT':'和了条件が不足しています。',
                'REVIEW_REQUIRED':'必要な規則の資格を確認できません。','UNSUPPORTED_RULE':'この条件の採点には未対応の規則があります。'}.get(data.get('judgment_status'),'採点を確定できません。')
        elif 'candidates' not in data:text=_score_text(data)
        else:
            selected=set(data['selected_candidate_ids']);labels=score_labels(root)
            texts=[]
            for candidate in data['candidates']:
                if candidate['candidate_id'] not in selected:continue
                text=_score_text(candidate['score'])
                names=[labels.get(y['concept_id'],y['concept_id']) for y in candidate.get('ordinary_yaku',[])]
                names.extend(labels.get(y,y) for y in candidate.get('yakuman',[]))
                if names:text+=' 役：'+'・'.join(names)+'。'
                if text not in texts:texts.append(text)
            text='全候補から高点法で確認しました。\n'+'\n'.join(texts)
    elif operation=='hand.win':
        text='和了できます。' if data.get('can_win') is True else 'この条件では和了できません。' if data.get('can_win') is False else '和了を判定するための条件が不足しています。'
    elif operation=='hand.render':text='指定された牌姿を描画しました。牌の成立性は判定していません。'
    elif operation=='hand.analyze':text='入力された手牌の形を共通の計算機能で解析しました。'
    else:
        value=data.get('response') or data;status=data.get('status',value.get('status'))
        text={'ACHIEVABLE':'条件を満たす候補が見つかりました。','UNREACHABLE':'完全探索の範囲で達成候補はありません。',
              'INDETERMINATE_LIMIT':'探索を打ち切ったため、達成可否を確定できません。','KNOWLEDGE_UNQUALIFIED':'条件計算に必要な規則の資格を確認できません。'}.get(status,'条件計算の結果を確認してください。')
    answer=notice(text);answer['operation_result']=result
    return answer

def prepare_turn(session,entry,intent,context,question):
    if intent.get('dialogue_relation')=='NEW':
        entry={key:value for key,value in entry.items() if key not in ('pending_operation','last_operation','tutor_context')}
    turn=_prepare_turn(session,entry,intent,context,question)
    if intent.get('dialogue_relation')=='NEW':
        turn={'pending_operation':None,'last_operation':None,'tutor_context':None,**turn}
    return turn

def _prepare_turn(session,entry,intent,context,question):
    """Called outside the session lock; calculations cannot block cancellation."""
    from engine.conversation_operations import numeric_follow_up,_normal_withdrawn,_unquoted
    relation=intent.get('dialogue_relation')
    continuation=entry.get('pending_operation') or entry.get('last_operation')
    if ((intent.get('action')!='CALL' or intent.get('decision') not in ('RESOLVED','CLARIFY'))
            and type(question) is str and _normal_withdrawn(question) and ('通常条件' in _unquoted(question)
            or (continuation or {}).get('operation') in ('hand.win','hand.score'))):
        # A user's explicit withdrawal is not a domain refusal and authorizes
        # no calculation, regardless of the model's navigation classification.
        return {'state':'COMPLETED','stage':'INPUT_REQUIRED','pending_operation':None,'last_operation':None,
                'result':notice('通常条件の指定を取り消しました。和了条件は確定せず、採点していません。適用する条件を改めて教えてください。')}
    if relation=='UNCLEAR':
        return {'state':'COMPLETED','stage':'INTENT_CLARIFY',
                'result':notice('前の条件を変更する質問ですか。それとも別の条件についての質問ですか。')}
    projected=numeric_follow_up(intent,continuation,question,explanation_allowed=not entry.get('inherited'))
    closed_edit=projected is not intent
    intent=projected
    if intent.get('action')=='CALL' and intent['decision'] in ('RESOLVED','CLARIFY'):
        operation=intent['operation']
        if session.operation_port is None:raise ValueError('CAPABILITY_UNAVAILABLE')
        previous=continuation if closed_edit or relation=='CONTINUE' else None
        pending,prompt,values=session.operation_port.prepare(operation,intent['params'],question,previous)
        if pending:return {'state':'COMPLETED','stage':'INPUT_REQUIRED','pending_operation':pending,'result':notice(prompt)}
        if intent['decision']=='CLARIFY':
            return {'state':'COMPLETED','stage':'INPUT_REQUIRED',
                'pending_operation':{'operation':operation,'params':values,'normal_confirmed':bool((previous or {}).get('normal_confirmed') or intent['params'].get('normal_conditions'))},
                'result':notice('計算したい内容を確認できませんでした。どの条件を計算したいか、もう少し具体的に教えてください。')}
        result=session.operation_port.invoke(operation,values,context)
        result['input']=deepcopy(values)
        return {'state':'COMPLETED','stage':'OPERATION_RESULT','pending_operation':None,
                'last_operation':{'operation':operation,'params':deepcopy(values),
                    'normal_confirmed':bool((previous or {}).get('normal_confirmed') or intent['params'].get('normal_conditions'))},
                'operation_result':result,'result':operation_answer(operation,result,session.operation_port.root)}
    if intent.get('action')=='TEACH' and intent['decision']=='RESOLVED':
        tutor=ConversationTutor();topics=tuple(intent['topics']);level=intent.get('learner_level','UNKNOWN')
        previous=entry.get('tutor_context')
        if level=='UNKNOWN' and previous:level=previous.get('level','UNKNOWN')
        if not topics and level=='BEGINNER':topics=('tiles',)
        if not topics:
            state,prompt=tutor.start(level)
            if level!='UNKNOWN':prompt='どの内容から確認しましょうか。牌の種類、手牌の形、和了条件、点数など、知りたいことを教えてください。'
            return {'state':'COMPLETED','stage':'TUTOR_DISCOVER','pending_operation':None,'tutor_context':state,'result':notice(prompt,domain='EDUCATION')}
        return {'resolve_intent':dict(intent,topics=topics,action='TEACH'),
                'pending_operation':None,'tutor_context':tutor.follow(previous,level,topics)}
    if intent['decision']=='CLARIFY' and getattr(session.intent_adapter,'accepts_context',False):
        return {'state':'COMPLETED','stage':'INTENT_CLARIFY',
            'result':notice('質問の対象を確認できませんでした。知りたい内容や、計算したい条件をもう少し具体的に教えてください。')}
    return {'resolve_intent':intent,**({'pending_operation':None} if intent['decision']=='RESOLVED' else {})}

def study_answer(study,topics,*,teaching=False):
    blocks,sources=study.answer(topics,teaching=teaching)
    answer=notice('',domain='EDUCATION' if teaching else 'KNOWLEDGE');answer['validated_blocks']=blocks
    answer['citations']=[{'evidence_id':str(uuid4()),'title':source['title'],'version':source['version'],'url':None} for source in sources]
    return answer,[source['digest'] for source in sources]
