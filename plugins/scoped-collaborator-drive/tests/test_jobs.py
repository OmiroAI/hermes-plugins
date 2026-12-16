import copy
import json
from pathlib import Path
import pytest
from collaborator_drive.job_store import JobStore,atomic_json
from collaborator_drive.job_runner import step
from collaborator_drive.job_intake import intake
from collaborator_drive.job_names import display_name
from collaborator_drive.registry import Denied
from conftest import FakeDrive


class JobDrive(FakeDrive):
    def __init__(self):
        super().__init__()
        self.docs={};self.creates=0;self.appends=0
        for i in range(2):
            self.items['media_test_'+str(i)]={'id':'media_test_'+str(i),'name':'Video '+str(i),
                'mimeType':'video/mp4','parents':['project_root_test'],'version':'1'}
    def children_page(self,target,token=None):
        return {'files':[{'id':'media_test_0'}],'nextPageToken':'second'} if token is None else {'files':[{'id':'media_test_1'}]}
    def media_info(self,target):return {'size':'100','videoMediaMetadata':{'durationMillis':'1000'}}
    def create_job_document(self,parent,key,kind):
        self.creates+=1;target='output_document_'+str(self.creates)
        self.items[target]={'id':target,'name':kind,'mimeType':'application/vnd.google-apps.document','parents':[parent]}
        self.docs[target]={'text':'\n','revision':1,'key':key,'kind':kind}
        return target
    def structured_document(self,target):
        d=self.docs[target]
        return {'documentId':target,'revisionId':str(d['revision']),'body':{'content':[{'paragraph':{'elements':[{'textRun':{'content':d['text']}}]}}]}}
    def batch_content(self,target,requests,revision):
        d=self.docs[target];assert str(d['revision'])==revision
        self.appends+=1;d['text']=d['text'][:-1]+requests[0]['insertText']['text']+'\n';d['revision']+=1
        return {'documentId':target,'replies':[{}]}
    def find_job_documents(self,parent,key,kind):
        return [{'id':k} for k,v in self.docs.items() if v['key']==key and v['kind']==kind]


def make(tmp_path,source):
    store=JobStore(tmp_path/'jobs');job,_=store.enqueue(source,'test-project','Transcribe the footage and draft a paper edit','synthetic-message')
    return store,job


def plan(config,job):
    return [{'type':'function_call','name':'scoped_drive','call_id':'synthetic-plan',
             'arguments':json.dumps({'operation':'plan_media_job','target':'project_root_test','action':'transcription',
                  'body':json.dumps({'draft_parent':'project_root_test','paper_edit':True,'max_files':0})})}]


def tick(store,job,registry,drive):
    # Reconstruct store and executor on every step: no in-memory continuation dependency.
    step(job['id'],JobStore(store.root),lambda:registry,lambda:drive,{},plan,lambda text,kind:'Summary: '+kind)
    return store.load(job['id'])


def complete(store,job,registry,drive):
    for _ in range(100):
        job=tick(store,job,registry,drive)
        if job['status'] in {'complete','paused','cancelled'}:return job
    raise AssertionError('Did not finish bounded synthetic job')


@pytest.fixture
def transcriptions(monkeypatch):
    calls=[]
    def transcribe(adapter,target,*args,**kwargs):calls.append(target);return {'text':'Transcript of '+target,'limit':'synthetic'}
    monkeypatch.setattr('collaborator_drive.media.transcribe',transcribe)
    return calls


def test_complete_paginated_job_survives_reconstructed_state_each_step(registry,source,tmp_path,transcriptions):
    store,job=make(tmp_path,source);drive=JobDrive()
    result=complete(store,job,registry,drive)
    assert result['status']=='complete',result.get('error')
    assert result['cursor']==2 and len(transcriptions)==2
    assert drive.creates==2 and drive.appends==2
    assert {x['kind'] for x in drive.docs.values()}=={'transcripts','paper-edit'}
    assert any('media_test_0' in d['text'] and 'media_test_1' in d['text'] for d in drive.docs.values())
    assert all((p.stat().st_mode & 0o077)==0 for p in store.root.rglob('*.json'))


