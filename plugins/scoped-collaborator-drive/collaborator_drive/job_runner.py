"""One durable media-job step. Credentials/models/delivery are injected by the host."""
import json
import time
from .executor import Executor
from .guard import DOC,FOLDER
from .registry import Denied,Uncertain,grant_for
from .job_store import atomic_json
from .google import document_text


class JobPause(Exception):
    def __init__(self,code):self.code=code


def scoped_config(job,loader,config):
    entry=grant_for(loader(),job['source'],job['venture'])
    return dict(config,venture=job['venture'],allowed_actions=entry['allowed_actions'],
                exclusions=entry['exclusions'],approved_drive_folder_ids=entry['approved_drive_folder_ids'])


def executor_for(job,store,loader,adapter,config):
    run=Executor(loader,adapter,job['source'],job['venture'],store.directory(job['id']),
                 job['id']+'-'+job['phase'],config)
    return run


def check_sources(job,run):
    for media in job['media']:
        if not media.get('transcribed'):continue
        item=run.check(media['id'],'transcription','read')
        if item.get('version')!=media.get('version'):raise JobPause('source_changed')


def plan_step(job,store,run,plan_model,config):
    run.sources=dict(job['sources'])
    run.recheck()
    if not job['pending']:
        if job['rounds']>=64:raise JobPause('needs_input')
        output=plan_model(config,job)
        calls=[x for x in output if x.get('type')=='function_call']
        if not calls or len(calls)>8:raise JobPause('needs_input')
        if len(json.dumps(job['messages']+output))>500000:raise JobPause('needs_input')
        job['messages'].extend(output);job['pending']=calls;job['rounds']+=1
        return
    call=job['pending'][0]
    if call.get('name')!='scoped_drive':raise Denied('Unknown planning tool.')
    args=json.loads(call['arguments']);op=args.get('operation')
    if op=='plan_media_job':
        select_plan(job,run,args)
        job['messages']=[];job['pending']=[];job['sources']={}
        return
    if op not in {'inspect','list_folder','read_text','read_doc'}:raise Denied('Planning is read-only.')
    # Unsupported file types are tool-selection information, not a permission failure.
    if op in {'read_text','read_doc'} and run.check(args['target'],args['action'],'read')['mimeType']!=DOC:
        result={'status':'not_a_google_doc','instruction':'Use folder metadata to select footage; do not read this item as a Google Doc.'}
    else:result=run.execute(args)
    job['sources']=dict(run.sources)
    job['messages'].append({'type':'function_call_output','call_id':call['call_id'],'output':json.dumps(result)})
    job['pending'].pop(0)


def select_plan(job,run,args):
    if set(args)!={'operation','target','action','body'}:raise Denied('Invalid media plan.')
    plan=json.loads(args['body'])
    if set(plan)!={'draft_parent','paper_edit','max_files'}:raise Denied('Invalid media plan fields.')
    if type(plan['paper_edit']) is not bool or type(plan['max_files']) is not int or not 0<=plan['max_files']<=500:
        raise Denied('Invalid media plan limits.')
    folder=run.check(args['target'],'transcription','read')
    if folder['mimeType']!=FOLDER:raise Denied('Select a footage folder.')
    run.check(plan['draft_parent'],'draft','create')
    if plan['paper_edit']:
        run.check(plan['draft_parent'],'paper_edit','create')
    job['plan']=dict(plan,root=args['target'])
    job['inventory']=[{'id':args['target']}];job['seen']=[];job['phase']='inventory'


