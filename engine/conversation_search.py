"""Staged owner-bound external search. All default/public Runtime paths stay off.

The host supplies trusted settings, a separate credential store and an accepted
safety port. Browser fields and page text cannot install these capabilities.
"""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from threading import RLock, BoundedSemaphore, Thread, Timer
import time
from uuid import uuid4
from urllib.parse import urlsplit

from engine.byok_contract import Attempt, ProviderFailure, canonical
from engine.conversation_search_provider import public_url
from engine.session_credentials import CredentialError

# Public lookup IDs resolve only on this server. No raw question is accepted.
TOPICS = {
    'chombo.updates': ('PRODUCT', 'Chombo 公開更新情報', 'Chombo release ImmortalFruit chombo_runtime', ('github.com',)),
    'chombo.issues': ('PRODUCT', 'Chombo 公開の既知不具合', 'Chombo issues ImmortalFruit chombo', ('github.com',)),
    'byok.openai': ('BYOK', 'OpenAI APIの公開設定・料金・保持情報', 'OpenAI API pricing data controls', ('openai.com', 'platform.openai.com', 'developers.openai.com')),
    'byok.anthropic': ('BYOK', 'Anthropic APIの公開設定・料金・保持情報', 'Anthropic API pricing data retention', ('anthropic.com', 'www.anthropic.com', 'docs.anthropic.com', 'platform.claude.com')),
    'byok.google': ('BYOK', 'Google APIの公開設定・料金・保持情報', 'Gemini API pricing data retention', ('ai.google.dev', 'cloud.google.com')),
    'install.macos': ('INSTALL', 'macOSの公式インストール案内', 'macOS install Apple support', ('support.apple.com',)),
    'install.windows': ('INSTALL', 'Windowsの公式インストール案内', 'Windows installation Microsoft support', ('support.microsoft.com',)),
    'event.mleague': ('EVENT', 'Mリーグの公式日程・結果案内', 'Mリーグ 日程 結果 公式', ('m-league.jp',)),
    'rules.mleague': ('EXTERNAL_RULES', 'Mリーグ公式ルール原文の紹介', 'Mリーグ 公式ルール', ('m-league.jp',)),
    'culture.mahjong': ('CULTURE', '麻雀の歴史・文化の公開資料', '麻雀 歴史 文化', ('ndl.go.jp', 'www.ndl.go.jp')),
}
PRICE_URL = 'https://brave.com/search/api/'
RETENTION_URL = 'https://api-dashboard.search.brave.com/privacy-policy'


