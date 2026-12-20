import json
import os
import pwd
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_test')
ORIGIN={'boot_id':'11111111-1111-4111-8111-111111111111','booted_slot':'rootfs.0',
        'boot_primary':'rootfs.0','update_path_digest':'a'*64}

class RehearsalTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home=Path(self.temp.name)
        self.uidpatch=mock.patch.object(pwd,'getpwuid',return_value=mock.Mock(pw_dir=str(self.home)))
        self.uidpatch.start(); self.addCleanup(self.uidpatch.stop)
        self.obs=mock.patch.dict(M['rehearsal_command'].__globals__,{'rehearsal_observation':lambda:ORIGIN.copy()})
        self.obs.start(); self.addCleanup(self.obs.stop)
        self.command=M['rehearsal_command']
        self.path=self.home/'.local/state/owo/update-rehearsal/gate.json'

    def test_persistent_baseline_and_reboot_never_authorize(self):
        result=self.command('start')
        self.assertEqual(result['recovery_decision'],'blocked')
        self.assertFalse(result['real_update_blocking_enabled'])
        self.assertEqual(self.path.stat().st_mode&0o777,0o600)
        self.assertEqual(self.command('status')['changes'],[])
        changed={**ORIGIN,'boot_id':'22222222-2222-4222-8222-222222222222','booted_slot':'rootfs.1'}
        with mock.patch.dict(self.command.__globals__,{'rehearsal_observation':lambda:changed}):
            status=self.command('status')
        self.assertEqual(status['changes'],['boot_id','booted_slot'])
        self.assertEqual(status['recovery_decision'],'blocked')
        self.assertEqual(status['transaction'],result['transaction'])

    def test_existing_state_is_never_overwritten(self):
        self.command('start'); before=self.path.read_bytes()
        with self.assertRaisesRegex(RuntimeError,'already exists'): self.command('start')
        self.assertEqual(before,self.path.read_bytes())

    def test_missing_corrupt_and_symlink_state_fail_closed(self):
        with self.assertRaises(RuntimeError): self.command('status')
        self.command('start')
        self.path.write_text('{"version":1,"version":1}')
        with self.assertRaises(RuntimeError): self.command('status')
        self.path.unlink(); self.path.symlink_to('/etc/passwd')
        with self.assertRaises(RuntimeError): self.command('status')

    def test_directory_symlink_and_open_permissions_refused(self):
        (self.home/'.local').symlink_to('/tmp')
        with self.assertRaises(RuntimeError): self.command('start')
        (self.home/'.local').unlink()
        (self.home/'.local').mkdir(mode=0o777); os.chmod(self.home/'.local',0o777)
        with self.assertRaises(RuntimeError): self.command('start')

    def test_invalid_observation_never_creates_state(self):
        with mock.patch.dict(self.command.__globals__,{'rehearsal_observation':mock.Mock(side_effect=RuntimeError('no status'))}):
            with self.assertRaises(RuntimeError): self.command('start')
        self.assertFalse((self.home/'.local').exists())

    def test_missing_boot_and_slots_denied(self):
        f=M['rehearsal_observation']
        with mock.patch.dict(f.__globals__,{'inspect_update_boot_identity':lambda:{'status':'unavailable'},'inspect_rauc_slot_status':lambda:{'status':'unavailable'}}):
            with self.assertRaises(RuntimeError): f()

if __name__=='__main__': unittest.main()
