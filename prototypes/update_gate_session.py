"""Prototype single-owner update session. Does not enforce host update policy."""
import fcntl
import os
import stat
from update_gate_journal import Journal, JournalError, MESSAGE


class GateSession:
    """Hold a lease for a coordinator lifetime and block abandoned work.

    All prototype callers must use this wrapper; the journal alone is not a
    security boundary. The containing directory must be trusted.
    """
    def __init__(self, directory):
        self.journal = Journal(directory)
        self.fd = None
        self.owner_pid = None

    def __enter__(self):
        if self.fd is not None:
            raise JournalError(MESSAGE + ' Coordinator session is already open')
        try:
            self.fd = os.open(self.journal.directory / 'session.lock',
                              os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
            if not stat.S_ISREG(os.fstat(self.fd).st_mode):
                raise JournalError(MESSAGE + ' Invalid session lock')
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise JournalError(MESSAGE + ' Another coordinator holds the session') from exc
            try:
                os.lstat(self.journal.path)
            except FileNotFoundError:
                pass
            else:
                self.journal.recover_interrupted()
            self.owner_pid = os.getpid()
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
            self.owner_pid = None

    def __exit__(self, exc_type, exc, traceback):
        self.close()

    def _require_open(self):
        if self.fd is None or self.owner_pid != os.getpid():
            raise JournalError(MESSAGE + ' Coordinator session is closed or belongs to another process')

    def begin(self, transaction):
        self._require_open()
        return self.journal.begin(transaction)

    def advance(self, expected, target, checks=None):
        self._require_open()
        return self.journal.advance(expected, target, checks)

    def block(self, reason):
        self._require_open()
        return self.journal.block(reason)

    def status(self):
        self._require_open()
        return self.journal.status()
