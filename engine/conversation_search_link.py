"""Trusted host bridge for compound conversation/search owners; no HTTP grants.

Questions resolve to fixed public search topics locally. Only an explicit host
call creates a preview; search authorization remains separate and single-use.
No snippet is forwarded to an explanation provider by this bridge.
"""
from dataclasses import replace
import re
from threading import RLock
import unicodedata

from engine.conversation_interpretation import inspect_question
from engine.conversation_search import SearchFailure, TOPICS


def search_topics(question):
    text=unicodedata.normalize('NFKC',inspect_question(question)).casefold()
    choices=[]
    if 'chombo' in text:
        if re.search('不具合|エラー|障害|issue',text):choices.append('chombo.issues')
        if re.search('更新|最新|リリース|release',text):choices.append('chombo.updates')
        if not choices:choices.extend(('chombo.updates','chombo.issues'))
    providers=(('byok.openai',r'openai'),('byok.anthropic',r'anthropic|claude'),('byok.google',r'google|gemini'))
    if re.search(r'api|byok|料金|保持|設定',text):
        matched=[topic for topic,pattern in providers if re.search(pattern,text)]
        choices.extend(matched or ([topic for topic,_ in providers] if re.search(r'api|byok',text) else []))
    if re.search('インストール|導入',text):
        if re.search(r'macos|mac os|mac|マック',text):choices.append('install.macos')
        if re.search(r'windows|ウィンドウズ',text):choices.append('install.windows')
    if re.search(r'mリーグ|mleague|m-league',text):
        if re.search('日程|結果|ニュース|開催',text):choices.append('event.mleague')
        if re.search('ルール|規則',text):choices.append('rules.mleague')
        if not any(topic in choices for topic in ('event.mleague','rules.mleague')):
            choices.extend(('event.mleague','rules.mleague'))
    if '麻雀' in text and re.search('歴史|文化',text):choices.append('culture.mahjong')
    return tuple(dict.fromkeys(choices))