def inventory_step(job,run,adapter):
    if not job['inventory']:
        if not job['media']:raise JobPause('needs_input')
        job['phase']='transcribe';return
    pending=job['inventory'][0];target=pending['id']
    if target in job['seen'] and not pending.get('token'):
        job['inventory'].pop(0);return
    if len(job['seen'])>=1000:raise JobPause('inventory_limit')
    try:item=run.check(target,'transcription','read')
    except Denied:
        job['inventory'].pop(0);job['omitted']=job.get('omitted',0)+1;return
    if item['mimeType']==FOLDER:
        page=adapter.children_page(target,pending.get('token'))
        job['inventory'].extend({'id':x['id']} for x in page.get('files',[]))
        if page.get('nextPageToken'):job['inventory'].append({'id':target,'token':page['nextPageToken']})
    elif item['mimeType'].startswith(('audio/','video/')):
        if not item.get('version'):raise Uncertain('Source version unavailable.')
        if len(job['media'])>=500:raise JobPause('inventory_limit')
        job['media'].append({'id':target,'name':item['name'],'version':item.get('version')})
        maximum=job['plan']['max_files']
        if maximum and len(job['media'])>=maximum:job['inventory']=[];job['phase']='transcribe';return
    if target not in job['seen']:job['seen'].append(target)
    job['inventory'].pop(0)


def transcribe_step(job,store,run,adapter):
    i=job['cursor'];media=job['media'][i]
    item=run.check(media['id'],'transcription','read')
    if not item.get('version'):raise JobPause('source_changed')
    saved=store.artifact(job,f'transcript-{i}')
    if saved:
        if saved['version']!=item.get('version'):raise JobPause('source_changed')
    else:
        info=adapter.media_info(media['id'])
        duration=int(info.get('videoMediaMetadata',{}).get('durationMillis',0))
        if duration>900000 or not info.get('size') or int(info.get('size',0))>run.config.get('max_media_bytes',200000000):
            raise JobPause('media_limit')
        result=run.execute({'operation':'transcribe','target':media['id'],'action':'transcription','body':''})
        current=run.check(media['id'],'transcription','read')
        if current.get('version')!=item.get('version'):raise JobPause('source_changed')
        saved={'text':result['text'],'version':item.get('version'),'limitation':result.get('limit','')}
        store.artifact(job,f'transcript-{i}',saved)
    media['version']=saved['version'];media['transcribed']=True;job['phase']='summarize'


def summarize_step(job,store,run,generate):
    i=job['cursor'];media=job['media'][i]
    item=run.check(media['id'],'transcription','read')
    if item.get('version')!=media['version']:raise JobPause('source_changed')
    if store.artifact(job,f'summary-{i}') is None:
        transcript=store.artifact(job,f'transcript-{i}')['text']
        prompt='Task brief:\n'+job['brief']+'\nSource '+str(i+1)+': '+media['name']+'\nTranscript:\n'+transcript
        summary=generate(prompt,'source summary (keep it under 4000 characters)')
        store.artifact(job,f'summary-{i}',{'text':summary})
    job['cursor']+=1
    if job['cursor']<len(job['media']):job['phase']='transcribe'
    else:
        job['summary_keys']=[f'summary-{n}' for n in range(len(job['media']))]
        job['reduce_level']=0;job['reduce_cursor']=0;job['reduced']=[]
        job['phase']='reduce' if job['plan']['paper_edit'] else 'assemble'


def reduce_step(job,store,run,generate):
    check_sources(job,run)
    keys=job['summary_keys'];offset=job['reduce_cursor'];chunk=keys[offset:8+offset]
    text='\n\n'.join(store.artifact(job,key)['text'] for key in chunk)
    if len(keys)<=8:
        draft=generate('Task brief:\n'+job['brief']+'\nAuthorized source summaries:\n'+text+
                       '\nCreate the paper edit. Clearly state this is transcript-based, with no visual reference review or verified timecodes.', 'paper-edit draft')
        store.artifact(job,'paper-edit',{'text':draft});job['phase']='assemble';return
    key=f"reduced-{job['reduce_level']}-{offset}"
    if store.artifact(job,key) is None:
        store.artifact(job,key,{'text':generate('Merge these source summaries, preserving source labels and useful detail:\n'+text,'combined source summary')})
    job['reduced'].append(key);job['reduce_cursor']+=len(chunk)
    if job['reduce_cursor']>=len(keys):
        job['summary_keys']=job['reduced'];job['reduced']=[];job['reduce_cursor']=0;job['reduce_level']+=1


