"""Runtime-owned compound search transport. No raw questions retained."""
from copy import deepcopy
import hashlib
from engine.byok_contract import canonical
from engine.conversation_search import SearchFailure
from engine.conversation_search_contract import check_request
from engine.conversation_search_link import ConversationSearchLink

class ConversationSearchDispatcher:
    def __init__(self,conversation,search):
        self.link=ConversationSearchLink(conversation,search);self.requests={}

    def available(self):return self.link.available()

    def invoke(self,request,binding,token):
        link=self.link
        with link.lock:
            if not self.available():raise SearchFailure('HOST_GUARD_UNAVAILABLE')
            request=deepcopy(request);check_request(request);data=request['input'];op=request['operation']
            if data['runtime_instance_id']!=link.conversation.instance_id:raise SearchFailure('INSTANCE_MISMATCH')
            # Credential generation/policy are checked even for replay or clarification.
            context=link.search._context(token);search_binding=link.search._binding(context)
            now=link.conversation.session.clock()
            self.requests={k:v for k,v in self.requests.items() if v['lease'][1]>now}
            key=(binding,token,request['request_id']);digest=hashlib.sha256(canonical(request)).hexdigest()
            prior=self.requests.get(key)
            if prior:
                if prior['digest']!=digest:raise SearchFailure('REQUEST_ID_CONFLICT')
                if link._parent(prior['parent'],binding)!=prior['lease'] or search_binding!=prior['search_binding']:
                    raise SearchFailure('SEARCH_PARENT_UNAVAILABLE')
                if prior['ref']:
                    value=link.read(prior['ref'],binding,token)
                    return {'state':'PREVIEW' if op.endswith('prepare') else 'SEARCH','choices':[],'search':value}
                return deepcopy(prior['value'])
            if op.endswith('.read'):
                return {'state':'SEARCH','choices':[],'search':link.read(data['interaction_id'],binding,token)}
            if len(self.requests)>=1024 or sum(k[0]==binding for k in self.requests)>=128:raise SearchFailure('RESOURCE_LIMIT')
            if op.endswith('.prepare'):
                parent=data['parent_interaction_id'];lease=link._parent(parent,binding)
                value=link.prepare(parent,binding,token,data['question'],explicit=True,topic_id=data['topic_id'])
            else:
                ref=data['interaction_id'];link._linked(ref,binding,token);record=link.links[ref]
                parent=record['parent'];lease=record['lease']
                if op.endswith('.authorize'):
                    item=link.authorize(ref,data['send_preview_id'],binding,token,expected_revision=data['expected_revision'],decision=data['decision'])
                else:item=link.cancel(ref,binding,token,expected_revision=data['expected_revision'])
                value={'state':'SEARCH','choices':[],'search':item}
            link.search.credentials.execute(token,'activity',{})
            self.requests[key]={'digest':digest,'parent':parent,'lease':lease,'search_binding':search_binding,
                'ref':value['search']['interaction_id'] if value['search'] else None,
                'value':deepcopy(value) if value['search'] is None else None}
            return value

    def close(self):
        with self.link.lock:self.link.close();self.requests.clear()
