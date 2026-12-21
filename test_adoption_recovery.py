import json
import os
import runpy
import shutil
import struct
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
