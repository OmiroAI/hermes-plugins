from collaborator_drive.job_errors import diagnostic, transient, ChildExitError
from collaborator_drive.job_runner import fail_step
from collaborator_drive.job_intake import status_text
from collaborator_drive.job_store import JobStore
from collaborator_drive.registry import Denied, Uncertain

class HttpError(Exception):
    def __init__(self,status): self.status_code=status

def test_safe_diagnostics_and_retry_boundary():
    for status in (408,429,500,502,503,504): assert transient(HttpError(status))
    for status in (400,401,403,404): assert not transient(HttpError(status))
    assert not transient(Denied('secret')) and not transient(Uncertain('secret'))
    assert diagnostic(ChildExitError(78)) == {'type':'ChildExitError','exit_code':78}
    assert 'secret' not in str(diagnostic(RuntimeError('secret')))

def test_retries_are_bounded_and_never_replay_writes(tmp_path):
    store=JobStore(tmp_path/'jobs');j,_=store.enqueue({'user_id':'test'},'test','secret','1')
    for expected in ('queued','queued','paused'):
        fail_step(j,store,HttpError(503));assert j['status']==expected
    text=status_text(j);assert 'HTTP 503' in text and 'secret' not in text
    j['intent']={'operation':'append'};j['attempts']=0
    fail_step(j,store,HttpError(503));assert j['status']=='paused' and not j['error']['retryable']
    assert j['error']['code']=='write_review'
