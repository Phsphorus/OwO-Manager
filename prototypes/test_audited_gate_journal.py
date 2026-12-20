import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from audited_gate_journal import AuditJournal,initialize_for_test
from update_coordinator_model import Coordinator
from update_gate_journal import JournalError,REQUIRED


class AuditJournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='owo-audit-journal-'); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.fd=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY)
        self.addCleanup(os.close,self.fd); initialize_for_test(self.fd,os.getuid())
        self.checks={k:True for k in REQUIRED}

    def journal(self): return AuditJournal(self.fd,os.getuid())

    def test_state_and_events_recorded_together_before_callback(self):
        with self.journal() as journal:
            def fake():
                record=journal.status()
                self.assertEqual(record['phase'],'applying')
                self.assertEqual([x['event'] for x in record['events']],['initialized','started','prepared','applying'])
                return 0
            c=Coordinator(journal); c.prepare_and_start('tx',self.checks,fake)
            c.observe_staging(True)
        with self.journal() as journal:
            result=journal.status()
            self.assertEqual(result['phase'],'blocked')
            self.assertEqual(result['error_code'],'interrupted')
            self.assertEqual(result['events'][-1],{'seq':6,'event':'blocked'})

    def test_failed_check_records_blocked_without_callback(self):
        with self.journal() as journal:
            callback=Mock(return_value=0)
            with self.assertRaises(JournalError): Coordinator(journal).prepare_and_start('tx',{},callback)
            callback.assert_not_called()
            self.assertEqual(journal.status()['error_code'],'checks_failed')

    def test_failure_never_persists_exception_text(self):
        with self.journal() as journal:
            def fake(): raise RuntimeError('secret-token')
            with self.assertRaises(JournalError): Coordinator(journal).prepare_and_start('tx',self.checks,fake)
            self.assertEqual(journal.status()['error_code'],'handler_exception')
        self.assertNotIn('secret-token',(self.root/'gate.json').read_text())

    def test_handler_exit_and_unknown_staging_have_distinct_codes(self):
        with self.journal() as journal:
            with self.assertRaises(JournalError): Coordinator(journal).prepare_and_start('tx',self.checks,lambda:7)
            self.assertEqual(journal.status()['error_code'],'handler_failed')
        with tempfile.TemporaryDirectory(prefix='owo-audit-staging-') as directory:
            fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY)
            try:
                initialize_for_test(fd,os.getuid())
                with AuditJournal(fd,os.getuid()) as journal:
                    coordinator=Coordinator(journal)
                    coordinator.prepare_and_start('tx',self.checks,lambda:0)
                    with self.assertRaises(JournalError): coordinator.observe_staging(None)
                    self.assertEqual(journal.status()['error_code'],'staging_unknown')
            finally: os.close(fd)

    def test_inconsistent_history_and_unknown_schema_are_denied(self):
        p=self.root/'gate.json'
        value=json.loads(p.read_text()); value['phase']='prepared'; p.write_text(json.dumps(value))
        with self.assertRaises(JournalError):
            with self.journal(): pass
        value['phase']='idle'; value['events'][0]['seq']=True; p.write_text(json.dumps(value))
        with self.assertRaises(JournalError):
            with self.journal(): pass

    def test_history_write_failure_prevents_callback(self):
        with self.journal() as journal:
            callback=Mock(return_value=0)
            with patch('secure_update_state.os.fsync',side_effect=OSError('I/O error')):
                with self.assertRaises(JournalError): Coordinator(journal).prepare_and_start('tx',self.checks,callback)
            callback.assert_not_called()

    def test_process_exit_recovers_with_interrupted_event(self):
        code='''import os,sys\nfrom audited_gate_journal import AuditJournal\nfrom update_gate_journal import REQUIRED\nfrom update_coordinator_model import Coordinator\nf=os.open(sys.argv[1],os.O_RDONLY|os.O_DIRECTORY)\nwith AuditJournal(f,os.getuid()) as j:\n Coordinator(j).prepare_and_start("tx",{k:True for k in REQUIRED},lambda:os._exit(42))'''
        child=subprocess.run([sys.executable,'-c',code,str(self.root)],cwd=Path(__file__).parent)
        self.assertEqual(child.returncode,42)
        with self.journal() as journal:
            result=journal.status()
            self.assertEqual(result['error_code'],'interrupted')
            self.assertEqual(result['events'][-1]['event'],'blocked')


if __name__=='__main__': unittest.main()
