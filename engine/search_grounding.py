"""Host-gated search grounding continuation; default Runtime has no adapter.

Advance creates a sealed preview; authorization consumes a separate one-use
attempt. Only bounded literal excerpts and issued source IDs reach the LLM.
"""
from copy import deepcopy
from datetime import datetime
import hashlib
import re
from threading import RLock,Thread,Timer
from uuid import uuid4

from engine.byok_contract import Attempt,ProviderFailure,canonical
from engine.conversation_interpretation import inspect_question
from engine.conversation_search import SearchFailure,TOPICS
from engine.conversation_search_provider import public_url
from engine.search_grounding_provider import SearchGroundingAdapter,realize

class GroundingFailure(SearchFailure):pass

def digest(value):return hashlib.sha256(canonical(value)).hexdigest()

def materialize(result,topic):
    """Revalidate a search projection, then produce bounded literal citations."""
    try:
        if type(result) is not dict or set(result)!={'locale','domain','notice','citations'} or result['locale']!='ja-JP' or result['domain']!='EXTERNAL':raise ValueError()
        values=result['citations']
        if type(values) is not list or not 1<=len(values)<=5:raise ValueError()
        sources=[];citations=[];seen=set();urls=set()
        for item in values:
            if type(item) is not dict or set(item)!={'source_id','url','title','snippet','published_at','retrieved_at','content_digest','verification_level'}:raise ValueError()
            source=item['source_id']
            if type(source) is not str or not re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}',source) or source in seen:raise ValueError()
            seen.add(source);url=public_url(item['url'],TOPICS[topic][3])
            if url in urls:raise ValueError()
            urls.add(url)
            if topic.startswith('chombo.'):
                from urllib.parse import urlsplit
                path=urlsplit(url).path.split('/')
                if len(path)<3 or path[1]!='ImmortalFruit' or path[2] not in ('chombo','chombo_runtime','chombo_runtime_archive'):raise ValueError()
            title,snippet=item['title'],item['snippet']
            if type(title) is not str or not 1<=len(title)<=300 or type(snippet) is not str or not 1<=len(snippet)<=2000:raise ValueError()
            if any(ord(c)<32 and c not in '\n\t' for c in title+snippet):raise ValueError()
            inspect_question(title+'\n'+snippet)
            if item['content_digest']!=digest({'url':url,'title':title,'snippet':snippet}) or item['verification_level']!='SEARCH_SNIPPET' or item['published_at'] is not None:raise ValueError()
            if type(item['retrieved_at']) is not str or datetime.fromisoformat(item['retrieved_at']).tzinfo is None:raise ValueError()
            # Bound each literal quotation to 240 characters and 25 whitespace words.
            quote=snippet[:240];words=list(re.finditer(r'\S+',quote))
            if len(words)>25:quote=quote[:words[25].start()].rstrip()
            if not quote.strip():raise ValueError()
            sources.append({'source_id':source,'title':title,'quote':quote,'truncated':quote!=snippet,'content_digest':item['content_digest']})
            citations.append({k:deepcopy(item[k]) for k in ('source_id','url','title','published_at','retrieved_at','content_digest','verification_level')})
        return {'question_id':str(uuid4()),'domain':'EXTERNAL','locale':'ja-JP','purpose':TOPICS[topic][1],'sources':sources},citations
    except (ValueError,TypeError,KeyError,UnicodeError,RecursionError):raise GroundingFailure('GROUNDING_SOURCE_UNAVAILABLE') from None

