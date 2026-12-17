"""Staged v0.5.3 evidence port; no network, free-text queries or public API.

The reviewed sources remain authoritative. The extraction manifest stores only
pointers/ranges, never a second copy of teaching prose. Existing 1.1.0 lessons
and capabilities are intentionally unchanged.
"""
from __future__ import annotations
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from threading import RLock
import time
from uuid import uuid4, UUID
from engine.application import ApplicationContext, NOTATION_IDS
from engine.position_conversation import ANALYSIS_CONCEPT_IDS
from engine.local_calculations import CALCULATOR_VERSION
from engine.knowledge_store import KnowledgeStore, PUBLIC_SKILL_IDS, _json as strict_json
MANIFEST_PATH = 'engine/conversation-evidence-manifest.json'
CONCEPT_FIELDS = {'mahjong-tiles': {'tile.normal': 'count members',
                   'tile.numbered': 'count families ranks',
                   'tile.honor': 'count members',
                   'tile.terminal': 'count ranks families',
                   'tile.simple': 'count ranks families',
                   'tile.terminal_or_honor': 'count members',
                   'tile.dragon': 'count members',
                   'tile.wind': 'count members'},
 'basic-tile-combinations': {'combination.sequence': 'tile_count tile_category '
                                                     'same_family_required rank_pattern '
                                                     'rank_wraparound_allowed honor_tiles_allowed',
                             'combination.triplet': 'tile_count all_tiles_identical',
                             'combination.pair': 'tile_count all_tiles_identical',
                             'combination.taatsu': 'tile_count tile_category same_family_required '
                                                   'completion',
                             'combination.quad': 'tile_count all_tiles_identical',
                             'combination.meld': 'members quad_is_four_tile_special_case'},
 'hand-completion-tenpai-and-waits': {'hand.complete.standard': 'tile_structure meld_concept_id '
                                                                'head_concept_id',
                                      'hand.head': 'base role',
                                      'hand.complete.seven_pairs': 'tile_count pair_count '
                                                                   'pairs_must_be_different '
                                                                   'concealed_required',
                                      'hand.complete.thirteen_orphans': 'tile_count '
                                                                        'required_distinct_tiles '
                                                                        'additional_tile '
                                                                        'concealed_required',
                                      'hand.shanten': 'meaning tenpai_value one_shanten_value '
                                                      'complete_hand_value_for_engine_contract '
                                                      'evaluated_forms overall_value',
                                      'hand.tenpai': 'shape_only_definition '
                                                     'equivalent_shanten_value '
                                                     'candidate_tile_constraint ignores',
                                      'hand.wait': 'definition result candidate_tile_constraint '
                                                   'ignores',
                                      'hand.wait.in_hand_copy_limit': 'maximum_copies_per_tile_type '
                                                                      'rule effect '
                                                                      'in_hand_remaining_copy_count '
                                                                      'total_in_hand_based_wait_copy_count '
                                                                      'does_not_consider'},
 'hand-ukeire': {'hand.ukeire': 'definition_kind definition comparison result evaluated_forms '
                                'includes_multiple_routes route_result does_not_output',
                 'hand.ukeire.in_hand_copy_count': 'maximum_copies_per_tile_type per_tile_count '
                                                   'total_count '
                                                   'exclude_when_per_tile_count_is_zero '
                                                   'does_not_consider'},
 'compact-tile-notation': {'tile.notation.compact.numbered': 'canonical_suits normal_ranks '
                                                             'canonical_grouping '
                                                             'accepted_expanded_form '
                                                             'equivalent_examples',
                           'tile.notation.compact.honor': 'canonical_suit canonical_mapping '
                                                          'accepted_ja_aliases '
                                                          'canonical_output_uses',
                           'tile.notation.compact.hand': 'accepted_forms preferred_teaching_form '
                                                         'equivalent_examples scope_note',
                           'tile.notation.compact.red_five': 'depends_on canonical_mapping '
                                                             'accepted_input_aliases '
                                                             'canonical_output_uses'},
 'mahjong-red-fives': {'tile.red_five': 'display_term_ja'}}
