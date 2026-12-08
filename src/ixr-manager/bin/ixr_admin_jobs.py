#!/usr/bin/env python3
"""Small durable queues for the privileged admin helper (Linux/flock).

Workers inherit an already locked descriptor: only one process per lane can be
started, including the gap between spawning Python and acquiring its first job.
The queue lock covers the empty-queue/worker-unlock handoff as well as enqueue.
"""
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


TERMINAL = {'succeeded', 'failed', 'interrupted'}


class JobQueue:
    def __init__(self, root, lane='config', entry=None):
        if lane not in {'config', 'probe'}:
            raise ValueError('Invalid queue lane')
        self.root = Path(root)
        self.lane = lane
        self.entry = Path(entry or Path(__file__).with_name('ixr_admin_xray.py')).resolve()

    def prepare(self):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)

    @contextmanager
    def locked(self):
        self.prepare()
        descriptor = os.open(self.root / 'queue.lock', os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(descriptor, 'r+') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def read(self, job_id):
        if not re.fullmatch(r'(?:config|probe)-[0-9a-f]{32}', str(job_id)):
            raise RuntimeError('任务编号无效')
        try:
            return json.loads((self.root / (job_id + '.json')).read_text(encoding='utf-8'))
        except FileNotFoundError as exc:
            raise RuntimeError('任务不存在或已过期') from exc

    def write(self, job):
        descriptor, name = tempfile.mkstemp(prefix='job-', suffix='.tmp', dir=self.root)
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
                json.dump(job, handle, ensure_ascii=False, separators=(',', ':'))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, self.root / (job['id'] + '.json'))
        finally:
            Path(name).unlink(missing_ok=True)

    def jobs(self):
        for path in self.root.glob(self.lane + '-*.json'):
            yield self.read(path.stem)

    def start_locked(self):
        """Caller holds the queue lock. Parent closes, but never unlocks, fd."""
        descriptor = os.open(self.root / (self.lane + '.worker.lock'), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            # A previous worker died. Never blindly replay a possibly committed
            # create/delete; its result must be inspected by the administrator.
            for job in self.jobs():
                if job['status'] == 'running':
                    job.update(status='interrupted', finished_at=time.time(),
                               error='后台进程意外中断，请核对配置与运行状态后重试')
                    job.pop('input', None)
                    self.write(job)
            subprocess.Popen(
                [sys.executable, '-B', str(self.entry), '--job-worker', self.lane, str(descriptor)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, close_fds=True, pass_fds=(descriptor,),
            )
        finally:
            os.close(descriptor)

    def submit(self, action, payload, reuse_seconds=0):
        signature = hashlib.sha256(json.dumps([action, payload], sort_keys=True).encode()).hexdigest()
        now = time.time()
        with self.locked():
            existing = None
            jobs = list(self.jobs())
            latest = max((job for job in jobs if job['status'] not in TERMINAL),
                         key=lambda job: (job.get('version', 0), job['created_at'], job['id']), default=None)
            for job in jobs:
                retention = 300 if self.lane == 'probe' else 86400
                if job['status'] in TERMINAL and now - job.get('finished_at', now) > retention:
                    (self.root / (job['id'] + '.json')).unlink(missing_ok=True)
                elif job['signature'] == signature and (
                    job['status'] not in TERMINAL or now - job.get('finished_at', 0) < reuse_seconds
                ) and (self.lane == 'probe' or job is latest):
                    existing = job
            if existing is None:
                job_id = self.lane + '-' + uuid.uuid4().hex
                existing = dict(id=job_id, action=action, input=payload, signature=signature,
                                status='queued', phase='queued', created_at=now, finished_at=0,
                                version=max((job.get('version', 0) for job in jobs), default=0) + 1)
                self.write(existing)
            try:
                if existing['status'] not in TERMINAL or any(job['status'] not in TERMINAL for job in jobs):
                    self.start_locked()
            except Exception as exc:
                if existing['status'] == 'queued':
                    existing.update(status='failed', error='无法启动后台任务：' + str(exc), finished_at=time.time())
                    existing.pop('input', None)
                    self.write(existing)
                raise
            # start_locked may have marked an abandoned job as interrupted.
            return self.public(self.read(existing['id']))

    @staticmethod
    def public(job):
        return {key: value for key, value in job.items() if key not in {'input', 'signature'}}

    def status(self, job_id):
        with self.locked():
            job = self.read(job_id)
            if job['status'] not in TERMINAL:
                self.start_locked()
                job = self.read(job_id)
        return self.public(job)

    def work(self, descriptor, dispatch, progress_context):
        with os.fdopen(descriptor, 'r+') as worker_lock:
            while True:
                with self.locked():
                    pending = sorted((job for job in self.jobs() if job['status'] == 'queued'),
                                     key=lambda job: (job.get('version', 0), job['created_at'], job['id']))
                    if not pending:
                        fcntl.flock(worker_lock, fcntl.LOCK_UN)
                        return 0
                    job = pending[0]
                    job.update(status='running', phase='saving', started_at=time.time())
                    self.write(job)

                def progress(phase):
                    job['phase'] = phase
                    self.write(job)

                token = progress_context.set(progress)
                try:
                    result = dispatch(job['action'], job['input'])
                    if result.get('success') is not True:
                        raise RuntimeError(result.get('error') or '后台操作失败')
                    job.update(status='succeeded', phase='applied', result=result)
                except Exception as exc:
                    job.update(status='failed', error=str(exc))
                finally:
                    progress_context.reset(token)
                    job.update(finished_at=time.time())
                    job.pop('input', None)
                    self.write(job)
