import contextlib
import hashlib
import io
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='offline_replication_test')

class OfflineCopyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.src=self.root/'source';self.dst=self.root/'dest';self.state=self.root/'state'
        for p in (self.src,self.dst,self.state):p.mkdir()
        self.image=self.src/'image.img';self.image.write_bytes(b'detached image contents')
        self.manifest=self.root/'manifest';data=self.image.read_bytes()
        self.manifest.write_text(json.dumps({'format':'owo-image-manifest','version':1,'size_bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()}))
        dev=f'{os.major(self.image.stat().st_dev)}:{os.minor(self.image.stat().st_dev)}'
        self.inventory={'source':{'mountpoint':str(self.src),'mode':'ro','device':dev,'uuid':'source'},'replica':{'mountpoint':str(self.dst),'mode':'rw','device':dev,'uuid':'replica'},'active_software_image':{'status':'unavailable'}}
        self.ns=M['replication_job_run'].__globals__;self.check=mock.Mock(return_value={'result':'clean','filesystem_uuid':'expected'})
        self.patch=mock.patch.dict(self.ns,{'STATE':self.state,'replication_inspect':lambda a,b:self.inventory,'replication_nested_mounts':lambda roots:[], 'replication_update_guard':lambda:None,'replication_offline_source_check':mock.Mock(),'image_check':self.check,'settings':lambda:{'storage_uuid':'expected'}})
        self.patch.start();self.addCleanup(self.patch.stop)
    def run_copy(self):
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            return M['replication_job_run'](str(self.src),str(self.dst),selection='image.img',manifest=str(self.manifest),filesystem_check=True,offline=True)
    def rows(self):
        with M['replication_jobs_locked']() as jobs:return M['replication_job_entries'](jobs)
    def test_actual_copy_and_journal(self):
        self.run_copy();self.assertEqual((self.dst/'image.img').read_bytes(),self.image.read_bytes())
        row=self.rows()[0];self.assertEqual(row['version'],8);self.assertEqual(row['statistics']['manifest_matched'],1)
        self.assertEqual(row['statistics']['filesystem_checked'],1);self.assertEqual(row['state'],'partial_complete')
    def test_stage_image_computes_and_persists_manifest_before_copy(self):
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            M['replication_job_run'](str(self.src),str(self.dst),selection='image.img',filesystem_check=True,offline=True,auto_manifest=True)
        row=self.rows()[0];self.assertEqual(row['version'],8)
        self.assertEqual(row['expected_manifest']['sha256'],hashlib.sha256(self.image.read_bytes()).hexdigest())
        self.assertEqual((self.dst/'image.img').read_bytes(),self.image.read_bytes())
        self.assertEqual(row['statistics']['filesystem_checked'],1)
    def test_stage_image_preserves_existing_replica_and_skips_hash(self):
        (self.dst/'image.img').write_bytes(b'old replica')
        hash_fn=mock.Mock()
        with mock.patch.dict(self.ns,{'image_manifest_hash':hash_fn}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'destination already exists'):
                M['replication_job_run'](str(self.src),str(self.dst),selection='image.img',filesystem_check=True,offline=True,auto_manifest=True)
        self.assertEqual((self.dst/'image.img').read_bytes(),b'old replica');hash_fn.assert_not_called();self.assertEqual(self.rows(),[])
    def test_auto_manifest_failure_before_copy_creates_no_job(self):
        with mock.patch.dict(self.ns,{'image_manifest_hash':mock.Mock(side_effect=RuntimeError('checksum interrupted'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'checksum interrupted'):
                M['replication_job_run'](str(self.src),str(self.dst),selection='image.img',filesystem_check=True,offline=True,auto_manifest=True)
        self.assertEqual(self.rows(),[]);self.assertFalse((self.dst/'image.img').exists())
    def test_auto_manifest_copy_rechecks_on_resume(self):
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('interrupted'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):
                M['replication_job_run'](str(self.src),str(self.dst),selection='image.img',filesystem_check=True,offline=True,auto_manifest=True)
        row=self.rows()[0];self.assertEqual(row['state'],'failed')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        self.assertEqual(self.check.call_count,2);self.assertEqual((self.dst/'image.img').read_bytes(),self.image.read_bytes())
    def test_auto_manifest_rejects_changed_mount_identity(self):
        old=self.ns['image_manifest_hash']
        def changed(path):
            result=old(path);self.inventory['source']['uuid']='changed';return result
        # Return distinct snapshots, as the real inspector does.
        import copy
        with mock.patch.dict(self.ns,{'image_manifest_hash':changed,'replication_inspect':lambda a,b:copy.deepcopy(self.inventory)}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'storage identity changed'):
                M['replication_job_run'](str(self.src),str(self.dst),selection='image.img',filesystem_check=True,offline=True,auto_manifest=True)
        self.assertEqual(self.rows(),[]);self.assertFalse((self.dst/'image.img').exists())
    def test_source_must_be_readonly_and_image_unmounted(self):
        for source_mode,active in [('rw',{'status':'unavailable'}),('ro',{'status':'observed'})]:
            self.inventory['source']['mode']=source_mode;self.inventory['active_software_image']=active
            with self.subTest(source_mode=source_mode,active=active),self.assertRaisesRegex(RuntimeError,'Offline copy requires'):
                self.run_copy()
        self.assertFalse((self.dst/'image.img').exists());self.assertEqual(self.rows(),[])
    def test_wrong_uuid_and_existing_destination_never_copy(self):
        self.check.return_value={'result':'clean','filesystem_uuid':'other'}
        with self.assertRaisesRegex(RuntimeError,'UUID differs'):self.run_copy()
        self.check.return_value={'result':'clean','filesystem_uuid':'expected'}
        (self.dst/'image.img').write_bytes(b'keep')
        with self.assertRaisesRegex(RuntimeError,'destination already exists'):self.run_copy()
        self.assertEqual((self.dst/'image.img').read_bytes(),b'keep')
    def test_failed_copy_resumes_with_filesystem_recheck(self):
        orig=self.ns['replication_copy_missing']
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('interrupted'))}):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):self.run_copy()
        row=self.rows()[0];self.assertEqual(row['state'],'failed')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        self.assertEqual(self.check.call_count,2);self.assertEqual((self.dst/'image.img').read_bytes(),self.image.read_bytes())
        self.assertEqual(self.rows()[0]['state'],'partial_complete')
    def test_cli_needs_manifest_and_fsck(self):
        for kw in ({'offline':True,'selection':'image.img'}, {'offline':True,'selection':'image.img','manifest':str(self.manifest)}):
            with self.subTest(kw=kw),self.assertRaisesRegex(RuntimeError,'requires a selected image'):
                M['replication_job_run'](str(self.src),str(self.dst),**kw)

class MountGuardTests(unittest.TestCase):
    def test_mount_alias_and_mounted_software_denied(self):
        guard=M['replication_offline_source_check'];ns=guard.__globals__
        with tempfile.TemporaryDirectory() as d:
            image=Path(d)/'image';image.write_bytes(b'fixture');st=image.stat();dev=f'{os.major(st.st_dev)}:{os.minor(st.st_dev)}'
            read=Path.read_bytes;data=[f'1 0 {dev} / /source ro - ext4 /dev/test ro\n'.encode()]
            def mocked(path):return data[0] if str(path)=='/proc/self/mountinfo' else read(path)
            with mock.patch.object(Path,'read_bytes',mocked),mock.patch.dict(ns,{'settings':lambda:{},'image_check_loops':lambda st:None}):
                guard({'device':dev},str(image))
                data[0]+=f'2 0 {dev} / /alias rw - ext4 /dev/test rw\n'.encode()
                with self.assertRaisesRegex(RuntimeError,'writable mount alias'):guard({'device':dev},str(image))
                data[0]=f'1 0 {dev} / /source ro - ext4 /dev/test ro\n2 0 7:0 / /var/mnt/Linux rw - ext4 /dev/loop0 rw\n'.encode()
                with self.assertRaisesRegex(RuntimeError,'software mount is still active'):guard({'device':dev},str(image))

if __name__=='__main__':unittest.main()
