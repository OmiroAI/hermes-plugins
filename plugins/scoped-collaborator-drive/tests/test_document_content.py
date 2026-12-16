import copy
import json
from types import SimpleNamespace as NS
import pytest
from collaborator_drive.documents import content_batch, imported_sources
from collaborator_drive.google import document_text, GoogleDrive
from collaborator_drive.executor import Executor
from collaborator_drive.registry import Denied, Uncertain
from collaborator_drive.outcomes import PriorMutation
from collaborator_drive import gate


def paragraph(text):
    return {'paragraph': {'elements': [{'textRun': {'content': text, 'textStyle': {
        'fontSize': {'magnitude': 12, 'unit': 'PT'}, 'link': {'url':'https://example.invalid'}}}}]}}


def rich_document():
    return {'documentId':'document_test_id','revisionId':'r1','tabs':[
        {'tabProperties':{'tabId':'t1'},'documentTab':{'body':{'content':[
            paragraph('Heading\n'),{'table':{'tableRows':[{'tableCells':[{'content':[paragraph('Cell\n')]}]}]}}]},
            'headers':{'h':{'content':[paragraph('Header\n')]}}},
         'childTabs':[{'tabProperties':{'tabId':'t2'},'documentTab':{'body':{'content':[paragraph('Child\n')]}}}]},
        {'tabProperties':{'tabId':'t3'},'documentTab':{'body':{'content':[paragraph('Other\n')]}}}]}


def test_rich_read_includes_tables_tabs_headers_without_duplicate_legacy_body():
    doc=rich_document();doc['body']={'content':[paragraph('Legacy duplicate\n')]}
    assert document_text(doc)=='Heading\nCell\nHeader\nChild\nOther\n'


def setup_editor(registry,source,drive,tmp_path):
    doc=rich_document()
    drive.structured_document=lambda target:copy.deepcopy(doc)
    def update(target,requests,revision):
        assert revision==doc['revisionId']
        drive.calls.append(copy.deepcopy(requests))
        doc['revisionId']='r2'
        return {'documentId':target,'replies':[{} for _ in requests]}
    drive.batch_content=update
    run=Executor(lambda:registry,drive,source,'test-project',tmp_path,'content-test')
    return run,doc


def args(requests=None,operation='edit_doc',target='document_test_id',revision='r1'):
    requests=requests or [{'updateTextStyle':{'range':{'startIndex':1,'endIndex':4,'tabId':'t1'},
        'textStyle':{'bold':True},'fields':'bold'}},
        {'insertTable':{'rows':2,'columns':2,'location':{'index':1,'tabId':'t3'}}}]
    return {'operation':operation,'target':target,'action':'paper_edit',
            'body':json.dumps({'revision_id':revision,'requests':requests}) if operation=='edit_doc' else ''}


def test_formatted_edit_is_targeted_revision_checked_and_nonreplayable(registry,source,drive,tmp_path):
    run,doc=setup_editor(registry,source,drive,tmp_path)
    assert run.execute(args(operation='read_doc'))==doc
    before=copy.deepcopy(doc['tabs'])
    result=run.execute(args())
    assert result['status']=='api_confirmed' and result['revision_id']=='r2'
    assert drive.calls==[json.loads(args()['body'])['requests']]
    assert doc['tabs']==before  # Executor must never reconstruct or strip structures.
    with pytest.raises(PriorMutation):run.execute(args(revision='r2'))
    assert len(drive.calls)==1


@pytest.mark.parametrize('case',['reader','outside','stale','excluded','revoked'])
def test_edit_denials_happen_before_mutation(registry,source,drive,tmp_path,case):
    run,doc=setup_editor(registry,source,drive,tmp_path)
    request=args()
    if case=='reader':drive.acl[0]['role']='reader'
    if case=='outside':request['target']='private_test_id'
    if case=='stale':doc['revisionId']='newer'
    if case=='excluded':request['action']='sharing_changes'
    if case=='revoked':registry['collaborators'][0]['status']='revoked'
    with pytest.raises((Denied,Uncertain)):run.execute(request)
    assert drive.calls==[] and not run.write_attempted


@pytest.mark.parametrize('name',['permissions','updatePermissions','deleteFile','publish','insertComment','addCommentReply','send'])
def test_no_permission_file_deletion_or_notification_api(name):
    with pytest.raises(Denied):content_batch(json.dumps({'revision_id':'r1','requests':[{name:{}}]}))


def test_external_import_requires_separate_approved_source(registry,source,drive,tmp_path):
    run,_=setup_editor(registry,source,drive,tmp_path)
    with pytest.raises(Denied):run.execute(args([{'insertInlineImage':{'uri':'https://example.invalid/private'}}]))
    with pytest.raises(Denied):run.execute(args([{'insertRichLink':{'uri':'https://docs.google.com/document/d/private_test_id/edit'}}]))
    assert not run.write_attempted and drive.calls==[]


def test_import_parser_only_accepts_drive_sources():
    assert imported_sources([{'replaceImage':{'uri':'https://drive.google.com/uc?id=document_test_id'}}])==['document_test_id']
    for uri in ('http://drive.google.com/uc?id=document_test_id','https://drive.google.com.evil.invalid/uc?id=document_test_id'):
        with pytest.raises(Denied):imported_sources([{'insertInlineImage':{'uri':uri}}])


def test_api_adapter_pins_target_revision_and_returns_structured_tabs():
    calls=[]
    class Docs:
        def documents(self):return self
        def get(self,**kwargs):calls.append(kwargs);return NS(execute=lambda:rich_document())
        def batchUpdate(self,**kwargs):calls.append(kwargs);return NS(execute=lambda:{'documentId':'document_test_id'})
    adapter=GoogleDrive.__new__(GoogleDrive);adapter.docs=Docs()
    adapter.structured_document('document_test_id')
    revision,requests=content_batch(args()['body'])
    adapter.batch_content('document_test_id',requests,revision)
    assert calls[0]=={'documentId':'document_test_id','includeTabsContent':True}
    assert calls[1]=={'documentId':'document_test_id','body':{'requests':requests,'writeControl':{'requiredRevisionId':'r1'}}}


@pytest.mark.parametrize('fail_after_call',[False,True])
def test_gateway_group_reply_and_uncertain_write(registry,source,drive,tmp_path,fail_after_call):
    tmp_path.chmod(0o700);source['chat_type']='group'
    _,doc=setup_editor(registry,source,drive,tmp_path)
    if fail_after_call:
        def uncertain(*args):raise TimeoutError('PRIVATE DETAIL')
        drive.batch_content=uncertain
    def worker(text,executor,config):
        executor.execute(args())
        return 'PRIVATE SOURCE TEXT'
    frame={'version':1,'kind':'message','source':source,'text':'edit content','message_id':'test-edit-group'}
    result=gate.dispatch(frame,lambda:registry,{},tmp_path,lambda:drive,worker)
    assert 'PRIVATE' not in result['reply']
    if fail_after_call:
        assert 'A Drive write was attempted' in result['reply']
    else:
        assert result['reply']=='https://docs.google.com/document/d/document_test_id'