LESSON_GROUPS = {'mahjong-tiles': ('tile-types-and-counts',
                   'numbered-tile-families',
                   'honor-tile-members',
                   'terminal-and-simple-tiles',
                   'terminal-or-honor-tiles'),
 'basic-tile-combinations': ('distinguish-sequence-and-triplet',
                             'distinguish-pair-and-taatsu',
                             'understand-quad',
                             'understand-melds'),
 'compact-tile-notation': ('read-numbered-tile-notation',
                           'read-honor-tile-notation',
                           'read-red-five-notation',
                           'read-grouped-hand-notation'),
 'hand-completion-tenpai-and-waits': ('understand-standard-complete-hand',
                                      'understand-seven-pairs-form',
                                      'understand-thirteen-orphans-form',
                                      'understand-shanten',
                                      'understand-ukeire',
                                      'identify-tenpai')}
CONCEPT_IDS = tuple((cid for group in CONCEPT_FIELDS.values() for cid in group))
LESSON_IDS = tuple((cid for group in LESSON_GROUPS.values() for cid in group))
SKILL_IDS = PUBLIC_SKILL_IDS
SKILL_EXCERPTS = {'render-hand': {'input': ['- 数牌は数字列の直後に', '- 字牌は数字列の直後に', '- 赤5牌は `0m`'],
                 'output': ['- 白背景に牌間を', '- 合成後、画像全体を'],
                 'constraints': ['- 麻雀の物理的な牌構成は検証しない。', '- 過大な画像生成を防ぐ']},
 'analyze-hand-completion': {'input': ['- 通常分析では、', '- 横向き・伏牌を含む'],
                             'output': ['- 対象3形それぞれと', '- 13枚の0シャンテンなら', '- 13枚の1シャンテン以上なら'],
                             'constraints': ['- 横向き・伏牌を含む']},
 'calculate-mahjong-score': {'input': ['符、翻、和了方法、親子、プロファイルを明示する。'],
                             'output': [],
                             'constraints': ['- 現在のEngineは成立役、',
                                             '- 責任払い、多家和の特例適用、',
                                             '- 未登録プロファイルや、']},
 'quick-game': {'input': ['- seed未指定時は'],
                'output': ['- 終局時に一局牌譜が保存'],
                'constraints': ['一局だけを実行する。']},
 'hanchan-session': {'input': ['- seed未指定時は'],
                     'output': ['- 局ごとの席風変更後も'],
                     'constraints': ['一局だけなら`quick-game`を使う。']},
 'configured-match-session': {'input': ['- 場風：',
                                        '- 局番号：',
                                        '- 本場、供託本数',
                                        '- 人間一名とChombo',
                                        '- 任意の再現用seed'],
                              'output': ['- 起動後は表示されたlocalhost URL'],
                              'constraints': ['- 供託は点数ではなく', '- これはテスト専用の開始経路']},
 'generate-autonomous-hand': {'input': ['- ユーザーが再現用seedを'],
                              'output': [],
                              'constraints': ['現在の生成範囲は一局だけであり、']},
 'replay-mahjong-hand': {'input': ['- 対応可否は牌譜内の'],
                         'output': ['Viewerでは保存済みイベントの'],
                         'constraints': ['- JSONの検証またはProjectionが']},
 'calculate-rank-conditions': {'input': [],
                               'output': [],
                               'constraints': ['- 牌姿、他家の意思、', '- 固定した状態、', '- Liveの自家制限、']},
 'report-chombo-bug': {'input': ['- 件名：', '- 最小の再現手順、', '- 発生頻度と、'],
                       'output': [],
                       'constraints': ['麻雀の誤答については、']}}

PRODUCT_SECTIONS = ('Available features', 'Use through Codex Skills', 'Standalone Runtime', 'Optional external LLM connections', 'Errors and support')
SOURCE_PATHS = tuple(dict.fromkeys([*(f'concepts/{name}.json' for name in CONCEPT_FIELDS), *(f'learning/{kind}/{name}.json' for name in LESSON_GROUPS for kind in ('curriculum', 'lessons')), *(f'docs/learning/ja-JP/lessons/{name}.md' for name in LESSON_IDS), *(f'skills/{name}/SKILL.md' for name in SKILL_IDS), 'distribution/README.md']))
PACK_PATHS = (*SOURCE_PATHS, MANIFEST_PATH)

