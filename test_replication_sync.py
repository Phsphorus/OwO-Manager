import contextlib
import io
import json
import os
import runpy
import signal
import time
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='replication_sync_test')

class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.src=self.root/'src';self.dst=self.root/'dst';self.state=self.root/'state'
        for path in (self.src,self.dst,self.state):path.mkdir(mode=0o700)
        self.image=self.src/'image.img';self.image.write_bytes(b'active')
        (self.src/'data').write_bytes(b'new');(self.dst/'data').write_bytes(b'old');(self.dst/'deleted').write_bytes(b'extra')
        dev=lambda p:f'{os.major(p.stat().st_dev)}:{os.minor(p.stat().st_dev)}'
        self.inv={'source':{'mountpoint':str(self.src),'uuid':'a','device':dev(self.src),'mode':'rw'},
                  'replica':{'mountpoint':str(self.dst),'uuid':'b','device':dev(self.dst),'mode':'rw'},
                  'active_software_image':{'status':'observed','backing_uuid':'a','backing_mountpoint':str(self.src),'backing_file':str(self.image)}}
        self.ns=M['replication_sync_run'].__globals__;self.code=0;self.argv=[]
        def mount_id(fd):
            target=os.readlink('/proc/self/fd/'+str(fd));return 1 if target.startswith(str(self.src)) else 2
        def fake_run(argv,job,attempt,verify=False,lock_fd=None):
            self.argv.append(argv)
            if verify:return (0,False)
            backup=Path(next(x.split('=',1)[1] for x in argv if x.startswith('--backup-dir=')))
            if (self.dst/'data').read_bytes()!=b'new':
                shutil.copyfile(self.dst/'data',backup/'data');(self.dst/'data').write_bytes(b'new')
            if '--delete-delay' in argv and (self.dst/'deleted').exists():
                shutil.move(self.dst/'deleted',backup/'deleted')
            return self.code
        self.mocked=mock.patch.dict(self.ns,{'STATE':self.state,'replication_inspect':lambda a,b:self.inv,
             'replication_nested_mounts':lambda roots:[],'replication_fd_mount_id':mount_id,
             'replication_update_guard':lambda:None,'sync_run_logged':fake_run,
             'sync_system_program':lambda name:'/usr/bin/bash' if name=='bash' else '/usr/bin/rsync'})
        self.mocked.start();self.addCleanup(self.mocked.stop)
        self.which=mock.patch.object(M['shutil'],'which',return_value='/usr/bin/rsync');self.which.start();self.addCleanup(self.which.stop)
    def run_sync(self,**kwargs):
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            return M['replication_sync_run'](str(self.src),str(self.dst),**kwargs)
    def jobs(self):return M['sync_job_entries']()
    def test_cli_requires_apply_and_accepts_either_flag_order(self):
        call=mock.Mock();ns=M['main'].__globals__
        for flags in (['--offline','--prune'],['--prune','--offline']):
            call.reset_mock()
            with mock.patch.object(sys,'argv',['owo','replication','sync','/a','/b',*flags,'--apply']),mock.patch.dict(ns,{'replication_sync_run':call}):M['main']()
            call.assert_called_once_with('/a','/b',prune=True,offline=True)
        for flags in ([],['--offline','--apply'],['--prune','--apply'],['--prune','--prune','--apply']):
            call.reset_mock()
            with mock.patch.object(sys,'argv',['owo','replication','sync','/a','/b',*flags]),mock.patch.dict(ns,{'replication_sync_run':call}):
                with self.assertRaisesRegex(RuntimeError,'Usage'):M['main']()
            call.assert_not_called()

    def test_changed_file_backed_up_and_deletions_disabled_by_default(self):
        self.run_sync();row=self.jobs()[0];backup=self.dst/'.owo-replication-backups'/row['attempts'][0]['backup']
        self.assertEqual(row['state'],'complete');self.assertEqual((backup/'data').read_bytes(),b'old')
        self.assertEqual((self.dst/'data').read_bytes(),b'new');self.assertTrue((self.dst/'deleted').exists())
        self.assertNotIn('--delete-delay',self.argv[0]);self.assertIn('--exclude=/image.img',self.argv[0])
    def test_failure_then_retry_keeps_prior_backup_and_uses_fresh_directory(self):
        self.code=23
        with self.assertRaisesRegex(RuntimeError,'rsync exited'):self.run_sync()
        row=self.jobs()[0];self.assertEqual(row['state'],'failed')
        first=self.dst/'.owo-replication-backups'/row['attempts'][0]['backup'];self.assertEqual((first/'data').read_bytes(),b'old')
        self.code=0
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_sync_run'](job_id=row['id'])
        row=self.jobs()[0];self.assertEqual(row['state'],'complete');self.assertEqual(len(row['attempts']),2)
        self.assertNotEqual(row['attempts'][0]['backup'],row['attempts'][1]['backup']);self.assertEqual((first/'data').read_bytes(),b'old')
    def test_process_death_after_copy_keeps_backup_and_resumes(self):
        original=self.ns['sync_run_logged'];pid=os.fork()
        if pid==0:
            try:
                def crash(argv,job,attempt,verify=False,lock_fd=None):
                    original(argv,job,attempt,verify=verify,lock_fd=lock_fd)
                    os._exit(77)
                with mock.patch.dict(self.ns,{'sync_run_logged':crash}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                    M['replication_sync_run'](str(self.src),str(self.dst))
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        row=self.jobs()[0];self.assertEqual(row['state'],'running')
        first=self.dst/'.owo-replication-backups'/row['attempts'][0]['backup']
        self.assertEqual((first/'data').read_bytes(),b'old')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_sync_run'](job_id=row['id'])
        row=self.jobs()[0];self.assertEqual(row['state'],'complete');self.assertEqual(len(row['attempts']),2)
        self.assertEqual((first/'data').read_bytes(),b'old')
    def test_final_verification_difference_marks_job_failed_and_keeps_backup(self):
        original=self.ns['sync_run_logged']
        def run(argv,job,attempt,verify=False,lock_fd=None):
            if verify:return (0,True)
            return original(argv,job,attempt,lock_fd=lock_fd)
        self.inv['source']['mode']='ro';self.inv['active_software_image']={'status':'unavailable'}
        patch={'sync_readonly_source':lambda mount:None,'sync_run_logged':run,
               'sync_offline_image_exclusion':lambda observed:('image.img',self.image.stat(),str(self.image)),
               'replication_offline_source_check':lambda *args:None}
        with mock.patch.dict(self.ns,patch):
            with self.assertRaisesRegex(RuntimeError,'checksum verification'):self.run_sync(prune=True,offline=True)
        row=self.jobs()[0];self.assertEqual(row['state'],'failed')
        backup=self.dst/'.owo-replication-backups'/row['attempts'][0]['backup']
        self.assertEqual((backup/'data').read_bytes(),b'old');self.assertEqual((backup/'deleted').read_bytes(),b'extra')

    def test_job_lock_survives_owner_death_until_supervised_child_finishes(self):
        bash='/usr/bin/bash';sleep='/usr/bin/sleep'
        if not Path(bash).is_file() or not Path(sleep).is_file():self.skipTest('bash or sleep unavailable')
        read_fd,write_fd=os.pipe();job_id='f'*16;pid=os.fork()
        if pid==0:
            os.close(read_fd)
            try:
                lock=M['sync_claim_job'](job_id);original=M['sp'].Popen
                def started(*args,**kwargs):
                    process=original(*args,**kwargs);os.write(write_fd,b'1');return process
                with mock.patch.object(M['sp'],'Popen',side_effect=started),mock.patch.dict(self.ns,{'sync_system_program':lambda name:bash}):
                    M['sync_run_logged']([sleep,'2'],job_id,1,lock_fd=lock)
            finally:os._exit(78)
        os.close(write_fd)
        try:
            self.assertEqual(os.read(read_fd,1),b'1');os.kill(pid,signal.SIGKILL);os.waitpid(pid,0);pid=None
            with self.assertRaisesRegex(RuntimeError,'still running'):M['sync_claim_job'](job_id)
            deadline=time.monotonic()+6
            while True:
                try:lock=M['sync_claim_job'](job_id);break
                except RuntimeError:
                    if time.monotonic()>deadline:raise
                    time.sleep(0.05)
            os.close(lock)
        finally:
            os.close(read_fd)
            if pid is not None:
                os.kill(pid,signal.SIGKILL);os.waitpid(pid,0)

    def test_changed_identity_refuses_retry(self):
        self.code=23
        with self.assertRaises(RuntimeError):self.run_sync()
        row=self.jobs()[0];self.inv['replica']['uuid']='different'
        with self.assertRaisesRegex(RuntimeError,'identity changed'):M['replication_sync_run'](job_id=row['id'])
    def test_prune_requires_readonly(self):
        with self.assertRaisesRegex(RuntimeError,'requires --offline'):self.run_sync(prune=True)
        self.assertTrue((self.dst/'deleted').exists());self.assertEqual(self.jobs(),[])
    def test_offline_prune_uses_detached_fstab_image_and_keeps_backup(self):
        self.inv['source']['mode']='ro';self.inv['active_software_image']={'status':'unavailable'}
        fstab=(f"UUID=a {self.src} ntfs3 rw 0 0\n{self.image} /var/mnt/Linux ext4 loop,rw 0 0\n").encode()
        patch={'metadata_read_file':lambda *args,**kwargs:fstab,'settings':lambda:{'storage_uuid':'inner'},
               'replication_offline_source_check':lambda *args:None,'adoption_probe_image':lambda path:{'status':'observed','filesystem':'ext4','uuid':'inner'},
               'sync_readonly_source':lambda mount:None}
        with mock.patch.dict(self.ns,patch):self.run_sync(prune=True,offline=True)
        row=self.jobs()[0];self.assertEqual(row['version'],2);self.assertTrue(row['offline'])
        backup=self.dst/'.owo-replication-backups'/row['attempts'][0]['backup']
        self.assertEqual((backup/'deleted').read_bytes(),b'extra');self.assertFalse((self.dst/'deleted').exists())
    def test_offline_prune_refuses_wrong_image_uuid(self):
        self.inv['source']['mode']='ro';self.inv['active_software_image']={'status':'unavailable'}
        fstab=(f"UUID=a {self.src} ntfs3 rw 0 0\n{self.image} /var/mnt/Linux ext4 loop,rw 0 0\n").encode()
        patch={'metadata_read_file':lambda *args,**kwargs:fstab,'settings':lambda:{'storage_uuid':'inner'},
               'replication_offline_source_check':lambda *args:None,'adoption_probe_image':lambda path:{'status':'observed','filesystem':'ext4','uuid':'wrong'},
               'sync_readonly_source':lambda mount:None}
        with mock.patch.dict(self.ns,patch):
            with self.assertRaisesRegex(RuntimeError,'cannot verify'):self.run_sync(prune=True,offline=True)
        self.assertTrue((self.dst/'deleted').exists());self.assertEqual(self.jobs(),[])

    def test_case_collisions_are_refused_before_replica_writes(self):
        (self.src/'Name').write_bytes(b'a');(self.src/'name').write_bytes(b'b')
        with self.assertRaisesRegex(RuntimeError,'may collide'):self.run_sync()
        self.assertEqual((self.dst/'data').read_bytes(),b'old');self.assertEqual(self.jobs(),[])

    def test_replica_special_file_prevents_changes_and_deletions(self):
        os.mkfifo(self.dst/'pipe')
        with self.assertRaisesRegex(RuntimeError,'special file in replica'):self.run_sync()
        self.assertEqual((self.dst/'data').read_bytes(),b'old');self.assertEqual(self.jobs(),[])

    def test_unsupported_special_file_prevents_any_copy(self):
        os.mkfifo(self.src/'pipe')
        with self.assertRaisesRegex(RuntimeError,'Unsupported special file'):self.run_sync()
        self.assertEqual((self.dst/'data').read_bytes(),b'old');self.assertEqual(self.jobs(),[])

    def test_replica_image_case_variant_is_also_excluded(self):
        (self.dst/'Image.img').write_bytes(b'prior image')
        self.run_sync()
        self.assertIn('--exclude=/image.img',self.argv[0]);self.assertIn('--exclude=/Image.img',self.argv[0])
        self.assertEqual((self.dst/'Image.img').read_bytes(),b'prior image')

    def test_active_image_hardlink_prevents_sync(self):
        os.link(self.image,self.src/'image-alias')
        with self.assertRaisesRegex(RuntimeError,'hardlink'):self.run_sync()
        self.assertEqual(self.jobs(),[]);self.assertEqual((self.dst/'data').read_bytes(),b'old')
    def test_abandon_keeps_backup_and_unblocks_new_run(self):
        self.code=23
        with self.assertRaises(RuntimeError):self.run_sync()
        row=self.jobs()[0];backup=self.dst/'.owo-replication-backups'/row['attempts'][0]['backup']
        with contextlib.redirect_stdout(io.StringIO()):M['replication_sync_abandon'](row['id'])
        self.assertEqual(self.jobs()[0]['state'],'abandoned');self.assertEqual((backup/'data').read_bytes(),b'old')
        self.code=0;self.run_sync();self.assertEqual(len(self.jobs()),2)
    def test_update_start_after_transfer_retains_backup_and_denies_completion(self):
        guard=mock.Mock(side_effect=[None,None,RuntimeError('update started')])
        with mock.patch.dict(self.ns,{'replication_update_guard':guard}):
            with self.assertRaisesRegex(RuntimeError,'update started'):self.run_sync()
        row=self.jobs()[0];self.assertEqual(row['state'],'failed')
        backup=self.dst/'.owo-replication-backups'/row['attempts'][0]['backup']
        self.assertEqual((backup/'data').read_bytes(),b'old')

    def test_missing_host_rsync_fails_before_any_write(self):
        self.mocked.stop()
        with mock.patch.dict(self.ns,{'STATE':self.state,'image_check_system_program':lambda path:None}):
            with self.assertRaisesRegex(RuntimeError,'owo install --host rsync'):
                M['replication_sync_run'](str(self.src),str(self.dst))
        self.assertEqual((self.dst/'data').read_bytes(),b'old')
        self.assertFalse((self.dst/'.owo-replication-backups').exists())
        self.mocked.start()

    def test_invalid_job_record_fails_closed(self):
        directory=self.state/'sync-jobs';directory.mkdir();(directory/('a'*16+'.json')).write_text('{}')
        with self.assertRaisesRegex(RuntimeError,'unreadable or invalid'):self.run_sync()
        self.assertEqual((self.dst/'data').read_bytes(),b'old')

if __name__=='__main__':unittest.main()
