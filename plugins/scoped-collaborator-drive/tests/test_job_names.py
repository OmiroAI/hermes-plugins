import json
import pytest
from collaborator_drive.job_store import JobStore,atomic_json
from collaborator_drive.job_names import display_name,mentioned
from collaborator_drive.job_intake import intake
from collaborator_drive.registry import Denied


def test_collision_gets_unique_persistent_name(source,tmp_path,monkeypatch):
    monkeypatch.setattr('collaborator_drive.job_names.generated_name',lambda key:'Maple Fox')
    store=JobStore(tmp_path/'jobs')
    first,_=store.enqueue(source,'test-project','First task','first')
    second,_=store.enqueue(source,'test-project','Second task','second')
    assert first['name']=='Maple Fox' and second['name']=='Maple Fox 2'
    assert display_name(JobStore(store.root).load(second['id']))=='Maple Fox 2'
    assert not mentioned(first,'Job Maple Fox 2: paused')
    assert mentioned(second,'Job Maple Fox 2: paused')


def test_named_commands_keep_same_job_and_legacy_reference(registry,source,tmp_path):
    store=JobStore(tmp_path/'jobs');job,_=store.enqueue(source,'test-project','Task','test')
    name=display_name(job);entry=registry['collaborators'][0]
    for reference in (name,name.lower().replace(' ','-'),job['id']):
        reply=intake(store,source,'test-project','job status '+reference,'status',entry,None)['reply']
        assert name in reply and job['id'] not in reply
    job.update(status='paused',error={'code':'needs_input'});store.save(job)
    reply=intake(store,source,'test-project','@SyntheticBot job clarify '+name+': 003_Event','clarify',entry,None)['reply']
    assert name in reply
    control=json.loads((store.directory(job['id'])/'control.json').read_text())
    assert control['action']=='clarify' and control['text']=='003_Event'
    assert len(store.list_jobs())==1


def test_name_cannot_access_another_chat_or_owner(registry,source,tmp_path):
    store=JobStore(tmp_path/'jobs');job,_=store.enqueue(source,'test-project','Task','test')
    for other in (dict(source,chat_id='other'),dict(source,user_id='other')):
        with pytest.raises(Denied):
            intake(store,other,'test-project','job resume '+display_name(job),'resume',registry['collaborators'][0],None)
    assert not (store.directory(job['id'])/'control.json').exists()


def test_duplicate_legacy_labels_fail_without_choosing_a_job(registry,source,tmp_path):
    store=JobStore(tmp_path/'jobs')
    for i in range(2):
        j,_=store.enqueue(source,'test-project','Task '+str(i),str(i));j['name']='Maple Fox';store.save(j)
    with pytest.raises(Denied):intake(store,source,'test-project','job cancel Maple Fox','cancel',registry['collaborators'][0],None)
    assert all(not (store.directory(j['id'])/'control.json').exists() for j in store.list_jobs())


def test_legacy_job_name_requires_no_checkpoint_mutation(source,tmp_path):
    store=JobStore(tmp_path/'jobs');job,_=store.enqueue(source,'test-project','Task','test');del job['name'];atomic_json(store.directory(job['id'])/'job.json',job)
    before=(store.directory(job['id'])/'job.json').read_bytes()
    assert display_name(job)==display_name(store.load(job['id']))
    assert (store.directory(job['id'])/'job.json').read_bytes()==before
    store.save(job)
    assert store.load(job['id'])['name']==display_name(job)


def test_name_collision_allocation_does_not_depend_on_other_chats(source,tmp_path,monkeypatch):
    monkeypatch.setattr('collaborator_drive.job_names.generated_name',lambda key:'Maple Fox')
    store=JobStore(tmp_path/'jobs')
    first,_=store.enqueue(source,'test-project','Task','one')
    other,_=store.enqueue(dict(source,chat_id='other'),'test-project','Task','two')
    assert first['name']==other['name']=='Maple Fox'


def test_quoted_friendly_name_attaches_answer_to_the_correct_paused_job(registry,source,tmp_path):
    store=JobStore(tmp_path/'jobs');jobs=[]
    for i in range(2):
        job,_=store.enqueue(source,'test-project','Task '+str(i),str(i))
        job.update(status='paused',error={'code':'needs_input'});store.save(job);jobs.append(job)
    text=json.dumps({'current_request':'It refers to 003_Event','quoted_message_context':'Job '+display_name(jobs[0])+': please share the folder.'})
    result=intake(store,source,'test-project',text,'reply',registry['collaborators'][0],lambda text:'clarification')
    assert 'attached' in result['reply']
    assert (store.directory(jobs[0]['id'])/'control.json').exists()
    assert not (store.directory(jobs[1]['id'])/'control.json').exists()