class EvidenceUnavailable(ValueError):

    def __init__(self, code):
        self.code = code
        super().__init__(code)

def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()

def _metadata(raw):
    text = raw.decode('utf-8')
    if not text.startswith('---\n'):
        raise EvidenceUnavailable('SOURCE_INVALID')
    front, _ = text[4:].split('\n---\n', 1)
    values = {}
    for line in front.splitlines():
        key, value = line.split(':', 1)
        if key in values or key != key.strip():
            raise EvidenceUnavailable('SOURCE_INVALID')
        values[key] = value.strip()
    return values

def _section(raw, heading, level=2):
    text = raw.decode('utf-8')
    marker = '#' * level + ' ' + heading
    matches = list(re.finditer('(?m)^' + re.escape(marker) + '\\n', text))
    if len(matches) != 1:
        raise EvidenceUnavailable('SOURCE_INVALID')
    start = matches[0].end()
    following = re.search('(?m)^#{1,' + str(level) + '} ', text[start:])
    end = start + following.start() if following else len(text)
    return [len(text[:start].encode()), len(text[:end].encode())]

def _skill_spans(raw, skill_id):
    """Closed public-spec excerpts; CLI blocks and execution instructions excluded."""
    lines = raw.decode('utf-8').splitlines(keepends=True)
    ranges = []
    position = 0
    for line in lines:
        ranges.append((position, position + len(line.rstrip('\n').encode()), line))
        position += len(line.encode())
    result = []
    for role, prefixes in SKILL_EXCERPTS[skill_id].items():
        for prefix in prefixes:
            matches = [(start,end) for start,end,line in ranges if line.startswith(prefix)]
            if len(matches) != 1:
                raise EvidenceUnavailable('SOURCE_INVALID')
            result.append({'role':role,'span':list(matches[0])})
    return result

def _paragraph_ranges(raw, span):
    content = raw[slice(*span)]
    return [[span[0]+match.start(), span[0]+match.end()]
            for match in re.finditer(rb'\S(?:.*?\S)?(?=\n\s*\n|\Z)', content, re.S)]

def _lesson_spans(raw, lesson_id, paragraphs):
    """Curated source positions; remove learning-route and unapproved roadmap prose."""
    selected = {
        'understand-standard-complete-hand': (0,1),
        'understand-seven-pairs-form': (0,2),
        'understand-thirteen-orphans-form': (0,2),
        'understand-shanten': (0,1),
        'understand-ukeire': (0,1,3,4,5,6,7,8,9,10,11),
    }.get(lesson_id, range(len(paragraphs)))
    spans = [list(paragraphs[index]) for index in selected]
    if lesson_id == 'understand-shanten':
        begin,end = spans[0]
        spans[0][1] = begin + raw[begin:end].index(b'Engine ')
    if lesson_id == 'understand-ukeire':
        index = list(selected).index(9)
        begin,end = spans[index]
        spans[index][1] = begin + raw[begin:end].index('将来'.encode())
    return spans

def _lesson_source(raw, entry, lesson_id, read):
    """Validate only this lesson's two direct indexes and source metadata."""
    group = next(g for g, ids in LESSON_GROUPS.items() if lesson_id in ids)
    path = f'docs/learning/ja-JP/lessons/{lesson_id}.md'
    if entry['curriculum_id'] != group or entry['path'] != path:
        raise EvidenceUnavailable('SOURCE_INVALID')
    meta = _metadata(raw)
    curriculum = strict_json(read(f'learning/curriculum/{group}.json'))
    index = strict_json(read(f'learning/lessons/{group}.json'))
    matches = [item for item in index['lessons'] if item['lesson_id'] == lesson_id]
    ids = [item.strip() for item in meta['concept_ids'].strip('[]').split(',')]
    if (meta['lesson_id'] != lesson_id or meta['availability'] != 'AVAILABLE'
            or meta['locale'] != 'ja-JP' or curriculum['status'] != 'AVAILABLE'
            or curriculum['curriculum_id'] != group or index['curriculum_id'] != group
            or type(curriculum['schema_version']) is not int or curriculum['schema_version'] != 1
            or type(index['schema_version']) is not int or index['schema_version'] != 1
            or lesson_id not in curriculum['lesson_ids'] or len(matches) != 1
            or matches[0]['status'] != 'AVAILABLE' or matches[0]['document_path'] != path
            or matches[0]['concept_ids'] != ids or ids != entry['concept_ids']
            or not ids or not set(ids) <= set(CONCEPT_IDS)):
        raise EvidenceUnavailable('LESSON_UNAVAILABLE')
    if (entry['span'] != _section(raw, '学習内容')
            or entry['paragraph_spans'] != _paragraph_ranges(raw, entry['span'])
            or entry['selected_spans'] != _lesson_spans(raw, lesson_id, entry['paragraph_spans'])):
        raise EvidenceUnavailable('SOURCE_INVALID')
    return meta

