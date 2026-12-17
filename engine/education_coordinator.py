"""Volatile local education with private solutions and one-use scoped actions.

No default public route, BYOK dependency, file grants, LLM, search or assessment
writes. A trusted, accepted host and reviewed bank are both required.
"""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import secrets
from threading import RLock, BoundedSemaphore, Thread, Timer
import time
from uuid import uuid4

from engine.application import ApplicationContext
from engine.byok_contract import canonical
from engine.conversation_evidence import EvidenceContext
from engine.education_contract import validate
from engine.education_registry import EducationRegistry, EducationFailure, CATEGORY, SHANTEN

TERMINAL={'COMPLETED','ENDED','EXPIRED'}


def exact_match(expected,value):
    return any(type(item) is type(value) and item==value for item in expected)


@dataclass(frozen=True)
class EducationContext:
    owner_token:str
    instance_id:str


class EducationCoordinator:
    OWNER_LIMIT=128
    SESSION_LIMIT=64
    PRIVATE_LIMIT=256*1024
    TOTAL_LIMIT=16*1024*1024
    REQUEST_LIMIT=1024
    OWNER_REQUEST_LIMIT=128

    def __init__(self,root,instance_id,*,clock=time.monotonic,safety_check=None,registry=None,enabled=False):
        self.instance=instance_id;self.clock=clock;self.epoch=time.time()-clock()
        self.safety_check=safety_check;self.enabled=enabled;self.lock=RLock();self.closed=False
        self.owners={};self.sessions={};self.requests={};self.slots=BoundedSemaphore(2)
        self.owns_registry=registry is None
        self.registry=EducationRegistry(root,instance_id,authorize=self._source_authorized) if registry is None else registry

    def _accepted(self):
        try:return not self.closed and self.enabled is True and self.safety_check is not None and self.safety_check() is True
        except Exception:return False

    def _source_authorized(self,context):
        return (self._accepted() and context.instance_id==self.instance
                and context.application.owner_id in self.owners
                and self.clock()<min(self.owners[context.application.owner_id]['idle'],self.owners[context.application.owner_id]['hard']))

    def _evidence(self,context):
        return EvidenceContext(ApplicationContext(context.owner_token),self.instance)

    def _owner(self,context):
        if not self._accepted():raise EducationFailure('HOST_GUARD_UNAVAILABLE',503)
        if (type(context) is not EducationContext or context.instance_id!=self.instance
                or type(context.owner_token) is not str or not 1<=len(context.owner_token)<=128):
            raise EducationFailure('OWNER_REQUIRED',403)
        owner=self.owners.get(context.owner_token)
        if owner is None:raise EducationFailure('OWNER_REQUIRED',403)
        if self.clock()>=min(owner['idle'],owner['hard']):
            self._end_owner(context.owner_token)
            raise EducationFailure('OWNER_REQUIRED',403)
        return owner

    def capabilities(self,context=None):
        result=[]
        with self.lock:
            for cap in (CATEGORY,SHANTEN):
                reason='HOST_GUARD_UNAVAILABLE'
                try:
                    self._owner(context)
                    bank,_,_,_=self.registry._source(cap,self._evidence(context))
                    reason=None if self.registry._reviewed(bank) else 'BANK_REVIEW_REQUIRED'
                except EducationFailure as error:reason=error.code
                result.append({'capability_id':cap,'capability_version':'1.0.0','available':reason is None,'reason_code':reason})
        return result

    def open_owner(self,existing=None):
        """Trusted host session port. Never accept an owner from request JSON."""
        with self.lock:
            if existing is not None:
                owner=self._owner(existing)
                owner['idle']=min(owner['hard'],self.clock()+1800)
                self._schedule_owner(existing.owner_token)
                return existing
            if not self._accepted():raise EducationFailure('HOST_GUARD_UNAVAILABLE',503)
            for token,owner in list(self.owners.items()):
                if self.clock()>=min(owner['idle'],owner['hard']):self._end_owner(token)
            if len(self.owners)>=self.OWNER_LIMIT:raise EducationFailure('CAPACITY_EXCEEDED',503)
            context=EducationContext(secrets.token_urlsafe(32),self.instance)
            self.owners[context.owner_token]={'idle':self.clock()+1800,'hard':self.clock()+7200,'timer':None}
            self._schedule_owner(context.owner_token)
            return context

    def _schedule_owner(self,token):
        owner=self.owners.get(token)
        if owner is None:return
        if owner['timer']:owner['timer'].cancel()
        timer=Timer(max(.001,min(owner['idle'],owner['hard'])-self.clock()),self._owner_deadline,args=(token,))
        timer.daemon=True;owner['timer']=timer;timer.start()

    def _owner_deadline(self,token):
        with self.lock:
            owner=self.owners.get(token)
            if owner and self.clock()>=min(owner['idle'],owner['hard']):self._end_owner(token)
            elif owner:self._schedule_owner(token)

    def _end_owner(self,token):
        owner=self.owners.pop(token,None)
        if owner and owner['timer']:owner['timer'].cancel()
        for entry in self.sessions.values():
            if entry['owner']==token:self._terminate(entry,'EXPIRED','OWNER_EXPIRED')
        self.requests={k:v for k,v in self.requests.items() if k[0]!=token}

    def end_owner(self,context):
        with self.lock:
            self._owner(context);self._end_owner(context.owner_token)

    def _touch(self,entry,context,owner=None):
        owner=self._owner(context) if owner is None else owner
        owner['idle']=min(owner['hard'],self.clock()+1800)
        entry['idle']=min(entry['hard'],self.clock()+1800)
        self._schedule_owner(context.owner_token);self._schedule(entry)

    def _stamp(self,deadline):
        return datetime.fromtimestamp(self.epoch+deadline,timezone.utc).isoformat()

    def _deadline(self,entry):
        owner=self.owners.get(entry['owner'])
        deadline=min(entry['idle'],entry['hard'],owner['idle'],owner['hard']) if owner else self.clock()
        if entry.get('question'):deadline=min(deadline,entry['question']['deadline'])
        return deadline

    def _schedule(self,entry):
        if entry.get('timer'):entry['timer'].cancel()
        deadline=entry['tombstone'] if entry['state'] in TERMINAL else self._deadline(entry)
        timer=Timer(max(.001,deadline-self.clock()),self._session_deadline,args=(entry['id'],))
        timer.daemon=True;entry['timer']=timer;timer.start()

    def _session_deadline(self,sid):
        with self.lock:
            entry=self.sessions.get(sid)
            if entry is None:return
            if entry['state'] in TERMINAL:
                if self.clock()>=entry['tombstone']:self._drop(sid)
                else:self._schedule(entry)
            elif self.clock()>=self._deadline(entry):self._terminate(entry,'EXPIRED','EXPIRED')
            else:self._schedule(entry)

    def _drop(self,sid):
        entry=self.sessions.pop(sid,None)
        if entry and entry.get('timer'):entry['timer'].cancel()
        self.requests={k:v for k,v in self.requests.items() if v['sid']!=sid}

    def _terminate(self,entry,state,reason=None):
        if entry.get('job_timer'):entry['job_timer'].cancel()
        entry.update(state=state,reason=reason,bundle=None,question=None,feedback=None,job=None,
                     actions={},revision=entry['revision']+1,tombstone=self.clock()+900)
        self._schedule(entry)

    def _unavailable(self,entry,code):
        if entry.get('job_timer'):entry['job_timer'].cancel()
        entry.update(state='UNAVAILABLE',reason=code,bundle=None,question=None,feedback=None,job=None,revision=entry['revision']+1)
        self._actions(entry);self._schedule(entry)

    def _get(self,sid,context):
        self._owner(context)
        entry=self.sessions.get(sid)
        if entry is None or entry['owner']!=context.owner_token:raise EducationFailure('NOT_FOUND',404)
        if entry['state'] in TERMINAL:
            if self.clock()>=entry['tombstone']:
                self._drop(sid);raise EducationFailure('NOT_FOUND',404)
            return entry
        if self.clock()>=self._deadline(entry):self._terminate(entry,'EXPIRED','EXPIRED');return entry
        if entry['bundle'] is not None:
            try:
                if hashlib.sha256(canonical(entry['bundle'])).hexdigest()!=entry['bundle_digest']:raise EducationFailure('SOURCE_CHANGED')
                self.registry.recheck(entry['bundle'],self._evidence(context))
            except EducationFailure as error:self._unavailable(entry,error.code)
        q=entry.get('question')
        if q is not None and q.get('private') is not None:
            if hashlib.sha256(canonical(q['private'])).hexdigest()!=q.get('private_digest'):
                self._unavailable(entry,'INVALID_EXERCISE')
        return entry

    def _actions(self,entry):
        op={'CONFIGURING':['configure','end'],'PREPARING':['end'],'ANSWERING':['submit_answer','hint','reveal','end'],
            'SUBMITTING':['end'],'FEEDBACK':['retry','next','end'],'UNAVAILABLE':['end']}.get(entry['state'],[])
        question=entry.get('question')
        if question:
            if question['hints']>=2:op=[s for s in op if s!='hint']
            if question['submissions']>=8:op=[s for s in op if s not in ('submit_answer','retry')]
        entry['actions']={str(uuid4()):'education.'+name for name in op}

    def _capacity(self,owner,*,new_session=False):
        # Reserve one ledger slot for END for every nonterminal unit.
        active=[s for s in self.sessions.values() if s['state'] not in TERMINAL]
        own=[s for s in active if s['owner']==owner]
        keys=[k for k in self.requests if k[0]==owner]
        if (len(self.requests)+len(active)+int(new_session)>=self.REQUEST_LIMIT
                or len(keys)+len(own)+int(new_session)>=self.OWNER_REQUEST_LIMIT):
            raise EducationFailure('CAPACITY_EXCEEDED',503)
        if new_session and (len(active)>=self.SESSION_LIMIT or len(own)>=2):raise EducationFailure('CAPACITY_EXCEEDED',503)

    def _check_size(self,entry):
        def size(item):
            return len(canonical({key:item[key] for key in ('bundle','question','feedback','progress')}))
        if size(entry)>self.PRIVATE_LIMIT or sum(size(s) for s in self.sessions.values() if s['id']!=entry['id'])+size(entry)>self.TOTAL_LIMIT:
            raise EducationFailure('CAPACITY_EXCEEDED',503)

    def _view(self,entry):
        actions=[{'action_id':aid,'kind':kind} for aid,kind in entry['actions'].items()]
        question=None
        q=entry['question']
        deadline=entry['tombstone'] if entry['state'] in TERMINAL else self._deadline(entry)
        if q is not None and q.get('public') is not None:
            card=deepcopy(q['public'])
            card['actions']=deepcopy(actions)
            card['public_view']['instruction_args']={'hint_level':q['hints'],'seen_answer':q['revealed']}
            card['validity']['expires_at']=self._stamp(deadline)
            question={'question_id':q['id'],'attempt_id':q['attempt'],'card':card}
        view={'education_session_id':entry['id'],'revision':entry['revision'],
              'capability_id':entry['capability'],'capability_version':'1.0.0','locale':'ja-JP','state':entry['state'],
              'progress':deepcopy(entry['progress']),'question':question,'feedback':deepcopy(entry['feedback']),
              'actions':actions,'expires_at':self._stamp(deadline),'hard_expires_at':self._stamp(entry['hard']),
              'unavailable_reason':entry['reason']}
        if len(canonical(view))>65536:raise EducationFailure('PAYLOAD_TOO_LARGE',413)
        return view

    def invoke(self,request,context):
        """Internal dispatcher; its trusted context cannot be constructed by JSON."""
        op,data=validate(request)
        with self.lock:
            self._owner(context)
            if data['runtime_instance_id']!=self.instance:raise EducationFailure('NOT_FOUND',404)
            digest=hashlib.sha256(canonical({'operation':op,'input':data})).hexdigest()
            key=(context.owner_token,request['request_id'])
            previous=self.requests.get(key)
            if previous:
                if previous['digest']!=digest:raise EducationFailure('REQUEST_CONFLICT',409)
                return self._view(self._get(previous['sid'],context))
            if op=='education.start':
                self._capacity(context.owner_token,new_session=True)
                bundle=self.registry.freeze(data['capability_id'],self._evidence(context))
                owner=self._owner(context);sid=str(uuid4())
                entry={'id':sid,'owner':context.owner_token,'capability':data['capability_id'],'revision':0,
                    'state':'CONFIGURING','reason':None,'idle':self.clock()+1800,
                    'hard':min(self.clock()+7200,owner['hard']),'tombstone':None,'timer':None,'job_timer':None,
                    'bundle':bundle,'bundle_digest':hashlib.sha256(canonical(bundle)).hexdigest(),'question':None,'feedback':None,'job':None,'cursor':0,'order':[],
                    'progress':{'target_count':0,'finished_count':0,'first_try_correct_count':0,'assisted_count':0}}
                self._actions(entry)
                self._check_size(entry)
                self.sessions[sid]=entry
                self._touch(entry,context)
            else:
                entry=self._get(data['education_session_id'],context)
                if op=='education.read':return self._view(entry)
                if entry['state'] in TERMINAL:raise EducationFailure('EXPIRED')
                if data['expected_revision']!=entry['revision']:raise EducationFailure('REVISION_CONFLICT',409)
                if entry['actions'].get(data['action_id'])!=op:raise EducationFailure('STATE_CONFLICT',409)
                if 'question_id' in data and (entry['question'] is None or entry['question']['id']!=data['question_id']):
                    raise EducationFailure('STATE_CONFLICT',409)
                if op!='education.end':self._capacity(context.owner_token)
                if op=='education.configure':
                    if data['question_count']>len(entry['bundle']['items']):raise EducationFailure('INVALID_EXERCISE')
                    self._job(entry,context,'prepare',configure_count=data['question_count'])
                elif op=='education.submit_answer':
                    answer=self._input(entry,data['answer'])
                    self._job(entry,context,'grade',answer)
                elif op=='education.hint':
                    entry['question']['hints']+=1;entry['revision']+=1
                    entry['question']['assisted']=True
                    self._actions(entry);self._touch(entry,context)
                elif op=='education.reveal':
                    q=entry['question'];q['revealed']=True;q['assisted']=True
                    self._feedback(entry,None,'SKIPPED')
                    self._touch(entry,context)
                elif op=='education.retry':
                    q=entry['question'];q['attempt']=str(uuid4());q['retry']=True;q['assisted']=True
                    entry.update(state='ANSWERING',feedback=None,revision=entry['revision']+1)
                    self._actions(entry);self._touch(entry,context)
                elif op=='education.next':
                    if entry['cursor']+1>=entry['progress']['target_count']:
                        self._touch(entry,context);self._terminate(entry,'COMPLETED')
                    else:
                        self._job(entry,context,'prepare',advance=True)
                elif op=='education.end':
                    self._touch(entry,context);self._terminate(entry,'ENDED')
            self.requests[key]={'digest':digest,'sid':entry['id']}
            return self._view(entry)

    def _input(self,entry,answer):
        q=entry['question']
        if entry['capability']==CATEGORY:
            if answer['kind']!='SINGLE_CHOICE' or answer['choice_id'] not in q['choices']:raise EducationFailure('INVALID_INPUT',400)
            return q['choices'][answer['choice_id']]
        if answer['kind']!='INTEGER':raise EducationFailure('INVALID_INPUT',400)
        return answer['value']

    def _job(self,entry,context,kind,answer=None,*,configure_count=None,advance=False):
        if not self.slots.acquire(blocking=False):raise EducationFailure('CAPACITY_EXCEEDED',503)
        try:owner=self._owner(context)
        except Exception:
            self.slots.release();raise
        if configure_count is not None:
            entry['progress']['target_count']=configure_count
            entry['order']=list(range(len(entry['bundle']['items'])))
            secrets.SystemRandom().shuffle(entry['order'])
        if advance:
            entry['cursor']+=1;entry['question']=None;entry['feedback']=None
        self._touch(entry,context,owner)
        job=str(uuid4());entry.update(job=job,job_deadline=self.clock()+5,state='PREPARING' if kind=='prepare' else 'SUBMITTING',revision=entry['revision']+1)
        if kind=='prepare':
            entry['question']={'id':str(uuid4()),'attempt':str(uuid4()),'deadline':min(self.clock()+1800,entry['hard']),
                               'public':None,'private':None,'choices':{},'hints':0,'submissions':0,
                               'revealed':False,'retry':False,'counted':False,'first_correct':False,'assisted':False}
        self._actions(entry);self._schedule(entry)
        timer=Timer(5,self._job_timeout,args=(entry['id'],job));timer.daemon=True;entry['job_timer']=timer
        thread=Thread(target=self._work,args=(entry['id'],job,context,kind,answer),daemon=True,name='chombo-education')
        try:timer.start();thread.start()
        except Exception:
            timer.cancel();self.slots.release();self._unavailable(entry,'HOST_GUARD_UNAVAILABLE')
            raise EducationFailure('HOST_GUARD_UNAVAILABLE',503) from None

    def _job_timeout(self,sid,job):
        with self.lock:
            entry=self.sessions.get(sid)
            if entry and entry['job']==job:self._unavailable(entry,'LOCAL_JOB_TIMEOUT')

    def _work(self,sid,job,context,kind,answer):
        try:
            with self.lock:
                entry=self._get(sid,context)
                if entry['job']!=job:return
                bundle=entry['bundle'];index=entry['order'][entry['cursor']]
                private=deepcopy(entry['question']['private']) if kind=='grade' else None
            if kind=='prepare':private=self.registry.prepare(bundle,index,self._evidence(context))
            else:
                self.registry.recheck(bundle,self._evidence(context))
                if (not private or not private['answers'] or hashlib.sha256(canonical(private)).hexdigest()!=entry['question']['private_digest']):raise EducationFailure('INVALID_EXERCISE')
                verdict='CORRECT' if exact_match(private['answers'],answer) else 'INCORRECT'
            with self.lock:
                entry=self._get(sid,context)
                if entry['job']!=job or entry['state'] not in ('PREPARING','SUBMITTING'):return
                if self.clock()>=entry['job_deadline']:
                    self._unavailable(entry,'LOCAL_JOB_TIMEOUT');return
                previous_progress=deepcopy(entry['progress'])
                try:
                    if kind=='prepare':self._question(entry,private)
                    else:self._feedback(entry,answer,verdict)
                    self._check_size(entry)
                    self._view(entry)  # Output-size failures are not successful grades.
                except Exception:
                    entry['progress']=previous_progress
                    raise
                entry['job_timer'].cancel();entry['job']=None
        except Exception as error:
            with self.lock:
                entry=self.sessions.get(sid)
                if entry and entry['job']==job:
                    self._unavailable(entry,error.code if isinstance(error,EducationFailure) else 'INVALID_EXERCISE')
        finally:self.slots.release()

    def _question(self,entry,private):
        q=entry['question'];q['private']=private;q['private_digest']=hashlib.sha256(canonical(private)).hexdigest()
        if entry['capability']==CATEGORY:
            labels=['tile.numbered','tile.honor'];secrets.SystemRandom().shuffle(labels)
            q['choices']={str(uuid4()):label for label in labels}
            spec={'kind':'SINGLE_CHOICE','choices':[{'choice_id':k,'label_id':v} for k,v in q['choices'].items()]}
        else:spec={'kind':'INTEGER','min':0,'max':13,'step':1}
        entry.update(state='ANSWERING',revision=entry['revision']+1)
        q['public']={'card_id':str(uuid4()),'schema_version':'chombo.card/1','revision':entry['revision'],
            'purpose':'PRACTICE','presentation_kind':'HAND','subject_ref':{'kind':'EDUCATION','education_session_id':entry['id'],'question_id':q['id']},
            'public_view':{'tiles':deepcopy(private['tiles']),'instruction_id':entry['capability']+'.prompt','instruction_args':{'hint_level':0}},
            'response_spec':spec,'actions':[],'provenance':deepcopy(entry['bundle']['provenance']),
            'validity':{'expires_at':self._stamp(self._deadline(entry)),'source_versions':deepcopy(entry['bundle']['provenance'])},'detail_target':None}
        self._actions(entry);self._schedule(entry)

    def _part(self,entry,value):
        if entry['capability']==CATEGORY:
            return {'kind':'SINGLE_CHOICE','label_id':value}
        return {'kind':'INTEGER','value':value}

    def _feedback(self,entry,answer,verdict):
        q=entry['question'];private=q['private'];progress=entry['progress']
        initial=q['submissions']==0 and not q['retry'] and q['hints']==0 and not q['revealed']
        if verdict!='SKIPPED':q['submissions']+=1
        if not q['counted']:
            q['counted']=True;progress['finished_count']+=1
            if verdict=='CORRECT' and initial:q['first_correct']=True;progress['first_try_correct_count']+=1
            if q['assisted'] or q['revealed']:progress['assisted_count']+=1
        elif q['assisted'] and not q.get('assisted_counted',False):
            progress['assisted_count']+=1
        q['assisted_counted']=q['assisted']
        if entry['capability']==CATEGORY:facts={'label_id':private['answers'][0]}
        else:facts={'overall_shanten':private['answers'][0],'shanten_by_form':deepcopy(private['shape_by_form'])}
        q['revealed']=True
        entry['feedback']={'question_id':q['id'],'attempt_id':q['attempt'],'verdict':verdict,
            'accepted_parts':[self._part(entry,answer)] if verdict=='CORRECT' else [],
            'missing_parts':[] if verdict=='CORRECT' else [self._part(entry,v) for v in private['answers']],
            'extra_parts':[self._part(entry,answer)] if verdict=='INCORRECT' else [],
            'explanation_refs':deepcopy(entry['bundle']['provenance']),
            'revealed_view':{'facts':facts,'lesson_quotes':deepcopy(entry['bundle']['quotes'])},
            'hint_usage':{'count':q['hints'],'ever_revealed':q['revealed']},
            'attempt_kind':'RETRY' if q['retry'] else 'ASSISTED' if q['assisted'] else 'INITIAL',
            'next_options':['education.next','education.end']+(['education.retry'] if q['submissions']<8 else [])}
        entry.update(state='FEEDBACK',revision=entry['revision']+1)
        self._actions(entry);self._schedule(entry)

    def close(self):
        with self.lock:
            self.closed=True
            for token in list(self.owners):self._end_owner(token)
            for sid in list(self.sessions):self._drop(sid)
            self.requests.clear()
            if self.owns_registry:self.registry.close()
