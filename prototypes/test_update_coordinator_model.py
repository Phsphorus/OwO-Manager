import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from update_coordinator_model import Coordinator
from update_gate_journal import JournalError, REQUIRED
from update_gate_session import GateSession


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory=self.tmp.name
        self.checks={k:True for k in REQUIRED}

    def test_journal_is_applying_before_stock_callback(self):
        with GateSession(self.directory) as session:
            observed=[]
            def stock(): observed.append(session.status()['phase']); return 0
            coordinator=Coordinator(session)
            self.assertEqual(coordinator.prepare_and_start('x',self.checks,stock)['phase'],'applying')
            self.assertEqual(observed,['applying'])
            self.assertEqual(coordinator.observe_staging(True)['phase'],'awaiting_boot')

    def test_failed_checks_never_call_stock(self):
        with GateSession(self.directory) as session:
            stock=Mock(return_value=0)
            with self.assertRaises(JournalError): Coordinator(session).prepare_and_start('x',{},stock)
            stock.assert_not_called()
            self.assertEqual(session.status()['phase'],'blocked')

    def test_failed_persistence_never_calls_stock(self):
        with GateSession(self.directory) as session:
            stock=Mock(return_value=0)
            # Fail while publishing the applying state, before the callback.
            real=session.advance
            def injected(expected,target,checks=None):
                if target=='applying': raise JournalError('simulated disk failure')
                return real(expected,target,checks)
            with patch.object(session,'advance',side_effect=injected):
                with self.assertRaises(JournalError): Coordinator(session).prepare_and_start('x',self.checks,stock)
            stock.assert_not_called()
        with GateSession(self.directory) as recovered:
            self.assertEqual(recovered.status()['phase'],'blocked')

    def test_handler_failure_blocks_and_does_not_store_exception_secrets(self):
        with GateSession(self.directory) as session:
            coordinator=Coordinator(session)
            def stock(): raise OSError('private-password')
            with self.assertRaises(JournalError): coordinator.prepare_and_start('x',self.checks,stock)
            state=session.status()
            self.assertEqual(state['phase'],'blocked')
            self.assertIn('cleanup verification',state['error'])
            self.assertNotIn('private-password',str(state))

    def test_unknown_staging_result_blocks(self):
        for value in (None,False,1,'success'):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as directory:
                with GateSession(directory) as session:
                    coordinator=Coordinator(session)
                    coordinator.prepare_and_start('x',self.checks,lambda:0)
                    with self.assertRaises(JournalError): coordinator.observe_staging(value)
                    self.assertEqual(session.status()['phase'],'blocked')

    def test_nonzero_and_noninteger_handler_result_block(self):
        for result in (1,-1,None,False,'0'):
            with self.subTest(result=result), tempfile.TemporaryDirectory() as directory:
                with GateSession(directory) as session:
                    callback=Mock(return_value=result)
                    with self.assertRaises(JournalError):
                        Coordinator(session).prepare_and_start('x',self.checks,callback)
                    callback.assert_called_once_with()
                    self.assertEqual(session.status()['phase'],'blocked')
                    self.assertIn('cleanup verification',session.status()['error'])

    def test_process_crash_during_handler_recovers_blocked(self):
        source='''import os,sys\nfrom update_gate_session import GateSession\nfrom update_gate_journal import REQUIRED\nfrom update_coordinator_model import Coordinator\nwith GateSession(sys.argv[1]) as s:\n Coordinator(s).prepare_and_start("x",{k:True for k in REQUIRED},lambda:os._exit(41))'''
        p=subprocess.run([sys.executable,'-c',source,self.directory],cwd=Path(__file__).parent)
        self.assertEqual(p.returncode,41)
        with GateSession(self.directory) as recovered:
            self.assertEqual(recovered.status()['phase'],'blocked')


if __name__=='__main__': unittest.main()