def test_enqueue_deduplicates_message_and_active_identical_request(source,tmp_path):
    store,job=make(tmp_path,source)
    for message in ('synthetic-message','new-message'):
        again,created=store.enqueue(source,'test-project',job['brief'],message)
        assert not created and again['id']==job['id']


def test_artifact_checkpoint_prevents_retranscription_after_crash(registry,source,tmp_path,transcriptions,monkeypatch):
    store,job=make(tmp_path,source);drive=JobDrive()
    while store.load(job['id'])['phase']!='transcribe':job=tick(store,job,registry,drive)
    original=JobStore.artifact
    def crash(self,record,key,value=None):
        result=original(self,record,key,value)
        if key=='transcript-0' and value is not None:raise SystemExit('simulated process loss')
        return result
    with monkeypatch.context() as m:
        m.setattr(JobStore,'artifact',crash)
        with pytest.raises(SystemExit):tick(store,job,registry,drive)
    result=complete(store,job,registry,drive)
    assert result['status']=='complete' and transcriptions.count('media_test_0')==1


@pytest.mark.parametrize('operation',['create','append'])
def test_confirmed_write_reconciles_after_process_loss_without_replay(registry,source,tmp_path,transcriptions,operation):
    store,job=make(tmp_path,source);drive=JobDrive()
    method='create_job_document' if operation=='create' else 'batch_content';original=getattr(drive,method)
    crashed=[]
    def crash(*args):
        result=original(*args)
        if not crashed:crashed.append(True);raise SystemExit('process loss after API success')
        return result
    setattr(drive,method,crash)
    with pytest.raises(SystemExit):complete(store,job,registry,drive)
    result=complete(store,job,registry,drive)
    assert result['status']=='complete'
    assert drive.creates==2 and drive.appends==2


def test_uncertain_write_with_no_confirmed_result_pauses_without_retry(registry,source,tmp_path,transcriptions):
    store,job=make(tmp_path,source);drive=JobDrive();calls=[]
    def timeout(*args):calls.append(1);raise TimeoutError()
    drive.create_job_document=timeout
    result=complete(store,job,registry,drive)
    assert result['status']=='paused' and result['error']['code']=='write_review'
    for _ in range(3):tick(store,job,registry,drive)
    assert len(calls)==1


def test_revocation_prevents_saved_transcript_use_and_publication(registry,source,tmp_path,transcriptions):
    store,job=make(tmp_path,source);drive=JobDrive()
    while store.load(job['id'])['phase']!='summarize':job=tick(store,job,registry,drive)
    registry['collaborators'][0]['status']='revoked'
    result=tick(store,job,registry,drive)
    assert result['status']=='paused' and result['error']['code']=='permission'
    assert drive.creates==0


def test_source_edit_pauses_before_derived_write(registry,source,tmp_path,transcriptions):
    store,job=make(tmp_path,source);drive=JobDrive()
    while store.load(job['id'])['phase']!='summarize':job=tick(store,job,registry,drive)
    drive.items['media_test_0']['version']='2'
    result=tick(store,job,registry,drive)
    assert result['status']=='paused' and result['error']['code']=='source_changed'
    assert drive.creates==0


def test_intake_is_short_and_cross_chat_status_denied(registry,source,tmp_path):
    store=JobStore(tmp_path/'jobs');entry=registry['collaborators'][0]
    result=intake(store,source,'test-project','Transcribe footage','request-1',entry,lambda text:'media_job')
    assert result['reply'].startswith('Queued job ')
    job=store.list_jobs()[0]
    assert intake(store,source,'test-project','Thanks','thanks',entry,lambda text:'none')=={'decision':'deny'}
    with pytest.raises(Denied):intake(store,dict(source,chat_id='other'),'test-project','job status '+job['id'],'status',entry,None)
    quoted=json.dumps({'current_request':'[Synthetic actor]\njob status '+job['id'],'quoted_message_context':'irrelevant'})
    assert 'queued' in intake(store,source,'test-project',quoted,'status',entry,None)['reply']


