"""Explicit local evaluation composition; synthetic keys/responses only.

No live transport is installed. The native local-only host receipt is required
and is never constructed from a request, config flag, model output or Cookie.
"""
import json
import time
from engine.byok_contract import canonical
from engine.byok_provider import ProviderAdapter
from engine.conversation_provider import AnswerPlanAdapter
from engine.conversation_search import SearchPolicy
from engine.conversation_search_provider import BraveSearchAdapter,SearchCredentials
from engine.session_credentials import SessionCredentials,CredentialError
from engine.search_dispatch import SearchDispatcher

DEMO_KEY='SIMULATED-KEY'

class _SimulationCredentials:
    def __init__(self,*args,**kwargs):super().__init__(*args,**kwargs);self.manual=set()
    def open(self,provider=None):
        provider=provider or self.PROVIDERS[0]
        result=super().open(provider)
        if provider not in self.manual:super().execute(result['session_token'],'set',{'secret':DEMO_KEY,'expected_config_revision':0},provider)
        return result
    def execute(self,token,action,body,provider=None):
        provider=provider or self.PROVIDERS[0]
        if action=='set' and (type(body) is not dict or body.get('secret')!=DEMO_KEY):raise CredentialError('INVALID_REQUEST')
        result=super().execute(token,action,body,provider)
        if action=='delete':self.manual.add(provider)
        return result

class SimulatedProviderCredentials(_SimulationCredentials,SessionCredentials):pass
class SimulatedSearchCredentials(_SimulationCredentials,SearchCredentials):pass

def provider_response(provider,answer):
    text=canonical(answer).decode()
    if provider=='openai':return canonical({'status':'completed','output':[{'type':'message','status':'completed','content':[{'type':'output_text','text':text}]}]})
    if provider=='anthropic':return canonical({'stop_reason':'end_turn','content':[{'type':'text','text':text}]})
    return canonical({'status':'completed','steps':[{'type':'model_output','content':[{'type':'text','text':text}]}]})

def simulated_provider(provider,body,headers,attempt,timeout):
    attempt.claim();attempt.started=True
    payload=json.loads(body);content=json.loads(payload.get('input') or payload['messages'][0]['content'])
    if 'sources' in content:
        answer={'plan_version':'chombo.education.explanation.plan/1' if content['domain']=='EDUCATION' else 'chombo.search.excerpts.plan/1','question_id':content['question_id'],'source_ids':[s['source_id'] for s in content['sources']]}
    elif 'purpose' in content:
        schema=payload['text']['format']['schema'] if provider=='openai' else payload['output_config']['format']['schema'] if provider=='anthropic' else payload['response_format']['schema']
        block=schema['properties']['blocks']['items']['oneOf'][0]
        values={key:field['const'] if 'const' in field else field['enum'][0] if 'enum' in field else field['items']['enum'] for key,field in block['properties'].items()}
        answer={'plan_version':'chombo.answer.plan/1','question_id':content['purpose']['question_id'],'decision':'ANSWER','blocks':[values]}
    else:
        fact=content['facts'][0];answer={'decision':'ANSWER','blocks':[{'fact_id':fact['fact_id'],'template_id':fact['template_id']}]}
    return provider_response(provider,answer)

def install(runtime,receipt):
    from engine.runtime_confinement import LocalConfinement
    if type(receipt) is not LocalConfinement or not receipt.accepted():raise ValueError('HOST_GUARD_UNAVAILABLE')
    runtime.credentials.close();runtime.credentials=SimulatedProviderCredentials()
    services=runtime.services
    services.byok.adapter.close();services.byok.adapter=ProviderAdapter(runtime.credentials,transport=simulated_provider)
    services.conversation_plans.adapter=AnswerPlanAdapter(runtime.credentials,transport=simulated_provider)
    services.conversation_plans.safety_check=lambda *_:receipt.accepted()
    services.conversation_dispatch.host_guard=receipt.accepted
    services.education.enabled=True;services.education.safety_check=receipt.accepted
    services.education_explanation_dispatch.close()
    services.search_grounding_dispatch.close()
    services.conversation_search_dispatch.close()
    services.search_dispatch.close();credentials=SimulatedSearchCredentials()
    def search(params,headers,attempt,timeout):
        attempt.claim();attempt.started=True
        from engine.conversation_search import TOPICS
        topic=next((entry for entry in TOPICS.values() if entry[2]==params['q']),None)
        if topic is None:raise ValueError('LOCAL_SCOPE_UNRESOLVED')
        url='https://'+topic[3][0]+('/ImmortalFruit/chombo/releases' if topic[3][0]=='github.com' else '/')
        return canonical({'query':{'original':params['q']},'web':{'results':[{
            'title':'模擬検索結果（実際の検索は行っていません）','url':url,
            'description':'画面動作確認用の固定データです。外部サービスへ送信していません。'}]}})
    services.search_dispatch=SearchDispatcher(runtime.instance_id,services.byok.slots,clock=time.monotonic,
        host_guard=receipt.accepted,safety_check=lambda *_:receipt.accepted(),
        credentials=credentials,adapter=BraveSearchAdapter(credentials,transport=search),
        policy=SearchPolicy(1,'simulation.only',frozenset({'TRANSIENT_DISPLAY','GROUNDING'}),'simulation.price','simulation.retention','2026-11-26T00:00:00+09:00',True))
    from engine.conversation_search_dispatch import ConversationSearchDispatcher
    services.conversation_search_dispatch=ConversationSearchDispatcher(services.conversation_dispatch,services.search_dispatch)
    from engine.search_grounding_dispatch import SearchGroundingDispatcher
    from engine.search_grounding_provider import SearchGroundingAdapter
    services.search_grounding_dispatch=SearchGroundingDispatcher(services.conversation_search_dispatch.link,
        adapter=SearchGroundingAdapter(runtime.credentials,transport=simulated_provider),host_guard=receipt.accepted,safety_check=lambda *_:receipt.accepted())
    from engine.education_explanation_dispatch import EducationExplanationDispatcher
    from engine.education_explanation import EducationExplanationAdapter
    services.education_explanation_dispatch=EducationExplanationDispatcher(services.education,runtime.credentials,services.byok.slots,
        adapter=EducationExplanationAdapter(runtime.credentials,transport=simulated_provider),host_guard=receipt.accepted,safety_check=lambda *_:receipt.accepted())
    runtime.evaluation_mode='SIMULATED_LOCAL'

def serve(assets,data,outside_canary):
    """Child entry point used only by the explicit development launcher."""
    import signal
    import sys
    from pathlib import Path
    from engine.runtime import Runtime
    from engine.runtime_confinement import apply_local
    root=Path(data).resolve();assets=Path(assets).resolve()
    config={'assets_dir':assets,'data_dir':root,'log_dir':root/'logs','log_level':'INFO',
        'allow_evaluation_records':False,'port':0,'shutdown_timeout_seconds':30,'config_source':'LOCAL_EVALUATION'}
    runtime=None
    try:
        runtime=Runtime(root,0,config=config).start()
        receipt=apply_local(runtime,outside_canary)
        install(runtime,receipt)
        for number in (signal.SIGTERM,signal.SIGINT):signal.signal(number,runtime.handle_signal)
        print(json.dumps({'state':'READY','url':runtime.url,'instance_id':runtime.instance_id,'mode':'SIMULATED_LOCAL','external_sends':False}),flush=True)
        runtime.serve()
        return runtime.exit_code
    except Exception:
        print(json.dumps({'code':'HOST_GUARD_UNAVAILABLE'}),file=sys.stderr,flush=True)
        return 5
    finally:
        if runtime is not None:runtime.close()
