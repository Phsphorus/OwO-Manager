import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from secure_update_state import SecureState,StateError


class SecureStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='owo-secure-state-')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.fd=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY)
        self.addCleanup(os.close,self.fd)
        self.state=SecureState(self.fd,os.getuid())
        self.addCleanup(self.state.close)

    def test_requires_lock_and_round_trips_atomically(self):
        with self.assertRaises(StateError): self.state.write(b'{}')
        self.state.lock(); self.state.write(b'{"phase":"blocked"}')
        self.assertEqual(self.state.read(),b'{"phase":"blocked"}')
        self.assertEqual((self.root/'gate.json').stat().st_mode & 0o777,0o600)

    def test_unreadable_missing_symlink_and_hardlink_denied(self):
        self.state.lock()
        with self.assertRaises(StateError): self.state.read()
        (self.root/'gate.json').symlink_to('/etc/passwd')
        with self.assertRaises(StateError): self.state.read()
        with self.assertRaises(StateError): self.state.write(b'{}')

    def test_existing_hardlink_and_bad_mode_denied(self):
        self.state.lock(); p=self.root/'gate.json'; p.write_bytes(b'{}'); p.chmod(0o600)
        os.link(p,self.root/'other')
        with self.assertRaises(StateError): self.state.read()
        (self.root/'other').unlink(); p.chmod(0o644)
        with self.assertRaises(StateError): self.state.read()

    def test_directory_permissions_and_owner_checked(self):
        self.root.chmod(0o711)
        with self.assertRaises(StateError): self.state.lock()
        self.root.chmod(0o700)
        with self.assertRaises(StateError): SecureState(self.fd,os.getuid()+1)

    def test_lock_excludes_second_coordinator(self):
        self.state.lock(); other=SecureState(self.fd,os.getuid()); self.addCleanup(other.close)
        with self.assertRaises(StateError): other.lock()

    def test_symlinked_lock_is_refused(self):
        (self.root/'session.lock').symlink_to('/etc/passwd')
        with self.assertRaises(StateError): self.state.lock()

    def test_renamed_and_replaced_lock_invalidates_old_owner(self):
        self.state.lock(); self.state.write(b'{}')
        (self.root/'session.lock').rename(self.root/'old.lock')
        replacement=self.root/'session.lock'; replacement.write_text(''); replacement.chmod(0o600)
        other=SecureState(self.fd,os.getuid()); self.addCleanup(other.close)
        other.lock()
        with self.assertRaises(StateError): self.state.read()
        with self.assertRaises(StateError): self.state.write(b'new')

    def test_failed_directory_fsync_poisons_process(self):
        self.state.lock()
        real=os.fsync; count=[]
        def fail_directory(fd):
            count.append(fd)
            if len(count)==2: raise OSError('simulated I/O error')
            return real(fd)
        with patch('secure_update_state.os.fsync',side_effect=fail_directory):
            with self.assertRaises(StateError): self.state.write(b'{}')
        with self.assertRaises(StateError): self.state.read()
        with self.assertRaises(StateError): self.state.write(b'{}')

    def test_oversized_and_nonbytes_never_write(self):
        self.state.lock()
        for value in ('text',b'x'*65537):
            with self.assertRaises(StateError): self.state.write(value)
        self.assertFalse((self.root/'gate.json').exists())

    def test_fifo_is_not_read_as_state(self):
        self.state.lock()
        os.mkfifo(self.root/'gate.json',0o600)
        with self.assertRaises(StateError): self.state.read()

    @unittest.skipUnless(hasattr(os,'fork'),'fork required')
    def test_forked_child_cannot_use_parent_lock(self):
        self.state.lock(); self.state.write(b'{}')
        child=os.fork()
        if child==0:
            try: self.state.read()
            except StateError: os._exit(0)
            os._exit(1)
        _,status=os.waitpid(child,0)
        self.assertEqual(os.waitstatus_to_exitcode(status),0)


if __name__=='__main__': unittest.main()