class ConversationSearchLink:
    def __init__(self,conversation,search):
        self.conversation=conversation;self.search=search
        self.lock=RLock();self.links={};self.closed=False

    def available(self):
        try:
            return (not self.closed and self.conversation.available() and self.search.available()
                    and self.conversation.instance_id==self.search.instance
                    and self.conversation.session.slots is self.search.search.shared_slots)
        except Exception:return False

    def _parent(self,ref,credential_binding):
        if not self.available():raise SearchFailure('SEARCH_LINK_UNAVAILABLE')
        try:
            # Never retain this lock while acquiring the search/dispatcher lock.
            with self.conversation.session.lock:
                context,binding=self.conversation._context(credential_binding)
                entry=self.conversation.session._entry(ref,context)
                if entry['state']!='COMPLETED':raise ValueError()
                return (binding,entry['deadline'],entry['revision'])
        except Exception:raise SearchFailure('SEARCH_PARENT_UNAVAILABLE') from None

    def _guard(self,ref,credential_binding,lease):
        try:return self._parent(ref,credential_binding)==lease
        except Exception:return False

    def _prune(self):
        now=self.conversation.session.clock()
        expired={ref:link for ref,link in self.links.items() if link['lease'][1]<=now}
        if not expired:return
        self.links={ref:link for ref,link in self.links.items() if ref not in expired}
        retained={link['binding'] for link in self.links.values()}
        with self.search.search.lock:
            for ref,link in expired.items():
                entry=self.search.search.entries.get(ref)
                if entry:self.search.search._discard(entry,'EXPIRED','SEARCH_PARENT_UNAVAILABLE')
                if link['binding'] not in retained:self.search.search.settings.pop(link['binding'],None)

    def prepare(self,parent_ref,credential_binding,search_token,question,*,explicit=False,topic_id=None):
        with self.lock:
            if explicit is not True:raise SearchFailure('SEARCH_PERMISSION_REQUIRED')
            lease=self._parent(parent_ref,credential_binding)
            context=replace(self.search._context(search_token),conversation_owner=(parent_ref,lease[0]))
            binding=self.search._binding(context)
            try:choices=search_topics(question)
            except ValueError:raise SearchFailure('SEARCH_QUESTION_REJECTED') from None
            if topic_id is not None and (type(topic_id) is not str or topic_id not in choices):
                raise SearchFailure('LOCAL_SCOPE_UNRESOLVED')
            if not choices:return {'state':'UNAVAILABLE','choices':[],'search':None}
            if topic_id is None and len(choices)!=1:
                return {'state':'NEEDS_CLARIFICATION','choices':[{'topic_id':t,'label':TOPICS[t][1]} for t in choices],'search':None}
            topic_id=topic_id or choices[0]
            self._prune()
            now=self.conversation.session.clock()
            if len(self.links)>=1024 or sum(v['lease'][0][:2]==lease[0][:2] for v in self.links.values())>=128:
                raise SearchFailure('RESOURCE_LIMIT')
            ttl=min(900,int(lease[1]-now))
            if ttl<1:raise SearchFailure('SEARCH_PARENT_UNAVAILABLE')
            with self.search.lock:
                with self.search.search.lock:
                    configured=binding not in self.search.search.settings
                    if configured:
                        self.search.search.configure(context,search_token,self.search.policy)
                try:
                    value=self.search.search.create(topic_id,context,explicit=True,ttl=ttl,
                        owner_check=lambda:self._guard(parent_ref,credential_binding,lease))
                except Exception:
                    if configured:
                        with self.search.search.lock:self.search.search.settings.pop(binding,None)
                    raise
            self.links[value['interaction_id']]={'parent':parent_ref,'credential':credential_binding,
                'token':search_token,'binding':binding,'context':context,'lease':lease}
            value=self.read(value['interaction_id'],credential_binding,search_token)
            return {'state':'PREVIEW','choices':[],'search':value}

    def _linked(self,ref,credential_binding,search_token):
        if not self.available():raise SearchFailure('SEARCH_LINK_UNAVAILABLE')
        link=self.links.get(ref) if type(ref) is str else None
        if not link or link['credential']!=credential_binding or link['token']!=search_token:
            raise SearchFailure('SEARCH_NOT_FOUND')
        try:
            lease=self._parent(link['parent'],credential_binding)
            context=replace(self.search._context(search_token),conversation_owner=(link['parent'],lease[0]))
            if lease!=link['lease'] or self.search._binding(context)!=link['binding']:raise ValueError()
            return context
        except Exception:
            with self.search.search.lock:
                entry=self.search.search.entries.get(ref)
                if entry:self.search.search._discard(entry,'EXPIRED','SEARCH_PARENT_UNAVAILABLE')
            del self.links[ref]
            if not any(item['binding']==link['binding'] for item in self.links.values()):
                with self.search.search.lock:self.search.search.settings.pop(link['binding'],None)
            raise SearchFailure('SEARCH_PARENT_UNAVAILABLE') from None

    def read(self,ref,credential_binding,search_token):
        with self.lock:
            return self.search.search.read(ref,self._linked(ref,credential_binding,search_token))

    def authorize(self,ref,preview_id,credential_binding,search_token,*,expected_revision,decision):
        with self.lock:
            return self.search.search.authorize(ref,preview_id,self._linked(ref,credential_binding,search_token),
                                               expected_revision=expected_revision,decision=decision)

    def cancel(self,ref,credential_binding,search_token,*,expected_revision):
        with self.lock:
            return self.search.search.cancel(ref,self._linked(ref,credential_binding,search_token),expected_revision=expected_revision)

    def close(self):
        with self.lock:
            self.closed=True
            with self.search.search.lock:
                for ref in self.links:
                    entry=self.search.search.entries.get(ref)
                    if entry:self.search.search._discard(entry,'CANCELLED','SEARCH_LINK_CLOSED')
                for link in self.links.values():self.search.search.settings.pop(link['binding'],None)
            self.links.clear()
