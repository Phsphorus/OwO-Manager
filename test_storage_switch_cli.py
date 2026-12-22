import contextlib
import io
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='switch_cli_test')

class SwitchCliTests(unittest.TestCase):
    def test_helper_source_matches_published_executable(self):
        self.assertEqual(M['ROOT_STORAGE_SWITCH'],Path(__file__).with_name('switch_root.py').read_text())
    def test_stage_connects_to_privileged_helper_and_locks(self):
        ns=M['storage_switch_command'].__globals__;call=mock.Mock()
        config={'storage_uuid':'inner','storage_mode':'legacy'}
        with mock.patch.dict(ns,{'settings':lambda:config,'metadata_restore_guard':lambda:None,
             'metadata_restore_locks':lambda:contextlib.nullcontext(None),'replication_update_guard':lambda:None,
             'load_growth_record':lambda:None,'replication_job_entries':lambda jobs:[],'call':call}):
            M['storage_switch_command'](['stage','/old','/new','/new/image','--apply'])
        self.assertEqual(call.call_args.args[:4],('sudo','/usr/bin/python3','-I','-c'))
        self.assertEqual(call.call_args.args[5:],('stage','/old','/new','/new/image','/var/mnt/Linux','inner'))
    def test_recovery_commands_and_missing_apply(self):
        ns=M['storage_switch_command'].__globals__;call=mock.Mock()
        with mock.patch.dict(ns,{'call':call,'metadata_restore_locks':lambda:contextlib.nullcontext(None)}):
            M['storage_switch_command'](['status']);M['storage_switch_command'](['finalize','--apply'])
            with self.assertRaisesRegex(RuntimeError,'Usage'):M['storage_switch_command'](['cancel'])
        self.assertEqual(call.call_count,2)
    def test_selected_copy_uses_separate_helper_action(self):
        ns=M['storage_switch_command'].__globals__;call=mock.Mock()
        with mock.patch.dict(ns,{'settings':lambda:{'storage_uuid':'inner','storage_mode':'legacy'},'metadata_restore_guard':lambda:None,
             'metadata_restore_locks':lambda:contextlib.nullcontext(None),'replication_update_guard':lambda:None,
             'load_growth_record':lambda:None,'replication_job_entries':lambda jobs:[],'sync_job_entries':lambda:[],'call':call}):
            M['storage_switch_command'](['stage','/old','/new','/new/image','--apply'],selected_copy=True)
        self.assertEqual(call.call_args.args[5:],('stage-selected-copy','/old','/new','/new/image','/var/mnt/Linux','inner'))
        call.reset_mock()
        with mock.patch.dict(ns,{'settings':lambda:{'storage_uuid':'inner','storage_mode':'legacy'},'metadata_restore_guard':lambda:None,
             'metadata_restore_locks':lambda:contextlib.nullcontext(None),'replication_update_guard':lambda:None,
             'load_growth_record':lambda:None,'replication_job_entries':lambda jobs:[],'sync_job_entries':lambda:[],'call':call}):
            M['storage_switch_command'](['stage','/old','/new','/new/image','--apply'],selected_copy=True,original_disconnected=True)
        self.assertEqual(call.call_args.args[5:],('stage-disconnected-copy','/old','/new','/new/image','/var/mnt/Linux','inner'))
    def test_copy_selection_requires_explicit_older_copy_acceptance_and_apply(self):
        ns=M['main'].__globals__;switch=mock.Mock()
        argv=['owo','storage','adopt','use-copy','/old','/new','/new/image']
        with mock.patch.dict(ns,{'storage_switch_guard':lambda:None,'storage_switch_command':switch}),contextlib.redirect_stderr(io.StringIO()):
            for suffix in ([],['--apply'],['--accept-older-copy']):
                with mock.patch.object(sys,'argv',argv+suffix),self.assertRaisesRegex(RuntimeError,'Usage'):M['main']()
            switch.assert_not_called()
            with mock.patch.object(sys,'argv',argv+['--accept-older-copy','--apply']):M['main']()
        switch.assert_called_once_with(['stage','/old','/new','/new/image','--apply'],selected_copy=True)
        switch.reset_mock()
        with mock.patch.dict(ns,{'storage_switch_guard':lambda:None,'storage_switch_command':switch}),contextlib.redirect_stderr(io.StringIO()):
            with mock.patch.object(sys,'argv',argv+['--original-disconnected','--apply']),self.assertRaisesRegex(RuntimeError,'Usage'):M['main']()
            switch.assert_not_called()
            with mock.patch.object(sys,'argv',argv+['--original-disconnected','--accept-older-copy','--apply']):M['main']()
        switch.assert_called_once_with(['stage','/old','/new','/new/image','--apply'],selected_copy=True,original_disconnected=True)
    def test_marker_denies_normal_mutations(self):
        ns=M['storage_switch_guard'].__globals__
        with tempfile.TemporaryDirectory() as d:
            marker=Path(d)/'pending';marker.write_text('{}')
            with mock.patch.dict(ns,{'STORAGE_SWITCH_PENDING':marker}):
                with self.assertRaisesRegex(RuntimeError,'marker is unsafe'):M['storage_switch_guard']()
                marker.unlink();self.assertIsNone(M['storage_switch_guard']())

if __name__=='__main__':unittest.main()
