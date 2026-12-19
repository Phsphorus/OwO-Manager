import subprocess
import sys
import tempfile
import unittest
import os
from pathlib import Path
from update_gate_journal import JournalError, REQUIRED
from update_gate_session import GateSession


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = self.tmp.name

    def test_restart_blocks_abandoned_transaction_before_advance(self):
        with GateSession(self.directory) as session:
            session.begin('x')
            session.advance('preparing', 'prepared', {k: True for k in REQUIRED})
        with GateSession(self.directory) as other:
            self.assertEqual(other.status()['phase'], 'blocked')
            with self.assertRaises(JournalError): other.advance('prepared', 'applying')

    def test_competing_process_cannot_take_lease(self):
        source = '''from update_gate_session import GateSession\nimport sys\nwith GateSession(sys.argv[1]): pass'''
        with GateSession(self.directory):
            p = subprocess.run([sys.executable, '-c', source, self.directory],
                               cwd=Path(__file__).parent, capture_output=True, text=True)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn('Another coordinator', p.stderr)

    def test_abrupt_process_exit_requires_recovery(self):
        source = '''from update_gate_session import GateSession\nimport os,sys\nwith GateSession(sys.argv[1]) as s:\n s.begin("x")\n os._exit(3)'''
        p = subprocess.run([sys.executable, '-c', source, self.directory], cwd=Path(__file__).parent)
        self.assertEqual(p.returncode, 3)
        with GateSession(self.directory) as session:
            self.assertEqual(session.status()['phase'], 'blocked')

    def test_corrupt_journal_refuses_session(self):
        Path(self.directory, 'gate.json').write_text('{')
        with self.assertRaises(JournalError):
            with GateSession(self.directory): pass

    def test_closed_session_cannot_advance(self):
        with GateSession(self.directory) as session:
            session.begin('x')
        with self.assertRaises(JournalError): session.advance('preparing', 'prepared', {})

    def test_double_entry_does_not_leak_original_lease(self):
        session = GateSession(self.directory)
        with session:
            with self.assertRaises(JournalError): session.__enter__()
        with GateSession(self.directory): pass

    @unittest.skipUnless(hasattr(os, 'fork'), 'fork required')
    def test_forked_child_cannot_use_parent_session(self):
        with GateSession(self.directory) as session:
            session.begin('x')
            child=os.fork()
            if child==0:
                try:
                    session.advance('preparing','prepared',{k: True for k in REQUIRED})
                except JournalError:
                    os._exit(0)
                os._exit(1)
            _, status=os.waitpid(child,0)
            self.assertEqual(os.waitstatus_to_exitcode(status),0)
            self.assertEqual(session.status()['phase'],'preparing')


if __name__ == '__main__':
    unittest.main()
