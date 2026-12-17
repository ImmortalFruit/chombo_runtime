"""Closed Skill commands. No module names, executable paths or file grants in argv."""
from dataclasses import dataclass


class LaunchError(ValueError):
    def __init__(self, code='CLI_REQUEST_REJECTED'):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Command:
    script: str | None
    module: str | None = None
    prefix: tuple = ()
    values: tuple = ()
    switches: tuple = ()
    files: tuple = ()
    positional: int = 0
    output: str | None = None
    server: bool = False


RULE = ('--rule-alias',)
MATCH = RULE + ('--seed', '--start-round', '--start-hand', '--honba', '--riichi-deposits', '--human-score')
COMMANDS = {
    'analyze-hand': Command('skills/analyze-hand-completion/scripts/analyze_hand.py',
        values=('--fixed-meld-count','--fixed-tiles','--win-tile','--method','--context-json','--claimants-json','--multiple-ron-profile'), positional=1),
    'calculate-score': Command('skills/calculate-mahjong-score/scripts/calculate_score.py',
        values=('--fu','--han','--yakuman-units','--method','--profile','--honba','--candidates-json'),switches=('--dealer','--non-dealer')),
    'calculate-conditions': Command('skills/calculate-rank-conditions/scripts/calculate_conditions.py',
        files=('--point-input','--request','--match-profile','--state','--support-ref','--aggregate-profile')),
    'render-hand': Command('skills/render-hand/scripts/generate_hand.py', positional=1, output='--output'),
    'generate-hand': Command('skills/generate-autonomous-hand/scripts/generate_hand_log.py',values=RULE+('--seed',),files=('--rule-ref',),output='--output'),
    'quick-game': Command(None,'engine.hand_app',('play',),values=RULE+('--seed',),files=('--rule-ref',),output='--log',server=True),
    'hanchan-session': Command(None,'engine.match_app',values=MATCH,files=('--rule-ref',),output='--log',server=True),
    'configured-match-session': Command(None,'engine.match_app',values=MATCH,files=('--rule-ref',),output='--log',server=True),
    'replay-hand': Command(None,'engine.hand_app',('replay',),switches=('--authorized-replay','--public-replay','--evaluation-record'),
        values=('--human-seat',),positional=1,server=True),
    'replay-match': Command(None,'engine.match_app',switches=('--authorized-replay','--public-replay','--allow-evaluation-records'),
        values=('--human-seat',),files=('--replay',),server=True),
    'knowledge': Command(None,'engine.knowledge_cli',values=('--concept','--document','--lesson'),switches=('--list',)),
}


def validate_arguments(command, arguments):
    spec = COMMANDS.get(command)
    if (spec is None or type(arguments) is not list or len(arguments)>64
            or any(type(v) is not str or not v or len(v)>32768 or '\0' in v for v in arguments)
            or sum(len(v.encode('utf-8')) for v in arguments)>60000):
        raise LaunchError()
    result=[]; selections=[]; seen=set(); positional=0; index=0
    while index<len(arguments):
        arg=arguments[index]; index+=1
        if arg.startswith('--'):
            if arg in seen:
                raise LaunchError()
            seen.add(arg)
            if arg in spec.switches:
                result.append(arg); continue
            if arg not in (*spec.values,*spec.files,'--chombo-scores') or (arg=='--chombo-scores' and command not in ('hanchan-session','configured-match-session')):
                raise LaunchError()
            count=3 if arg=='--chombo-scores' else 1
            values=arguments[index:index+count];index+=count
            if len(values)!=count or any(v.startswith('--') for v in values):
                raise LaunchError()
            if arg in spec.files:
                if values!=['@select']:
                    raise LaunchError('HOST_FILE_SELECTION_REQUIRED')
                selections.append((len(result)+1,arg))
            if command=='knowledge' and (arg=='--document' and (values[0].startswith('/') or '..' in values[0].split('/') or '\\' in values[0])):
                raise LaunchError()
            result.extend((arg,*values))
        else:
            positional+=1
            if positional>spec.positional:
                raise LaunchError()
            if command=='replay-hand':
                if arg!='@select':raise LaunchError('HOST_FILE_SELECTION_REQUIRED')
                selections.append((len(result),'RECORD_IMPORT'))
            result.append(arg)
    if spec.positional and command!='analyze-hand' and positional!=spec.positional:
        raise LaunchError()
    # Arbitrary --output/--log/--port/--rule-ref/--rule-store/--force are absent.
    # Generated files and loopback ports are assigned only by trusted bootstrap.
    return spec,result,selections
