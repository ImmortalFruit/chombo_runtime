"""Shared read-only Skill operations. No shell, arbitrary module or file grants."""
import base64
import io
from pathlib import Path

from engine.knowledge_store import KnowledgeStore
from engine.scoring import calculate_score,select_highest_score,validate_profile_snapshot
from engine.score_integration import integrate_win_score
from engine.winning import analyze_win,resolve_multiple_ron
from engine.scoring_presentation import add_score_declarations
from engine.conversation_profile_assets import installed_profile
from engine.renderer_resources import RendererResources,verify_renderer

OPERATIONS=frozenset({'hand.win','hand.resolve_ron','hand.score','score.calculate','hand.render'})

def qualify(root,operation):
    store=KnowledgeStore(root)
    if operation=='hand.render':
        verify_renderer(root)
        document=store.read_json('concepts/compact-tile-notation.json')
        if document.get('status')!='QUALIFIED':raise ValueError('REVIEW_REQUIRED')
        return [v['concept_id'] for v in document['concepts']]
    snapshot=validate_profile_snapshot(repository_root=Path(root))
    if not snapshot['valid']:raise ValueError('REVIEW_REQUIRED')
    # The profile's qualification is checked against this application's root,
    # never a caller-supplied source path or a cached permission flag.
    profile=installed_profile('chombo_qualified_snapshot_v1.json')
    sources=[source['path'] for source in profile['source_concepts']]
    if operation in ('hand.win','hand.score'):sources.append('concepts/compact-tile-notation.json')
    ids=[]
    for path in sources:
        document=store.read_json(path)
        if document.get('status')!='QUALIFIED' or any(c.get('status','QUALIFIED')!='QUALIFIED' for c in document['concepts']):
            raise ValueError('REVIEW_REQUIRED')
        ids.extend(c['concept_id'] for c in document['concepts'])
    return ids

def _renderer(root):
    return RendererResources(root)

def execute(root,operation,values):
    if operation=='hand.render':
        renderer=_renderer(root)
        try:
            hand=renderer.random_hand(values['notation']) or renderer.parse_hand(values['notation'])
            image=renderer.render_image(hand)
            try:
                stream=io.BytesIO();image.save(stream,format='PNG')
                return {'media_type':'image/png','image_base64':base64.b64encode(stream.getvalue()).decode('ascii'),
                        'width':image.width,'height':image.height}
            finally:image.close()
        finally:renderer.close()
    if operation=='hand.win':return analyze_win(values['notation'],values['win_tile'],values['method'],context=values['context'])
    if operation=='hand.score':
        return add_score_declarations(integrate_win_score(values['notation'],values['win_tile'],values['method'],context=values['context'],
            profile_id=values['profile_id'],dealer=values['dealer'],honba_count=values.get('honba_count',0)))
    if operation=='score.calculate':
        if 'candidates' in values:return add_score_declarations(select_highest_score(values['candidates']))
        return add_score_declarations(calculate_score(**dict({'fu':0,'han':0,'yakuman_units':0,'honba_count':0},**values['candidate'])))
    if operation=='hand.resolve_ron':
        profiles=installed_profile('multiple_ron_profiles.v1.json')['profiles']
        default=installed_profile('conversation-operation-aliases.v1.json')['default_multiple_ron_profile']
        profile=profiles[values.get('multiple_ron_profile',default)]
        return resolve_multiple_ron(values['claimants'],profile)
    raise ValueError('CAPABILITY_UNAVAILABLE')