def extraction_manifest(read):
    """Developer build-time inventory only; regeneration never grants approval."""
    raw = {p: read(p) for p in SOURCE_PATHS}
    files = {p: {'sha256': hashlib.sha256(b).hexdigest()} for p, b in raw.items()}
    if not re.search(b'(?m)^# Chombo v0\\.5\\.2$', raw['distribution/README.md']):
        raise EvidenceUnavailable('SOURCE_INVALID')
    files['distribution/README.md']['version'] = '0.5.2'
    concepts = {}
    for group, ids in CONCEPT_FIELDS.items():
        path = f'concepts/{group}.json'
        doc = strict_json(raw[path])
        if doc.get('status') != 'QUALIFIED':
            raise EvidenceUnavailable('REVIEW_REQUIRED')
        files[path]['version'] = 'sha256:' + files[path]['sha256']
        for cid, fields in ids.items():
            indices = [i for i, c in enumerate(doc['concepts']) if c['concept_id'] == cid]
            if len(indices) != 1 or any((key not in doc['concepts'][indices[0]] for key in fields.split())):
                raise EvidenceUnavailable('SOURCE_INVALID')
            if doc['concepts'][indices[0]].get('status', 'QUALIFIED') != 'QUALIFIED':
                raise EvidenceUnavailable('REVIEW_REQUIRED')
            concepts[cid] = {'path': path, 'pointer': f'/concepts/{indices[0]}', 'fields': fields.split()}
    lessons = {}
    for group, ids in LESSON_GROUPS.items():
        for cid in ids:
            path = f'docs/learning/ja-JP/lessons/{cid}.md'
            meta = _metadata(raw[path])
            span = _section(raw[path], '学習内容')
            files[path]['version'] = meta['version']
            content = raw[path][span[0]:span[1]]
            parts = []
            for m in re.finditer(b'\\S(?:.*?\\S)?(?=\\n\\s*\\n|\\Z)', content, re.S):
                parts.append([span[0] + m.start(), span[0] + m.end()])
            lessons[cid] = {'path': path, 'curriculum_id': group, 'span': span, 'paragraph_spans': parts, 'concept_ids': [x.strip() for x in meta['concept_ids'].strip('[]').split(',')]}
    for cid, entry in lessons.items():
        entry['selected_spans'] = _lesson_spans(raw[entry['path']], cid, entry['paragraph_spans'])
        _lesson_source(raw[entry['path']], entry, cid, lambda path: raw[path])
    skills = {cid: {'path': f'skills/{cid}/SKILL.md', 'fields': ['name', 'description'], 'source_version': '0.5.2'} for cid in SKILL_IDS}
    for cid, entry in skills.items():
        files[entry['path']]['version'] = entry['source_version']
        entry['excerpts'] = _skill_spans(raw[entry['path']], cid)
    products = {str(i + 1): {'path': 'distribution/README.md', 'heading': heading, 'span': _section(raw['distribution/README.md'], heading), 'source_version': '0.5.2'} for i, heading in enumerate(PRODUCT_SECTIONS)}
    return {'format_version': 1, 'review_status': 'REVIEW_REQUIRED', 'files': files, 'concepts': concepts, 'lessons': lessons, 'skills': skills, 'products': products}

