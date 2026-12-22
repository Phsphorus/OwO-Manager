import contextlib
import copy
import io
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='replication_prepare_test')

class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.source=self.root/'source';self.replica=self.root/'replica';self.state=self.root/'state'
        for path in (self.source,self.replica,self.state):path.mkdir(mode=0o700)
        self.image=self.source/'software.img';self.image.write_bytes(b'clean offline image')
        self.device=lambda path:f'{os.major(path.stat().st_dev)}:{os.minor(path.stat().st_dev)}'
        self.observed={'source':{'mountpoint':str(self.source),'mode':'ro','device':self.device(self.source),'uuid':'A'},
                       'replica':{'mountpoint':str(self.replica),'mode':'rw','device':self.device(self.replica),'uuid':'B'},
                       'active_software_image':{'status':'unavailable'}}
        self.ns=M['replication_prepare'].__globals__;self.rsync_code=0
        def mount_id(fd):
            path=os.readlink('/proc/self/fd/'+str(fd))
            return 11 if path.startswith(str(self.source)) else 22
        def run(argv,job,attempt,verify=False,lock_fd=None,confirm=None):return (0,False) if verify else self.rsync_code
        patch={'STATE':self.state,'replication_inspect':lambda *args:self.observed,'replication_nested_mounts':lambda roots:[],
               'replication_fd_mount_id':mount_id,'replication_update_guard':lambda:None,'sync_readonly_source':lambda mount:None,
               'sync_offline_image_exclusion':lambda observed:('software.img',self.image.stat(),str(self.image)),
               'replication_offline_source_check':lambda *args:None,'sync_system_program':lambda name:'/usr/bin/'+name,
               'sync_run_logged':run,'image_check':lambda path:{'result':'clean','filesystem_uuid':'inner'},
               'settings':lambda:{'storage_uuid':'inner'}}
        self.patch=mock.patch.dict(self.ns,patch);self.patch.start();self.addCleanup(self.patch.stop)
    def prepare(self):
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            return M['replication_prepare'](str(self.source),str(self.replica),'software-prepared.img')
    def resume(self,job):
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):return M['replication_prepare'](job_id=job)
    def test_cli_requires_apply_and_passes_arguments(self):
        fn=mock.Mock()
        with mock.patch.object(sys,'argv',['owo','replication','prepare','/a','/b','new.img','--apply']),mock.patch.dict(self.ns,{'replication_prepare':fn}):M['main']()
        fn.assert_called_once_with('/a','/b','new.img')
        fn.reset_mock()
        with mock.patch.object(sys,'argv',['owo','replication','prepare','/a','/b','new.img']),mock.patch.dict(self.ns,{'replication_prepare':fn}):
            with self.assertRaisesRegex(RuntimeError,'Usage'):M['main']()
        fn.assert_not_called()

    def test_verified_offline_sync_and_image_copy_are_connected(self):
        report=self.prepare();self.assertEqual(report['result'],'prepared');self.assertFalse(report['switch_scheduled'])
        self.assertEqual((self.replica/'software-prepared.img').read_bytes(),self.image.read_bytes())
        row=M['sync_job_entries']()[0];self.assertEqual(row['version'],3);self.assertTrue(row['attempts'][-1]['verified'])
        image=M['preparation_image_job'](report['image_job']);self.assertEqual(image['state'],'partial_complete')
        self.assertEqual(image['statistics']['manifest_matched'],1);self.assertEqual(image['statistics']['filesystem_checked'],1)
        self.assertIn('replication prepare-finish',report['finish_command'])
    def test_finish_cli_requires_apply(self):
        fn=mock.Mock();job='a'*16
        with mock.patch.object(sys,'argv',['owo','replication','prepare-finish',job,'--apply']),mock.patch.dict(self.ns,{'preparation_finish':fn}):M['main']()
        fn.assert_called_once_with(job);fn.reset_mock()
        with mock.patch.object(sys,'argv',['owo','replication','prepare-finish',job]),mock.patch.dict(self.ns,{'preparation_finish':fn}):
            with self.assertRaisesRegex(RuntimeError,'Usage'):M['main']()
        fn.assert_not_called()
    def test_wildcard_destination_refused_before_sync(self):
        with self.assertRaisesRegex(RuntimeError,'safely excluded'):
            M['replication_prepare'](str(self.source),str(self.replica),'bad*.img')
        self.assertEqual(M['sync_job_entries'](),[])

    def test_later_sync_protects_staged_image(self):
        report=self.prepare();self.assertTrue((self.replica/'software-prepared.img').exists())
        calls=[]
        def run(argv,job,attempt,verify=False,lock_fd=None,confirm=None):
            calls.append(argv);return (0,False) if verify else 0
        with mock.patch.dict(self.ns,{'sync_run_logged':run}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            M['replication_sync_run'](str(self.source),str(self.replica),prune=True,offline=True)
        self.assertIn('--exclude=/software-prepared.img',calls[0])
        self.assertEqual((self.replica/'software-prepared.img').read_bytes(),self.image.read_bytes())
    def test_later_sync_refuses_renamed_case_variant_of_prepared_image(self):
        self.prepare();original=self.replica/'software-prepared.img';renamed=self.replica/'Software-Prepared.img';original.rename(renamed)
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'conflicts with the selected sync'):
                M['replication_sync_run'](str(self.source),str(self.replica),prune=True,offline=True)
        self.assertEqual(renamed.read_bytes(),self.image.read_bytes())

    def test_later_sync_refuses_case_variant_of_protected_image(self):
        self.prepare();(self.source/'Software-Prepared.img').write_bytes(b'case variant')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'conflicts with the selected sync'):
                M['replication_sync_run'](str(self.source),str(self.replica),prune=True,offline=True)
        self.assertEqual((self.replica/'software-prepared.img').read_bytes(),self.image.read_bytes())

    def test_later_sync_refuses_source_conflict_with_protected_image(self):
        self.prepare();(self.source/'software-prepared.img').write_bytes(b'new source file')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'conflicts with the selected sync'):
                M['replication_sync_run'](str(self.source),str(self.replica),prune=True,offline=True)
        self.assertEqual((self.replica/'software-prepared.img').read_bytes(),self.image.read_bytes())

    def test_status_reports_prepared_and_pending_switch(self):
        report=self.prepare()
        with contextlib.redirect_stdout(io.StringIO()):status=M['preparation_status'](report['sync_job'])
        self.assertEqual(status['sync_state'],'complete');self.assertEqual(status['image_state'],'partial_complete')
        self.assertIn('prepare-finish',status['next_step'])
        marker=self.root/'pending';marker.write_text('fixture')
        with mock.patch.dict(self.ns,{'STORAGE_SWITCH_PENDING':marker}),contextlib.redirect_stdout(io.StringIO()):
            status=M['preparation_status'](report['sync_job'])
        self.assertTrue(status['switch_marker_present']);self.assertIn('storage switch status',status['next_step'])
    def test_status_survives_parent_replication_lock(self):
        report=self.prepare()
        with M['replication_jobs_locked'](),contextlib.redirect_stdout(io.StringIO()):
            status=M['preparation_status'](report['sync_job'])
        self.assertEqual(status['image_state'],'partial_complete')

    def test_status_lists_confirmation_logs(self):
        report=self.prepare();job=report['sync_job'];directory=M['sync_job_directory']()
        log=directory/(job+'-1-confirm-1234abcd.log');log.write_text('differences')
        with contextlib.redirect_stdout(io.StringIO()):status=M['preparation_status'](job)
        self.assertEqual(status['confirmation_logs'],[str(log)])

    def test_resume_completed_preparation_accepts_readonly_replica(self):
        report=self.prepare();self.observed['replica']['mode']='ro'
        resumed=self.resume(report['sync_job'])
        self.assertEqual(resumed['result'],'prepared');self.assertEqual(resumed['image_job'],report['image_job'])
    def test_resume_failed_image_requires_writable_replica(self):
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('interrupted'))}):
            with self.assertRaises(RuntimeError):self.prepare()
        job=M['sync_job_entries']()[0]['id'];self.observed['replica']['mode']='ro'
        with self.assertRaisesRegex(RuntimeError,'must be writable'):self.resume(job)

    def test_finish_checks_readonly_data_and_invokes_real_switch_entry_point(self):
        report=self.prepare();self.observed['replica']['mode']='ro';switch=mock.Mock()
        with mock.patch.dict(self.ns,{'storage_switch_command':switch}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            result=M['preparation_finish'](report['sync_job'])
        self.assertEqual(result['result'],'switch_scheduled')
        switch.assert_called_once_with(['stage',str(self.source),str(self.replica),str(self.replica/'software-prepared.img'),'--apply'],
                                       expected_backing=('A','B',str(self.image)))
    def test_finish_refuses_writable_replica_before_switch(self):
        report=self.prepare();switch=mock.Mock()
        with mock.patch.dict(self.ns,{'storage_switch_command':switch}):
            with self.assertRaisesRegex(RuntimeError,'read-only'):M['preparation_finish'](report['sync_job'])
        switch.assert_not_called()
    def test_finish_never_switches_when_final_data_comparison_fails(self):
        report=self.prepare();self.observed['replica']['mode']='ro';switch=mock.Mock()
        with mock.patch.dict(self.ns,{'storage_switch_command':switch,'sync_run_logged':lambda *args,**kwargs:(0,True)}),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'verification found differences'):M['preparation_finish'](report['sync_job'])
        switch.assert_not_called();self.assertTrue((self.replica/'software-prepared.img').exists())
    def test_finish_refuses_changed_destination_identity(self):
        report=self.prepare();self.observed['replica']['mode']='ro';self.observed['replica']['uuid']='other';switch=mock.Mock()
        with mock.patch.dict(self.ns,{'storage_switch_command':switch}):
            with self.assertRaisesRegex(RuntimeError,'original filesystems'):M['preparation_finish'](report['sync_job'])
        switch.assert_not_called()

    def test_interrupted_sync_resumes_with_new_backup_then_copies_image(self):
        self.rsync_code=23
        with self.assertRaisesRegex(RuntimeError,'rsync exited'):self.prepare()
        row=M['sync_job_entries']()[0];self.assertEqual(row['state'],'failed')
        self.rsync_code=0;report=self.resume(row['id'])
        row=M['sync_job_entries']()[0];self.assertEqual(len(row['attempts']),2);self.assertEqual(report['result'],'prepared')
        self.assertTrue((self.replica/'software-prepared.img').exists())
    def test_interrupted_image_job_resumes_without_repeating_prune(self):
        original=self.ns['replication_copy_missing']
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('copy interrupted'))}):
            with self.assertRaisesRegex(RuntimeError,'copy interrupted'):self.prepare()
        sync=M['sync_job_entries']()[0];image=M['preparation_image_job'](sync['workflow']['image_job'])
        self.assertEqual(sync['state'],'complete');self.assertEqual(image['state'],'failed')
        report=self.resume(sync['id']);self.assertEqual(report['result'],'prepared')
        self.assertEqual(len(M['sync_job_entries']()[0]['attempts']),1)
        self.assertEqual((self.replica/'software-prepared.img').read_bytes(),self.image.read_bytes())
    def test_preparation_refuses_changed_device_before_prune(self):
        original=copy.deepcopy(self.observed);changed=copy.deepcopy(self.observed);changed['replica']['uuid']='other'
        with mock.patch.dict(self.ns,{'replication_inspect':mock.Mock(side_effect=[original,changed])}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'identity changed before synchronization'):self.prepare()
        self.assertEqual(M['sync_job_entries'](),[]);self.assertFalse((self.replica/'software-prepared.img').exists())

    def test_existing_destination_refuses_before_sync(self):
        target=self.replica/'software-prepared.img';target.write_bytes(b'keep')
        with self.assertRaisesRegex(RuntimeError,'new path absent'):self.prepare()
        self.assertEqual(target.read_bytes(),b'keep');self.assertEqual(M['sync_job_entries'](),[])
    def test_preparation_refuses_case_variant_destination_before_sync(self):
        (self.source/'Software-Prepared.img').write_bytes(b'case variant')
        with self.assertRaisesRegex(RuntimeError,'new path absent'):self.prepare()
        self.assertEqual(M['sync_job_entries'](),[])

    def test_existing_source_destination_name_refuses_before_sync(self):
        (self.source/'software-prepared.img').write_bytes(b'legitimate source file')
        with self.assertRaisesRegex(RuntimeError,'new path absent'):self.prepare()
        self.assertEqual(M['sync_job_entries'](),[])
    def test_changed_authority_refuses_resume(self):
        self.rsync_code=23
        with self.assertRaises(RuntimeError):self.prepare()
        job=M['sync_job_entries']()[0]['id'];self.observed['replica']['uuid']='changed'
        # A real inspection returns a fresh observation rather than mutating the journal in memory.
        with self.assertRaisesRegex(RuntimeError,'identity changed'):self.resume(job)
        self.assertFalse((self.replica/'software-prepared.img').exists())

if __name__=='__main__':unittest.main()