class SearchFailure(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class SearchPolicy:
    config_revision: int
    account_policy_ref: str
    permitted_uses: frozenset[str]
    price_notice_ref: str
    retention_notice_ref: str
    owner_ack_at: str
    enabled: bool = False
    provider_id: str = 'BRAVE_WEB'
    endpoint_id: str = 'BRAVE_WEB_V1'

    def validate(self):
        refs = (self.account_policy_ref, self.price_notice_ref, self.retention_notice_ref)
        if (type(self.config_revision) is not int or self.config_revision < 1
                or type(self.enabled) is not bool or self.provider_id != 'BRAVE_WEB'
                or self.endpoint_id != 'BRAVE_WEB_V1'
                or type(self.permitted_uses) is not frozenset
                or not self.permitted_uses <= {'TRANSIENT_DISPLAY', 'GROUNDING', 'EVALUATION'}
                or any(type(v) is not str or not 1 <= len(v) <= 128 or not v.isascii()
                       or any(not (c.isalnum() or c in '._-:') for c in v) for v in refs)
                or type(self.owner_ack_at) is not str):
            raise SearchFailure('SEARCH_POLICY_UNCONFIRMED')
        try:
            stamp = datetime.fromisoformat(self.owner_ack_at)
            if stamp.tzinfo is None:
                raise ValueError()
        except ValueError:
            raise SearchFailure('SEARCH_POLICY_UNCONFIRMED') from None


class ConversationSearch:
    def __init__(self, binding, shared_slots, *, clock=time.monotonic, adapter=None,
                 credentials=None, safety_check=None, wall_clock=None):
        self.binding = binding
        self.shared_slots = shared_slots
        self.clock = clock
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc).isoformat())
        self.adapter = adapter
        self.credentials = credentials
        self.safety_check = safety_check
        self.lock = RLock()
        self.slot = BoundedSemaphore(1)
        self.settings = {}
        self.entries = {}
        self.closed = False

    def configure(self, context, token, policy):
        """Trusted host port, never exposed as an arbitrary request-body setting."""
        with self.lock:
            binding = self.binding(context)
            if self.closed or self.adapter is None or self.credentials is None or self.safety_check is None:
                raise SearchFailure('SEARCH_NOT_CONNECTED')
            if type(policy) is not SearchPolicy:
                raise SearchFailure('SEARCH_POLICY_UNCONFIRMED')
            policy.validate()
            revision = self.credentials.check(token, 'BRAVE_WEB')
            old = self.settings.get(binding)
            if old and policy.config_revision <= old['policy'].config_revision:
                raise SearchFailure('SEARCH_CONFIGURATION_CHANGED')
            self.settings[binding] = {'token': token, 'credential_revision': revision, 'policy': policy}
            for entry in self.entries.values():
                if entry['binding'] == binding:
                    self._discard(entry, 'EXPIRED', 'SEARCH_CONFIGURATION_CHANGED')

    def _configuration(self, context):
        binding = self.binding(context)
        if self.closed or self.adapter is None or self.safety_check is None:
            raise SearchFailure('SEARCH_NOT_CONNECTED')
        setting = self.settings.get(binding)
        if not setting or not setting['policy'].enabled:
            raise SearchFailure('SEARCH_DISABLED')
        policy = setting['policy']
        policy.validate()
        if 'TRANSIENT_DISPLAY' not in policy.permitted_uses:
            raise SearchFailure('SEARCH_USE_NOT_PERMITTED')
        try:
            self.credentials.check(setting['token'], 'BRAVE_WEB', setting['credential_revision'])
        except CredentialError:
            raise SearchFailure('SEARCH_CREDENTIAL_UNAVAILABLE') from None
        return binding, setting

    def create(self, topic_id, context, *, explicit=False, ttl=900, owner_check=None):
        with self.lock:
            if explicit is not True:
                raise SearchFailure('SEARCH_PERMISSION_REQUIRED')
            if type(topic_id) is not str or topic_id not in TOPICS:
                raise SearchFailure('LOCAL_SCOPE_UNRESOLVED')
            if type(ttl) is not int or not 1 <= ttl <= 900:
                raise SearchFailure('INVALID_REQUEST')
            if owner_check is not None and not callable(owner_check):
                raise SearchFailure('INVALID_REQUEST')
            if not self._owner_allowed(owner_check):
                raise SearchFailure('SEARCH_PARENT_UNAVAILABLE')
            binding, setting = self._configuration(context)
            for ref, entry in list(self.entries.items()):
                if self.clock() >= entry['deadline']:
                    self._discard(entry, 'EXPIRED', 'SEARCH_EXPIRED')
                    del self.entries[ref]
            if len(self.entries) >= 1024 or sum(e['binding'][:2] == binding[:2] for e in self.entries.values()) >= 128:
                raise SearchFailure('RESOURCE_LIMIT')
            _, label, query, _ = TOPICS[topic_id]
            transport = self.adapter.prepare(query)
            policy = setting['policy']
            preview = {'send_preview_id': str(uuid4()), 'provider': 'BRAVE_WEB',
                       'endpoint': transport['endpoint'], 'query': query, 'purpose': label,
                       'payload_digest': transport['payload_digest'], 'config_revision': policy.config_revision,
                       'price_notice_url': PRICE_URL, 'retention_notice_url': RETENTION_URL,
                       'local_ttl_seconds': ttl}
            entry = {'id': str(uuid4()), 'question_id': str(uuid4()), 'attempt_id': str(uuid4()),
                     'binding': binding, 'setting': deepcopy(setting), 'topic': topic_id,
                     'deadline': self.clock() + ttl, 'revision': 0, 'state': 'WAITING_SEND_PERMISSION',
                     'preview': preview, 'transport': transport,
                     'digest': hashlib.sha256(canonical(preview)).hexdigest(),
                     'attempt': None, 'result': None, 'reason': None, 'delivery': 'NOT_SENT',
                     'owner_check':owner_check}
            if not self._accepted(context, preview):
                raise SearchFailure('SAFETY_NOT_ACCEPTED')
            if not self._owner_allowed(owner_check):
                raise SearchFailure('SEARCH_PARENT_UNAVAILABLE')
            self.entries[entry['id']] = entry
            timer = Timer(ttl, self._expire_ref, args=(entry['id'],))
            timer.daemon = True
            entry['timer'] = timer
            timer.start()
            return self._public(entry)

    def _expire_ref(self, ref):
        with self.lock:
            entry = self.entries.get(ref)
            if entry is not None:
                self._discard(entry, 'EXPIRED', 'SEARCH_EXPIRED')

    def _accepted(self, context, preview):
        try:
            return self.safety_check(context, deepcopy(preview)) is True
        except Exception:
            return False

    @staticmethod
    def _owner_allowed(check):
        if check is None:return True
        try:return check() is True
        except Exception:return False

    def _entry(self, ref, context):
        binding = self.binding(context)
        if type(ref) is not str or ref not in self.entries or self.entries[ref]['binding'] != binding:
            raise SearchFailure('SEARCH_NOT_FOUND')
        entry = self.entries[ref]
        if entry['state'] in ('EXPIRED', 'CANCELLED', 'FAILED'):
            return entry
        try:
            if not self._owner_allowed(entry.get('owner_check')):
                raise SearchFailure('SEARCH_PARENT_UNAVAILABLE')
            _, setting = self._configuration(context)
            if setting != entry['setting']:
                raise SearchFailure('SEARCH_CONFIGURATION_CHANGED')
            if self.clock() >= entry['deadline']:
                raise SearchFailure('SEARCH_EXPIRED')
            if hashlib.sha256(canonical(entry['preview'])).hexdigest() != entry['digest']:
                raise SearchFailure('SEND_PREVIEW_CONFLICT')
            if not self._accepted(context, entry['preview']):
                raise SearchFailure('SAFETY_NOT_ACCEPTED')
        except SearchFailure as error:
            self._discard(entry, 'EXPIRED', error.code)
            raise
        return entry

    @staticmethod
    def _revision(entry, expected):
        if type(expected) is not int or expected != entry['revision']:
            raise SearchFailure('REVISION_CONFLICT')

    @staticmethod
    def _discard(entry, state, reason):
        if entry.get('timer') is not None:
            entry['timer'].cancel()
        if entry['attempt'] is not None:
            entry['attempt'].cancel()
            if entry['attempt'].started:
                entry['delivery'] = 'UNKNOWN'
        entry.update(state=state, result=None, reason=reason, revision=entry['revision'] + 1)
        entry['preview'] = None
        entry['transport'] = None
        entry['owner_check'] = None

    def _public(self, entry):
        return deepcopy({'interaction_id': entry['id'], 'revision': entry['revision'], 'state': entry['state'],
                         'expires_in_seconds': max(0, int(entry['deadline'] - self.clock())),
                         'search_preview': entry['preview'] if entry['state'] == 'WAITING_SEND_PERMISSION' else None,
                         'result': entry['result'], 'reason_code': entry['reason'], 'delivery_status': entry['delivery']})

    def read(self, ref, context):
        with self.lock:
            return self._public(self._entry(ref, context))

    def authorize(self, ref, preview_id, context, *, expected_revision, decision):
        with self.lock:
            entry = self._entry(ref, context)
            self._revision(entry, expected_revision)
            if (entry['state'] != 'WAITING_SEND_PERMISSION' or type(preview_id) is not str
                    or entry['preview']['send_preview_id'] != preview_id):
                raise SearchFailure('SEND_PREVIEW_CONFLICT')
            if decision not in ('ALLOW', 'DENY'):
                raise SearchFailure('INVALID_DECISION')
            if decision == 'DENY':
                self._discard(entry, 'CANCELLED', 'USER_CANCELLED')
                return self._public(entry)
            if not self.slot.acquire(blocking=False):
                raise SearchFailure('RESOURCE_LIMIT')
            if not self.shared_slots.acquire(blocking=False):
                self.slot.release()
                raise SearchFailure('RESOURCE_LIMIT')
            attempt = Attempt()
            attempt.claim = lambda: self._claim(ref, context, attempt)
            entry.update(state='RUNNING', attempt=attempt, revision=entry['revision'] + 1)
            thread = Thread(target=self._work, args=(ref, context, attempt), daemon=True, name='chombo-search')
            try:
                thread.start()
            except Exception:
                self.slot.release()
                self.shared_slots.release()
                self._discard(entry, 'FAILED', 'WORKER_UNAVAILABLE')
                raise SearchFailure('WORKER_UNAVAILABLE') from None
            return self._public(entry)

    def _claim(self, ref, context, attempt):
        with self.lock:
            entry = self._entry(ref, context)
            if entry['state'] != 'RUNNING' or entry['attempt'] is not attempt or attempt.cancelled.is_set():
                raise ProviderFailure('USER_CANCELLED')

    def _work(self, ref, context, attempt):
        try:
            with self.lock:
                entry = self._entry(ref, context)
                setting = entry['setting']
                timeout = min(30, entry['deadline'] - self.clock())
                transport = deepcopy(entry['transport'])
            results = self.adapter.send(transport, setting['token'], setting['credential_revision'], attempt, timeout=timeout)
            with self.lock:
                entry = self._entry(ref, context)
                if entry['state'] != 'RUNNING' or attempt.cancelled.is_set():
                    return
                citations = self._citations(entry, results)
                entry.update(state='COMPLETED', result={
                    'locale': 'ja-JP', 'domain': 'EXTERNAL',
                    'notice': '外部の検索抜粋です。本文・事実・現在の版との一致は未確認です。麻雀規則の適用・戦術助言には使用しません。',
                    'citations': citations}, revision=entry['revision'] + 1, delivery='STARTED')
        except Exception as error:
            with self.lock:
                entry = self.entries.get(ref)
                if entry and entry['state'] == 'RUNNING':
                    code = error.code if isinstance(error, (SearchFailure, ProviderFailure)) else 'SEARCH_OUTPUT_INVALID'
                    self._discard(entry, 'FAILED', code)
                    entry['delivery'] = getattr(error, 'delivery', 'UNKNOWN' if attempt.started else 'NOT_SENT')
        finally:
            self.slot.release()
            self.shared_slots.release()

    def _citations(self, entry, results):
        citations = []
        _, _, _, hosts = TOPICS[entry['topic']]
        if type(results) is not list or len(results) > 5:
            raise SearchFailure('SEARCH_OUTPUT_INVALID')
        seen = set()
        for result in results:
            if type(result) is not dict:
                raise SearchFailure('SEARCH_OUTPUT_INVALID')
            try:
                url = public_url(result.get('url'), hosts)
                if entry['topic'].startswith('chombo.'):
                    parts = urlsplit(url).path.split('/')
                    if (len(parts) < 3 or parts[1] != 'ImmortalFruit'
                            or parts[2] not in ('chombo', 'chombo_runtime', 'chombo_runtime_archive')):
                        raise ValueError('INVALID_SOURCE_URL')
            except ValueError:
                raise SearchFailure('SEARCH_SOURCE_UNAVAILABLE') from None
            title, snippet = result.get('title'), result.get('description')
            if (type(title) is not str or not 1 <= len(title) <= 300 or type(snippet) is not str
                    or len(snippet) > 2000 or any(ord(c) < 32 and c not in '\n\t' for c in title + snippet)):
                raise SearchFailure('SEARCH_OUTPUT_INVALID')
            if url in seen:
                continue
            seen.add(url)
            # No HTML interpretation, inferred publication dates, or model-made URLs.
            content = {'url': url, 'title': title, 'snippet': snippet}
            citations.append({**content, 'source_id': str(uuid4()), 'published_at': None,
                              'retrieved_at': self.wall_clock(), 'verification_level': 'SEARCH_SNIPPET',
                              'content_digest': hashlib.sha256(canonical(content)).hexdigest()})
        return citations

    def cancel(self, ref, context, *, expected_revision):
        with self.lock:
            entry = self._entry(ref, context)
            self._revision(entry, expected_revision)
            self._discard(entry, 'CANCELLED', 'USER_CANCELLED')
            return self._public(entry)

    def close(self):
        with self.lock:
            self.closed = True
            if callable(getattr(self.adapter, 'close', None)):
                self.adapter.close()
            for entry in self.entries.values():
                self._discard(entry, 'CANCELLED', 'RUNTIME_STOPPING')
            self.entries.clear()
            self.settings.clear()
            if self.credentials is not None:
                self.credentials.close()
