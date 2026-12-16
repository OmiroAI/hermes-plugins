"""Private, atomic file checkpoints. No credentials, executable plans or pickle."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
from .registry import Denied, Uncertain
from .job_names import allocate_name, display_name

TERMINAL = {'complete', 'paused', 'cancelled'}


def atomic_json(path, value):
    path = Path(path)
    fd, temporary = tempfile.mkstemp(prefix='.checkpoint-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(value, handle, ensure_ascii=False, allow_nan=False)
            handle.flush(); os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try: os.fsync(directory)
        finally: os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


class JobStore:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.is_symlink() or self.root.stat().st_mode & 0o077:
            raise Uncertain('Job storage must be private.')

    def directory(self, job_id):
        if not isinstance(job_id, str) or not re.fullmatch(r'[a-f0-9]{32}', job_id):
            raise Denied('Invalid job reference.')
        path = self.root / job_id
        if path.is_symlink(): raise Denied('Invalid job directory.')
        return path

    def load(self, job_id):
        return json.loads((self.directory(job_id) / 'job.json').read_text())

    def save(self, job):
        job.setdefault('name',display_name(job))
        job['updated_at'] = time.time()
        atomic_json(self.directory(job['id']) / 'job.json', job)

    def artifact(self, job, key, value=None):
        if not re.fullmatch(r'[a-z0-9_-]+', key): raise Denied('Invalid artifact key.')
        path = self.directory(job['id']) / (key + '.json')
        if value is not None: atomic_json(path, value)
        return json.loads(path.read_text()) if path.exists() else None

    @contextlib.contextmanager
    def lock(self, name='runner'):
        if not re.fullmatch(r'[a-z0-9_-]+', name): raise Denied('Invalid lock name.')
        with (self.root / (name + '.lock')).open('a') as handle:
            os.chmod(handle.name, 0o600)
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def enqueue(self, source, venture, text, message_id):
        if not message_id: raise Denied('Background tasks require a stable message ID.')
        identity = json.dumps([source, venture, message_id], sort_keys=True)
        key = hashlib.sha256(identity.encode()).hexdigest()[:32]
        with self.lock('intake'):
            directory = self.directory(key)
            if (directory / 'job.json').exists(): return self.load(key), False
            jobs = self.list_jobs()
            active = [j for j in jobs if j['status'] not in TERMINAL]
            for existing in jobs:
                if existing['status'] in TERMINAL and not existing.get('intent'): continue
                if existing['source']==source and existing['venture']==venture and existing['brief']==text:
                    return existing, False
            if len(active) >= 32: raise Uncertain('Background queue is full.')
            if sum(j['source'] == source for j in active) >= 3:
                raise Uncertain('This requester already has three active jobs.')
            directory.mkdir(mode=0o700, exist_ok=True)
            names_in_scope=[j for j in jobs if j['venture']==venture and all(
                j['source'].get(k)==source.get(k) for k in ('platform','chat_id','thread_id'))]
            job = {'version':1, 'id':key, 'name':allocate_name(key,names_in_scope), 'source':source, 'venture':venture, 'brief':text,
                   'status':'queued', 'phase':'plan', 'created_at':time.time(), 'updated_at':time.time(),
                   'messages':[{'role':'user','content':text}], 'pending':[], 'rounds':0,
                   'sources':{}, 'inventory':[], 'media':[], 'cursor':0, 'outputs':{},
                   'intent':None, 'attempts':0, 'notifications':{}, 'error':None}
            self.save(job)
            return job, True

    def list_jobs(self):
        jobs = []
        for path in self.root.iterdir():
            if re.fullmatch(r'[a-f0-9]{32}', path.name) and not path.is_symlink():
                try: jobs.append(self.load(path.name))
                except FileNotFoundError: pass
        return sorted(jobs, key=lambda j:j['updated_at'])
