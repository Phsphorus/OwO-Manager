"""Experimental journal; simulation only, not an OS update gate.

A missing or invalid journal is never permission to apply an update. Nothing in
this module installs a system hook or invokes an updater.
"""
import fcntl
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path


class JournalError(RuntimeError):
    pass


MESSAGE = 'Update denied: not safe to update now; diagnose the error before proceeding.'
PHASES = {'preparing', 'prepared', 'applying', 'awaiting_boot', 'verifying', 'blocked', 'complete'}
REQUIRED = frozenset({'account', 'storage', 'recovery', 'update_path', 'quiescence'})
TRANSITIONS = {'preparing': 'prepared', 'prepared': 'applying', 'applying': 'awaiting_boot',
               'awaiting_boot': 'verifying', 'verifying': 'complete'}


class Journal:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / 'gate.json'
        self.lock_path = self.directory / 'gate.lock'
        self._write_failed = False

    @contextmanager
    def locked(self):
        flags = os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW
        try:
            fd = os.open(self.lock_path, flags, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise JournalError('Invalid lock file')
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)
        except OSError as exc:
            raise JournalError(MESSAGE + ' Journal unavailable: ' + str(exc)) from exc

    def _load(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            with os.fdopen(fd, 'rb') as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    raise ValueError('not a regular file')
                raw = f.read(65537)
            if len(raw) > 65536:
                raise ValueError('journal too large')
            data = json.loads(raw)
            if (not isinstance(data, dict) or set(data) != {'version','phase','transaction','error'}
                    or type(data['version']) is not int or data['version'] != 1
                    or data['phase'] not in PHASES or not isinstance(data['transaction'], str)
                    or not data['transaction'].strip() or len(data['transaction']) > 128
                    or not isinstance(data['error'], str) or len(data['error']) > 1024
                    or (data['phase'] == 'blocked' and not data['error'])
                    or (data['phase'] != 'blocked' and data['error'])):
                raise ValueError('invalid journal schema')
            return data
        except (OSError, ValueError, TypeError, UnicodeError) as exc:
            raise JournalError(MESSAGE + ' Missing or invalid journal: ' + str(exc)) from exc

    def _write(self, state):
        data = (json.dumps(state, sort_keys=True) + '\n').encode()
        name = None
        fd = None
        try:
            fd, name = tempfile.mkstemp(prefix='.gate-', dir=self.directory)
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'wb') as f:
                fd = None
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, self.path)
            name = None
            dfd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError as exc:
            self._write_failed = True
            raise JournalError(MESSAGE + ' Cannot persist journal: ' + str(exc)) from exc
        finally:
            if fd is not None:
                os.close(fd)
            if name is not None:
                try:
                    os.unlink(name)
                except FileNotFoundError:
                    pass

    def status(self):
        with self.locked():
            return self._load()

    def begin(self, transaction):
        self._check_write_health()
        if not isinstance(transaction, str) or not transaction.strip() or len(transaction) > 128:
            raise JournalError(MESSAGE + ' Invalid transaction ID')
        with self.locked():
            self._check_write_health()
            try:
                os.lstat(self.path)
            except FileNotFoundError:
                pass
            else:
                raise JournalError(MESSAGE + ' Existing journal requires inspection')
            self._write({'version': 1, 'phase': 'preparing', 'transaction': transaction, 'error': ''})

    def advance(self, expected, target, checks=None):
        self._check_write_health()
        with self.locked():
            self._check_write_health()
            state = self._load()
            if state['phase'] != expected or TRANSITIONS.get(expected) != target:
                raise JournalError(MESSAGE + ' Invalid state transition')
            if target in ('prepared', 'complete') and (not isinstance(checks, dict) or
                    any(checks.get(k) is not True for k in REQUIRED)):
                state.update(phase='blocked', error='Required checks failed or are missing')
                self._write(state)
                raise JournalError(MESSAGE + ' ' + state['error'])
            state['phase'] = target
            self._write(state)
            return state

    def block(self, reason):
        self._check_write_health()
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1024:
            raise JournalError(MESSAGE + ' Invalid error description')
        with self.locked():
            self._check_write_health()
            state = self._load()
            if state['phase'] in ('blocked', 'complete'):
                raise JournalError(MESSAGE + ' Terminal transaction cannot be changed')
            state.update(phase='blocked', error=reason)
            self._write(state)
            return state

    def recover_interrupted(self):
        """Fail closed on restart; a future implementation must verify boot identity."""
        self._check_write_health()
        with self.locked():
            self._check_write_health()
            state = self._load()
            if state['phase'] not in ('blocked', 'complete'):
                state.update(phase='blocked', error='Interrupted transaction requires diagnosis')
                self._write(state)
            return state

    def _check_write_health(self):
        if self._write_failed:
            raise JournalError(MESSAGE + ' A previous journal write failed; restart and diagnose')
