"""Runtime-owned grounding session and bounded owner-specific request replay."""
from copy import deepcopy
from threading import RLock
from engine.search_grounding import SearchGrounding,digest,GroundingFailure
from engine.search_grounding_contract import check_request

class SearchGroundingDispatcher:
    def __init__(self,link,*,adapter=None,host_guard=None,safety_check=None):
        self.ground=SearchGrounding(link,adapter=adapter,host_guard=host_guard,safety_check=safety_check)
        self.lock=RLock();self.requests={}
    def available(self):return self.ground.available()
    def expire_unavailable(self):
        with self.lock:
            if self.available():return
            with self.ground.lock:
                for entry in self.ground.entries.values():self.ground._discard(entry,'EXPIRED','GROUNDING_NOT_AVAILABLE')
            self.requests.clear()
    def invoke(self,request,binding,token):
        with self.lock:
            if not self.available():
                self.expire_unavailable();raise GroundingFailure('HOST_GUARD_UNAVAILABLE')
            request=deepcopy(request);check_request(request);data=request['input'];op=request['operation'];ground=self.ground
            if data['runtime_instance_id']!=ground.link.conversation.instance_id:raise GroundingFailure('INSTANCE_MISMATCH')
            now=ground.link.conversation.session.clock();self.requests={k:v for k,v in self.requests.items() if v['deadline']>now}
            key=(binding,token,request['request_id']);hashed=digest(request);prior=self.requests.get(key)
            if prior:
                if prior['digest']!=hashed:raise GroundingFailure('REQUEST_ID_CONFLICT')
                return ground.read(prior['ref'],binding,token)
            if op.endswith('.read'):return ground.read(data['interaction_id'],binding,token)
            if len(self.requests)>=1024 or sum(k[0]==binding for k in self.requests)>=128:raise GroundingFailure('RESOURCE_LIMIT')
            if op.endswith('.create'):value=ground.create(data['source_interaction_id'],binding,token,explicit=True)
            elif op.endswith('.advance'):value=ground.advance(data['interaction_id'],data['continuation_id'],binding,token,expected_revision=data['expected_revision'])
            elif op.endswith('.authorize'):value=ground.authorize(data['interaction_id'],data['send_preview_id'],binding,token,expected_revision=data['expected_revision'],decision=data['decision'])
            else:value=ground.cancel(data['interaction_id'],binding,token,expected_revision=data['expected_revision'])
            # Only a successful new explicit gesture renews activity, never replay/read.
            ground.adapter.credentials.execute(binding[1],'activity',{},binding[0]);ground.link.search.credentials.execute(token,'activity',{})
            with ground.lock:deadline=ground.entries[value['interaction_id']]['deadline']
            self.requests[key]={'digest':hashed,'ref':value['interaction_id'],'deadline':deadline}
            return value
    def close(self):
        with self.lock:
            self.ground.close();self.requests.clear()
            if self.ground.adapter is not None:self.ground.adapter.close()