def assemble_step(job,store):
    parts=['Transcripts — job '+job['id']+'\nSpeech transcription; verify against the footage. No visual review or invented timecodes.\n']
    for i,media in enumerate(job['media']):
        parts.append('\nSource '+str(i+1)+': '+media['name']+'\n'+store.artifact(job,f'transcript-{i}')['text']+'\n')
    text=''.join(parts)
    if len(text)>5000000:raise JobPause('inventory_limit')
    store.artifact(job,'output-transcripts',{'text':text})
    outputs=['transcripts']
    if job['plan']['paper_edit']:
        store.artifact(job,'output-paper-edit',store.artifact(job,'paper-edit'));outputs.append('paper-edit')
    job['output_queue']=outputs;job['phase']='publish'


def output_text(store,job,kind):
    return store.artifact(job,'output-'+kind)['text']


def reconcile_write(job,store,run,adapter):
    intent=job['intent'];kind=intent['kind']
    check_sources(job,run)
    run.check(job['plan']['draft_parent'],'draft','create')
    if intent['operation']=='create':
        matches=adapter.find_job_documents(job['plan']['draft_parent'],job['id'],kind)
        if len(matches)!=1:raise JobPause('write_review')
        target=matches[0]['id'];run.check(target,'draft','edit')
        text=document_text(adapter.structured_document(target))
        if text!='\n':raise JobPause('write_review')
        job['outputs'][kind]={'id':target,'offset':0}
    else:
        target=job['outputs'][kind]['id'];run.check(target,'draft','edit')
        text=document_text(adapter.structured_document(target))
        expected=output_text(store,job,kind)[:intent['end']]+'\n'
        if text!=expected:raise JobPause('write_review')
        job['outputs'][kind]['offset']=intent['end']
    job['intent']=None
    store.save(job)


def publish_step(job,store,run,adapter):
    if job['intent']:
        reconcile_write(job,store,run,adapter);return
    if not job['output_queue']:
        check_sources(job,run)
        for output in job['outputs'].values():run.check(output['id'],'draft','read')
        job['status']='complete';job['phase']='complete';return
    check_sources(job,run)
    kind=job['output_queue'][0];text=output_text(store,job,kind)
    run.check(job['plan']['draft_parent'],'draft','create')
    if kind not in job['outputs']:
        job['intent']={'operation':'create','kind':kind};store.save(job)
        target=adapter.create_job_document(job['plan']['draft_parent'],job['id'],kind)
        run.check(target,'draft','edit')
        job['outputs'][kind]={'id':target,'offset':0};job['intent']=None
        return
    output=job['outputs'][kind];target=output['id'];offset=output['offset']
    run.check(target,'draft','edit')
    document=adapter.structured_document(target)
    if document_text(document)!=text[:offset]+'\n':raise JobPause('write_review')
    if offset==len(text):job['output_queue'].pop(0);return
    revision=document.get('revisionId')
    if not revision:raise JobPause('write_review')
    end=min(len(text),offset+60000)
    job['intent']={'operation':'append','kind':kind,'start':offset,'end':end};store.save(job)
    result=adapter.batch_content(target,[{'insertText':{'endOfSegmentLocation':{},'text':text[offset:end]}}],revision)
    if not isinstance(result,dict) or result.get('documentId')!=target:raise JobPause('write_review')
    run.check(target,'draft','read')
    if document_text(adapter.structured_document(target))!=text[:end]+'\n':raise JobPause('write_review')
    output['offset']=end;job['intent']=None


