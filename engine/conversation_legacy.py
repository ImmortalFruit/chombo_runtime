"""Private 1.2 delegation to qualified 1.1 interaction execution.

The new dispatcher owns IDs and idempotency. The legacy wire entry points never
receive delegated IDs or share their request cache with this adapter.
"""
from copy import deepcopy
from engine.application_schema import inputs_for, validate, json_tree
from engine.conversation_session import ConversationFailure
from engine.navigator import NavigatorError, _plain
from engine.dialogue_knowledge import KnowledgeUnavailable
from engine.session_credentials import CredentialError

OPERATIONS={'interaction.create','interaction.read','interaction.confirm','interaction.cancel',
            'interaction.authorize_send','interaction.retry'}


class LegacyTargetDelegate:
    def __init__(self, services, accepted):
        self.services=services;self.accepted=accepted;self.entries={};self.closed=False

    def owns(self, reference):
        with self.services.lock:return reference in self.entries

    def _binding(self, context):
        if self.closed:raise ConversationFailure('RUNTIME_STOPPING')
        try:
            if self.accepted() is not True:raise ConversationFailure('HOST_GUARD_UNAVAILABLE')
            return self.services.conversation_plans._binding(context)
        except ConversationFailure:raise
        except Exception:raise ConversationFailure('OWNER_UNAVAILABLE') from None

    def _entry(self, reference, context, *, allow_expired=False):
        binding=self._binding(context)
        entry=self.entries.get(reference)
        if entry is None or entry['binding']!=binding:raise ConversationFailure('CONTEXT_NOT_FOUND')
        if not allow_expired and self.services.clock()>=entry['deadline']:raise ConversationFailure('CONTEXT_EXPIRED')
        return entry

    def _send_allowed(self, reference, context):
        # Called at the old transport's final claim, under the services RLock.
        # Never acquire the dispatcher lock from this path.
        try:
            self._entry(reference,context)
            item=self.services.interactions[reference]
            preview=item.get('preview')
            if not preview:return False
            check=self.services.conversation_plans.safety_check
            return check is not None and check(context,deepcopy(preview)) is True
        except Exception:return False

    def invoke(self, operation, inputs, context):
        if operation not in OPERATIONS:raise ConversationFailure('CAPABILITY_UNAVAILABLE')
        with self.services.lock:
            binding=self._binding(context)
            data=deepcopy(inputs)
            if operation=='interaction.create':
                if 'target' not in data:
                    data['target']={'kind':'POSITION','conversation_ref_id':data.pop('conversation_ref_id'),'intent':data.pop('intent')}
                target=data.get('target',{})
                if target.get('kind') not in ('POSITION','KNOWLEDGE'):raise ConversationFailure('INVALID_REQUEST')
                validate(data,inputs_for('1.1.0')[operation])
            else:
                self._entry(data['interaction_id'],context,allow_expired=True)
                validate(data,inputs_for('1.1.0')[operation])
                if operation=='interaction.authorize_send' and data['decision']=='ALLOW' and not self._send_allowed(data['interaction_id'],context):
                    raise ConversationFailure('SAFETY_NOT_ACCEPTED')
            try:
                value=self.services.interaction(self.services.runtime.application,operation,data,
                    version='1.1.0',binding=context.application.credential_binding,delegated=True)
            except (NavigatorError,KnowledgeUnavailable,CredentialError) as error:
                raise ConversationFailure(error.code) from None
            if operation=='interaction.create':
                reference=value['interaction_id'];item=self.services.interactions[reference]
                item['conversation_delegate']=True
                item['binding']=context.application.credential_binding
                self.entries[reference]={'binding':binding,'deadline':item['deadline']}
                item['delegation_check']=lambda:self._send_allowed(reference,context)
            self._binding(context)  # Recheck before disclosure after calculation.
            value=_plain(value)
            json_tree(value)
            value['knowledge_ref']=None  # Original document paths remain private.
            from engine.runtime_application import INTERACTION_V11
            validate(value,INTERACTION_V11)
            if value.get('target') is None:raise ConversationFailure('OUTPUT_INVALID')
            return deepcopy(value)

    def read(self, reference, context):
        return self.invoke('interaction.read',{'interaction_id':reference},context)

    def listing(self, context):
        with self.services.lock:
            binding=self._binding(context)
            return [self.read(ref,context) for ref,entry in self.entries.items()
                    if entry['binding']==binding]

    def deadline(self, reference):
        with self.services.lock:return self.entries[reference]['deadline']

    def close(self):
        with self.services.lock:
            self.closed=True
            for ref in self.entries:
                item=self.services.interactions.get(ref)
                if not item:continue
                self.services.byok.cancel(item)
                item['public'].update(state='CANCELLED',reason_code='RUNTIME_STOPPING',result=None,send_preview=None,
                                      revision=item['public']['revision']+1)
                for key in ('question','evidence','facts','preview'):item.pop(key,None)
            self.entries.clear()
