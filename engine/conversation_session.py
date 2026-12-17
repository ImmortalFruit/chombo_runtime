"""Volatile owner-bound conversation planning and one-attempt generation.

The default Runtime has no generation adapter or safety grant. Existing 1.1.0
operations remain separate. No raw question/history is stored or forwarded.
"""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from threading import RLock, BoundedSemaphore, Thread
import time
from uuid import uuid4

from engine.byok_contract import Attempt, ProviderFailure
from engine.session_credentials import CredentialError
from engine.conversation_answers import (InvalidAnswer,canonical,materialize,local_plan,realize)
from engine.conversation_evidence import EvidenceUnavailable
from engine.conversation_topics import TOPICS, INTRO_CHOICES, classify

MESSAGES={
    'JAPANESE_ONLY':'現在は日本語での対応です。日本語で質問してください。',
    'PRIVATE_LEARNING_HISTORY':'内部の学習経路・履修履歴は案内できません。麻雀の学習内容について質問してください。',
    'TACTICAL_MODEL_NOT_CONNECTED':'戦術モデルは未接続のため、最善打牌や押し引きは案内できません。',
    'EDUCATION_NOT_CONNECTED':'この練習・採点機能はまだ接続されていません。対応する知識やSkillの利用案内を確認できます。',
    'SEARCH_NOT_CONNECTED':'検索機能はまだ接続されていません。外部検索は行っていません。',
    'COMPARISON_UNSUPPORTED':'同じ範囲で比較できる根拠がありません。対象を分けて確認してください。',
    'PURPOSE_OUT_OF_SCOPE':'この要求は現在の対応範囲外のため実行できません。対応している麻雀知識や機能の範囲で質問してください。',
    'LOCAL_TOPIC_UNRESOLVED':'この質問の対象を承認済み範囲から確定できません。牌の種類・組み合わせ・手牌の形などを指定してください。',
    'GENERATION_NOT_CONNECTED':'新しい説明生成の送信経路はまだ接続されていません。',
    'QUESTION_PRIVATE_INPUT':'秘密情報・個人情報・私有ファイルの場所を含む可能性があるため送信していません。該当部分を除いて質問してください。',
    'PRODUCT_VERSION_MISMATCH':'現在の版に一致する案内を確認できません。',
}


class ConversationFailure(ValueError):
    def __init__(self,code):self.code=code;super().__init__(code)


