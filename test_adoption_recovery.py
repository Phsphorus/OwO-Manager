import json
import contextlib
import io
import os
import runpy
import shutil
import struct
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_recovery_test')

class ImageProbeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('blkid'),'host blkid unavailable')
    def test_real_blkid_detects_synthetic_ext4_superblock(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'image'; ident=uuid.uuid4()
            block=bytearray(1024)
            for off,val in [(0,2048),(4,8192),(24,0),(32,8192),(40,2048),(76,1),(96,0x40)]:struct.pack_into('<I',block,off,val)
            struct.pack_into('<H',block,56,0xef53);struct.pack_into('<H',block,58,1);block[104:120]=ident.bytes
            with path.open('wb') as f:f.truncate(8*1024*1024);f.seek(1024);f.write(block)
            result=M['adoption_probe_image'](str(path))
            self.assertEqual(result['status'],'observed');self.assertEqual(result['filesystem'],'ext4')
            self.assertEqual(result['uuid'],str(ident))
            self.assertIn('does not prove',result['limitations'][0])

    def test_probe_rejects_symlink_and_missing_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);(base/'real').write_bytes(b'data');(base/'alias').symlink_to(base/'real')
            with mock.patch.object(M['shutil'],'which',return_value='/usr/sbin/blkid'):
                self.assertEqual(M['adoption_probe_image'](str(base/'alias'))['status'],'unavailable')
            with mock.patch.object(M['shutil'],'which',return_value=None):
                self.assertEqual(M['adoption_probe_image'](str(base/'real'))['status'],'unavailable')

    def test_changed_file_never_trusted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'image';path.write_bytes(b'old')
            def change(*args,**kwargs):
                path.write_bytes(b'changed contents')
                return mock.Mock(returncode=0,stdout='TYPE=ext4\nUUID=abcd\n')
            with mock.patch.object(M['shutil'],'which',return_value='/usr/sbin/blkid'), mock.patch.object(M['sp'],'run',side_effect=change):
                self.assertEqual(M['adoption_probe_image'](str(path))['status'],'unavailable')


class ImageComparisonTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.first=self.root/'one.img';self.second=self.root/'two.img'
        self.first.write_bytes(b'A'*(1024*1024)+b'B');self.second.write_bytes(self.first.read_bytes())

    def compare(self):return M['adoption_compare_images'](str(self.first),str(self.second))

    def test_real_file_matching_and_different_content(self):
        result=self.compare();self.assertEqual(result['result'],'matching')
        self.assertFalse(result['activation_implemented'])
        self.assertEqual(result['images'][0]['sha256'],result['images'][1]['sha256'])
        self.second.write_bytes(b'A'*(1024*1024)+b'C')
        result=self.compare();self.assertEqual(result['result'],'different')
        self.assertNotEqual(result['images'][0]['sha256'],result['images'][1]['sha256'])

    def test_same_file_hardlink_and_symlink_are_rejected(self):
        hard=self.root/'hard';hard.hardlink_to(self.first)
        alias=self.root/'alias';alias.symlink_to(self.second)
        for path in (self.first,hard,alias):
            with self.subTest(path=path),self.assertRaises(RuntimeError):
                M['adoption_compare_images'](str(self.first),str(path))

    def test_source_change_during_second_read_invalidates_result(self):
        old_read=os.read;inode=self.second.stat().st_ino;changed=[False]
        def change(fd,size):
            data=old_read(fd,size)
            if data and not changed[0] and os.fstat(fd).st_ino==inode:
                changed[0]=True;self.first.write_bytes(b'new data')
            return data
        with mock.patch.object(os,'read',side_effect=change):
            with self.assertRaisesRegex(RuntimeError,'changed during comparison'):self.compare()

    def test_path_replacement_during_read_invalidates_result(self):
        old_read=os.read;inode=self.second.stat().st_ino;changed=[False]
        def swap(fd,size):
            data=old_read(fd,size)
            if data and not changed[0] and os.fstat(fd).st_ino==inode:
                changed[0]=True
                replacement=self.root/'replacement';replacement.write_bytes(self.first.read_bytes())
                replacement.replace(self.first)
            return data
        with mock.patch.object(os,'read',side_effect=swap):
            with self.assertRaisesRegex(RuntimeError,'changed during comparison'):self.compare()

    def test_different_sizes_and_empty_files(self):
        self.first.write_bytes(b'');self.second.write_bytes(b'x')
        self.assertEqual(self.compare()['result'],'different')
        self.second.write_bytes(b'');self.assertEqual(self.compare()['result'],'matching')

    def test_parent_symlink_and_directories_rejected(self):
        alias=self.root/'parent';alias.symlink_to(self.root,target_is_directory=True)
        for path in (str(alias/'two.img'),str(self.root),'relative'):
            with self.subTest(path=path),self.assertRaises(RuntimeError):M['adoption_compare_images'](str(self.first),path)

class AdoptionCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.image=self.root/'copy.img';self.image.write_bytes(b'image')
        st=self.root.stat();dev=f'{os.major(st.st_dev)}:{os.minor(st.st_dev)}'
        self.mount={'mountpoint':str(self.root),'uuid':'disk','device':dev,'source':'/dev/test','filesystem':'ext4','filesystem_root':'/','mode':'ro'}
        self.row={'target':str(self.root),'uuid':'disk','maj:min':dev,'source':'/dev/test','fstype':'ext4','fsroot':'/','options':'ro'}
        self.recovery={'growth':{'status':'not_present'},'transactions':{'status':'observed','unresolved':[]},'replication_jobs':{'status':'not_present','unresolved':[]}}
        self.ns=M['storage_adoption_check'].__globals__
        self.context=mock.patch.dict(self.ns,{'storage_adoption_inspect':lambda path:{'kind':'file','image_signature':{'status':'observed','filesystem':'ext4','uuid':'inner'},'configured_storage_uuid':'inner','backing_mount':dict(self.mount)},
            'image_check':lambda path:{'result':'clean','filesystem_uuid':'inner','repairs_made':False},
            'growth_mount':lambda path:dict(self.row),'adoption_host_recovery_inventory':lambda:dict(self.recovery),'sync_job_entries':lambda:[]})
        self.context.start();self.addCleanup(self.context.stop)
    def test_checked_reports_actual_fsck_result_and_does_not_change_image(self):
        report=M['storage_adoption_check'](str(self.image))
        self.assertEqual(report['result'],'checked');self.assertTrue(report['configured_uuid_matches'])
        self.assertFalse(report['filesystem_check']['repairs_made']);self.assertEqual(self.image.read_bytes(),b'image')
    def test_reports_pending_sync_and_inaccessible_recovery_state(self):
        self.recovery['transactions']={'status':'unavailable'}
        with mock.patch.dict(self.ns,{'sync_job_entries':lambda:[{'id':'a'*16,'state':'failed'}]}):
            report=M['storage_adoption_check'](str(self.image))
        self.assertEqual(report['result'],'attention_required');self.assertTrue(report['unknown'])
        self.assertEqual(report['host_recovery']['sync_jobs']['unresolved'][0]['id'],'a'*16)
    def test_mismatched_uuid_requires_attention(self):
        fn=self.ns['storage_adoption_inspect']
        def inspect(path):
            data=fn(path);data['configured_storage_uuid']='other';return data
        with mock.patch.dict(self.ns,{'storage_adoption_inspect':inspect}):report=M['storage_adoption_check'](str(self.image))
        self.assertEqual(report['result'],'attention_required');self.assertFalse(report['configured_uuid_matches'])
    def test_failed_filesystem_check_requires_attention(self):
        with mock.patch.dict(self.ns,{'image_check':lambda path:{'result':'issues_found','filesystem_uuid':'inner','repairs_made':False}}):
            report=M['storage_adoption_check'](str(self.image))
        self.assertEqual(report['result'],'attention_required');self.assertTrue(report['findings'])
    def test_image_or_backing_mount_change_discards_result(self):
        def mutate(path):
            self.image.write_bytes(b'changed');return {'result':'clean','filesystem_uuid':'inner'}
        with mock.patch.dict(self.ns,{'image_check':mutate}):
            with self.assertRaisesRegex(RuntimeError,'changed during'):M['storage_adoption_check'](str(self.image))
        self.row['uuid']='other'
        with self.assertRaisesRegex(RuntimeError,'changed during'):M['storage_adoption_check'](str(self.image))
    def test_cli_does_not_claim_success_if_review_needed(self):
        fn=mock.Mock(return_value={'result':'attention_required'})
        with mock.patch.dict(self.ns,{'storage_switch_guard':lambda:None,'storage_adoption_check':fn}),mock.patch.object(sys,'argv',['owo','storage','adopt','check',str(self.image)]),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'needs attention'):M['main']()
        fn.assert_called_once_with(str(self.image))

class HostRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.state=Path(self.tmp.name)/'state';self.state.mkdir()
        self.ns=M['adoption_host_recovery_inventory'].__globals__
        self.patch=mock.patch.dict(self.ns,{'STATE':self.state});self.patch.start();self.addCleanup(self.patch.stop)

    def test_missing_state_is_not_reported_as_clean(self):
        report=M['adoption_host_recovery_inventory']()
        self.assertEqual(report['growth']['status'],'not_present')
        self.assertEqual(report['transactions']['status'],'not_present')
        self.assertTrue(report['limitations'])

    def test_pending_failed_and_completed_transactions(self):
        d=self.state/'transactions';d.mkdir()
        for i,state in enumerate(('pending','failed','complete')):
            tid=(str(i+1)*16)
            (d/(tid+'.json')).write_text(json.dumps({'schema':M['TX_SCHEMA'],'id':tid,'state':state}))
        report=M['adoption_host_recovery_inventory']()
        self.assertEqual([r['state'] for r in report['transactions']['unresolved']],['pending','failed'])

    def test_invalid_journal_and_symlink_fail_closed(self):
        d=self.state/'transactions';d.mkdir()
        (d/('a'*16+'.json')).write_text('{invalid')
        self.assertEqual(M['adoption_host_recovery_inventory']()['transactions']['status'],'unavailable')
        (d/('a'*16+'.json')).unlink();d.rmdir();d.symlink_to(self.state)
        self.assertEqual(M['adoption_host_recovery_inventory']()['transactions']['status'],'unavailable')

    def test_unresolved_replication_is_reported_in_host_recovery(self):
        job='d'*16
        identity={'source':{'mountpoint':'/source'},'replica':{'mountpoint':'/replica'},'active_software_image':{}}
        record={'version':1,'id':job,'state':'failed','attempt':1,'identity':identity,'statistics':{},'error':'failed','updated':''}
        with M['replication_jobs_locked'](create=True) as jobs:
            with M['replication_job_record'](jobs,job,create=True) as state:M['replication_job_write'](state,record)
        with M['replication_jobs_locked']():report=M['adoption_host_recovery_inventory']()
        self.assertEqual(report['replication_jobs']['status'],'observed')
        self.assertEqual(report['replication_jobs']['unresolved'][0]['id'],job)

if __name__=='__main__':unittest.main()
