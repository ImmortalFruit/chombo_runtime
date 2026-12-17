"""Staged I53-02 operation dispatcher, not an advertised HTTP/API capability.

Only a trusted composition root supplies the context factory and host guard.
JSON never supplies an owner, credential token, adapter, or permission grant.
Search remains outside this bounded dispatcher; legacy targets use a private delegate.
"""
from copy import deepcopy
import hashlib
from threading import RLock
from uuid import UUID

from engine.byok_contract import canonical
from engine.conversation_session import ConversationFailure
from engine.conversation_topics import TOPICS, classify

OPERATIONS = ('interaction.create', 'interaction.read', 'interaction.list',
              'interaction.confirm', 'interaction.advance',
              'interaction.authorize_send', 'interaction.cancel', 'interaction.retry')
REVISION = {'interaction_id', 'expected_revision'}
INPUTS = {
    'interaction.create': {'runtime_instance_id', 'channel', 'question', 'target'},
    'interaction.list': {'runtime_instance_id'},
    'interaction.read': {'interaction_id'},
    'interaction.confirm': REVISION | {'choice_id'},
    'interaction.advance': REVISION | {'continuation_id'},
    'interaction.authorize_send': REVISION | {'send_preview_id', 'decision'},
    'interaction.cancel': REVISION,
    'interaction.retry': REVISION | {'failure_id'},
}


def _id(value):
    if type(value) is not str:
        return False
    try:
        parsed = UUID(value)
        return parsed.version == 4 and str(parsed) == value
    except ValueError:
        return False


def validate(request):
    """Closed staged 1.2 conversation branch; no permissive JSON passthrough."""
    try:
        if len(canonical(request)) > 65536:
            raise ConversationFailure('RESOURCE_LIMIT')
        if (type(request) is not dict or set(request) != {
                'contract_id', 'contract_version', 'request_id', 'operation', 'input'}
                or request['contract_id'] != 'chombo.application'
                or request['contract_version'] != '1.2.0' or not _id(request['request_id'])):
            raise ConversationFailure('INVALID_REQUEST')
        operation = request['operation']
        if type(operation) is not str or operation not in INPUTS:
            raise ConversationFailure('CAPABILITY_UNAVAILABLE')
        data = request['input']
        legacy_create=operation=='interaction.create' and type(data) is dict and (
            'conversation_ref_id' in data or type(data.get('target')) is dict and data['target'].get('kind') in ('POSITION','KNOWLEDGE'))
        legacy_confirm=operation=='interaction.confirm' and type(data) is dict and 'confirmation_id' in data
        if legacy_create or legacy_confirm:
            from engine.application_schema import inputs_for, validate as check
            check(data,inputs_for('1.1.0')[operation])
            if legacy_create:
                if data['channel']=='CODEX':raise ConversationFailure('CAPABILITY_UNAVAILABLE')
                if len(data.get('question','').encode('utf-8'))>16384:raise ConversationFailure('INVALID_REQUEST')
            return
        if type(data) is not dict or set(data) != INPUTS[operation]:
            raise ConversationFailure('INVALID_REQUEST')
        for key in ('interaction_id', 'choice_id', 'continuation_id', 'send_preview_id'):
            if key in data and not _id(data[key]):
                raise ConversationFailure('INVALID_REQUEST')
        if 'expected_revision' in data and (type(data['expected_revision']) is not int
                or not 0 <= data['expected_revision'] <= 9007199254740991):
            raise ConversationFailure('INVALID_REQUEST')
        if 'runtime_instance_id' in data and (type(data['runtime_instance_id']) is not str
                or not 1 <= len(data['runtime_instance_id']) <= 80):
            raise ConversationFailure('INVALID_REQUEST')
        if operation == 'interaction.create':
            if (type(data['channel']) is not str or data['channel'] not in ('LOCAL_TEMPLATE', 'STANDALONE_BYOK')
                    or type(data['question']) is not str or not data['question'].strip()
                    or len(data['question'].encode('utf-8')) > 16384):
                raise ConversationFailure('INVALID_REQUEST')
            target = data['target']
            if (type(target) is not dict or set(target) != {'kind', 'topic_hint', 'context_ref_id', 'search_request'}
                    or target['kind'] != 'CONVERSATION'
                    or target['topic_hint'] is not None and (type(target['topic_hint']) is not str or target['topic_hint'] not in TOPICS)
                    or target['context_ref_id'] is not None and not _id(target['context_ref_id'])
                    or target['search_request'] != {'kind': 'NONE'}):
                raise ConversationFailure('INVALID_REQUEST')
        if operation == 'interaction.authorize_send' and data['decision'] not in ('ALLOW', 'DENY'):
            raise ConversationFailure('INVALID_REQUEST')
    except ConversationFailure:
        raise
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ConversationFailure('INVALID_REQUEST') from None


