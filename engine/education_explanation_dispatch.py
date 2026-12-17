"""K07 one-use ExplanationGrants and idempotent, owner-bound HTTP operations."""
from threading import RLock
from copy import deepcopy
from engine.education_explanation import EducationExplanation
from engine.education_explanation_contract import check_request
from engine.search_grounding import GroundingFailure,digest
class EducationExplanationDispatcher:
    def __init__(self,education,credentials,slots,**kwargs):
        self.ground=EducationExplanation(education,credentials,slots,**kwargs);self.requests={};self.lock=RLock()
    def available(self):return self.ground.available()
    def expire_unavailable(self):
        with self.lock:
            if self.available():return
            with self.ground.lock:
                for entry in self.ground.entries.values():self.ground._discard(entry,'EXPIRED','EDUCATION_EXPLANATION_UNAVAILABLE')
            self.requests.clear()
    def invoke(self,request,binding,token):
        with self.lock:
            ground=self.ground
            if not self.available():
                self.expire_unavailable();raise GroundingFailure('HOST_GUARD_UNAVAILABLE')
            request=deepcopy(request);check_request(request);data=request['input'];op=request['operation']
            if data['runtime_instance_id']!=ground.education.instance:raise GroundingFailure('INSTANCE_MISMATCH')
            now=ground._clock();self.requests={k:v for k,v in self.requests.items() if v['deadline']>now}
            key=(binding,token,request['request_id']);hashed=digest(request);prior=self.requests.get(key)
            if prior:
                if hashed!=prior['digest']:raise GroundingFailure('REQUEST_ID_CONFLICT')
                return ground.read(prior['ref'],binding,token)
            if op.endswith('_read'):return ground.read(data['interaction_id'],binding,token)
            if len(self.requests)>=1024 or sum(k[0]==binding for k in self.requests)>=128:raise GroundingFailure('RESOURCE_LIMIT')
            if op.endswith('_prepare'):
                if binding[0]!=data['provider']:raise GroundingFailure('OWNER_REQUIRED')
                source=ground._source(data['education_session_id'],binding,token)
                if source['public_identity']['question_id']!=data['question_id'] or source['revision']!=data['expected_revision']:raise GroundingFailure('REVISION_CONFLICT')
                if source['configuration_revision']!=data['expected_config_revision']:raise GroundingFailure('PROVIDER_CONFIGURATION_CHANGED')
                value=self._prepare(data['education_session_id'],binding,token)
            elif op.endswith('_retry'):
                with ground.lock:
                    old=ground._entry(data['interaction_id'],binding,token);ground._revision(old,data['expected_revision'])
                    if old['state']!='FAILED':raise GroundingFailure('RETRY_NOT_AVAILABLE')
                    source=ground._source(old['source'],binding,token)
                    if source['binding']!=old['source_binding'] or digest({k:v for k,v in source.items() if k!='binding'})!=old['source_digest']:raise GroundingFailure('EDUCATION_GRANT_EXPIRED')
                    value=self._prepare(old['source'],binding,token)
            elif op.endswith('_authorize_send'):value=ground.authorize(data['interaction_id'],data['send_preview_id'],binding,token,expected_revision=data['expected_revision'],decision=data['decision'])
            else:value=ground.cancel(data['interaction_id'],binding,token,expected_revision=data['expected_revision'])
            ground.credentials.execute(binding[1],'activity',{},binding[0])
            with ground.lock:deadline=ground.entries[value['interaction_id']]['deadline']
            self.requests[key]={'digest':hashed,'ref':value['interaction_id'],'deadline':deadline}
            return value
    def _prepare(self,sid,binding,token):
        value=self.ground.create(sid,binding,token,explicit=True)
        return self.ground.advance(value['interaction_id'],value['continuation_id'],binding,token,expected_revision=value['revision'])
    def close(self):
        with self.lock:
            self.ground.close();self.requests.clear()
            if self.ground.adapter is not None:self.ground.adapter.close()
