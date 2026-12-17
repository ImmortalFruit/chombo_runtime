"""Application-owned, volatile typed dialogue state. No files or send grants."""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import hmac
import json
import math
import re
import secrets
from threading import RLock
import time

from engine.conversation_operations import public_dialogue_context, validate_dialogue_context
from engine.conversation_operations import _partial, DESCRIPTIONS
from engine.application_schema import INPUTS

STATE_FIELDS=frozenset({'topics','pending_operation','last_operation','tutor_context','study_focus'})

@dataclass(frozen=True)
class ContextSnapshot:
    revision: int
    state: dict

def _validated(state):
    if type(state) is not dict or set(state)-STATE_FIELDS:raise ValueError('INVALID_REQUEST')
    value=deepcopy(state)
    focus=value.get('study_focus',[])
    if (type(focus) is not list or len(focus)>32 or any(type(f) is not str or re.fullmatch(r'[a-z][a-z0-9_.-]{0,127}:[0-9]{1,3}',f) is None for f in focus)):
        raise ValueError('INVALID_REQUEST')
    for key in ('pending_operation','last_operation'):
        if key not in value:continue
        item=value[key]
        fields={'operation','params','normal_confirmed'}
        if key=='pending_operation' and type(item) is dict and 'honba_required' in item:fields.add('honba_required')
        if (type(item) is not dict or set(item)!=fields
                or type(item['operation']) is not str or item['operation'] not in DESCRIPTIONS
                or type(item['params']) is not dict or type(item['normal_confirmed']) is not bool):
            raise ValueError('INVALID_REQUEST')
        _partial(item['params'],INPUTS[item['operation']])
    topics=value.get('topics',[])
    tutor=value.get('tutor_context',{}).get('topics',[]) if type(value.get('tutor_context',{})) is dict else []
    for ids in (topics,tutor):
        if (type(ids) is not list or len(ids)>2 or any(type(t) is not str or re.fullmatch(r'[a-z][a-z0-9_.-]{0,127}',t) is None for t in ids)):
            raise ValueError('INVALID_REQUEST')
    # Storage checks closed shape. Current catalog/qualification remains an
    # Application/transport check, including after reading a stored snapshot.
    dialogue={k:v for k,v in value.items() if k not in ('topics','study_focus')}
    validate_dialogue_context(public_dialogue_context(dialogue),set(tutor))
    value['topics']=topics
    return value

class ConversationContextStore:
    def __init__(self,*,clock=time.monotonic):
        self.clock=clock;self._key=secrets.token_bytes(32)
        self._records={};self._lock=RLock();self._closed=False

    def _scope(self,binding):
        try:
            if type(binding) is not tuple or len(binding)!=5:raise ValueError()
            owner,credential,revision,skills,version=binding
            if (type(owner) is not str or not owner or type(revision) is not int or revision<0
                    or type(skills) is not frozenset or any(type(s) is not str for s in skills)
                    or type(version) is not str or not version
                    or credential is not None and (type(credential) is not tuple or len(credential)!=2
                        or any(type(s) is not str or not s for s in credential))):raise ValueError()
            raw=json.dumps([owner,credential,revision,sorted(skills),version],ensure_ascii=False,separators=(',',':')).encode()
        except (TypeError,ValueError):raise ValueError('INVALID_REQUEST') from None
        return hmac.new(self._key,raw,hashlib.sha256).digest()

    def _live(self):
        if self._closed:raise ValueError('RUNTIME_STOPPING')

    def _record(self,ref,binding):
        self._live()
        if type(ref) is not str:raise ValueError('INVALID_REFERENCE')
        item=self._records.get(ref)
        if item is None or not hmac.compare_digest(item['scope'],self._scope(binding)):
            raise ValueError('CONTEXT_NOT_FOUND')
        if self.clock()>=item['deadline']:
            del self._records[ref];raise ValueError('CONTEXT_EXPIRED')
        return item

    def create(self,ref,binding,deadline,state):
        value=_validated(state)
        with self._lock:
            self._live();now=self.clock()
            if type(ref) is not str or re.fullmatch(r'[a-zA-Z0-9-]{1,128}',ref) is None:raise ValueError('INVALID_REFERENCE')
            if type(deadline) not in (int,float) or not math.isfinite(deadline) or not now<deadline<=now+900:
                raise ValueError('INVALID_REQUEST')
            self._records={k:v for k,v in self._records.items() if v['deadline']>now}
            scope=self._scope(binding)
            if ref in self._records:raise ValueError('REVISION_CONFLICT')
            if len(self._records)>=1024 or sum(v['scope']==scope for v in self._records.values())>=128:
                raise ValueError('RESOURCE_LIMIT')
            self._records[ref]={'scope':scope,'deadline':deadline,'revision':0,'state':value}
            return ContextSnapshot(0,deepcopy(value))

    def read(self,ref,binding):
        with self._lock:
            item=self._record(ref,binding)
            return ContextSnapshot(item['revision'],deepcopy(item['state']))

    def update(self,ref,binding,expected_revision,changes):
        if type(changes) is not dict or set(changes)-STATE_FIELDS:raise ValueError('INVALID_REQUEST')
        with self._lock:
            item=self._record(ref,binding)
            if type(expected_revision) is not int or expected_revision!=item['revision']:raise ValueError('REVISION_CONFLICT')
            state=deepcopy(item['state'])
            for key,value in changes.items():
                if value is None:state.pop(key,None)
                else:state[key]=deepcopy(value)
            state=_validated(state)
            if state!=item['state']:
                item.update(state=state,revision=item['revision']+1)
            return ContextSnapshot(item['revision'],deepcopy(item['state']))

    def discard(self,ref,binding):
        with self._lock:
            item=self._records.get(ref)
            if item is not None and hmac.compare_digest(item['scope'],self._scope(binding)):
                del self._records[ref]

    def close(self):
        with self._lock:self._closed=True;self._records.clear();self._key=b''
