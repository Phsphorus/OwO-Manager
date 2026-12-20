import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from secure_gate_journal import SecureJournal,initialize_for_test
from update_coordinator_model import Coordinator
from update_gate_journal import JournalError,REQUIRED


class SecureJournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='owo-protected-journal-'); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.fd=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY); self.addCleanup(os.close,self.fd)
        self.checks={k:True for k in REQUIRED}
        initialize_for_test(self.fd,os.getuid())

    def journal(self): return SecureJournal(self.fd,os.getuid())

    def test_coordinator_calls_handler_only_after_persisted_applying(self):
        with self.journal() as journal:
            called=[]
            def stock(): called.append(journal.status()['phase']); return 0
            c=Coordinator(journal)
            self.assertEqual(c.prepare_and_start('tx',self.checks,stock)['phase'],'applying')
            self.assertEqual(called,['applying'])
            self.assertEqual(c.observe_staging(True)['phase'],'awaiting_boot')
        with self.journal() as journal:
            self.assertEqual(journal.status()['phase'],'blocked')

    def test_incomplete_checks_prevent_callback(self):
        with self.journal() as journal:
            stock=Mock(return_value=0)
            with self.assertRaises(JournalError): Coordinator(journal).prepare_and_start('tx',{},stock)
            stock.assert_not_called()
            self.assertEqual(journal.status()['phase'],'blocked')

    def test_interrupted_subprocess_is_blocked_on_new_session(self):
        code='''import os,sys\nfrom secure_gate_journal import SecureJournal\nfrom update_gate_journal import REQUIRED\nfrom update_coordinator_model import Coordinator\nf=os.open(sys.argv[1],os.O_RDONLY|os.O_DIRECTORY)\nwith SecureJournal(f,os.getuid()) as j:\n Coordinator(j).prepare_and_start("tx",{k:True for k in REQUIRED},lambda:os._exit(42))'''
        child=subprocess.run([sys.executable,'-c',code,str(self.root)],cwd=Path(__file__).parent)
        self.assertEqual(child.returncode,42)
        with self.journal() as journal: self.assertEqual(journal.status()['phase'],'blocked')

    def test_invalid_or_duplicate_json_cannot_be_treated_as_new(self):
        p=self.root/'gate.json'; p.write_text('{"version":1,"version":1}'); p.chmod(0o600)
        with self.assertRaises(JournalError):
            with self.journal(): pass
        self.assertEqual(p.read_text(),'{"version":1,"version":1}')

    def test_simulated_fsync_failure_never_calls_handler(self):
        with self.journal() as journal:
            callback=Mock(return_value=0)
            with patch('secure_update_state.os.fsync',side_effect=OSError('I/O error')):
                with self.assertRaises(JournalError): Coordinator(journal).prepare_and_start('tx',self.checks,callback)
            callback.assert_not_called()

    def test_untrusted_directory_and_competing_lease_denied(self):
        with self.assertRaises(JournalError): SecureJournal(self.fd,os.getuid()+1)
        with self.journal():
            with self.assertRaises(JournalError):
                with self.journal(): pass

    def test_missing_state_is_never_implicitly_reinitialized(self):
        (self.root/'gate.json').unlink()
        with self.assertRaisesRegex(JournalError,'State missing'):
            with self.journal(): pass
        self.assertFalse((self.root/'gate.json').exists())

    def test_test_initializer_refuses_overwrite(self):
        before=(self.root/'gate.json').read_bytes()
        with self.assertRaises(JournalError): initialize_for_test(self.fd,os.getuid())
        self.assertEqual((self.root/'gate.json').read_bytes(),before)

    def test_deleted_inflight_state_cannot_start_another_transaction(self):
        with self.journal() as journal:
            journal.begin('tx')
            (self.root/'gate.json').unlink()
            with self.assertRaises(JournalError): journal.begin('other')
        with self.assertRaises(JournalError):
            with self.journal(): pass


if __name__=='__main__': unittest.main()
