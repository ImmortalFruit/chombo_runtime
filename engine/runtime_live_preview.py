"""Explicit native-confined OpenAI evaluation, separate from offline simulation."""
import json
import os
from pathlib import Path
import signal
import sys

from engine.byok_provider import ProviderAdapter
from engine.conversation_provider import AnswerPlanAdapter
from engine.conversation_operation_intent import LiveOperationIntentAdapter
from engine.conversation_operations import ConversationOperations
from engine.conversation_study import StudyKnowledge
from engine.conversation_grounded import GroundedStudyAdapter
from engine.runtime import Runtime
from engine.runtime_confinement import apply_local,LocalConfinement
from engine.runtime_egress import BrokerTransport

def install(runtime,receipt,transport):
    if type(receipt) is not LocalConfinement or not receipt.accepted():raise ValueError('HOST_GUARD_UNAVAILABLE')
    services=runtime.services
    services.byok.adapter.close();services.byok.adapter=ProviderAdapter(runtime.credentials,transport=transport)
    if services.conversation_plans.adapter is not None:services.conversation_plans.adapter.close()
    services.conversation_plans.adapter=AnswerPlanAdapter(runtime.credentials,transport=transport)
    services.conversation_plans.intent_adapter=LiveOperationIntentAdapter(runtime.credentials,transport=transport,study=StudyKnowledge(runtime.config['assets_dir']))
    services.conversation_plans.study_adapter=GroundedStudyAdapter(runtime.credentials,transport=transport)
    services.conversation_plans.operation_port=ConversationOperations(runtime.config['assets_dir'],runtime.application)
    services.conversation_plans.safety_check=lambda *_:receipt.accepted()
    services.conversation_dispatch.host_guard=receipt.accepted
    services.education.enabled=True;services.education.safety_check=receipt.accepted
    # Search stays unavailable. No synthetic search in a real-provider screen.
    runtime.evaluation_mode='LIVE_OPENAI'

def serve(assets,data,canary,config_fd):
    runtime=None
    try:
        with os.fdopen(int(config_fd)) as stream:broker=json.load(stream)
        root=Path(data).resolve();assets=Path(assets).resolve()
        config={'assets_dir':assets,'data_dir':root,'log_dir':root/'logs','log_level':'INFO',
            'allow_evaluation_records':False,'port':0,'shutdown_timeout_seconds':30,'config_source':'LIVE_EVALUATION'}
        runtime=Runtime(root,0,config=config).start()
        receipt=apply_local(runtime,canary,broker_port=broker['port'])
        install(runtime,receipt,BrokerTransport(broker['port'],broker['token']))
        for number in (signal.SIGTERM,signal.SIGINT):signal.signal(number,runtime.handle_signal)
        print(json.dumps({'state':'READY','url':runtime.url,'instance_id':runtime.instance_id,'mode':'LIVE_OPENAI','external_sends':True}),flush=True)
        runtime.serve();return runtime.exit_code
    except Exception:
        print(json.dumps({'code':'HOST_GUARD_UNAVAILABLE'}),file=sys.stderr,flush=True);return 5
    finally:
        if runtime is not None:runtime.close()
