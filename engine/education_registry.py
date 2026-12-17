"""Closed educational registry and reviewed fixed banks; no LLM generation.

Internal composition only. A bank review is independent of Concept qualification
and of the host safety/rollout acceptance needed for public activation.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import os
import re
from uuid import uuid4

from engine.application import Application, ApplicationContext, CONCEPT_FILES
from engine.byok_contract import canonical
from engine.conversation_evidence import ConversationEvidence, EvidenceContext, EvidenceUnavailable
from engine.hand_completion import TILE_NAMES as TILE_TYPES, parse_tiles
from engine.knowledge_store import KnowledgeStore
from engine.local_calculations import CALCULATOR_VERSION
from engine.rule_drafts import strict_json

BANK_PATH = 'engine/profiles/education_bank.v1.json'
CODE_PATHS = ('engine/hand_completion.py', 'engine/local_calculations.py', 'engine/application.py',
              'engine/education_registry.py','engine/education_contract.py','engine/education_coordinator.py',
              'engine/schemas/education-request.v1.2.schema.json')
CATEGORY = 'education.tile-category'
SHANTEN = 'education.shanten-integer'
SOURCES = {
 CATEGORY: (('CONCEPT','tile.normal'),('CONCEPT','tile.numbered'),('CONCEPT','tile.honor'),
            ('CONCEPT','tile.notation.compact.numbered'),('CONCEPT','tile.notation.compact.honor'),
            ('LESSON','tile-types-and-counts')),
 SHANTEN: (('CONCEPT','hand.shanten'),('CONCEPT','hand.complete.standard'),
           ('CONCEPT','hand.complete.seven_pairs'),('CONCEPT','hand.complete.thirteen_orphans'),
           ('LESSON','understand-shanten')),
}


class EducationFailure(ValueError):
    def __init__(self, code, status=422):
        self.code, self.status = code, status
        super().__init__(code)


def content_digest(bank):
    return hashlib.sha256(canonical({k:v for k,v in bank.items()
        if k not in ('review_status','reviewed_content_sha256','approval_ref')})).hexdigest()


def descriptor(capability):
    return dict(capability_id=capability,capability_version='1.0.0',api_range=['1.2.0'],
        schema_refs=['education.session/1','chombo.card/1'],
        objective_refs=[cid for kind,cid in SOURCES[capability] if kind=='CONCEPT'],
        source_provider_id='education.reviewed-bank.v1',generator_id=None,
        evaluator_id='education.exact.v1',explanation_provider_id='education.canonical-facts.v1',
        presentation_recipe={'kind':'HAND','response':'SINGLE_CHOICE' if capability==CATEGORY else 'INTEGER'},
        supported_rules=['SHAPE_ONLY'],supported_locales=['ja-JP'],
        requirements=['QUALIFIED_SOURCES','REVIEWED_BANK','ACCEPTED_HOST','ACCEPTED_UI'],
        conformance_ref='V53-05',rollout_flag='education.initial.v1')


class EducationRegistry:
    def __init__(self, root, instance, *, authorize):
        self.root=Path(root)
        self.installed=Path(__file__).absolute().parents[1]
        self.files=self.installed_files=None
        if os.name=='posix':
            from engine.knowledge_files import KnowledgeFiles
            try:
                self.files=KnowledgeFiles(self.root,self._allowed)
                self.installed_files=KnowledgeFiles(self.installed,self._allowed_code)
            except (OSError,ValueError):
                if self.files is not None:self.files.close()
                raise EducationFailure('SOURCE_CHANGED') from None
        self.evidence=ConversationEvidence(root,instance,authorize=authorize)
        self.descriptors={cap:descriptor(cap) for cap in SOURCES}

    @staticmethod
    def _allowed(path):
        # Fixed installed asset allowlist, never paths supplied by a request.
        if path not in (BANK_PATH,)+CODE_PATHS:raise EducationFailure('SOURCE_CHANGED')

    @staticmethod
    def _allowed_code(path):
        if path not in CODE_PATHS:raise EducationFailure('SOURCE_CHANGED')

    def _read(self,path):
        self._allowed(path)
        return self._read_asset(self.files,self.root,path)

    def _read_installed(self,path):
        self._allowed_code(path)
        return self._read_asset(self.installed_files,self.installed,path)

    @staticmethod
    def _read_asset(files,root,path):
        try:
            if files is not None:return files.read(path,1048576)
        except (OSError,ValueError):raise EducationFailure('SOURCE_CHANGED') from None
        # Existing non-POSIX path remains outside this POSIX certification.
        target=root
        for part in path.split('/'):
            target=target/part
            if target.is_symlink():raise EducationFailure('SOURCE_CHANGED')
        try:
            raw=target.read_bytes()
            if len(raw)>1048576:raise EducationFailure('SOURCE_CHANGED')
            return raw
        except OSError:raise EducationFailure('SOURCE_CHANGED') from None

    def close(self):
        for files in (self.files,self.installed_files):
            if files is not None:files.close()

    def _source(self, cap, context):
        if type(cap) is not str or cap not in SOURCES:raise EducationFailure('CAPABILITY_UNAVAILABLE')
        try:
            spec=self.descriptors[cap]
            if spec!=descriptor(cap):raise EducationFailure('CAPABILITY_UNAVAILABLE')
            self.evidence._binding(context)
            payload,stamps,_=self.evidence._resolve(SOURCES[cap],context)
            raw=self._read(BANK_PATH);bank=strict_json(raw)
            if (type(bank) is not dict or set(bank)!={'schema_version','bank_version','review_status',
                    'reviewed_content_sha256','approval_ref','tile_category_source','shanten_items'}
                    or type(bank['schema_version']) is not int or bank['schema_version']!=1
                    or bank['bank_version']!='1.0.0' or bank['tile_category_source']!='QUALIFIED_NORMAL_TILE_SET'):
                raise EducationFailure('INVALID_EXERCISE')
            code={}
            for path in CODE_PATHS:
                raw_code=self._read(path)
                if raw_code!=self._read_installed(path):raise EducationFailure('SOURCE_CHANGED')
                code[path]=hashlib.sha256(raw_code).hexdigest()
            application_sources={}
            if cap==SHANTEN:
                Application(concepts_dir=self.root/'concepts')._qualified()
                store=KnowledgeStore(self.root)
                application_sources={name:hashlib.sha256(store.read_bytes('concepts/'+name)).hexdigest() for name in CONCEPT_FILES}
            fingerprint=hashlib.sha256(canonical({'application_sources':application_sources,'sources':sorted((list(k),v) for k,v in stamps.items()),
                'bank':hashlib.sha256(raw).hexdigest(),'calculator':CALCULATOR_VERSION,'code':code})).hexdigest()
            claims={c['subject']:c for c in payload['claims']}
            provenance=[{'kind':c['kind'],'source_id':c['subject'],'version':c['source_version']}
                        for c in payload['claims'] if c['kind']=='LESSON' or
                        (c['kind']=='CONCEPT' and not c['subject'].startswith('tile.notation.'))]
            if cap==SHANTEN:provenance.append({'kind':'ENGINE','source_id':'shape-analysis','version':CALCULATOR_VERSION})
            return bank,claims,provenance,fingerprint
        except EducationFailure:raise
        except (EvidenceUnavailable,OSError,ValueError,KeyError,TypeError,UnicodeError):
            raise EducationFailure('SOURCE_CHANGED') from None

    @staticmethod
    def _reviewed(bank):
        return (bank['review_status']=='REVIEWED' and bank['reviewed_content_sha256']==content_digest(bank)
                and type(bank['approval_ref']) is str and re.fullmatch(r'[A-Za-z0-9._:-]{1,128}',bank['approval_ref']))

    def _freeze(self, cap, context, *, review_only=False):
        bank,claims,provenance,fingerprint=self._source(cap,context)
        if not review_only and not self._reviewed(bank):raise EducationFailure('BANK_REVIEW_REQUIRED')
        items=[]
        if cap==CATEGORY:
            numbered=claims['tile.numbered']['value'];honor=claims['tile.honor']['value']
            notation=claims['tile.notation.compact.numbered']['value']
            numbered_tiles={str(rank)+notation['canonical_suits'][family]
                            for family in numbered['families'] for rank in numbered['ranks']}
            honor_tiles=set(claims['tile.notation.compact.honor']['value']['canonical_mapping'])
            if (len(numbered_tiles)!=numbered['count'] or len(honor_tiles)!=honor['count']
                    or numbered_tiles&honor_tiles or numbered_tiles|honor_tiles!=set(TILE_TYPES)
                    or claims['tile.normal']['value']['count']!=len(TILE_TYPES)):
                raise EducationFailure('INVALID_EXERCISE')
            for tile in TILE_TYPES:
                items.append({'key':tile,'tiles':[{'tile_type':tile}],
                              'answers':['tile.numbered' if tile in numbered_tiles else 'tile.honor']})
        else:
            rows=bank['shanten_items']
            if type(rows) is not list or not 5<=len(rows)<=32:raise EducationFailure('INVALID_EXERCISE')
            seen=set();best=set();has_tie=False
            for row in rows:
                if (type(row) is not dict or set(row)!={'item_id','notation'}
                        or type(row['item_id']) is not str or not re.fullmatch(r'shape-[0-9]{2}',row['item_id'])
                        or type(row['notation']) is not str or len(row['notation'])>64 or not re.fullmatch(r'(?:[1-9]+[mpsz])+',row['notation'])
                        or row['item_id'] in seen):raise EducationFailure('INVALID_EXERCISE')
                counts=parse_tiles(row['notation'])
                if sum(counts)!=13:raise EducationFailure('INVALID_EXERCISE')
                normalized=tuple(counts)
                if normalized in seen:raise EducationFailure('INVALID_EXERCISE')
                seen.update((row['item_id'],normalized))
                # Use the qualified shared Application, including its before/after gates.
                application=Application(concepts_dir=self.root/'concepts')
                answer=application.invoke({'contract_id':'chombo.application','contract_version':'1.0.0',
                    'request_id':str(uuid4()),'operation':'hand.analyze','input':{'notation':row['notation']}},context.application)
                if answer['status']!='SUCCEEDED':raise EducationFailure('SOURCE_CHANGED')
                shape=answer['data'];value=shape['overall_shanten'];forms=shape['shanten_by_form']
                if type(value) is not int or not 0<=value<=13 or value!=min(forms.values()):raise EducationFailure('INVALID_EXERCISE')
                minima=[key for key,n in forms.items() if n==value]
                if len(minima)==1:best.update(minima)
                else:has_tie=True
                items.append({'key':row['item_id'],'tiles':[{'tile_type':t} for t,n in zip(TILE_TYPES,counts) for _ in range(n)],
                              'answers':[value],'shape_by_form':forms,'notation':row['notation']})
            if not set(('hand.complete.standard','hand.complete.seven_pairs','hand.complete.thirteen_orphans'))<=best or not has_tie:
                raise EducationFailure('INVALID_EXERCISE')
        frozen={'capability':cap,'stamp':fingerprint,'items':items,'provenance':provenance,
                'quotes':claims['tile-types-and-counts' if cap==CATEGORY else 'understand-shanten']['value']['quotes'],
                'bank_content_digest':content_digest(bank)}
        self.recheck(frozen,context,review_only=review_only)
        return frozen

    def freeze(self, cap, context, *, review_only=False):
        try:return self._freeze(cap,context,review_only=review_only)
        except EducationFailure:raise
        except (ValueError,TypeError,KeyError,IndexError,UnicodeError):
            raise EducationFailure('INVALID_EXERCISE') from None

    def recheck(self, frozen, context, *, review_only=False):
        bank,_,_,stamp=self._source(frozen['capability'],context)
        if stamp!=frozen['stamp']:raise EducationFailure('SOURCE_CHANGED')
        if not review_only and not self._reviewed(bank):raise EducationFailure('BANK_REVIEW_REQUIRED')

    def prepare(self, frozen, index, context):
        self.recheck(frozen,context)
        if type(index) is not int or not 0<=index<len(frozen['items']):raise EducationFailure('INVALID_EXERCISE')
        item=deepcopy(frozen['items'][index])
        if not item['answers']:raise EducationFailure('INVALID_EXERCISE')
        return item