def control_step(job,store,loader):
    path=store.directory(job['id'])/'control.json'
    if not path.exists():return
    control=json.loads(path.read_text());path.unlink()
    action=control['action']
    if action=='clarify':
        from .job_intake import can_manage,clarification_control
        actor=control['source'];entry=grant_for(loader(),actor,job['venture'])
        if not can_manage(job,actor,job['venture'],entry):raise Denied('Clarifier no longer has job authority.')
        validated=clarification_control(job,actor,control['text'])
        clarification='Folder clarification from the authorized requester:\n'+validated['text']
        if job['phase']=='inventory':
            # Selecting a plan cleared the planner conversation. Restore the original request.
            job['phase']='plan'
            job['messages']=[{'role':'user','content':job['brief']}]
            for key in ('plan','seen','omitted'):
                job.pop(key,None)
        job['brief']+='\n\n'+clarification
        job['messages'].append({'role':'user','content':clarification})
        job['pending']=[];job['rounds']=0;job['status']='queued';job['error']=None;job['attempts']=0
        job.pop('next_attempt',None)
        return
    if action=='cancel':job['status']='cancelled';return
    if job['status']=='paused' and (action=='reconcile' or (action=='resume' and not job['intent'])):
        job['status']='queued';job['error']=None;job['attempts']=0;job.pop('next_attempt',None)


def error_code(exc,job):
    if job.get('intent'):return 'write_review'
    if isinstance(exc,JobPause):return exc.code
    if isinstance(exc,Denied):return 'permission'
    from .registry import PermissionUncertain,MissingGrant
    if isinstance(exc,(PermissionUncertain,MissingGrant)):return 'permission'
    if isinstance(exc,TimeoutError):return 'timeout'
    return 'execution'


def fail_step(job,store,exc):
    code=error_code(exc,job)
    from .job_errors import diagnostic, transient
    retryable = transient(exc) and code not in {'permission', 'write_review'}
    job['error']={'code':code,**diagnostic(exc),'phase':job['phase'],'at':time.time(), 'retryable':retryable}
    job['attempts']=job.get('attempts',0)+1
    job.pop('next_attempt',None)
    # Only known transport/time limits are auto-retried. Never retry a Drive write.
    if retryable and not job.get('intent') and job['attempts']<3:
        job['status']='queued';job['next_attempt']=time.time()+30*job['attempts']
    else:job['status']='paused'
    job['running_step']=False;store.save(job)


def step(job_id,store,loader,adapter_factory,config,plan_model,generate):
    job=store.load(job_id)
    try:
        # Revoke/expire identity or scope before reading any saved source artifact.
        control_step(job,store,loader)
        if job['status'] in {'paused','cancelled','complete'}:store.save(job);return
        scoped=scoped_config(job,loader,config)
        if job.get('next_attempt',0)>time.time():return
        job['status']='running';job['running_step']=True;store.save(job)
        adapter=adapter_factory();run=executor_for(job,store,loader,adapter,scoped)
        phase=job['phase']
        if job.get('intent'):reconcile_write(job,store,run,adapter)
        elif phase=='plan':plan_step(job,store,run,plan_model,scoped)
        elif phase=='inventory':inventory_step(job,run,adapter)
        elif phase=='transcribe':transcribe_step(job,store,run,adapter)
        elif phase=='summarize':summarize_step(job,store,run,generate)
        elif phase=='reduce':reduce_step(job,store,run,generate)
        elif phase=='assemble':
            check_sources(job,run)
            assemble_step(job,store);job['phase']='save_results'
        elif phase=='save_results':publish_step(job,store,run,adapter)
        else:raise Uncertain('Unknown background job phase.')
        job['running_step']=False;job['attempts']=0;job['error']=None;job.pop('next_attempt',None)
        if job['status']=='running':job['status']='queued'
        store.save(job)
    except Exception as exc:
        # Reload if a durable pre-write intent was saved before a process/API error.
        durable=store.load(job_id)
        if durable.get('intent'):job['intent']=durable['intent']
        fail_step(job,store,exc)
