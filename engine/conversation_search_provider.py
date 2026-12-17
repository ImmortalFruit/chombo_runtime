"""Fixed-host Brave search transport; no page fetch, proxy, redirects or retry.

Internal only. The Runtime does not install a search credential/API route yet.
"""
from copy import deepcopy
import hashlib
import http.client
import ipaddress
import ssl
import threading
import time
from urllib.parse import urlencode, urlsplit, unquote

from engine.byok_contract import ProviderFailure, canonical
from engine.rule_drafts import strict_json
from engine.session_credentials import SessionCredentials, CredentialError
from engine.security_ports import PayloadSeals, SecurityFailure

HOST = 'api.search.brave.com'
PATH = '/res/v1/web/search'
ENDPOINT = 'https://' + HOST + PATH
MAX_BYTES = 1048576


class SearchCredentials(SessionCredentials):
    """Separate volatile store; explanation-provider tokens never work here."""
    PROVIDERS = ('BRAVE_WEB',)

    def open(self, provider='BRAVE_WEB'):
        return super().open(provider)

    def execute(self, token, action, body, provider='BRAVE_WEB'):
        return super().execute(token, action, body, provider)


def public_url(value, hosts):
    """Closed official-host projection. Never opens a socket or resolves a URL."""
    if type(value) is not str or not value or len(value) > 2048:
        raise ValueError('INVALID_SOURCE_URL')
    if any(ord(c) < 33 or ord(c) > 126 for c in value) or '\\' in value:
        raise ValueError('INVALID_SOURCE_URL')
    parts = urlsplit(value)
    if (parts.scheme != 'https' or parts.hostname not in hosts or parts.username is not None
            or parts.password is not None or parts.port not in (None, 443)):
        raise ValueError('INVALID_SOURCE_URL')
    decoded_path = unquote(parts.path)
    if '\\' in decoded_path or any(segment in ('.', '..') for segment in decoded_path.split('/')):
        raise ValueError('INVALID_SOURCE_URL')
    try:
        ipaddress.ip_address(parts.hostname)
    except ValueError:
        pass
    else:
        raise ValueError('INVALID_SOURCE_URL')
    return value


class BraveSearchAdapter:
    def __init__(self, credentials, *, transport=None):
        self.credentials = credentials
        self.transport = transport or self._https
        self.seals = PayloadSeals()

    def prepare(self, query):
        if (type(query) is not str or not query or len(query) > 200
                or len(query.encode('utf-8')) > 600 or len(query.split()) > 75
                or any(ord(c) < 32 or ord(c) == 127 for c in query)):
            raise ProviderFailure('LOCAL_SCOPE_UNRESOLVED')
        params = dict(q=query, count=5, spellcheck='false', text_decorations='false', result_filter='web')
        return self.seals.register({'provider': 'BRAVE_WEB', 'endpoint': ENDPOINT, 'params': params,
                'payload_digest': hashlib.sha256(canonical(params)).hexdigest()})

    def send(self, preview, token, revision, attempt, *, timeout):
        # Even internal callers cannot change endpoint, parameter set or digest.
        try:
            if type(timeout) not in (int, float) or not 0 < timeout <= 30:
                raise SecurityFailure()
            expected = deepcopy(preview)
            self.seals.consume(expected, attempt)
        except (SecurityFailure, TypeError, ValueError):
            raise ProviderFailure('SEND_PREVIEW_CONFLICT') from None
        try:
            secret = self.credentials.use(token, 'BRAVE_WEB', revision)
        except CredentialError as error:
            raise ProviderFailure(error.code) from None
        headers = {'Accept': 'application/json', 'Accept-Encoding': 'identity', 'X-Subscription-Token': secret}
        try:
            raw = self.transport(expected['params'], headers, attempt, timeout)
            if type(raw) is not bytes or len(raw) > MAX_BYTES:
                raise ProviderFailure('SEARCH_OUTPUT_INVALID', 'STARTED')
            if secret.encode('utf-8') in raw:
                raise ProviderFailure('SEARCH_OUTPUT_INVALID', 'STARTED')
            data = strict_json(raw)
            if secret in canonical(data).decode('utf-8'):
                raise ProviderFailure('SEARCH_OUTPUT_INVALID', 'STARTED')
            if type(data) is not dict or type(data.get('query')) is not dict:
                raise ValueError()
            query = data['query']
            if query.get('original') != expected['params']['q']:
                raise ProviderFailure('SEARCH_QUERY_MISMATCH', 'STARTED')
            if query.get('altered') not in (None, expected['params']['q']):
                raise ProviderFailure('SEARCH_QUERY_CHANGED', 'STARTED')
            web = data.get('web', {})
            if type(web) is not dict or type(web.get('results', [])) is not list:
                raise ValueError()
            return web.get('results', [])[:5]
        except ProviderFailure:
            raise
        except (ValueError, TypeError, KeyError, RecursionError, UnicodeError):
            raise ProviderFailure('SEARCH_OUTPUT_INVALID', 'STARTED') from None
        except Exception:
            raise ProviderFailure('DELIVERY_UNKNOWN' if attempt.started else 'TRANSPORT_FAILED',
                                  'UNKNOWN' if attempt.started else 'NOT_SENT') from None
        finally:
            headers.clear()
            secret = None

    def close(self):
        self.seals.close()

    @staticmethod
    def _https(params, headers, attempt, timeout):
        connection = http.client.HTTPSConnection(HOST, timeout=min(10, timeout), context=ssl.create_default_context())
        deadline = time.monotonic() + timeout
        with attempt.lock:
            if attempt.cancelled.is_set():
                raise ProviderFailure('USER_CANCELLED')
            attempt.connection = connection
        timer = threading.Timer(timeout, attempt.cancel)
        timer.daemon = True
        timer.start()
        try:
            connection.connect()
            attempt.claim()
            with attempt.lock:
                if attempt.cancelled.is_set():
                    raise ProviderFailure('USER_CANCELLED')
                connection.sock.settimeout(max(.001, deadline - time.monotonic()))
                attempt.started = True
            connection.request('GET', PATH + '?' + urlencode(params), headers=headers)
            response = connection.getresponse()
            if response.status != 200:
                code = ('AUTHENTICATION_FAILED' if response.status in (401, 403) else
                        'RATE_LIMITED' if response.status == 429 else
                        'BILLING_REQUIRED' if response.status == 402 else
                        'SEARCH_UNAVAILABLE' if response.status >= 500 else 'SEARCH_REQUEST_REJECTED')
                raise ProviderFailure(code, 'STARTED')
            if (response.getheader('Content-Encoding', 'identity') != 'identity'
                    or response.getheader('Content-Type', '').split(';')[0].strip().lower() != 'application/json'):
                raise ProviderFailure('SEARCH_OUTPUT_INVALID', 'STARTED')
            raw = response.read(MAX_BYTES + 1)
            if time.monotonic() >= deadline or attempt.cancelled.is_set():
                raise ProviderFailure('DELIVERY_UNKNOWN', 'UNKNOWN')
            return raw
        finally:
            timer.cancel()
            connection.close()
            with attempt.lock:
                attempt.connection = None
