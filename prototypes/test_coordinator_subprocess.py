"""Integration tests with fake handlers in temporary directories only.

Nothing invokes RAUC, usermod, systemd or an operating-system update.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from update_coordinator_model import Coordinator
from update_gate_journal import JournalError, REQUIRED
from update_gate_session import GateSession


class FakeHandlerProcessTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='owo-fake-handler-')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.state=self.root/'state'; self.state.mkdir()
        self.fixture=self.root/'fixture.py'
        self.fixture.write_text('''import json,os,sys,time\nfrom pathlib import Path\nroot=Path(sys.argv[1])\nstate=json.loads((root/"state"/"gate.json").read_text())\n(root/"phase-seen").write_text(state["phase"])\n(root/"side-effect").write_text("simulated")\nassert os.environ["RAUC_BUNDLE_MOUNT_POINT"]==str(root/"fake-bundle")\n(root/"env-verified").write_text("yes")\nif sys.argv[2]=="timeout": time.sleep(5)\nsys.exit(7 if sys.argv[2]=="fail" else 0)\n''')
        (self.root/'fake-bundle').mkdir()
        self.checks={k:True for k in REQUIRED}

    def fake_handler(self,mode):
        env=os.environ.copy()
        env['RAUC_BUNDLE_MOUNT_POINT']=str(self.root/'fake-bundle')
        result=subprocess.run([sys.executable,str(self.fixture),str(self.root),mode],
                              env=env,capture_output=True,text=True,timeout=2,check=False)
        return result.returncode

    def test_real_fake_process_runs_after_journal_transition(self):
        with GateSession(self.state) as session:
            c=Coordinator(session)
            self.assertEqual(c.prepare_and_start('fixture',self.checks,lambda:self.fake_handler('ok'))['phase'],'applying')
            self.assertEqual((self.root/'phase-seen').read_text(),'applying')
            self.assertEqual((self.root/'env-verified').read_text(),'yes')
            self.assertEqual(c.observe_staging(True)['phase'],'awaiting_boot')

    def test_real_fake_process_failure_after_side_effect_stays_blocked(self):
        with GateSession(self.state) as session:
            with self.assertRaises(JournalError):
                Coordinator(session).prepare_and_start('fixture',self.checks,lambda:self.fake_handler('fail'))
            self.assertTrue((self.root/'side-effect').exists())
            self.assertTrue((self.root/'env-verified').exists())
            self.assertEqual(session.status()['phase'],'blocked')
            self.assertIn('cleanup verification',session.status()['error'])

    def test_timed_out_fake_process_stays_blocked(self):
        with GateSession(self.state) as session:
            with self.assertRaises(JournalError):
                Coordinator(session).prepare_and_start('fixture',self.checks,lambda:self.fake_handler('timeout'))
            self.assertTrue((self.root/'side-effect').exists())
            self.assertEqual(session.status()['phase'],'blocked')
            self.assertIn('TimeoutExpired',session.status()['error'])

    def test_precheck_failure_never_executes_fake_process(self):
        with GateSession(self.state) as session:
            with self.assertRaises(JournalError):
                Coordinator(session).prepare_and_start('fixture',{},lambda:self.fake_handler('ok'))
            self.assertFalse((self.root/'side-effect').exists())

    def test_cannot_record_failure_requires_recovery_on_restart(self):
        with GateSession(self.state) as session:
            with patch.object(session,'block',side_effect=JournalError('simulated write error')):
                with self.assertRaises(JournalError):
                    Coordinator(session).prepare_and_start('fixture',self.checks,lambda:self.fake_handler('fail'))
            self.assertEqual(session.status()['phase'],'applying')
        with GateSession(self.state) as restarted:
            self.assertEqual(restarted.status()['phase'],'blocked')


if __name__=='__main__': unittest.main()
