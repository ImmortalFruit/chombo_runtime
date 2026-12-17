"""Qualified knowledge and conversational teaching, independent of practice banks.

Only AVAILABLE Japanese teaching sections are presented. No assessment keys,
curriculum progress or learner history is returned or sent to a provider.
"""
import hashlib
import re
from engine.knowledge_store import KnowledgeStore
from engine.dialogue_knowledge import conversation_text

ID=re.compile(r'^[a-z0-9][a-z0-9-]{0,127}$')

# Explicit teaching projections for the reported lessons and direct boundaries.
# No fallback to a document body, assessment, or undeclared section.
TEACHING_SECTIONS={
 'understand-shanten':('学習内容','対象外'),
 'distinguish-tsumo-and-ron':('学習内容','同時ロンと頭はね','判定手順','対象外'),
 'track-riichi-post-establishment-actions':('学習内容','成立可否の確認','送り槓','公式規定の差','後続への受け渡し','対象外'),
 'understand-furiten-restrictions':('共通効果','3種類の振り聴','判定手順','状態比較','入力不足','対象外'),
 'understand-win-validation':('確認順','Engine の3結果','既習 Concept との接続','対象外'),
 'understand-riichi-deposit-state':('学習内容','判定例'),
 'compose-ordinary-yaku-and-calculate-han':('判定手順','代表的な包含・非複合','対象外'),
 'understand-fu-foundations':('基本手順','構成符','例外','例','対象外'),
 'calculate-four-han-or-less-score':('場ゾロ','計算例','判定手順'),
 'classify-four-han-boundary-and-limit-score':('点数区分','自然な満貫','切り上げ満貫','規則差'),
 'classify-approved-yakuman':('採用候補','学習上の注意'),
 'distinguish-yakuman-from-ordinary-yaku':('学習内容','判定優先順位','対象外'),
 'evaluate-yakuman-conditions':('判定表','判定順序'),
 'understand-yakuman-rule-variants':('Mリーグ主プロファイル','後続への境界'),
 'track-uninterrupted-first-turn':('自家基準の巡','第一巡状態'),
 'track-complete-ippatsu-right-lifecycle':('状態遷移','搶槓と宣言牌の鳴き'),
}


def index_paths(root):
    store=KnowledgeStore(root)
    if store.entries is not None:return tuple(p for p in store.entries if p.startswith('learning/lessons/') and p.endswith('.json'))
    return tuple('learning/lessons/'+p.name for p in sorted((store.root/'learning/lessons').glob('*.json')))

def pack_paths(root):
    store=KnowledgeStore(root);paths=set(index_paths(root))
    for path in tuple(paths):
        index=store.read_json(path);cid=index.get('curriculum_id','')
        if not ID.fullmatch(cid):continue
        paths.add('learning/curriculum/'+cid+'.json')
        for entry in index.get('lessons',[]):
            lid=entry.get('lesson_id','')
            if entry.get('status')=='AVAILABLE' and ID.fullmatch(lid) and entry.get('document_path')=='docs/learning/ja-JP/lessons/'+lid+'.md':
                paths.add(entry['document_path'])
    return paths

