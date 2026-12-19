import json
import os
import tempfile
import threading
import unittest
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
from update_gate_journal import Journal, JournalError, REQUIRED


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.j = Journal(self.tmp.name)
        self.ok = {k: True for k in REQUIRED}

    def test_missing_corrupt_and_symlink_are_denied(self):
        with self.assertRaises(JournalError): self.j.status()
        self.j.path.write_text('{')
        with self.assertRaises(JournalError): self.j.status()
        self.j.path.unlink()
        self.j.path.symlink_to('/etc/passwd')
        with self.assertRaises(JournalError): self.j.status()
        with self.assertRaises(JournalError): self.j.begin('x')

    def test_crash_restart_preserves_block(self):
        self.j.begin('x')
        with self.assertRaises(JournalError): self.j.advance('preparing', 'prepared', {})
        other = Journal(self.tmp.name)
        self.assertEqual(other.status()['phase'], 'blocked')
        with self.assertRaises(JournalError): other.advance('blocked', 'prepared', self.ok)
        with self.assertRaises(JournalError): other.begin('y')

    def test_complete_requires_all_checks(self):
        self.j.begin('x')
        for a,b in [('preparing','prepared'),('prepared','applying'),('applying','awaiting_boot'),('awaiting_boot','verifying')]:
            self.j.advance(a,b,self.ok)
        with self.assertRaises(JournalError): self.j.advance('verifying','complete', {'account': True})
        self.assertEqual(self.j.status()['phase'], 'blocked')

    def test_failed_write_does_not_allow_advance(self):
        self.j.begin('x')
        with patch('update_gate_journal.os.replace', side_effect=OSError('disk error')):
            with self.assertRaises(JournalError): self.j.advance('preparing','prepared',self.ok)
        self.assertEqual(self.j.status()['phase'], 'preparing')
        with self.assertRaises(JournalError): self.j.advance('prepared','applying')

    def test_concurrent_begin_only_one_succeeds(self):
        barrier = threading.Barrier(2)
        result = []
        def worker():
            barrier.wait()
            try: self.j.begin('x'); result.append('ok')
            except JournalError: result.append('denied')
        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
        self.assertCountEqual(result, ['ok', 'denied'])

    def test_illegal_transition_and_bad_schema_denied(self):
        self.j.begin('x')
        with self.assertRaises(JournalError): self.j.advance('preparing','applying')
        self.j.path.write_text(json.dumps({'version': True, 'phase': 'prepared', 'transaction': 'x', 'error': ''}))
        with self.assertRaises(JournalError): self.j.status()

    def test_process_abrupt_exit_restart_is_blocked(self):
        source = 'from update_gate_journal import Journal; import os,sys; Journal(sys.argv[1]).begin("crash"); os._exit(17)'
        child = subprocess.run([sys.executable, '-c', source, self.tmp.name],
                               cwd=Path(__file__).parent, check=False)
        self.assertEqual(child.returncode, 17)
        self.assertEqual(Journal(self.tmp.name).recover_interrupted()['phase'], 'blocked')
        with self.assertRaises(JournalError): self.j.advance('preparing', 'prepared', self.ok)

    def test_fsync_failure_after_replace_does_not_allow_same_instance_to_continue(self):
        self.j.begin('x')
        real_fsync = os.fsync
        calls = []
        def fail_directory(fd):
            calls.append(fd)
            if len(calls) == 2:
                raise OSError('directory fsync failed')
            return real_fsync(fd)
        with patch('update_gate_journal.os.fsync', side_effect=fail_directory):
            with self.assertRaises(JournalError): self.j.advance('preparing', 'prepared', self.ok)
        self.assertEqual(self.j.status()['phase'], 'prepared')
        with self.assertRaises(JournalError): self.j.advance('prepared', 'applying')
        self.assertEqual(Journal(self.tmp.name).recover_interrupted()['phase'], 'blocked')

    def test_block_does_not_overwrite_original_error(self):
        self.j.begin('x')
        self.j.block('first error')
        with self.assertRaises(JournalError): self.j.block('second error')
        self.assertEqual(self.j.status()['error'], 'first error')

    def test_float_version_is_invalid(self):
        self.j.path.write_text(json.dumps({'version': 1.0, 'phase': 'prepared', 'transaction': 'x', 'error': ''}))
        with self.assertRaises(JournalError): self.j.status()


if __name__ == '__main__':
    unittest.main()