def test_cancel_is_processed_without_reading_revoked_artifacts(registry,source,tmp_path,transcriptions):
    store,job=make(tmp_path,source);drive=JobDrive()
    registry['collaborators'][0]['status']='revoked'
    atomic_json(store.directory(job['id'])/'control.json',{'action':'cancel'})
    assert tick(store,job,registry,drive)['status']=='cancelled'
    assert not transcriptions


def test_job_status_is_natural_language_without_cross_venture_leaks(registry,source,tmp_path):
    store,job=make(tmp_path,source)
    result=intake(store,source,'test-project','How is the job going?','status',registry['collaborators'][0],lambda text:'status')
    assert display_name(job) in result['reply'] and job['id'] not in result['reply']
    other=intake(store,source,'other-project','Status?','status2',registry['collaborators'][0],lambda text:'status')
    assert display_name(job) not in other['reply'] and job['id'] not in other['reply']


def test_cannot_resume_uncertain_write_by_repeating_request(registry,source,tmp_path,transcriptions):
    store,job=make(tmp_path,source);drive=JobDrive()
    drive.create_job_document=lambda *args:(_ for _ in ()).throw(TimeoutError())
    result=complete(store,job,registry,drive)
    reply=intake(store,source,'test-project','job resume '+job['id'],'resume',registry['collaborators'][0],None)
    assert 'uncertain write' in reply['reply']
    assert not (store.directory(job['id'])/'control.json').exists()


def test_repeated_brief_does_not_bypass_uncertain_write(registry,source,tmp_path,transcriptions):
    store,job=make(tmp_path,source);drive=JobDrive()
    drive.create_job_document=lambda *args:(_ for _ in ()).throw(TimeoutError())
    result=complete(store,job,registry,drive)
    again,created=store.enqueue(source,'test-project',job['brief'],'different-message')
    assert not created and again['id']==job['id'] and again['intent']


@pytest.mark.parametrize('identity,expected,queued', [('collaborator-test',True,True),('unknown',False,False)])
def test_gate_queues_only_after_grant_without_drive(registry,source,tmp_path,identity,expected,queued):
    from collaborator_drive.gate import dispatch
    state=tmp_path/'gate';state.mkdir(mode=0o700)
    calls=[]
    def background(*args):calls.append(1);return {'decision':'deny','reply':'queued'}
    def no_drive():pytest.fail('Intake must not construct Drive')
    frame={'version':1,'kind':'message','source':dict(source,user_id=identity),'text':'Transcribe footage','message_id':'test'}
    result=dispatch(frame,lambda:registry,{'background_jobs':True},state,no_drive,background=background)
    assert bool(calls)==queued
    assert (result.get('reply')=='queued')==expected


def test_observed_chatter_does_not_classify_or_queue(registry,source,tmp_path):
    from collaborator_drive.gate import dispatch
    state=tmp_path/'gate';state.mkdir(mode=0o700)
    frame={'version':1,'kind':'message','source':dict(source,chat_type='group'),'text':'Thanks','message_id':'test','reply_expected':False}
    result=dispatch(frame,lambda:registry,{'background_jobs':True},state,
        background=lambda *args:pytest.fail('Chatter must not queue'))
    assert result=={'decision':'deny'}


def test_file_access_revocation_blocks_assembly_before_artifact_read(registry,source,tmp_path,transcriptions,monkeypatch):
    store,job=make(tmp_path,source);drive=JobDrive()
    while store.load(job['id'])['phase']!='assemble':job=tick(store,job,registry,drive)
    drive.acl=[]
    monkeypatch.setattr(JobStore,'artifact',lambda *args,**kwargs:pytest.fail('Revoked source artifact must not be read'))
    result=tick(store,job,registry,drive)
    assert result['status']=='paused' and result['error']['code']=='permission'
    assert drive.creates==0


def test_planner_does_not_inherit_inline_one_video_budget(registry,source,tmp_path,monkeypatch):
    from collaborator_drive import job_model
    store,job=make(tmp_path,source);config=registry['collaborators'][0]
    captured={}
    def capture(client,config,items,system,tools):captured.update(system=system,tools=tools);return []
    monkeypatch.setattr(job_model,'model_turn',capture)
    job_model.plan_turn(None,config,job)
    assert 'do not attempt an entire folder in one request' not in captured['system']
    assert 'Default otherwise is all videos recursively' in captured['system']
    assert 'plan_media_job' in captured['tools'][0]['parameters']['properties']['operation']['enum']


