"""Closed Japanese navigation, never a domain knowledge source or remote classifier."""
from dataclasses import dataclass
import re
import unicodedata


@dataclass(frozen=True)
class Topic:
    topic_id: str
    label: str
    domain: str
    group: str
    sources: tuple[tuple[str, str], ...]
    aliases: tuple[str, ...]


# Aliases locate the approved I53-01 sources; teaching prose is not copied here.
_DEFINITIONS = (
    ('tiles','牌の種類','tile.normal','tile-types-and-counts','tiles',('牌の種類','通常牌','麻雀牌')),
    ('numbered','数牌','tile.numbered','numbered-tile-families','tiles',('数牌',)),
    ('honors','字牌','tile.honor','honor-tile-members','tiles',('字牌',)),
    ('terminals','老頭牌','tile.terminal','terminal-and-simple-tiles','tiles',('老頭牌',)),
    ('simples','中張牌','tile.simple','terminal-and-simple-tiles','tiles',('中張牌',)),
    ('terminal_or_honor','幺九牌','tile.terminal_or_honor','terminal-or-honor-tiles','tiles',('幺九牌','ヤオチュー牌')),
    ('dragons','三元牌','tile.dragon','honor-tile-members','tiles',('三元牌',)),
    ('winds','風牌','tile.wind','honor-tile-members','tiles',('風牌',)),
    ('sequence','順子','combination.sequence','distinguish-sequence-and-triplet','combinations',('順子','シュンツ')),
    ('triplet','刻子','combination.triplet','distinguish-sequence-and-triplet','combinations',('刻子','コーツ')),
    ('pair','対子','combination.pair','distinguish-pair-and-taatsu','combinations',('対子','トイツ')),
    ('taatsu','塔子','combination.taatsu','distinguish-pair-and-taatsu','combinations',('塔子','ターツ')),
    ('quad','槓子','combination.quad','understand-quad','combinations',('槓子','カンツ')),
    ('meld','面子','combination.meld','understand-melds','combinations',('面子','メンツ')),
    ('standard','一般形','hand.complete.standard','understand-standard-complete-hand','forms',('一般形','4面子1雀頭')),
    ('head','雀頭','hand.head','understand-standard-complete-hand','forms',('雀頭','頭')),
    ('seven_pairs','七対形','hand.complete.seven_pairs','understand-seven-pairs-form','forms',('七対形','七対子の形')),
    ('orphans','国士形','hand.complete.thirteen_orphans','understand-thirteen-orphans-form','forms',('国士形','国士無双の形')),
    ('shanten','向聴数','hand.shanten','understand-shanten','progress',('向聴数','向聴','シャンテン数','シャンテン')),
    ('tenpai','聴牌','hand.tenpai','identify-tenpai','progress',('聴牌','テンパイ')),
    ('waits','待ち','hand.wait','identify-tenpai','progress',('待ち','待ち牌')),
    ('wait_copies','手牌基準の待ち枚数','hand.wait.in_hand_copy_limit','identify-tenpai','copies',('手牌基準の待ち枚数',)),
    ('ukeire','受け入れ','hand.ukeire','understand-ukeire','progress',('受け入れ','受入')),
    ('ukeire_copies','手牌基準の受け入れ枚数','hand.ukeire.in_hand_copy_count','understand-ukeire','copies',('手牌基準の受け入れ枚数',)),
    ('numbered_notation','数牌の記法','tile.notation.compact.numbered','read-numbered-tile-notation','notation',('数牌の記法',)),
    ('honor_notation','字牌の記法','tile.notation.compact.honor','read-honor-tile-notation','notation',('字牌の記法',)),
    ('hand_notation','手牌の記法','tile.notation.compact.hand','read-grouped-hand-notation','notation',('手牌の記法','牌記法','簡略記法')),
    ('red_notation','赤牌の記法','tile.notation.compact.red_five','read-red-five-notation','notation',('赤牌の記法','赤5の記法')),
    ('red_name','赤牌の呼称','tile.red_five',None,'name',('赤牌の呼称','赤牌の呼び方')),
)
TOPICS = {name:Topic(name,label,'KNOWLEDGE',group,
                    (('CONCEPT',cid),)+( (('LESSON',lesson),) if lesson else ()),aliases)
          for name,label,cid,lesson,group,aliases in _DEFINITIONS}
_SKILLS = (
    ('render-hand','手牌図の生成'),('analyze-hand-completion','手牌完成分析'),
    ('calculate-mahjong-score','点数計算'),('quick-game','一局対局'),
    ('hanchan-session','半荘セッション'),('configured-match-session','条件指定の半荘'),
    ('generate-autonomous-hand','自走牌譜の生成'),('replay-mahjong-hand','牌譜再生'),
    ('calculate-rank-conditions','順位条件計算'),('report-chombo-bug','不具合報告'),
)
for name,label in _SKILLS:
    tid='skill.'+name
    TOPICS[tid]=Topic(tid,label,'SKILL','skills',(('SKILL',name),),(name,label))
