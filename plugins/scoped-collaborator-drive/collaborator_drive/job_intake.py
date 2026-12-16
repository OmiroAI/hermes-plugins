"""Short intake and status responses; authorization is supplied by gate.handle."""
import re
import json
from .registry import Denied
from .job_store import atomic_json
from .job_names import display_name,matches,mentioned

ERROR_TEXT = {
    'permission':'Current access could not be verified.',
    'source_changed':'Source content changed; review is needed before continuing.',
    'write_review':'A document write needs reconciliation; it will not be replayed.',
    'needs_input':'Planning needs clarification. Can you share the exact footage folder name or its Google Drive link?',
    'timeout':'A subtask exceeded its time limit.',
    'execution':'A subtask failed; completed checkpoints were retained.',
    'media_limit':'A media file exceeds the configured processing limits.',
    'inventory_limit':'The job exceeds the configured file limit.',
}


def notification_event(job):
    event=f"{job['status']}:{job['phase']}:{job['cursor']}"
    if job['status']=='paused' and (job.get('error') or {}).get('at') is not None:
        event+=':'+str(job['error']['at'])
    return event


def status_text(job):
    total=len(job.get('media',[]));done=job.get('cursor',0)
    text=f"Job {display_name(job)}: {job['status']}. Stage: {job['phase']}. Transcribed {done}/{total} videos."
    if job.get('intent'):text+=' A prior write still requires reconciliation.'
    if job.get('error'):
        from .job_errors import public_detail
        text+=' '+ERROR_TEXT.get(job['error']['code'],ERROR_TEXT['execution'])
        detail=public_detail(job['error'])
        if detail:text+=' Failure: '+detail+'.'
        if job.get('next_attempt'):text+=' A bounded retry is scheduled.'
    return text


def can_manage(job, source, venture, entry):
    return (job['venture']==venture
            and all(job['source'].get(k)==source.get(k) for k in ('platform','chat_id','thread_id'))
            and (job['source'].get('user_id')==source.get('user_id') or entry.get('_scope_kind')=='founder_service'))


def resolve_job(visible,reference):
    found=[job for job in visible if matches(job,reference)]
    if len(found)!=1:raise Denied('Job name is unknown or ambiguous in this scope.')
    return found[0]


def awaiting_clarification(job):
    empty_inventory=(job['phase']=='inventory' and job['inventory']==[] and job['media']==[])
    return (job['status']=='paused' and (job['phase']=='plan' or empty_inventory)
            and (job.get('error') or {}).get('code')=='needs_input'
            and not job.get('intent') and not job.get('outputs'))


def clarification_control(job, source, text):
    if not awaiting_clarification(job):
        raise Denied('This job cannot accept a planning clarification.')
    if not isinstance(text,str) or not text.strip() or len(text)>4000 or len(job['brief'])+len(text)>119000:
        raise Denied('Invalid folder clarification.')
    return {'action':'clarify','text':text.strip(),'source':source}


def accept_clarification(store, job, source, text):
    control=clarification_control(job,source,text)
    path=store.directory(job['id'])/'control.json'
    if path.exists():return {'decision':'deny','reply':f"Job {display_name(job)}: a control request is already pending."}
    atomic_json(path,control)
    return {'decision':'deny','reply':f"Thanks—I’ve attached the folder clarification to job {display_name(job)}. It will resume planning with fresh access checks."}


def intake(store, source, venture, text, message_id, entry, classify):
    command_text=text
    try:
        envelope=json.loads(text)
        if isinstance(envelope,dict) and isinstance(envelope.get('current_request'),str):
            command_text=envelope['current_request']
    except ValueError:pass
    first,separator,remainder=command_text.partition('\n')
    if separator and first.startswith('[') and first.endswith(']'):command_text=remainder
    command_text=re.sub(r'^\s*@[A-Za-z0-9_]+\s+(?=/?job\b)','',command_text,count=1,flags=re.I)
    visible=[j for j in store.list_jobs() if can_manage(j,source,venture,entry)]
    clarification=re.fullmatch(r'\s*/?job\s+clarify\s+([^:\n]+):\s*(.+?)\s*',command_text,re.I|re.S)
    if clarification is None:
        clarification=re.fullmatch(r'\s*/?job\s+clarify\s+([a-f0-9]{32})\s+(.+?)\s*',command_text,re.I|re.S)
    if clarification:
        reference,value=clarification.groups();job=resolve_job(visible,reference)
        if not can_manage(job,source,venture,entry):raise Denied('Job is outside the current request scope.')
        return accept_clarification(store,job,source,value)
    command=re.fullmatch(r'\s*/?job\s+(status|resume|cancel|reconcile)\s+(.+?)\s*',command_text,re.I)
    if command:
        action,reference=command.groups();job=resolve_job(visible,reference)
        if not can_manage(job,source,venture,entry):
            raise Denied('Job is outside the current request scope.')
        action=action.lower()
        if action=='status':return {'decision':'deny','reply':status_text(job)}
        if action=='resume' and job.get('intent'):
            return {'decision':'deny','reply':'This job has an uncertain write. Use job reconcile before resuming.'}
        atomic_json(store.directory(job['id'])/'control.json',{'action':action})
        return {'decision':'deny','reply':f"Job {display_name(job)}: {action} requested."}
    waiting=[j for j in visible if awaiting_clarification(j)]
    classify_text=json.dumps({'current_message':text,'awaiting_folder_clarification':True}) if waiting else text
    kind=classify(classify_text)
    if kind=='clarification':
        referenced=[j for j in waiting if mentioned(j,text)]
        candidates=referenced or waiting
        if len(candidates)!=1:
            return {'decision':'deny','reply':'Please identify the paused job: job clarify <job name>: <folder name or Drive link>.'}
        return accept_clarification(store,candidates[0],source,command_text)
    if kind=='status':
        selected=[j for j in visible if mentioned(j,text)] or visible
        reply='\n'.join(status_text(j) for j in selected[-3:]) if selected else 'No background job matches this account and chat.'
        return {'decision':'deny','reply':reply}
    if kind=='inline':return None
    if kind=='none':return {'decision':'deny'}
    if kind!='media_job':raise Denied('Invalid background task classification.')
    if 'transcription' not in entry['allowed_actions'] or 'draft' not in entry['allowed_actions']:
        raise Denied('Transcription and draft actions are required for a media job.')
    job,created=store.enqueue(source,venture,text,message_id)
    reply=(f"Queued job {display_name(job)}. I’ll transcribe speech one video at a time and save progress. Visual review and verified timecodes are not available. "
           f"Check it with: job status {display_name(job)}" if created else status_text(job))
    return {'decision':'deny','reply':reply}