class StudyKnowledge:
    def __init__(self,root):self.root=root

    def _qualified(self,store):
        return {c['concept_id'] for _,doc in store.concept_documents() if doc.get('status')=='QUALIFIED'
                for c in doc.get('concepts',[]) if c.get('status','QUALIFIED')=='QUALIFIED'}

    def _document(self,store,entry):
        lid=entry['lesson_id'];path='docs/learning/ja-JP/lessons/'+lid+'.md'
        if not ID.fullmatch(lid) or entry.get('document_path')!=path:raise ValueError('LESSON_UNAVAILABLE')
        raw=store.read_bytes(path)
        if len(raw)>262144:raise ValueError('RESOURCE_LIMIT')
        text=raw.decode();front,body=text.removeprefix('---\n').split('\n---\n',1)
        if not text.startswith('---\n'):raise ValueError('LESSON_UNAVAILABLE')
        meta={}
        for line in front.splitlines():
            key,value=line.split(':',1)
            if key in meta or key!=key.strip():raise ValueError('LESSON_UNAVAILABLE')
            meta[key]=value.strip()
        ids=[x.strip() for x in meta['concept_ids'].strip('[]').split(',') if x.strip()]
        if meta.get('availability')!='AVAILABLE' or meta.get('locale')!='ja-JP' or meta.get('lesson_id')!=lid or ids!=entry['concept_ids']:
            raise ValueError('LESSON_UNAVAILABLE')
        title=re.search(r'(?m)^# (.+)$',body)
        sections=re.findall(r'(?ms)^## ([^\n]+)\n(.*?)(?=^## |\Z)',body)
        headings=TEACHING_SECTIONS.get(lid,('学習内容',))
        selected=[]
        for heading in headings:
            matches=[content.strip() for name,content in sections if name.strip()==heading]
            if len(matches)!=1:raise ValueError('LESSON_UNAVAILABLE')
            selected.append(matches[0] if lid not in TEACHING_SECTIONS else '### '+heading+'\n\n'+matches[0])
        if not title:raise ValueError('LESSON_UNAVAILABLE')
        return title[1],conversation_text(lid,'\n\n'.join(selected)),meta['version'],hashlib.sha256(raw).hexdigest()

    def catalog(self):
        store=KnowledgeStore(self.root);qualified=self._qualified(store);result={}
        for path in index_paths(self.root):
            index=store.read_json(path);cid=index.get('curriculum_id','')
            if not ID.fullmatch(cid):continue
            curriculum=store.read_json('learning/curriculum/'+cid+'.json')
            if curriculum.get('status')!='AVAILABLE':continue
            for entry in index.get('lessons',[]):
                if (entry.get('status')!='AVAILABLE' or entry.get('lesson_id') not in curriculum.get('lesson_ids',[])
                        or not entry.get('concept_ids') or not set(entry['concept_ids'])<=qualified):continue
                try:title,_,_,_=self._document(store,entry)
                except (OSError,ValueError,KeyError,UnicodeError):continue
                topic='study.'+hashlib.sha256(entry['lesson_id'].encode()).hexdigest()[:16]
                if topic in result:raise ValueError('LESSON_ID_COLLISION')
                result[topic]={'label':title,'entry':entry,'index':path}
        # Do not advertise a parent whose declared prerequisite cannot be
        # disclosed. This closes metadata dependencies, never recursively
        # appends teaching content to an answer.
        while True:
            available={item['entry']['lesson_id'] for item in result.values()}
            unavailable=[tid for tid,item in result.items()
                         if not set(item['entry'].get('prerequisite_lesson_ids',[]))<=available]
            if not unavailable:break
            for tid in unavailable:del result[tid]
        return result

    def answer(self,topics,*,teaching=False):
        if not 1<=len(topics)<=2:raise ValueError('SUBJECT_AMBIGUOUS')
        catalog=self.catalog();store=KnowledgeStore(self.root);blocks=[];citations=[]
        for topic in topics:
            if topic not in catalog:raise ValueError('LESSON_UNAVAILABLE')
            entry=catalog[topic]['entry'];title,text,version,digest=self._document(store,entry)
            # Recheck qualification at disclosure, including mutable dev sources.
            if not set(entry['concept_ids'])<=self._qualified(store):raise ValueError('REVIEW_REQUIRED')
            blocks.append({'kind':'TEACH' if teaching else 'EXPLAIN','format':'plain_text','text':title+'\n\n'+text})
            citations.append({'title':title,'version':version,'digest':digest})
        if teaching:blocks.append({'kind':'NOTICE','format':'plain_text','text':'ここまでで分かりにくいところはありますか。言い換えや別の説明が必要なら教えてください。'})
        return blocks,citations

class ConversationTutor:
    """Small dialogue state, no practice owner, question bank or grading."""
    def start(self,level='UNKNOWN'):
        return {'level':level,'stage':'DISCOVER'},'麻雀は初めてですか。それとも基本用語はご存じですか。知りたいことや、困っているところから教えてください。'

    def follow(self,previous,level,topics):
        return {'level':level if level!='UNKNOWN' else (previous or {}).get('level','UNKNOWN'),
                'stage':'EXPLAIN','topics':list(topics)}