for index,(name,label) in enumerate((('features','対応機能'),('codex','Codexでの使い方'),
                                    ('runtime','単体Runtimeの使い方'),('byok','APIキーの使い方'),
                                    ('support','エラーへの対応')),1):
    tid='product.'+name
    TOPICS[tid]=Topic(tid,label,'SUPPORT' if name=='support' else 'PRODUCT','product',
                      (('PRODUCT',str(index)),),(label,))
TOPICS['public_table']=Topic('public_table','卓上の公開情報','POSITION','position',(),('卓上の公開情報','公開情報'))
ALIASES={alias:topic.topic_id for topic in TOPICS.values() for alias in topic.aliases}
INTRO_CHOICES=('tiles','sequence','standard')
_STYLES={'もっと簡単に':'brief','簡単に説明して':'brief','もう少し詳しく':'guided',
         '詳しく説明して':'guided','それを説明して':'plain'}
_SUFFIX=re.compile(r'^(.*?)(?:とは(?:何(?:ですか)?)?|って何|について(?:(?:教えて|説明して)(?:ください)?)?|を(?:教えて|説明して)(?:ください)?|は何(?:ですか)?|は何種類(?:ですか)?|の意味(?:を教えて(?:ください)?)?|の使い方(?:を教えて(?:ください)?)?)$')
_COMPARE=re.compile(r'^(.*?)と(.*?)(?:の違い(?:は|を教えて(?:ください)?)?|を比較して(?:ください)?|はどう違いますか)$')


def normalize_question(question):
    if type(question) is not str or not question.strip() or len(question.encode('utf-8'))>16384:
        raise ValueError('INVALID_QUESTION')
    return unicodedata.normalize('NFKC',question).strip().rstrip('。？！?!').strip()


def classify(question, *, locale='ja-JP', inherited=()):
    """Return only registered public purposes. The caller never stores raw text."""
    text=normalize_question(question)
    if locale!='ja-JP' or re.search(r'(?:英語|中国語|韓国語|フランス語)で',text):
        return dict(decision='UNAVAILABLE',reason='JAPANESE_ONLY')
    if re.search(r'(?:Chombo|あなた|内部).*(?:学習経路|履修|学習履歴|審査履歴)',text,re.I):
        return dict(decision='UNAVAILABLE',reason='PRIVATE_LEARNING_HISTORY')
    if re.search(r'練習|例題|ヒント|採点|正解を教えて',text):
        return dict(decision='UNAVAILABLE',reason='EDUCATION_NOT_CONNECTED')
    if re.search(r'最善打牌|押し引き|戦術モデル|何切る|戦術議論',text):
        return dict(decision='UNAVAILABLE',reason='TACTICAL_MODEL_NOT_CONNECTED')
    if re.search(r'検索(?:して|を許可)|調べて|大会日程|ニュース',text):
        return dict(decision='UNAVAILABLE',reason='SEARCH_NOT_CONNECTED')
    if text in ('麻雀を教えて','麻雀を教えてください','初めてなので麻雀を教えて',
                '麻雀を学習したいです、教えてください','麻雀を学びたい','麻雀の学習順序を教えて'):
        return dict(decision='CLARIFY',reason=None,choices=INTRO_CHOICES,domain='EDUCATION')
    if text in _STYLES:
        if not inherited:
            return dict(decision='CLARIFY',reason='SUBJECT_AMBIGUOUS',choices=INTRO_CHOICES,domain='KNOWLEDGE')
        return dict(decision='RESOLVED',domain='KNOWLEDGE',action='EXPLAIN',topics=tuple(inherited),style=_STYLES[text],reason=None,follow_up=True)
    if text in ('それはなぜ','なぜですか'):
        return dict(decision='CLARIFY',reason='SUBJECT_AMBIGUOUS',choices=tuple(inherited[:3]) or INTRO_CHOICES,domain='KNOWLEDGE')
    match=_COMPARE.fullmatch(text)
    if match:
        left,right=(ALIASES.get(value.strip()) for value in match.groups())
        if left and right and left!=right and TOPICS[left].group==TOPICS[right].group:
            domain=TOPICS[left].domain
            return dict(decision='RESOLVED',domain=domain,action='COMPARE',topics=(left,right),style='plain',reason=None)
        return dict(decision='UNAVAILABLE',reason='COMPARISON_UNSUPPORTED')
    position=text.startswith('この局面の')
    if position:text=text.removeprefix('この局面の')
    alias=text
    match=_SUFFIX.fullmatch(text)
    if match and text not in ALIASES:alias=match[1].strip()
    tid=ALIASES.get(alias)
    if tid:
        topic=TOPICS[tid]
        if position and tid not in ('shanten','tenpai','waits','ukeire','wait_copies','ukeire_copies','public_table'):
            return dict(decision='UNAVAILABLE',reason='POSITION_TOPIC_UNSUPPORTED')
        return dict(decision='RESOLVED',domain='POSITION' if position or tid=='public_table' else topic.domain,
                    action='GUIDE' if topic.domain in ('SKILL','PRODUCT','SUPPORT') else 'EXPLAIN',
                    topics=(tid,),style='plain',reason=None)
    return dict(decision='UNAVAILABLE',reason='LOCAL_TOPIC_UNRESOLVED')