def waiting_job(store,job):
    job.update(status='paused',phase='plan',error={'code':'needs_input','at':1000})
    store.save(job)
    return job


def test_quoted_folder_reply_acknowledges_and_resumes_same_job(registry,source,tmp_path):
    store,job=make(tmp_path,source);waiting_job(store,job);seen=[]
    text=json.dumps({'current_request':"It's referring to 003_Event_Footage",
                     'quoted_message_context':'Job '+job['id']+': please share the folder name.'})
    def classify(value):seen.append(json.loads(value));return 'clarification'
    result=intake(store,source,'test-project',text,'folder-reply',registry['collaborators'][0],classify)
    assert 'attached the folder clarification' in result['reply'] and display_name(job) in result['reply']
    assert seen[0]['awaiting_folder_clarification'] is True
    assert len(store.list_jobs())==1
    result=tick(store,job,registry,JobDrive())
    assert result['status']=='queued' and result['pending']
    assert '003_Event_Footage' in result['brief']
    assert not result['intent'] and not result['outputs']


def test_clarification_cannot_cross_chat_or_bypass_uncertain_write(registry,source,tmp_path):
    store,job=make(tmp_path,source);waiting_job(store,job)
    command='job clarify '+job['id']+' 003_Event'
    with pytest.raises(Denied):intake(store,dict(source,chat_id='different'),'test-project',command,'reply',registry['collaborators'][0],None)
    job['intent']={'operation':'create'};store.save(job)
    with pytest.raises(Denied):intake(store,source,'test-project',command,'reply',registry['collaborators'][0],None)
    assert not (store.directory(job['id'])/'control.json').exists()


def test_clarifier_authority_rechecked_before_using_reply(registry,source,tmp_path):
    store,job=make(tmp_path,source);waiting_job(store,job)
    intake(store,source,'test-project','job clarify '+job['id']+' 003_Event','reply',registry['collaborators'][0],None)
    registry['collaborators'][0]['status']='revoked'
    result=tick(store,job,registry,JobDrive())
    assert result['status']=='paused' and result['error']['code']=='permission'
    assert '003_Event' not in result['brief']


def test_ambiguous_folder_reply_does_not_choose_another_job(registry,source,tmp_path):
    store,job=make(tmp_path,source);waiting_job(store,job)
    other,_=store.enqueue(source,'test-project','Different footage task','different');waiting_job(store,other)
    result=intake(store,source,'test-project','003_Event','reply',registry['collaborators'][0],lambda text:'clarification')
    assert 'identify the paused job' in result['reply']
    assert not any(store.directory(j['id']).joinpath('control.json').exists() for j in (job,other))


@pytest.mark.parametrize('explicit',[True,False])
def test_empty_inventory_clarification_replans_same_job(registry,source,tmp_path,transcriptions,explicit):
    store,job=make(tmp_path,source)
    drive=JobDrive()
    drive.children_page=lambda target,token=None:{'files':[]}
    paused=complete(store,job,registry,drive)
    assert paused['status']=='paused' and paused['error']['code']=='needs_input'

    def classify(value):
        assert json.loads(value)['awaiting_folder_clarification']
        return 'clarification'

    text='003_Event'
    if explicit:text='job clarify '+job['id']+' '+text
    reply=intake(store,source,'test-project',text,'reply',registry['collaborators'][0],classify)
    assert 'attached the folder clarification' in reply['reply']
    resumed=tick(store,job,registry,JobDrive())
    assert resumed['phase']=='plan' and resumed['pending']
    assert resumed['messages'][0]=={'role':'user','content':job['brief']}
    assert '003_Event' in resumed['messages'][1]['content']
    assert 'plan' not in resumed and not resumed.get('seen')
    assert complete(store,job,registry,JobDrive())['status']=='complete'
    assert len(store.list_jobs())==1 and len(transcriptions)==2
