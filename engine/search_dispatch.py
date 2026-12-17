"""Separate search-cookie owner and bounded idempotent dispatcher.

Only an accepted host installs adapter, safety callback and reviewed account
policy. Credential JSON cannot install a policy, endpoint or permission.
"""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
from threading import RLock

from engine.byok_contract import canonical
from engine.conversation_search import ConversationSearch, SearchFailure, SearchPolicy
from engine.conversation_search_provider import SearchCredentials
from engine.session_credentials import CredentialError
from engine.search_contract import check_request

@dataclass(frozen=True)
class SearchContext:
    token:str
    instance_id:str
    credential_revision:int
    policy_identity:tuple
    conversation_owner:tuple|None=None

class SearchDispatcher:
    def __init__(self,instance_id,shared_slots,*,clock,host_guard=None,policy=None,credentials=None,adapter=None,safety_check=None):
        self.instance=instance_id;self.clock=clock;self.host_guard=host_guard;self.policy=policy
        self.credentials=credentials if credentials is not None else SearchCredentials(clock=clock)
        self.lock=RLock();self.requests={};self.closed=False;self.safety_check=safety_check
        self.search=ConversationSearch(self._binding,shared_slots,clock=clock,adapter=adapter,
            credentials=self.credentials,safety_check=self._safety)

    def available(self):
        try:
            if (self.closed or self.host_guard is None or self.host_guard() is not True
                    or type(self.policy) is not SearchPolicy or self.search.adapter is None or self.safety_check is None):return False
            self.policy.validate()
            return self.policy.enabled is True and 'TRANSIENT_DISPLAY' in self.policy.permitted_uses
        except Exception:return False

    def _accepted(self):
        if not self.available():raise SearchFailure('HOST_GUARD_UNAVAILABLE')

    def _identity(self):
        p=self.policy
        return (p.config_revision,p.account_policy_ref,tuple(sorted(p.permitted_uses)),p.price_notice_ref,
                p.retention_notice_ref,p.owner_ack_at,p.enabled,p.provider_id,p.endpoint_id)

    def _context(self,token):
        self._accepted()
        try:revision=self.credentials.check(token,'BRAVE_WEB')
        except CredentialError:raise SearchFailure('SEARCH_CREDENTIAL_UNAVAILABLE') from None
        return SearchContext(token,self.instance,revision,self._identity())

    def _binding(self,context):
        # Workers call this under search.lock. Never acquire dispatcher.lock here.
        self._accepted()
        if type(context) is not SearchContext or context.instance_id!=self.instance:raise SearchFailure('SEARCH_NOT_FOUND')
        if context.policy_identity!=self._identity():raise SearchFailure('SEARCH_CONFIGURATION_CHANGED')
        try:self.credentials.check(context.token,'BRAVE_WEB',context.credential_revision)
        except CredentialError:raise SearchFailure('SEARCH_CREDENTIAL_UNAVAILABLE') from None
        binding=(context.token,context.credential_revision,context.policy_identity)
        if context.conversation_owner is not None:
            owner=context.conversation_owner
            if type(owner) is not tuple or len(owner)!=2 or type(owner[0]) is not str or type(owner[1]) is not tuple:
                raise SearchFailure('SEARCH_NOT_FOUND')
            try:hash(owner)
            except TypeError:raise SearchFailure('SEARCH_NOT_FOUND') from None
            return (*binding,owner)
        return binding

    def _safety(self,context,preview):
        try:return self.available() and self.safety_check(context,preview) is True
        except Exception:return False

    def owner(self,token=None):
        with self.lock:
            self._accepted()
            if token is not None:
                self.credentials.execute(token,'status',{})
                return token
            return self.credentials.open()['session_token']

    def credential(self,token,action,body):
        with self.lock:
            self._accepted()
            result=self.credentials.execute(token,action,body)
            if action in ('set','delete','end'):
                with self.search.lock:
                    for entry in self.search.entries.values():
                        if entry['binding'][0]==token:self.search._discard(entry,'EXPIRED','SEARCH_CONFIGURATION_CHANGED')
                    self.search.settings={k:v for k,v in self.search.settings.items() if k[0]!=token}
                if action in ('delete','end'):self.requests={k:v for k,v in self.requests.items() if k[0]!=token}
            return result

    def invoke(self,request,token):
        with self.lock:
            self._accepted();request=deepcopy(request);check_request(request)
            data=request['input'];operation=request['operation']
            if data['runtime_instance_id']!=self.instance:raise SearchFailure('INSTANCE_MISMATCH')
            context=self._context(token);binding=self._binding(context)
            key=(token,request['request_id']);digest=hashlib.sha256(canonical(request)).hexdigest()
            previous=self.requests.get(key)
            if previous:
                if previous['digest']!=digest:raise SearchFailure('REQUEST_ID_CONFLICT')
                if previous['binding']!=binding or self.clock()>=previous['deadline']:raise SearchFailure('SEARCH_EXPIRED')
                return self.search.read(previous['reference'],context)
            if operation=='search.read':return self.search.read(data['interaction_id'],context)
            if len(self.requests)>=1024 or sum(k[0]==token for k in self.requests)>=128:raise SearchFailure('RESOURCE_LIMIT')
            if operation=='search.create':
                with self.search.lock:
                    if binding not in self.search.settings:self.search.configure(context,token,self.policy)
                value=self.search.create(data['topic_id'],context,explicit=True)
            elif operation=='search.authorize':
                value=self.search.authorize(data['interaction_id'],data['send_preview_id'],context,
                    expected_revision=data['expected_revision'],decision=data['decision'])
            else:value=self.search.cancel(data['interaction_id'],context,expected_revision=data['expected_revision'])
            # Only a successful explicit mutation renews credential activity.
            self.credentials.execute(token,'activity',{})
            with self.search.lock:deadline=self.search.entries[value['interaction_id']]['deadline']
            self.requests[key]={'digest':digest,'reference':value['interaction_id'],'deadline':deadline,'binding':binding}
            return value

    def close(self):
        with self.lock:
            self.closed=True;self.requests.clear();self.search.close()