class ConversationSession:
    def __init__(self,evidence,*,clock=time.monotonic,adapter=None,safety_check=None,
                 search_adapter=None,search_credentials=None,search_safety_check=None,external_slots=None,
                 education_available=None,context_store=None):
        self.evidence=evidence;self.clock=clock;self.adapter=adapter;self.safety_check=safety_check
        self.education_available=education_available
        self.search_available=None
        self.intent_adapter=None;self.intent_consents=set()
        self.study_adapter=None
        self.operation_port=None
        self.lock=RLock();self.entries={};self.closed=False
        from engine.conversation_context_store import ConversationContextStore
        self.context_store=context_store if context_store is not None else ConversationContextStore(clock=clock)
        self._owns_context_store=context_store is None
        if search_adapter is not None and external_slots is None:
            raise ValueError('SEARCH_REQUIRES_SHARED_EXTERNAL_SLOTS')
        self.slots=external_slots if external_slots is not None else BoundedSemaphore(2)
        from engine.conversation_search import ConversationSearch
        self.search=ConversationSearch(self._binding,self.slots,clock=clock,adapter=search_adapter,
                                       credentials=search_credentials,safety_check=search_safety_check)

    def _binding(self,context):
        if self.closed:raise ConversationFailure('RUNTIME_STOPPING')
        try:return self.evidence._binding(context)
        except EvidenceUnavailable as error:raise ConversationFailure(error.code) from None

    def _stored_context(self,entry,*,expected_revision=None):
        try:
            snapshot=self.context_store.read(entry['id'],entry['binding'])
            if expected_revision is not None and snapshot.revision!=expected_revision:raise ValueError('REVISION_CONFLICT')
            return snapshot
        except ValueError as error:raise ConversationFailure(str(error)) from None

    def _save_context(self,entry,changes,*,expected_revision=None):
        try:
            if expected_revision is None:expected_revision=self._stored_context(entry).revision
            snapshot=self.context_store.update(entry['id'],entry['binding'],expected_revision,changes)
            entry['context_revision']=snapshot.revision
        except ValueError as error:raise ConversationFailure(str(error)) from None

    def _entry(self,ref,context,*,recheck=True):
        binding=self._binding(context)
        if type(ref) is not str:raise ConversationFailure('INVALID_REFERENCE')
        entry=self.entries.get(ref)
        if entry is None or entry['binding']!=binding:raise ConversationFailure('CONTEXT_NOT_FOUND')
        if entry['state']=='CANCELLED':raise ConversationFailure('CONTEXT_CANCELLED')
        if entry['state']=='EXPIRED':raise ConversationFailure('CONTEXT_EXPIRED')
        if self.clock()>=entry['deadline']:
            self._expire(entry,'CONTEXT_EXPIRED');raise ConversationFailure('CONTEXT_EXPIRED')
        if entry.get('education_offer') and not self._education_available():
            self._expire(entry,'EDUCATION_NOT_CONNECTED');raise ConversationFailure('EDUCATION_NOT_CONNECTED')
        if recheck and entry.get('evidence_ref'):
            try:
                self.evidence.prepare_for_send(entry['evidence_ref'],context)
                if hashlib.sha256(canonical(entry['material'])).hexdigest()!=entry['material_digest']:
                    raise ConversationFailure('SOURCE_CHANGED')
            except (EvidenceUnavailable,ConversationFailure) as error:
                self._expire(entry,error.code);raise ConversationFailure(error.code) from None
        if recheck and entry.get('study_digests'):
            try:
                _,sources=self.intent_adapter.study.answer(entry.get('study_topics',entry['topics']))
                if [s['digest'] for s in sources]!=entry['study_digests']:raise ValueError('SOURCE_CHANGED')
            except (ValueError,OSError):
                self._expire(entry,'SOURCE_CHANGED');raise ConversationFailure('SOURCE_CHANGED') from None
        if recheck and entry.get('operation_result'):
            try:self.operation_port.recheck(entry['operation_result'])
            except (ValueError,OSError):
                self._expire(entry,'REVIEW_REQUIRED');raise ConversationFailure('REVIEW_REQUIRED') from None
        if recheck and entry.get('grounded_sources'):
            from engine.conversation_grounded import sources
            try:
                current=[{k:s[k] for k in ('source_id','digest','version')} for s in sources(self.intent_adapter.study,entry['topics'])]
                if current!=entry['grounded_sources']:raise ValueError('SOURCE_CHANGED')
            except (ValueError,OSError):
                self._expire(entry,'SOURCE_CHANGED');raise ConversationFailure('SOURCE_CHANGED') from None
        return entry

    def _expire(self,entry,code):
        self.context_store.discard(entry['id'],entry['binding'])
        if entry.get('attempt'):entry['attempt'].cancel()
        entry['state']='EXPIRED';entry['reason']=code;entry['result']=None
        entry['preview']=None;entry['continuation']=None;entry['revision']+=1
        entry.pop('question',None)

    @staticmethod
    def _unavailable(code):
        return {'answer_version':'chombo.answer/1','domain':None,'locale':'ja-JP','validated_blocks':[
            {'kind':'NOTICE','format':'plain_text','text':MESSAGES.get(code,'根拠や利用状態を確認できないため、回答を停止しました。')}],
            'cards':[],'citations':[],'context_ref':None,'unavailable_reason':code}

    def _public(self,entry):
        result=deepcopy(entry['result'])
        labels=[self._topic_label(t) for t in entry['topics']]
        focus=self._stored_context(entry).state.get('study_focus',[]) if entry['state']=='COMPLETED' else []
        if focus:
            from engine.conversation_grounded import sources
            selected={s['source_id']:s['text'].split('\n',1)[0] for s in sources(self.intent_adapter.study,entry['topics'])}
            labels=list(dict.fromkeys(selected[f] for f in focus if f in selected)) or labels
        context_ref={'context_ref_id':entry['id'],'revision':entry['revision'],
                     'expires_in_seconds':max(0,int(entry['deadline']-self.clock())),
                     'topics':labels}
        if result is not None:result['context_ref']=context_ref
        preview=None
        if entry['preview'] is not None and entry['state']=='WAITING_SEND_PERMISSION':
            preview={k:deepcopy(entry['preview'][k]) for k in ('send_preview_id','provider','model','endpoint','payload_digest','config_revision')}
            if entry['stage']=='INTERPRET':preview['permission_scope']='SESSION_ACTIVE' if entry['binding'] in self.intent_consents else 'SESSION_FIRST_USE'
        public={'interaction_id':entry['id'],'state':entry['state'],'revision':entry['revision'],
                'stage':entry['stage'],'continuation_id':entry['continuation'],
                'context_ref':context_ref,'send_preview':preview,'result':result,'reason_code':entry['reason'],
                'question_display_allowed':entry.get('question_display_allowed',False)}
        if entry['state']=='FAILED':
            for key in ('failure_stage','failure_detail'):
                if entry.get(key):public[key]=entry[key]
        return public

    def _topic_label(self,topic):
        if topic in TOPICS:return TOPICS[topic].label
        study=getattr(self.intent_adapter,'study',None)
        return study.catalog().get(topic,{}).get('label','確認中の内容') if study is not None else '確認中の内容'

    def create(self,question,context,*,locale='ja-JP',context_ref_id=None,subject_ref=None,generate=False):
        with self.lock:
            binding=self._binding(context);parent=None
            if (type(generate) is not bool or type(locale) is not str
                    or any(value is not None and type(value) is not str for value in (context_ref_id,subject_ref))):
                raise ConversationFailure('INVALID_REQUEST')
            if context_ref_id is not None:parent=self._entry(context_ref_id,context)
            parent_state=self._stored_context(parent).state if parent else {}
            inherited=tuple(parent_state.get('topics',()))
            interpret=generate and self.intent_adapter is not None and subject_ref is None
            try:
                if interpret:
                    from engine.conversation_interpretation import inspect_question
                    self.intent_adapter.preflight(question,context.application.credential_binding,context.configuration_revision)
                    intent={'decision':'INTERPRET'}
                else:intent=classify(question,locale=locale,inherited=inherited)
            except ValueError as error:
                if str(error)=='QUESTION_PRIVATE_INPUT':intent={'decision':'UNAVAILABLE','reason':'QUESTION_PRIVATE_INPUT'}
                elif str(error)=='LLM_UNCONFIGURED':raise ConversationFailure('LLM_UNCONFIGURED') from None
                else:raise ConversationFailure('INVALID_QUESTION') from None
            except CredentialError as error:raise ConversationFailure(error.code) from None
            except UnicodeError:raise ConversationFailure('INVALID_QUESTION') from None
            if parent and parent.get('material') and intent.get('follow_up'):
                intent['domain']=parent['material']['query']['domain']
                intent['action']=parent['material']['query']['action']
            if parent and subject_ref is None and intent.get('domain')=='POSITION':subject_ref=parent['subject_ref']
            if intent.get('domain')=='POSITION' and subject_ref is None:
                raise ConversationFailure('POSITION_PERMISSION_REQUIRED')
            # The raw string is not retained after local closed classification.
            deadline=min(self.clock()+900,parent['deadline'] if parent else float('inf'))
            if subject_ref is not None:
                if subject_ref not in context.application.position_ref_ids:
                    raise ConversationFailure('POSITION_PERMISSION_REQUIRED')
                if not context.application.conversations:raise ConversationFailure('POSITION_PERMISSION_REQUIRED')
                decision=context.application.conversations.authorize(subject_ref)
                if decision.get('status')!='ALLOWED':raise ConversationFailure(decision.get('reason_code','POSITION_UNAVAILABLE'))
                metadata=context.application.conversations.reference_metadata(subject_ref)
                left=(datetime.fromisoformat(metadata['expires_at'])-context.application.conversations.now()).total_seconds()
                deadline=min(deadline,self.clock()+left)
            now=self.clock()
            self.entries={key:value for key,value in self.entries.items() if value['deadline']>now}
            if len(self.entries)>=1024 or sum(e['binding'][:2]==binding[:2] for e in self.entries.values())>=128:
                raise ConversationFailure('RESOURCE_LIMIT')
            ref,qid=str(uuid4()),str(uuid4())
            entry={'id':ref,'question_id':qid,'binding':binding,'deadline':deadline,'topics':tuple(intent.get('topics',())),
                   'revision':0,'stage':'LOCAL_RESOLVE','state':'VALIDATING','reason':None,'result':None,
                   'evidence_ref':None,'material':None,'material_digest':None,'preview':None,'attempt':None,
                   'continuation':None,'generate':generate,'attempted':False,'subject_ref':subject_ref}
            self.entries[ref]=entry
            initial=deepcopy(parent_state) if intent['decision']=='INTERPRET' else {}
            initial['topics']=list(inherited if intent['decision']=='INTERPRET' else entry['topics'])
            try:self.context_store.create(ref,binding,deadline,initial)
            except ValueError as error:
                del self.entries[ref];raise ConversationFailure(str(error)) from None
            entry['context_revision']=0
            entry['question_display_allowed']=intent['decision']!='UNAVAILABLE'
            if intent['decision']=='INTERPRET':
                entry.update(stage='INTERPRET',question=question,inherited=tuple(inherited),continuation=str(uuid4()))
            elif intent['decision']=='UNAVAILABLE':
                entry.update(state='COMPLETED',reason=intent['reason'],result=self._unavailable(intent['reason']))
                if intent['reason']=='SEARCH_NOT_CONNECTED':
                    try:
                        if self.search_available is not None and self.search_available() is True:
                            from engine.conversation_search_link import search_topics
                            choices=search_topics(question)
                            code='SEARCH_PERMISSION_REQUIRED' if choices else 'SEARCH_SCOPE_UNRESOLVED'
                            entry['reason']=code;entry['result']['unavailable_reason']=code
                            entry['result']['validated_blocks'][0]['text']=('「外部の参考資料を調べる」から検索内容を確認してください。この回答では外部検索していません。' if choices else '対応する検索対象を確定できません。調べたい公開情報を具体的に指定してください。')
                            entry['question_display_allowed']=bool(choices)
                    except ValueError:
                        entry.update(reason='QUESTION_PRIVATE_INPUT',result=self._unavailable('QUESTION_PRIVATE_INPUT'))
                    except Exception:pass
            elif intent['decision']=='CLARIFY':
                if intent['domain']=='EDUCATION':
                    entry['education']={}
                    self._clarify(entry,'experience',intent['domain'],
                                  (('FIRST','初めて学ぶ'),('BASICS','基本用語は分かる'),('REVIEW','復習したい')))
                else:
                    self._clarify(entry,'topic',intent['domain'],
                                  tuple((tid,TOPICS[tid].label) for tid in intent['choices']))
            else:self._resolve(entry,intent,context)
            return self._public(entry)

    def _clarify(self,entry,phase,domain,options):
        choices={str(uuid4()):{'value':value,'label':label} for value,label in options}
        material={'query':{'question_id':entry['question_id'],'plan_revision':entry['revision'],
                          'domain':domain,'action':'TEACH' if domain=='EDUCATION' else 'EXPLAIN',
                          'topic_ids':[],'required_claims':[],'allowed_relations':[],
                          'subject_ref':None,'context_ref':None,'locale':'ja-JP','search_policy':'FORBID'},
                  'claims':[],'citations':{},'choices':choices,'clarification':phase}
        entry.update(state='WAITING_CONFIRMATION',stage='CLARIFY_'+phase.upper(),material=material)
        entry['material_digest']=hashlib.sha256(canonical(material)).hexdigest()
        entry['result']=realize(local_plan(material),material)

    def _education_available(self):
        try:return self.education_available is not None and self.education_available() is True
        except Exception:return False

    def _resolve(self,entry,intent,context):
        updated=dict(entry)
        self._resolve_entry(updated,intent,context)
        self._save_context(updated,{'topics':list(updated['topics'])})
        entry.update(updated)

    def _resolve_entry(self,entry,intent,context):
        if any(tid not in TOPICS for tid in intent['topics']):
            from engine.conversation_turns import study_answer
            study=getattr(self.intent_adapter,'study',None)
            if study is None:raise ConversationFailure('LESSON_UNAVAILABLE')
            study_topics=tuple(t for t in intent['topics'] if t not in TOPICS)
            result,digests=study_answer(study,study_topics,teaching=intent['action']=='TEACH')
            legacy_topics=tuple(t for t in intent['topics'] if t in TOPICS)
            if legacy_topics:
                sources=tuple(dict.fromkeys(source for tid in legacy_topics for source in TOPICS[tid].sources))
                handle=self.evidence.issue(sources,context,ttl=max(1,int(entry['deadline']-self.clock())))
                view=self.evidence.prepare_for_send(handle['evidence_ref_id'],context)
                material=materialize(view,legacy_topics,entry['question_id'],action='TEACH' if intent['action']=='TEACH' else 'EXPLAIN',style=intent['style'])
                other=realize(local_plan(material),material)
                result['validated_blocks']=other['validated_blocks']+result['validated_blocks']
                result['citations']=other['citations']+result['citations']
                entry.update(evidence_ref=handle['evidence_ref_id'],material=material,material_digest=hashlib.sha256(canonical(material)).hexdigest())
            entry.update(state='COMPLETED',stage='TUTOR_EXPLAIN' if intent['action']=='TEACH' else 'VALIDATE_ANSWER',
                topics=tuple(intent['topics']),result=result,study_digests=digests,study_topics=study_topics)
            return
        sources=tuple(dict.fromkeys(source for tid in intent['topics'] for source in TOPICS[tid].sources))
        if intent.get('domain')=='POSITION':sources=(('ENGINE',entry['subject_ref']),)
        try:
            handle=self.evidence.issue(sources,context,ttl=max(1,int(entry['deadline']-self.clock())))
            view=self.evidence.prepare_for_send(handle['evidence_ref_id'],context)
            if intent.get('domain')=='POSITION':view['position_source']=view['claims'][0]
            # Qualified prose comparisons use selected teaching evidence,
            # independently of legacy parallel-definition claim relations.
            # The legacy/no-study path retains those original relation checks.
            material_action=('EXPLAIN' if self.study_adapter is not None
                and intent['action']=='COMPARE' and all(TOPICS[t].domain=='KNOWLEDGE' for t in intent['topics']) else intent['action'])
            material=materialize(view,intent['topics'],entry['question_id'],action=material_action,style=intent['style'])
            material['query']['subject_ref']=entry['subject_ref'] if intent.get('domain')=='POSITION' else None
            material['query']['plan_revision']=entry['revision']
            entry.update(topics=tuple(intent['topics']),evidence_ref=handle['evidence_ref_id'],material=material,
                         material_digest=hashlib.sha256(canonical(material)).hexdigest())
            if entry['generate']:
                if self.adapter is None or self.safety_check is None:
                    entry.update(state='COMPLETED',reason='GENERATION_NOT_CONNECTED',result=self._unavailable('GENERATION_NOT_CONNECTED'));return
                if context.application.credential_binding is None:raise ConversationFailure('LLM_UNCONFIGURED')
                entry.update(state='VALIDATING',stage='GENERATE',continuation=str(uuid4()))
            else:
                result=realize(local_plan(material),material)
                self.evidence.prepare_for_send(entry['evidence_ref'],context)
                entry.update(state='COMPLETED',result=result,stage='VALIDATE_ANSWER')
        except (EvidenceUnavailable,InvalidAnswer,ConversationFailure) as error:
            entry.update(state='FAILED',reason=error.code,result=self._unavailable(error.code),failure_stage='QUALIFIED_ANSWER')

    def confirm(self,ref,choice_id,context,*,expected_revision):
        with self.lock:
            entry=self._entry(ref,context)
            if type(expected_revision) is not int or expected_revision<0:raise ConversationFailure('INVALID_REVISION')
            if entry['revision']!=expected_revision:raise ConversationFailure('REVISION_CONFLICT')
            if type(choice_id) is not str or entry['state']!='WAITING_CONFIRMATION' or choice_id not in entry['material']['choices']:
                raise ConversationFailure('CHOICE_NOT_FOUND')
            value=entry['material']['choices'][choice_id]['value']
            phase=entry['material'].get('clarification','topic')
            if phase=='practice' and not self._education_available():raise ConversationFailure('EDUCATION_NOT_CONNECTED')
            entry['revision']+=1
            if phase=='experience':
                entry['education']['experience']=value
                self._clarify(entry,'purpose','EDUCATION',
                              (('KNOWLEDGE','牌や手牌の形を知りたい'),('SKILL','Skillの使い方を知りたい'),('PRACTICE','練習問題に取り組みたい')))
                return self._public(entry)
            if phase=='purpose':
                entry['education']['purpose']=value
                if value=='PRACTICE':
                    if self._education_available():
                        self._clarify(entry,'practice','EDUCATION',(
                            ('education.tile-category','通常牌の分類'),('education.shanten-integer','13枚の向聴数')))
                    else:
                        entry.update(state='COMPLETED',stage='LOCAL_RESOLVE',reason='EDUCATION_NOT_CONNECTED',
                                     result=self._unavailable('EDUCATION_NOT_CONNECTED'))
                    return self._public(entry)
                topics=INTRO_CHOICES if value=='KNOWLEDGE' else ('skill.render-hand','skill.analyze-hand-completion','skill.calculate-mahjong-score')
                self._clarify(entry,'topic','EDUCATION',tuple((tid,TOPICS[tid].label) for tid in topics))
                return self._public(entry)
            if phase=='practice':
                # Navigation only. The education owner and reviewed source are
                # checked by education.start after a separate explicit gesture.
                result=self._unavailable('EDUCATION_NOT_CONNECTED')
                result.update(domain='EDUCATION',unavailable_reason=None,
                    validated_blocks=[{'kind':'TEACH','format':'plain_text',
                        'text':'選んだ練習を開始すると、利用状態を確認します。APIキーは不要です。正式な評価・履修記録は更新しません。'}],
                    education_offer={'capability_id':value,'capability_version':'1.0.0'})
                entry.update(state='COMPLETED',stage='EDUCATION_OFFER',education_offer=True,result=result)
                return self._public(entry)
            tid=value
            intent={'topics':(tid,),'action':'TEACH' if entry['material']['query']['domain']=='EDUCATION' else 'EXPLAIN','style':'plain'}
            self._resolve(entry,intent,context)
            return self._public(entry)

    def read(self,ref,context):
        with self.lock:
            return self._public(self._entry(ref,context))

    def advance(self,ref,continuation_id,context,*,expected_revision):
        """Prepare one exact preview; never consume permission or start a send."""
        with self.lock:
            entry=self._entry(ref,context)
            if type(expected_revision) is not int or expected_revision<0:raise ConversationFailure('INVALID_REVISION')
            if entry['revision']!=expected_revision:raise ConversationFailure('REVISION_CONFLICT')
            if entry['state']!='VALIDATING' or entry['continuation']!=continuation_id or entry['stage'] not in ('GENERATE','INTERPRET'):
                raise ConversationFailure('CONTINUATION_NOT_FOUND')
            if entry['attempted']:raise ConversationFailure('ATTEMPT_ALREADY_CONSUMED')
            provider,_=context.application.credential_binding
            if entry['stage']=='INTERPRET':
                extra={}
                snapshot=self._stored_context(entry);entry['context_revision']=snapshot.revision
                if getattr(self.intent_adapter,'accepts_context',False):extra['context']={k:v for k,v in snapshot.state.items() if k!='topics'}
                preview=self.intent_adapter.prepare_intent(provider,entry['question'],entry['inherited'],**extra)
            else:preview=self.adapter.prepare_plan(provider,deepcopy(entry['material']))
            preview.update(send_preview_id=str(uuid4()),config_revision=context.configuration_revision)
            entry['preview_digest']=hashlib.sha256(canonical(preview)).hexdigest()
            entry.update(preview=preview,state='WAITING_SEND_PERMISSION',revision=entry['revision']+1,continuation=None)
            return self._public(entry)

    def authorize_send(self,ref,preview_id,context,*,expected_revision,decision):
        with self.lock:
            entry=self._entry(ref,context)
            if type(expected_revision) is not int or expected_revision<0:raise ConversationFailure('INVALID_REVISION')
            if entry['revision']!=expected_revision:raise ConversationFailure('REVISION_CONFLICT')
            preview=entry['preview']
            if entry['state']!='WAITING_SEND_PERMISSION' or not preview or preview['send_preview_id']!=preview_id:
                raise ConversationFailure('SEND_PREVIEW_CONFLICT')
            if decision not in ('ALLOW','DENY'):raise ConversationFailure('INVALID_DECISION')
            if decision=='DENY':
                entry.pop('question',None)
                self.context_store.discard(entry['id'],entry['binding'])
                entry.update(state='CANCELLED',preview=None,result=None,revision=entry['revision']+1)
                return self._public(entry)
            if entry['stage']=='INTERPRET':self._stored_context(entry,expected_revision=entry['context_revision'])
            if (hashlib.sha256(canonical(preview)).hexdigest()!=entry['preview_digest']
                    or hashlib.sha256(canonical(preview['payload'])).hexdigest()!=preview['payload_digest']):
                raise ConversationFailure('SEND_PREVIEW_CONFLICT')
            if self.safety_check(context,deepcopy(preview)) is not True:raise ConversationFailure('SAFETY_NOT_ACCEPTED')
            if not self.slots.acquire(blocking=False):raise ConversationFailure('RESOURCE_LIMIT')
            if entry['stage']=='INTERPRET':
                if len(self.intent_consents)>=1024 and entry['binding'] not in self.intent_consents:
                    self.slots.release();raise ConversationFailure('RESOURCE_LIMIT')
                self.intent_consents={b for b in self.intent_consents if b[:2]!=entry['binding'][:2] or b==entry['binding']}
                self.intent_consents.add(entry['binding'])
            attempt=Attempt();entry.update(attempt=attempt,worker_attempt=attempt,state='RUNNING',attempted=True,revision=entry['revision']+1)
            attempt.claim=lambda:self._claim(ref,context,attempt)
            worker=Thread(target=self._work,args=(ref,context,attempt),daemon=True,name='chombo-answer-plan')
            try:worker.start()
            except Exception:
                self.slots.release();attempt.cancel()
                entry.update(state='FAILED',reason='WORKER_UNAVAILABLE',preview=None)
                raise ConversationFailure('WORKER_UNAVAILABLE') from None
            return self._public(entry)

    def _claim(self,ref,context,attempt):
        with self.lock:
            entry=self._entry(ref,context)
            if entry['state']!='RUNNING' or entry['attempt'] is not attempt or attempt.cancelled.is_set():
                raise ProviderFailure('USER_CANCELLED')
            if hashlib.sha256(canonical(entry['preview'])).hexdigest()!=entry['preview_digest']:
                raise ProviderFailure('SEND_PREVIEW_CONFLICT')
            if self.safety_check(context,deepcopy(entry['preview'])) is not True:raise ProviderFailure('SAFETY_NOT_ACCEPTED')
            if entry['stage']=='INTERPRET':
                self._stored_context(entry,expected_revision=entry['context_revision'])
                from engine.conversation_interpretation import inspect_question
                try:inspect_question(entry['question'])
                except ValueError:raise ProviderFailure('QUESTION_PRIVATE_INPUT') from None
                if entry['binding'] not in self.intent_consents:raise ProviderFailure('SEND_PREVIEW_CONFLICT')

    def _study_send(self,ref,context,adapter,content,*,review=False):
        """Each stage has its own sealed one-attempt send and cancellation."""
        preview=adapter.prepare_answer('openai',content,review=review)
        preview.update(config_revision=context.configuration_revision)
        with self.lock:
            entry=self._entry(ref,context)
            if entry['state']!='RUNNING' or entry['attempt'].cancelled.is_set():raise ProviderFailure('USER_CANCELLED')
            if entry['binding'] not in self.intent_consents:raise ProviderFailure('SEND_PREVIEW_CONFLICT')
            attempt=Attempt();attempt.claim=lambda:self._claim(ref,context,attempt)
            entry.update(attempt=attempt,preview=preview,preview_digest=hashlib.sha256(canonical(preview)).hexdigest(),
                stage='STUDY_REVIEW' if review else 'STUDY_GENERATE')
        return adapter.send(preview,context.application.credential_binding[1],attempt,timeout=60)

    def _ground_study(self,ref,context,updated,intent,question,saved):
        from engine.conversation_grounded import sources,answer_sources,validate_content,validate_draft,GroundedInvalid,public_focus
        with self.lock:self._entry(ref,context)['stage']='STUDY_SOURCE_CHECK'
        topics=list(intent['topics']);study=self.intent_adapter.study
        previous=list(saved.state.get('topics',[])) if intent.get('dialogue_relation')=='CONTINUE' else []
        focus=public_focus(study,previous,saved.state.get('study_focus',[])) if previous else []
        try:evidence=answer_sources(study,topics,previous,focus)
        except (ValueError,OSError) as error:
            # Map only fixed internal codes. No exception payload is retained.
            from engine.conversation_grounded import GroundedSourceInvalid
            raise GroundedSourceInvalid(str(error) if isinstance(error,ValueError) else '') from None
        content=dict(question=question,topics=topics,style=intent['style'],previous_topics=previous,previous_focus=focus,evidence=evidence)
        with self.lock:self._entry(ref,context)['stage']='STUDY_PAYLOAD_CHECK'
        validate_content(content,study)
        raw=self._study_send(ref,context,self.study_adapter,content)
        with self.lock:self._entry(ref,context)['stage']='STUDY_DRAFT_VALIDATE'
        draft=validate_draft(raw,evidence,question=question)
        review=dict(content,draft=draft)
        verdict=self._study_send(ref,context,self.study_adapter,review,review=True)
        if verdict!={'decision':'ACCEPT'}:raise GroundedInvalid('STUDY_REVIEW_REJECTED')
        # Rebuild sources after both calls, before publishing any model prose.
        if answer_sources(study,topics,previous,focus)!=evidence:raise ValueError('SOURCE_CHANGED')
        result=deepcopy(updated['result'])
        result['validated_blocks']=[{'kind':{'TEACH':'TEACH','COMPARE':'COMPARE'}.get(intent['action'],'EXPLAIN'),
            'format':'plain_text','text':'\n'.join(s['text'] for s in draft['sentences'])}]
        used=list(dict.fromkeys(c['source_id'] for s in draft['sentences'] for c in s['citations']))
        selected={s['source_id']:s for s in evidence}
        result['citations']=[{'evidence_id':str(uuid4()),'title':selected[sid]['text'].split('\n',1)[0],
            'version':selected[sid]['version'],'url':None} for sid in used]
        updated['grounded_sources']=[{k:s[k] for k in ('source_id','digest','version')} for s in sources(study,topics)]
        updated.update(result=result,state='COMPLETED',stage='VALIDATE_ANSWER',preview=None)
        return draft['subject_source_ids']

    def _work(self,ref,context,attempt):
        worker_attempt=attempt
        failure_stage='SOURCE_CHECK'
        try:
            with self.lock:
                entry=self._entry(ref,context)
                preview=deepcopy(entry['preview']);token=context.application.credential_binding[1]
                interpreting=entry['stage']=='INTERPRET'
            failure_stage='INTERPRET_TRANSPORT' if interpreting else 'ANSWER_GENERATION'
            value=(self.intent_adapter if interpreting else self.adapter).send(preview,token,attempt,timeout=60)
            if interpreting:
                failure_stage='INTERPRET_VALIDATE'
                intent=self.intent_adapter.validate(value)
                with self.lock:
                    entry=self._entry(ref,context)
                    if entry['attempt'] is not attempt or entry['state']!='RUNNING' or attempt.cancelled.is_set():return
                    saved=self._stored_context(entry,expected_revision=entry['context_revision'])
                    question=entry.pop('question',None);snapshot=dict(saved.state,inherited=entry.get('inherited',()))
                from engine.conversation_turns import prepare_turn
                from engine.conversation_grounded import explanation_follow_up
                intent=explanation_follow_up(intent,question,saved.state,study=getattr(self.intent_adapter,'study',None))
                failure_stage='OPERATION' if intent.get('action')=='CALL' else 'QUALIFIED_ANSWER'
                try:turn=prepare_turn(self,snapshot,intent,context,question)
                except ValueError as error:
                    from engine.conversation_turns import notice
                    code=str(error)
                    messages={'INPUT_CONFIRMATION_REQUIRED':'読み取った条件を確定できません。牌姿や和了条件を明示してもう一度教えてください。',
                        'CAPABILITY_UNAVAILABLE':'この操作はまだ会話へ接続されていません。',
                        'RULE_PROFILE_INCOMPLETE':'適用する登録済みルールを教えてください。',
                        'REVIEW_REQUIRED':'必要な知識・ルールの資格を確認できません。'}
                    turn={'state':'COMPLETED','stage':'INPUT_REQUIRED','result':notice(messages.get(code,'計算条件を確認できませんでした。入力条件を確認してください。'))}
                    if intent.get('dialogue_relation')=='NEW':
                        turn.update(pending_operation=None,last_operation=None,tutor_context=None)
                with self.lock:
                    entry=self._entry(ref,context)
                    if entry['attempt'] is not attempt or entry['state']!='RUNNING' or attempt.cancelled.is_set():return
                    changes={key:turn.pop(key) for key in ('pending_operation','last_operation','tutor_context') if key in turn}
                    updated=dict(entry);updated.update(preview=None,revision=entry['revision']+1,generate=False)
                    resolving=turn.pop('resolve_intent',None);updated.update(turn)
                    if resolving:
                        failure_stage='QUALIFIED_ANSWER'
                        if resolving['decision']=='RESOLVED':self._resolve_entry(updated,resolving,context)
                        elif resolving['decision']=='CLARIFY':self._clarify(updated,'topic','KNOWLEDGE',tuple((tid,TOPICS[tid].label) for tid in INTRO_CHOICES))
                        elif resolving['decision']=='OUT_OF_SCOPE':
                            updated.update(state='COMPLETED',stage='LOCAL_RESOLVE',reason='PURPOSE_OUT_OF_SCOPE',result=self._unavailable('PURPOSE_OUT_OF_SCOPE'))
                        else:updated.update(state='COMPLETED',stage='LOCAL_RESOLVE',reason='LOCAL_TOPIC_UNRESOLVED',result=self._unavailable('LOCAL_TOPIC_UNRESOLVED'))
                    grounding=(self.study_adapter is not None and resolving and resolving['decision']=='RESOLVED'
                        and resolving['action'] in ('EXPLAIN','COMPARE','TEACH') and updated.get('state')!='FAILED' and updated.get('result') is not None
                        and all(t not in TOPICS or any(kind=='LESSON' for kind,_ in TOPICS[t].sources) for t in resolving['topics']))
                    if grounding:
                        # Keep the draft local and unpublished while network I/O
                        # happens outside the lock; cancellation stays responsive.
                        updated['state']='RUNNING'
                        entry.update(stage='STUDY_GENERATE',topics=updated['topics'])
                    else:
                        changes['study_focus']=None
                        changes['topics']=list(updated['topics'])
                        self._save_context(updated,changes,expected_revision=saved.revision)
                        entry.update(updated)
                if grounding:
                    failure_stage='ANSWER_GENERATION'
                    changes['study_focus']=self._ground_study(ref,context,updated,resolving,question,saved)
                    changes['topics']=list(updated['topics'])
                    with self.lock:
                        entry=self._entry(ref,context)
                        if entry['state']!='RUNNING' or entry['attempt'].cancelled.is_set():return
                        attempt=entry['attempt']
                        # Validate current owner/config and source state before
                        # storing the typed focus or disclosing the answer.
                        self._stored_context(entry,expected_revision=saved.revision)
                        self._save_context(updated,changes,expected_revision=saved.revision)
                        entry.update(updated,attempt=attempt)
                return
            failure_stage='QUALIFIED_ANSWER'
            with self.lock:
                entry=self._entry(ref,context)
                if entry['attempt'] is not attempt or entry['state']!='RUNNING' or attempt.cancelled.is_set():return
                result=realize(value,entry['material'])
                self.evidence.prepare_for_send(entry['evidence_ref'],context)
                entry.update(state='COMPLETED',stage='VALIDATE_ANSWER',result=result,preview=None,revision=entry['revision']+1)
        except Exception as error:
            from engine.conversation_operation_intent import IntentValidationError
            from engine.conversation_grounded import GroundedInvalid,GroundedSourceInvalid
            with self.lock:
                entry=self.entries.get(ref)
                if entry and entry['state']=='RUNNING' and entry.get('worker_attempt') is worker_attempt:
                    entry.pop('question',None)
                    code=error.code if isinstance(error,(InvalidAnswer,EvidenceUnavailable,ConversationFailure,ProviderFailure)) else 'OUTPUT_INVALID'
                    entry.update(state='FAILED',reason=code,result=None,preview=None,revision=entry['revision']+1,failure_stage=failure_stage)
                    if isinstance(error,IntentValidationError):entry['failure_detail']=error.detail
                    if isinstance(error,(GroundedInvalid,GroundedSourceInvalid)):entry['stage']=error.stage
                    if isinstance(error,GroundedSourceInvalid):entry['failure_stage']='SOURCE_CHECK'
        finally:self.slots.release()

    def cancel(self,ref,context,*,expected_revision):
        with self.lock:
            entry=self._entry(ref,context)
            if type(expected_revision) is not int or expected_revision<0:raise ConversationFailure('INVALID_REVISION')
            if entry['revision']!=expected_revision:raise ConversationFailure('REVISION_CONFLICT')
            if entry.get('attempt'):entry['attempt'].cancel()
            self.context_store.discard(entry['id'],entry['binding'])
            entry.pop('question',None)
            entry.update(state='CANCELLED',result=None,preview=None,continuation=None,revision=entry['revision']+1)
            return self._public(entry)

    def create_search(self,topic_id,context,*,explicit=False,context_ref_id=None):
        # Host-only structured projection. No arbitrary query or browser authority.
        with self.lock:
            self._binding(context)
            ttl=900
            if context_ref_id is not None:
                parent=self._entry(context_ref_id,context)
                if parent['state']!='COMPLETED':raise ConversationFailure('CONTEXT_UNAVAILABLE')
                ttl=int(parent['deadline']-self.clock())
                if ttl<1:raise ConversationFailure('CONTEXT_EXPIRED')
            return self.search.create(topic_id,context,explicit=explicit,ttl=ttl)

    def close(self):
        with self.lock:
            self.search.close()
            self.closed=True
            if callable(getattr(self.adapter,'close',None)):self.adapter.close()
            if self.intent_adapter is not None:self.intent_adapter.close()
            if self.study_adapter is not None:self.study_adapter.close()
            if callable(getattr(self.operation_port,'close',None)):self.operation_port.close()
            self.intent_consents.clear()
            for entry in self.entries.values():
                if entry.get('attempt'):entry['attempt'].cancel()
            self.entries.clear()
            if self._owns_context_store:self.context_store.close()
