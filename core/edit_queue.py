"""One FIFO writer per application process, shared by all edit routes."""
import logging
import os
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from threading import Lock, RLock
from weakref import WeakValueDictionary
from uuid import uuid4

_current = ContextVar('edit', default=None)


# Mutagen can rewrite a tag in place. Keep metadata reads of that file out
# of the write, without locking unrelated files for the duration of a batch.
_file_locks = WeakValueDictionary()
_registry_lock = Lock()


def file_lock(path):
    key = os.path.realpath(path)
    with _registry_lock:
        return _file_locks.setdefault(key, RLock())


def track_files(files):
    """Advance after each attempted file, including skipped and failed ones."""
    report = _current.get()
    if report:
        report(0, len(files))
    for index, path in enumerate(files, 1):
        with file_lock(path):
            yield path
        if report:
            report(index, len(files))


class EditQueue:
    def __init__(self, capacity=32, retention=128):
        self.capacity = capacity
        self.retention = retention
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='edits')
        self._lock = Lock()
        self._active = OrderedDict()
        self._finished = OrderedDict()

    def submit(self, label, operation):
        with self._lock:
            if len(self._active) >= self.capacity:
                return None
            job_id = uuid4().hex
            self._active[job_id] = dict(id=job_id, label=label, done=0, total=1)
            future = self._executor.submit(self._run, job_id, operation)
            return job_id, future

    def _run(self, job_id, operation):
        def report(done, total):
            with self._lock:
                self._active[job_id].update(done=done, total=total)

        token = _current.set(report)
        try:
            payload, code = operation()
        except Exception:
            logging.exception('Edit failed')
            payload, code = {'error': 'Edit failed'}, 500
        finally:
            _current.reset(token)
        with self._lock:
            del self._active[job_id]
            self._finished[job_id] = dict(result=payload, code=code)
            while len(self._finished) > self.retention:
                self._finished.popitem(last=False)
        return payload, code

    def snapshot(self, ids):
        with self._lock:
            return {
                'active': [job.copy() for job in self._active.values()],
                'finished': {i: self._finished.get(i) for i in ids if i not in self._active},
            }
