"""Shared conventional score declarations for CLI and conversation results."""
def score_declaration(result):
    inputs=result['input'];base=result['base_payments'];total=result['total_payments'];honba=inputs['honba_count']>0
    if inputs['method']=='ron':return f"{base['discarder']}は{total['discarder']}" if honba else str(total['discarder'])
    if inputs['dealer']:return f"{base['each_non_winner']}は{total['each_non_winner']}オール" if honba else f"{total['each_non_winner']}オール"
    before=f"{base['each_non_dealer']}・{base['dealer']}";after=f"{total['each_non_dealer']}・{total['dealer']}"
    return before+'は'+after if honba else after

def add_score_declarations(result):
    if 'candidates' in result:
        for candidate in result['candidates']:candidate['score']['score_declaration']=score_declaration(candidate['score'])
    elif result.get('judgment_status')=='SCORED':result['score_declaration']=score_declaration(result)
    return result
