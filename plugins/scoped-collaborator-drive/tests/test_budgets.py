"""Exercise both transports at the new boundaries, not just their constants."""
import json
from types import SimpleNamespace as NS
import pytest
from collaborator_drive.worker import respond
from collaborator_drive.outcomes import BudgetExceeded
from collaborator_drive import gate
from test_responses import Stream


def run_batches(transport, batches, executed):
    rounds = iter(batches)
    def create(**kwargs):
        count = next(rounds)
        if transport == 'responses':
            return Stream([{'type':'function_call','name':'scoped_drive',
                            'arguments':'{}','call_id':str(i)} for i in range(count)]
                          if count else [{'type':'message','content':[{'type':'output_text','text':'done'}]}])
        calls = [NS(id=str(i),function=NS(name='scoped_drive',arguments='{}')) for i in range(count)]
        message = NS(tool_calls=calls,content='done',model_dump=lambda **kw: {'role':'assistant'})
        return NS(choices=[NS(message=message)])
    client = NS(responses=NS(create=create),chat=NS(completions=NS(create=create)))
    executor = NS(execute=lambda args: executed.append(args),recheck=lambda:None)
    return respond('test',executor,{'model':'synthetic','allowed_actions':['footage_review'],
                                   'api_mode':transport},client)


@pytest.mark.parametrize('transport',['responses','chat'])
def test_eight_calls_allowed(transport):
    calls=[]
    assert run_batches(transport,[8,0],calls)=='done'
    assert len(calls)==8


@pytest.mark.parametrize('transport',['responses','chat'])
def test_nine_calls_rejected_before_any_execution(transport):
    calls=[]
    with pytest.raises(BudgetExceeded): run_batches(transport,[9],calls)
    assert calls==[]


@pytest.mark.parametrize('transport',['responses','chat'])
def test_sixteenth_round_can_finish(transport):
    calls=[]
    assert run_batches(transport,[1]*15+[0],calls)=='done'
    assert len(calls)==15


@pytest.mark.parametrize('transport',['responses','chat'])
def test_no_seventeenth_round(transport):
    calls=[]
    with pytest.raises(BudgetExceeded): run_batches(transport,[1]*16+[0],calls)
    assert len(calls)==16


@pytest.mark.parametrize('write_attempted',[False,True])
def test_budget_reply_respects_write_state(registry,source,drive,tmp_path,write_attempted):
    tmp_path.chmod(0o700)
    def worker(text,executor,config):
        executor.write_attempted=write_attempted
        raise BudgetExceeded('PRIVATE DETAILS')
    result=gate.dispatch({'version':1,'kind':'message','source':source,'text':'test',
                          'message_id':'synthetic-budget'},lambda:registry,{},tmp_path,lambda:drive,worker)
    assert 'PRIVATE DETAILS' not in result['reply']
    if write_attempted:
        assert 'A Drive write was attempted' in result['reply']
    else:
        assert 'processing limit' in result['reply']
        assert 'No Drive write was attempted' in result['reply']