@dataclass(frozen=True)
class EvidenceContext:
    application: ApplicationContext
    instance_id: str
    configuration_revision: int = 0
    skill_ids: frozenset[str] = frozenset()
    product_version: str = '0.5.2'

class ConversationEvidence:
    """Private, owner-bound resolution and revalidation port; not a send grant."""

    def __init__(self, root, instance_id, *, authorize, clock=time.monotonic):
        self.root = Path(root)
        self.instance_id = instance_id
        self.clock = clock
        self.authorize = authorize
        self._tickets = {}
        self._lock = RLock()

    def _binding(self, context):
        if (type(context) is not EvidenceContext
                or type(context.application) is not ApplicationContext
                or type(context.application.owner_id) is not str
                or (not context.application.owner_id)
                or (context.instance_id != self.instance_id)
                or type(context.product_version) is not str
                or not 1 <= len(context.product_version) <= 80
                or (type(context.configuration_revision) is not int)
                or (context.configuration_revision < 0)
                or (context.application.credential_binding is not None
                and (type(context.application.credential_binding) is not tuple
                or len(context.application.credential_binding) != 2
                or any((type(x) is not str
                or not x for x in context.application.credential_binding))))
                or (type(context.skill_ids) is not frozenset)
                or (not context.skill_ids <= set(SKILL_IDS))):
            raise EvidenceUnavailable('OWNER_MISMATCH')
        try:
            allowed = self.authorize(context)
        except (ValueError, TypeError, KeyError):
            raise EvidenceUnavailable('OWNER_UNAVAILABLE') from None
        if allowed is not True:
            raise EvidenceUnavailable('OWNER_UNAVAILABLE')
        return (context.application.owner_id, context.application.credential_binding, context.configuration_revision, context.skill_ids, context.product_version)

    def _manifest(self, store, *, review=True):
        manifest = store.read_json(MANIFEST_PATH)
        if (type(manifest) is not dict
                or set(manifest) != {'format_version', 'review_status', 'files', 'concepts', 'lessons', 'skills', 'products'}
                or type(manifest['format_version']) is not int
                or (manifest['format_version'] != 1)
                or (manifest['review_status'] not in ('REVIEW_REQUIRED', 'APPROVED'))
                or (set(manifest['files']) != set(SOURCE_PATHS))
                or (set(manifest['concepts']) != set(CONCEPT_IDS))
                or (set(manifest['lessons']) != set(LESSON_IDS))
                or (set(manifest['skills']) != set(SKILL_IDS))
                or (set(manifest['products']) != {str(i) for i in range(1, 6)})):
            raise EvidenceUnavailable('SOURCE_INVALID')
        if review and manifest['review_status'] != 'APPROVED':
            raise EvidenceUnavailable('REVIEW_REQUIRED')
        return manifest

    def _read(self, store, manifest, path):
        if path not in SOURCE_PATHS:
            raise EvidenceUnavailable('EVIDENCE_OUT_OF_SCOPE')
        if store.entries is None:
            target = self.root
            for part in path.split('/'):
                target = target / part
                if target.is_symlink():
                    raise EvidenceUnavailable('SOURCE_INVALID')
        raw = store.read_bytes(path)
        if hashlib.sha256(raw).hexdigest() != manifest['files'][path]['sha256']:
            raise EvidenceUnavailable('EVIDENCE_DIGEST_MISMATCH')
        return raw

    def _concept(self, store, manifest, cid, read=None):
        group = next((g for g, ids in CONCEPT_FIELDS.items() if cid in ids))
        entry = manifest['concepts'][cid]
        expected_path = f'concepts/{group}.json'
        if entry.get('path') != expected_path or entry.get('fields') != CONCEPT_FIELDS[group][cid].split():
            raise EvidenceUnavailable('SOURCE_INVALID')
        raw = read(expected_path) if read is not None else self._read(store, manifest, expected_path)
        if manifest['files'][expected_path]['version'] != 'sha256:' + manifest['files'][expected_path]['sha256']:
            raise EvidenceUnavailable('SOURCE_INVALID')
        doc = strict_json(raw)
        matches = [(i, c) for i, c in enumerate(doc['concepts']) if c['concept_id'] == cid]
        if len(matches) != 1 or entry.get('pointer') != '/concepts/' + str(matches[0][0]):
            raise EvidenceUnavailable('SOURCE_INVALID')
        concept = matches[0][1]
        if doc['status'] != 'QUALIFIED' or concept.get('status', 'QUALIFIED') != 'QUALIFIED':
            raise EvidenceUnavailable('REVIEW_REQUIRED')
        return (concept, entry)

    def review_inventory(self):
        """Local developer review data, never an externally sendable evidence view."""
        try:
            store = KnowledgeStore(self.root)
            manifest = self._manifest(store, review=False)
            expected = extraction_manifest(lambda p: self._read(store, manifest, p))
            expected['review_status'] = manifest['review_status']
            if manifest != expected:
                raise EvidenceUnavailable('EVIDENCE_DIGEST_MISMATCH')
            return deepcopy(manifest)
        except (OSError, ValueError, KeyError, TypeError, UnicodeError, AttributeError, IndexError) as error:
            if isinstance(error, EvidenceUnavailable):
                raise
            raise EvidenceUnavailable('EVIDENCE_UNAVAILABLE') from None

    def _resolve(self, selections, context):
        store = KnowledgeStore(self.root)
        manifest = self._manifest(store)
        claims = []
        source_stamps = {}
        envelopes = []
        def read(path):
            raw = self._read(store, manifest, path)
            source_stamps['SOURCE', path] = manifest['files'][path]['sha256']
            return raw
        for kind, cid in selections:
            if kind == 'ENGINE':
                app = context.application
                if cid not in app.position_ref_ids or app.conversations is None:
                    raise EvidenceUnavailable('POSITION_PERMISSION_REQUIRED')
                for concept_id in ANALYSIS_CONCEPT_IDS + NOTATION_IDS:
                    self._concept(store, manifest, concept_id, read)
                answer = app.conversations.answer(cid)
                if answer.get('status') != 'ALLOWED':
                    raise EvidenceUnavailable(answer.get('reason_code', 'POSITION_UNAVAILABLE'))
                for concept_id in ANALYSIS_CONCEPT_IDS + NOTATION_IDS:
                    self._concept(store, manifest, concept_id, read)
                if app.conversations.authorize(cid).get('status') != 'ALLOWED':
                    raise EvidenceUnavailable('POSITION_UNAVAILABLE')
                if answer['subject'] == 'PUBLIC_TABLE':
                    value = {'seats': {seat: {key: details[key] for key in ('points', 'river', 'melds') if key in details} for seat, details in answer['public_state'].get('seats', {}).items()}}
                else:
                    shape = answer['engine_results']['shape']
                    value = {key: shape[key] for key in ('overall_shanten', 'shanten_by_form') if key in shape}
                    value['waits'] = [{'tile': x['tile']} for x in shape.get('waits', [])]
                    value['ukeire'] = [{k: x[k] for k in ('tile', 'remaining_copies', 'advanced_shanten') if k in x} for x in shape.get('ukeire', [])]
                public = {'subject': answer['subject'], 'predicate': 'authorized_position_values', 'value': value, 'scope': 'FIXED_AUTHORIZED_PROJECTION'}
                source_stamps[kind, cid] = hashlib.sha256(_canonical(answer)).hexdigest()
            else:
                table = {'CONCEPT': 'concepts', 'LESSON': 'lessons', 'SKILL': 'skills', 'PRODUCT': 'products'}.get(kind)
                if table is None or cid not in manifest[table]:
                    raise EvidenceUnavailable('EVIDENCE_OUT_OF_SCOPE')
                entry = manifest[table][cid]
                path = entry['path']
                raw = read(path)
                source_stamps[kind, cid] = manifest['files'][path]['sha256']
                if kind == 'CONCEPT':
                    concept, entry = self._concept(store, manifest, cid, read)
                    public = {'subject': cid, 'predicate': 'qualified_properties', 'value': {k: concept[k] for k in entry['fields']}, 'scope': 'NOTATION_RECOGNITION_ONLY' if cid == 'tile.red_five' else 'D53_01_CONFIRMED_SCOPE'}
                elif kind == 'LESSON':
                    meta = _lesson_source(raw, entry, cid, read)
                    if meta['version'] != manifest['files'][path]['version']:
                        raise EvidenceUnavailable('LESSON_UNAVAILABLE')
                    for concept_id in entry['concept_ids']:
                        self._concept(store, manifest, concept_id, read)
                    public = {'subject': cid, 'predicate': 'source_quote', 'value': {'quotes':[raw[slice(*span)].decode().strip() for span in entry['selected_spans']]}, 'version': meta['version'], 'scope': 'REVIEWED_QUOTE_GROUP_REQUIRED', 'concept_ids': entry['concept_ids']}
                elif kind == 'SKILL':
                    meta = _metadata(raw)
                    if path != f'skills/{cid}/SKILL.md' or entry['fields'] != ['name', 'description'] or entry['source_version'] != '0.5.2':
                        raise EvidenceUnavailable('SOURCE_INVALID')
                    if meta['name'] != cid or entry['excerpts'] != _skill_spans(raw, cid):
                        raise EvidenceUnavailable('SOURCE_INVALID')
                    specification = {role:[] for role in ('input','output','constraints')}
                    for excerpt in entry['excerpts']:
                        specification[excerpt['role']].append(raw[slice(*excerpt['span'])].decode())
                    public = {'subject': cid, 'predicate': 'public_skill_description', 'value': {**{k: meta[k] for k in entry['fields']}, 'specification':specification}, 'execution_available': cid in context.skill_ids, 'scope': 'GUIDANCE_ONLY_NOT_EXECUTION'}
                else:
                    if (path != 'distribution/README.md'
                            or entry['heading'] != PRODUCT_SECTIONS[int(cid) - 1]
                            or entry['span'] != _section(raw, entry['heading'])):
                        raise EvidenceUnavailable('SOURCE_INVALID')
                    if context.product_version != entry['source_version'] or entry['source_version'] != '0.5.2':
                        raise EvidenceUnavailable('PRODUCT_VERSION_MISMATCH')
                    public = {'subject': cid, 'predicate': 'source_quote', 'value': raw[slice(*entry['span'])].decode().strip(), 'version': entry['source_version'], 'scope': 'SOURCE_DOCUMENT_ONLY_EXPLICIT_053_NOTES_NOT_GENERAL_AVAILABILITY'}
            source_id = f'{kind.lower()}:{len(claims) + 1}' if kind == 'ENGINE' else f'{kind.lower()}:{cid}'
            if kind == 'ENGINE':
                pointer = '/public_state/seats' if answer['subject'] == 'PUBLIC_TABLE' else '/engine_results/shape'
                source_version = CALCULATOR_VERSION
                source_ref = {'position_ref_id': cid, 'pointer': pointer, 'rule_profile_id': answer['rule_profile_id'], 'rule_snapshot_id': answer['rule_snapshot_id']}
            else:
                source_version = manifest['files'][path]['version']
                pointer = entry['pointer'] if kind == 'CONCEPT' else ('/frontmatter' if kind == 'SKILL' else '/utf8/' + ';'.join('-'.join(map(str, span)) for span in (entry['selected_spans'] if kind == 'LESSON' else [entry['span']])))
                source_ref = {'path': path, 'pointer': pointer}
                if kind == 'LESSON':
                    source_ref['ranges'] = entry['selected_spans']
                elif kind == 'SKILL':
                    source_ref['ranges'] = [excerpt['span'] for excerpt in entry['excerpts']]
            public_pointer = '#' + pointer
            claims.append({'claim_id': str(len(claims) + 1), 'kind': kind, 'source_id': source_id, 'source_sha256': hashlib.sha256(_canonical(public)).hexdigest() if kind == 'ENGINE' else source_stamps[kind, cid], 'source_version': source_version, 'source_pointer': public_pointer, 'value_type': 'object' if isinstance(public['value'], dict) else 'string', 'unit': None, 'polarity': 'AS_RECORDED', 'conditions': {'scope': public['scope'], 'retain_full_value': True}, **public})
            envelopes.append({'evidence_id': source_id, 'kind': kind, 'source_ref': source_ref, 'source_version': source_version, 'sha256': source_stamps[kind, cid], 'locale': 'ja-JP', 'scope': public['scope'], 'claims': [claims[-1]['claim_id']], 'expires_at': None})
        payload = {'evidence_version': 'chombo.evidence/1', 'locale': 'ja-JP', 'claims': claims}
        if len(_canonical(payload)) > 65536:
            raise EvidenceUnavailable('EVIDENCE_LIMIT')
        return (payload, source_stamps, envelopes)

    def issue(self, selections, context, *, ttl=900):
        """Selections are closed (kind, ID) pairs, not paths, questions or tool calls."""
        binding = self._binding(context)
        if (type(selections) is not tuple
                or not 1 <= len(selections) <= 8
                or any((type(s) is not tuple
                or len(s) != 2
                or any((type(x) is not str
                or len(x) > 128 for x in s)) for s in selections))
                or (len(set(selections)) != len(selections))
                or (type(ttl) is not int)
                or (not 0 < ttl <= 900)):
            raise EvidenceUnavailable('INVALID_SELECTION')
        try:
            payload, stamps, envelopes = self._resolve(selections, context)
            with self._lock:
                now = self.clock()
                self._tickets = {k: v for k, v in self._tickets.items() if v['expires'] > now}
                if sum((t['binding'][:2] == binding[:2] for t in self._tickets.values())) >= 128 or len(self._tickets) >= 1024:
                    raise EvidenceUnavailable('EVIDENCE_LIMIT')
                for envelope in envelopes:
                    envelope['expires_at'] = now + ttl
                ref = str(uuid4())
                self._tickets[ref] = {'binding': binding, 'expires': now + ttl, 'selections': selections, 'digest': hashlib.sha256(_canonical(payload)).hexdigest(), 'stamps': stamps, 'envelopes': envelopes}
                return {'evidence_ref_id': ref, 'expires_in_seconds': ttl}
        except (OSError, ValueError, KeyError, TypeError, UnicodeError, RecursionError, AttributeError, IndexError) as error:
            if isinstance(error, EvidenceUnavailable):
                raise
            raise EvidenceUnavailable('EVIDENCE_UNAVAILABLE') from None

    def prepare_for_send(self, ref, context):
        binding = self._binding(context)
        self._reference(ref)
        try:
            with self._lock:
                ticket = self._tickets.get(ref)
                if ticket is None or ticket['binding'] != binding:
                    raise EvidenceUnavailable('EVIDENCE_NOT_FOUND')
                if self.clock() >= ticket['expires']:
                    del self._tickets[ref]
                    raise EvidenceUnavailable('EVIDENCE_EXPIRED')
                ticket = deepcopy(ticket)
            payload, stamps, _ = self._resolve(ticket['selections'], context)
            if stamps != ticket['stamps'] or hashlib.sha256(_canonical(payload)).hexdigest() != ticket['digest']:
                raise EvidenceUnavailable('EVIDENCE_CHANGED')
            with self._lock:
                current = self._tickets.get(ref)
                if current is None or current['binding'] != self._binding(context):
                    raise EvidenceUnavailable('EVIDENCE_NOT_FOUND')
                if self.clock() >= current['expires']:
                    raise EvidenceUnavailable('EVIDENCE_EXPIRED')
                for kind, cid in ticket['selections']:
                    if kind == 'ENGINE' and context.application.conversations.authorize(cid).get('status') != 'ALLOWED':
                        raise EvidenceUnavailable('POSITION_UNAVAILABLE')
            return payload
        except (OSError, ValueError, KeyError, TypeError, UnicodeError, RecursionError, AttributeError, IndexError) as error:
            if isinstance(error, EvidenceUnavailable):
                raise
            raise EvidenceUnavailable('EVIDENCE_UNAVAILABLE') from None

    @staticmethod
    def _reference(ref):
        try:
            if type(ref) is not str or str(UUID(ref)) != ref or UUID(ref).version != 4:
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise EvidenceUnavailable('INVALID_REFERENCE') from None

    def revoke(self, ref, context):
        binding = self._binding(context)
        self._reference(ref)
        with self._lock:
            ticket = self._tickets.get(ref)
            if ticket is None or ticket['binding'] != binding:
                raise EvidenceUnavailable('EVIDENCE_NOT_FOUND')
            del self._tickets[ref]