class ConversationDispatcher:
    """One trusted owner binding per call; duplicate mutations never execute twice.

    Request ledgers store only a digest and an opaque interaction reference.
    Replays re-read current state and recheck credentials/evidence, never cached
    answer text. The default guard denies every call, including local answers.
    """
    def __init__(self, session, instance_id, context_factory, *, host_guard=None, legacy=None):
        self.session = session
        self.instance_id = instance_id
        self.context_factory = context_factory
        self.host_guard = host_guard
        self.legacy = legacy
        self.lock = RLock()
        self.requests = {}
        self.closed = False

    def available(self):
        try:
            return (not self.closed and self.host_guard is not None and self.host_guard() is True
                    and self.session.adapter is not None and self.session.safety_check is not None)
        except Exception:
            return False

    def _context(self, credential_binding):
        if (type(credential_binding) is not tuple or len(credential_binding) != 2
                or credential_binding[0] not in ('openai', 'anthropic', 'google')
                or any(type(value) is not str or not value for value in credential_binding)):
            raise ConversationFailure('OWNER_REQUIRED')
        try:
            context = self.context_factory(credential_binding)
            binding = self.session._binding(context)
        except Exception:
            raise ConversationFailure('OWNER_UNAVAILABLE') from None
        if (context.instance_id != self.instance_id
                or context.application.credential_binding != credential_binding):
            raise ConversationFailure('OWNER_UNAVAILABLE')
        return context, binding

    def _read(self, reference, context):
        if self.legacy is not None and self.legacy.owns(reference):
            return self.legacy.read(reference,context)
        try:
            return self.session.read(reference, context)
        except ConversationFailure:
            # Session.read deliberately rejects cancelled/expired continuations.
            # Status disclosure may show those terminal states, never old text.
            with self.session.lock:
                entry = self.session.entries.get(reference)
                if (entry and entry['binding'] == self.session._binding(context)
                        and entry['state'] in ('CANCELLED', 'EXPIRED')):
                    value = self.session._public(entry)
                    value.update(result=None, send_preview=None, continuation_id=None)
                    return value
            raise

    def invoke(self, request, credential_binding):
        with self.lock:
            if self.closed:
                raise ConversationFailure('RUNTIME_STOPPING')
            try:
                accepted = self.host_guard is not None and self.host_guard() is True
            except Exception:
                accepted = False
            if not accepted:
                raise ConversationFailure('HOST_GUARD_UNAVAILABLE')
            request = deepcopy(request)
            validate(request)
            context, binding = self._context(credential_binding)
            operation, data = request['operation'], request['input']
            if 'runtime_instance_id' in data and data['runtime_instance_id'] != self.instance_id:
                raise ConversationFailure('INSTANCE_MISMATCH')
            now = self.session.clock()
            key = (binding[:2], request['request_id'])
            digest = hashlib.sha256(canonical(request)).hexdigest()
            previous = self.requests.get(key)
            if previous:
                if previous['digest'] != digest:
                    raise ConversationFailure('REQUEST_ID_CONFLICT')
                if previous['binding'] != binding or previous['deadline'] <= now:
                    raise ConversationFailure('CONTEXT_EXPIRED')
                return self._read(previous['reference'], context)
            if operation == 'interaction.list':
                with self.session.lock:
                    references = [ref for ref, entry in self.session.entries.items() if entry['binding'] == binding]
                values=[self._read(ref,context) for ref in references]
                if self.legacy is not None:values.extend(self.legacy.listing(context))
                return {'interactions':values}
            if operation == 'interaction.read':
                return self._read(data['interaction_id'], context)
            if len(self.requests) >= 1024 or sum(k[0] == binding[:2] for k in self.requests) >= 128:
                raise ConversationFailure('RESOURCE_LIMIT')
            legacy_operation=(operation=='interaction.create' and (
                'target' not in data or data['target'].get('kind')!='CONVERSATION')) or (
                operation!='interaction.create' and self.legacy is not None and self.legacy.owns(data.get('interaction_id')))
            if legacy_operation:
                if self.legacy is None:raise ConversationFailure('CAPABILITY_UNAVAILABLE')
                value=self.legacy.invoke(operation,data,context)
            elif operation == 'interaction.create':
                target = data['target']
                # A hint may confirm a locally resolved topic, never override it.
                if target['topic_hint'] is not None:
                    with self.session.lock:
                        inherited=self.session._entry(target['context_ref_id'],context)['topics'] if target['context_ref_id'] else ()
                        intent=classify(data['question'],inherited=inherited)
                    if intent['decision']!='RESOLVED' or target['topic_hint'] not in intent.get('topics',()):
                        raise ConversationFailure('TOPIC_HINT_CONFLICT')
                value = self.session.create(data['question'], context,
                    context_ref_id=target['context_ref_id'], generate=data['channel'] == 'STANDALONE_BYOK')
            else:
                if operation=='interaction.confirm' and 'confirmation_id' in data:raise ConversationFailure('INVALID_REQUEST')
                reference, revision = data['interaction_id'], data['expected_revision']
                if operation == 'interaction.cancel':
                    value = self.session.cancel(reference, context, expected_revision=revision)
                elif operation == 'interaction.confirm':
                    value = self.session.confirm(reference, data['choice_id'], context, expected_revision=revision)
                elif operation == 'interaction.advance':
                    value = self.session.advance(reference, data['continuation_id'], context, expected_revision=revision)
                elif operation=='interaction.authorize_send':
                    value = self.session.authorize_send(reference, data['send_preview_id'], context,
                        expected_revision=revision, decision=data['decision'])
                else:raise ConversationFailure('CAPABILITY_UNAVAILABLE')
            if legacy_operation:deadline=self.legacy.deadline(value['interaction_id'])
            else:
                with self.session.lock:deadline=self.session.entries[value['interaction_id']]['deadline']
            self.requests[key] = {'digest': digest, 'reference': value['interaction_id'], 'deadline': deadline, 'binding': binding}
            return deepcopy(value)

    def close(self):
        with self.lock:
            self.closed = True
            self.requests.clear()
            if self.legacy is not None:self.legacy.close()