class SearchGrounding:
    def __init__(self,link,*,adapter=None,host_guard=None,safety_check=None):
        self.link=link;self.adapter=adapter;self.host_guard=host_guard;self.safety_check=safety_check
        self.lock=RLock();self.entries={};self.closed=False

    def available(self):
        try:return (not self.closed and self.link.available() and isinstance(self.adapter,SearchGroundingAdapter)
            and self.host_guard is not None and self.host_guard() is True and self.safety_check is not None
            and 'GROUNDING' in self.link.search.policy.permitted_uses)
        except Exception:return False

    def _clock(self):return self.link.conversation.session.clock()
    def _slots(self):return self.link.conversation.session.slots
    def _material(self,source):return materialize(source['result'],source['topic'])
    def _result(self,plan,entry):return realize(plan,entry['material'],entry['citations'])
    def _ttl(self,source,binding,token):return min(900,source['deadline']-self._clock())

    def _source(self,ref,binding,token):
        if not self.available():raise GroundingFailure('GROUNDING_NOT_AVAILABLE')
        link=self.link
        with link.lock:
            context=link._linked(ref,binding,token)
            with link.search.search.lock:
                entry=link.search.search._entry(ref,context)
                if entry['state']!='COMPLETED' or entry['result'] is None:raise GroundingFailure('GROUNDING_SOURCE_UNAVAILABLE')
                policy=entry['setting']['policy']
                if 'GROUNDING' not in policy.permitted_uses:raise GroundingFailure('GROUNDING_NOT_AVAILABLE')
                record=link.links[ref];lease=link._parent(record['parent'],binding)
                # Use the actual parent configuration revision, never a caller value.
                context_parent,current_binding=link.conversation._context(binding)
                if current_binding!=lease[0]:raise GroundingFailure('GROUNDING_PARENT_UNAVAILABLE')
                self.adapter.credentials.check(binding[1],binding[0],context_parent.configuration_revision)
                return {'binding':entry['binding'],'revision':entry['revision'],'deadline':min(entry['deadline'],lease[1]),
                    'topic':entry['topic'],'result':deepcopy(entry['result']),'configuration_revision':context_parent.configuration_revision}

    def _safe(self,binding,preview):
        try:return self.safety_check(binding,deepcopy(preview)) is True
        except Exception:return False

    def _discard(self,entry,state,code):
        if entry['attempt']:
            if entry['attempt'].started:entry['delivery']='STARTED'
            entry['attempt'].cancel()
        if entry.get('timer'):entry['timer'].cancel()
        entry.update(state=state,reason=code,revision=entry['revision']+1,material=None,citations=None,preview=None,result=None,continuation=None)

    def _entry(self,ref,binding,token):
        entry=self.entries.get(ref) if type(ref) is str else None
        if not entry or entry['owner']!=(binding,token):raise GroundingFailure('GROUNDING_NOT_FOUND')
        if entry['state'] in ('EXPIRED','CANCELLED','FAILED'):return entry
        try:
            if self._clock()>=entry['deadline']:raise GroundingFailure('GROUNDING_EXPIRED')
            if digest({'material':entry['material'],'citations':entry['citations']})!=entry['material_digest']:raise GroundingFailure('GROUNDING_SOURCE_CHANGED')
            source=self._source(entry['source'],binding,token)
            if source['binding']!=entry['source_binding'] or digest({k:v for k,v in source.items() if k!='binding'})!=entry['source_digest']:raise GroundingFailure('GROUNDING_SOURCE_CHANGED')
            if entry['preview'] is not None and not self._safe(binding,entry['preview']):raise GroundingFailure('SAFETY_NOT_ACCEPTED')
        except Exception as error:
            self._discard(entry,'EXPIRED',error.code if isinstance(error,SearchFailure) else 'GROUNDING_PARENT_UNAVAILABLE')
            raise GroundingFailure(entry['reason']) from None
        return entry

    def _public(self,entry):
        preview=None
        if entry['state']=='WAITING_SEND_PERMISSION':preview={k:entry['preview'][k] for k in ('send_preview_id','provider','model','endpoint','payload_digest','config_revision')}
        return deepcopy({'interaction_id':entry['id'],'source_interaction_id':entry['source'],'revision':entry['revision'],'state':entry['state'],
            'continuation_id':entry['continuation'],'send_preview':preview,'result':entry['result'],'reason_code':entry['reason'],
            'expires_in_seconds':max(0,int(entry['deadline']-self._clock())),
            'delivery_status':'STARTED' if entry['delivery']=='NOT_SENT' and entry['attempt'] and entry['attempt'].started else entry['delivery']})

    def create(self,source_ref,binding,token,*,explicit=False):
        with self.lock:
            if explicit is not True:raise GroundingFailure('GROUNDING_PERMISSION_REQUIRED')
            source=self._source(source_ref,binding,token);now=self._clock()
            for ref,entry in list(self.entries.items()):
                if now>=entry['deadline']:
                    self._discard(entry,'EXPIRED','GROUNDING_EXPIRED');del self.entries[ref]
            if len(self.entries)>=1024 or sum(e['owner'][0]==binding for e in self.entries.values())>=128:raise GroundingFailure('RESOURCE_LIMIT')
            material,citations=self._material(source)
            ttl=self._ttl(source,binding,token)
            if ttl<=0:raise GroundingFailure('GROUNDING_EXPIRED')
            entry={'id':str(uuid4()),'owner':(binding,token),'source':source_ref,'source_binding':source['binding'],'source_digest':digest({k:v for k,v in source.items() if k!='binding'}),
                'deadline':now+ttl,'configuration_revision':source['configuration_revision'],'source_metadata':deepcopy(source.get('public_identity',{})),'revision':0,'state':'VALIDATING',
                'continuation':str(uuid4()),'material':material,'citations':citations,'material_digest':digest({'material':material,'citations':citations}),'preview':None,'result':None,
                'attempt':None,'attempted':False,'delivery':'NOT_SENT','reason':None}
            timer=Timer(ttl,self._expire,args=(entry['id'],));timer.daemon=True;entry['timer']=timer
            self.entries[entry['id']]=entry
            try:timer.start()
            except Exception:
                self._discard(entry,'FAILED','WORKER_UNAVAILABLE');del self.entries[entry['id']]
                raise GroundingFailure('WORKER_UNAVAILABLE') from None
            return self._public(self._entry(entry['id'],binding,token))

    def _expire(self,ref):
        with self.lock:
            if ref in self.entries:self._discard(self.entries[ref],'EXPIRED','GROUNDING_EXPIRED')

    @staticmethod
    def _revision(entry,value):
        if type(value) is not int or value<0:raise GroundingFailure('INVALID_REQUEST')
        if value!=entry['revision']:raise GroundingFailure('REVISION_CONFLICT')

    def advance(self,ref,continuation,binding,token,*,expected_revision):
        with self.lock:
            entry=self._entry(ref,binding,token);self._revision(entry,expected_revision)
            if entry['state']!='VALIDATING' or type(continuation) is not str or continuation!=entry['continuation']:raise GroundingFailure('CONTINUATION_NOT_FOUND')
            preview=self.adapter.prepare_grounding(binding[0],deepcopy(entry['material']))
            preview.update(send_preview_id=str(uuid4()),config_revision=entry['configuration_revision'])
            if not self._safe(binding,preview):raise GroundingFailure('SAFETY_NOT_ACCEPTED')
            entry.update(preview=preview,preview_digest=digest(preview),continuation=None,state='WAITING_SEND_PERMISSION',revision=entry['revision']+1)
            return self._public(self._entry(ref,binding,token))

    def authorize(self,ref,preview_id,binding,token,*,expected_revision,decision):
        with self.lock:
            entry=self._entry(ref,binding,token);self._revision(entry,expected_revision)
            if entry['state']!='WAITING_SEND_PERMISSION' or type(preview_id) is not str or entry['preview']['send_preview_id']!=preview_id:raise GroundingFailure('SEND_PREVIEW_CONFLICT')
            if decision not in ('ALLOW','DENY'):raise GroundingFailure('INVALID_REQUEST')
            if decision=='DENY':self._discard(entry,'CANCELLED','USER_CANCELLED');return self._public(entry)
            if entry['attempted'] or digest(entry['preview'])!=entry['preview_digest']:raise GroundingFailure('SEND_PREVIEW_CONFLICT')
            slots=self._slots()
            if not slots.acquire(blocking=False):raise GroundingFailure('RESOURCE_LIMIT')
            attempt=Attempt();attempt.claim=lambda:self._claim(ref,binding,token,attempt)
            entry.update(attempt=attempt,attempted=True,state='RUNNING',revision=entry['revision']+1)
            worker=Thread(target=self._work,args=(ref,binding,token,attempt,slots),daemon=True,name='chombo-search-grounding')
            try:worker.start()
            except Exception:
                slots.release();self._discard(entry,'FAILED','WORKER_UNAVAILABLE');raise GroundingFailure('WORKER_UNAVAILABLE') from None
            return self._public(entry)

    def _claim(self,ref,binding,token,attempt):
        with self.lock:
            entry=self._entry(ref,binding,token)
            if entry['state']!='RUNNING' or entry['attempt'] is not attempt or attempt.cancelled.is_set():raise ProviderFailure('USER_CANCELLED')
            if digest(entry['preview'])!=entry['preview_digest']:raise ProviderFailure('SEND_PREVIEW_CONFLICT')

    def _work(self,ref,binding,token,attempt,slots):
        try:
            with self.lock:
                entry=self._entry(ref,binding,token);preview=deepcopy(entry['preview']);timeout=min(30,entry['deadline']-self._clock())
            plan=self.adapter.send(preview,binding[1],attempt,timeout)
            with self.lock:
                entry=self._entry(ref,binding,token)
                if entry['state']!='RUNNING' or attempt.cancelled.is_set():return
                result=self._result(plan,entry)
                entry.update(result=result,state='COMPLETED',revision=entry['revision']+1,delivery='STARTED')
        except Exception as error:
            with self.lock:
                entry=self.entries.get(ref)
                if entry and entry['state']=='RUNNING':
                    self._discard(entry,'FAILED',error.code if isinstance(error,(SearchFailure,ProviderFailure)) else 'GROUNDING_OUTPUT_INVALID')
                    entry['delivery']=getattr(error,'delivery','UNKNOWN' if attempt.started else 'NOT_SENT')
        finally:slots.release()

    def read(self,ref,binding,token):
        with self.lock:return self._public(self._entry(ref,binding,token))

    def cancel(self,ref,binding,token,*,expected_revision):
        with self.lock:
            entry=self._entry(ref,binding,token);self._revision(entry,expected_revision);self._discard(entry,'CANCELLED','USER_CANCELLED')
            return self._public(entry)

    def close(self):
        with self.lock:
            self.closed=True
            for entry in self.entries.values():self._discard(entry,'CANCELLED','RUNTIME_STOPPING')
            self.entries.clear()
