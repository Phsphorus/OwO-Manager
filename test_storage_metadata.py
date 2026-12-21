import contextlib
import fcntl
import io
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_metadata_test')

class MetadataBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.state=self.root/'state'; self.config=self.root/'config'
        self.state.mkdir(); self.config.mkdir(); (self.state/'lock').touch(mode=0o600)
        (self.config/'config.json').write_text('{"storage_uuid":"test"}')
        (self.state/'exports.json').write_text('{"packages":["example"]}')
        (self.state/'transactions').mkdir()
        (self.state/'transactions'/('a'*16+'.json')).write_text('{"state":"pending"}')
        self.podman=self.root/'podman'/'storage.conf';self.podman.parent.mkdir()
        self.podman.write_text('[storage]\ngraphroot = \"/home/deck/storage\"\n')
        self.fstab=self.root/'fstab' # absent unless a test specifically models a system fstab
        self.out=self.root/'backup.owo-meta'
        self.ns=M['metadata_export'].__globals__
        self.patch=mock.patch.dict(self.ns,{'STATE':self.state,'CONFIG':self.config/'config.json',
                                           'METADATA_PODMAN_CONFIG':self.podman,'METADATA_FSTAB':self.fstab})
        self.patch.start();self.addCleanup(self.patch.stop)

    def export(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            M['metadata_export'](str(self.out))
        return json.loads(output.getvalue())

    def test_roundtrip_preserves_exact_files_and_absences(self):
        result=self.export();doc,files=M['metadata_load'](self.out)
        self.assertEqual(result['result'],'exported');self.assertEqual(doc['version'],3)
        self.assertEqual(files['config/containers/storage.conf'],self.podman.read_bytes())
        self.assertIn('system/fstab',doc['absent'])
        self.assertEqual(files['config/config.json'],b'{"storage_uuid":"test"}')
        self.assertIn('state/transactions/'+('a'*16)+'.json',files)
        self.assertIn('state/storage-growth.json',doc['absent'])
        self.assertEqual(self.out.stat().st_mode & 0o777,0o600)
        self.assertNotIn('image',files)

    def test_unpack_is_staged_and_never_overwrites(self):
        self.export();destination=self.root/'recovery'
        with contextlib.redirect_stdout(io.StringIO()): M['metadata_unpack'](str(self.out),str(destination))
        self.assertEqual((destination/'config/config.json').read_bytes(),(self.config/'config.json').read_bytes())
        self.assertEqual((destination/'config/containers/storage.conf').read_bytes(),self.podman.read_bytes())
        self.assertEqual((destination/'state/transactions'/('a'*16+'.json')).read_bytes(),b'{\"state\":\"pending\"}')
        self.assertEqual((destination/'config/config.json').stat().st_mode & 0o777,0o600)
        with self.assertRaisesRegex(RuntimeError,'already exists'):M['metadata_unpack'](str(self.out),str(destination))
        self.assertEqual((self.config/'config.json').read_text(),'{\"storage_uuid\":\"test\"}')

    def test_version_one_archive_remains_readable_and_unpackable(self):
        self.export();doc=json.loads(self.out.read_text())
        doc['version']=1
        doc['files'].pop('config/containers/storage.conf')
        doc['absent'].remove('system/fstab')
        self.out.write_text(json.dumps(doc))
        old,files=M['metadata_load'](self.out)
        self.assertEqual(old['version'],1)
        self.assertNotIn('config/containers/storage.conf',files)
        destination=self.root/'v1-restore'
        with contextlib.redirect_stdout(io.StringIO()): M['metadata_unpack'](str(self.out),str(destination))
        self.assertEqual((destination/'config/config.json').read_bytes(),(self.config/'config.json').read_bytes())

    def test_version_one_rejects_version_two_fields(self):
        self.export();doc=json.loads(self.out.read_text())
        doc['version']=1;doc['absent'].remove('system/fstab')
        self.out.write_text(json.dumps(doc))
        with self.assertRaises(RuntimeError):M['metadata_load'](self.out)

    def test_root_owned_system_fstab_is_backed_up_when_readable(self):
        actual=Path('/etc/fstab')
        if not actual.is_file() or actual.is_symlink() or actual.stat().st_uid!=0: self.skipTest('root-owned fstab unavailable')
        with mock.patch.dict(self.ns,{'METADATA_FSTAB':actual}): self.export()
        doc,files=M['metadata_load'](self.out)
        self.assertEqual(files['system/fstab'],actual.read_bytes())
        destination=self.root/'system-staging'
        with contextlib.redirect_stdout(io.StringIO()): M['metadata_unpack'](str(self.out),str(destination))
        self.assertEqual((destination/'system/fstab').read_bytes(),actual.read_bytes())

    def test_system_fstab_is_copied_with_root_requirement(self):
        self.fstab.write_text('UUID=example /mnt/data ext4 defaults 0 2\n')
        original=M['metadata_read_file']; calls=[]
        def read(path,require_root=False):
            if path==self.fstab:
                calls.append(require_root)
                return self.fstab.read_bytes()
            return original(path,require_root=require_root)
        with mock.patch.dict(self.ns,{'metadata_read_file':read}): self.export()
        doc,files=M['metadata_load'](self.out)
        self.assertEqual(calls,[True])
        self.assertEqual(files['system/fstab'],self.fstab.read_bytes())
        destination=self.root/'fstab-staging'
        with contextlib.redirect_stdout(io.StringIO()): M['metadata_unpack'](str(self.out),str(destination))
        self.assertEqual((destination/'system/fstab').read_bytes(),self.fstab.read_bytes())

    def test_symlinked_podman_config_is_rejected(self):
        self.podman.unlink();self.podman.symlink_to(self.config/'config.json')
        with self.assertRaises(OSError): self.export()
        self.assertFalse(self.out.exists())

    def test_compare_reports_differences_missing_and_newer_records(self):
        self.export()
        (self.state/'exports.json').write_text('{"packages":["changed"]}')
        (self.state/'transactions'/('a'*16+'.json')).unlink()
        (self.state/'transactions'/('b'*16+'.json')).write_text('{"state":"complete"}')
        report=M['metadata_compare_archive'](str(self.out))
        rows={row['name']:row for row in report['entries']}
        self.assertEqual(report['operation_lock'],'held')
        self.assertEqual(rows['state/exports.json']['comparison'],'different')
        self.assertEqual(rows['state/transactions/'+('a'*16)+'.json']['comparison'],'archive_only')
        self.assertEqual(rows['state/transactions/'+('b'*16)+'.json']['comparison'],'not_captured')
        self.assertEqual(rows['config/config.json']['comparison'],'match')
        self.assertEqual((self.state/'exports.json').read_text(),'{"packages":["changed"]}')

    def test_compare_refuses_busy_lock_without_writes(self):
        self.export();fd=os.open(self.state/'lock',os.O_RDWR)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError,'in progress'):M['metadata_compare_archive'](str(self.out))
        finally:os.close(fd)

    def test_recovery_plan_matches_image_uuid_but_never_activates(self):
        self.export()
        fake={'image_signature':{'status':'observed','uuid':'test'}}
        with mock.patch.dict(self.ns,{'storage_adoption_inspect':lambda path:fake}):
            result=M['metadata_recovery_plan'](str(self.out),'/candidate.img')
        self.assertTrue(result['image_uuid_matches'])
        self.assertFalse(result['activation_implemented'])
        self.assertEqual(result['decision'],'blocked')
        fake['image_signature']['uuid']='different'
        with mock.patch.dict(self.ns,{'storage_adoption_inspect':lambda path:fake}):
            result=M['metadata_recovery_plan'](str(self.out),'/candidate.img')
        self.assertFalse(result['image_uuid_matches'])

    def test_plan_cannot_infer_uuid_from_invalid_config_or_unobserved_image(self):
        (self.config/'config.json').write_text('{invalid')
        self.export()
        fake={'image_signature':{'status':'unavailable'}}
        with mock.patch.dict(self.ns,{'storage_adoption_inspect':lambda path:fake}):
            result=M['metadata_recovery_plan'](str(self.out),'/candidate.img')
        self.assertIsNone(result['archive_image_uuid'])
        self.assertIsNone(result['image_uuid_matches'])
        self.assertEqual(result['decision'],'blocked')

    def test_old_archive_does_not_claim_new_fields_were_absent(self):
        self.export();doc=json.loads(self.out.read_text());doc['version']=1
        doc['files'].pop('config/containers/storage.conf');doc['absent'].remove('system/fstab')
        self.out.write_text(json.dumps(doc))
        report=M['metadata_compare_archive'](str(self.out))
        rows={row['name']:row for row in report['entries']}
        self.assertEqual(rows['config/containers/storage.conf']['comparison'],'not_captured')
        self.assertEqual(rows['system/fstab']['comparison'],'not_captured')

    def test_no_overwrite_and_integrity_failure(self):
        self.export();before=self.out.read_bytes()
        with self.assertRaisesRegex(RuntimeError,'already exists'):self.export()
        self.assertEqual(self.out.read_bytes(),before)
        doc=json.loads(before);doc['files']['config/config.json']['sha256']='0'*64
        self.out.write_text(json.dumps(doc))
        with self.assertRaises(RuntimeError):M['metadata_load'](self.out)

    def test_symlink_and_bad_output_do_not_overwrite(self):
        (self.state/'exports.json').unlink();(self.state/'exports.json').symlink_to(self.config/'config.json')
        with self.assertRaises(OSError):self.export()
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.root.glob('.owo-metadata-*')))

    def test_missing_config_refuses_to_publish(self):
        (self.config/'config.json').unlink()
        with self.assertRaisesRegex(RuntimeError,'configuration is missing'): self.export()
        self.assertFalse(self.out.exists())

    def test_busy_lock_fails_without_creating_archive(self):
        fd=os.open(self.state/'lock',os.O_RDWR)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError,'lock'):self.export()
        finally:os.close(fd)
        self.assertFalse(self.out.exists())

    def test_archive_disallows_paths_and_duplicate_keys(self):
        self.export();doc=json.loads(self.out.read_text())
        doc['files']['../../bad']=doc['files'].pop('state/exports.json')
        self.out.write_text(json.dumps(doc))
        with self.assertRaises(RuntimeError):M['metadata_load'](self.out)
        self.out.write_text('{"format":"a","format":"b"}')
        with self.assertRaises(RuntimeError):M['metadata_load'](self.out)

    def create_replication_record(self):
        job='c'*16
        identity={'source':{'mountpoint':'/mnt/source'},'replica':{'mountpoint':'/mnt/replica'},'active_software_image':{}}
        record={'version':1,'id':job,'state':'failed','attempt':1,'identity':identity,'statistics':{},'error':'interrupted','updated':''}
        with M['replication_jobs_locked'](create=True) as jobs:
            with M['replication_job_record'](jobs,job,create=True) as state:M['replication_job_write'](state,record)
        return job

    def test_replication_journal_export_and_staged_recovery(self):
        job=self.create_replication_record(); self.export()
        doc,files=M['metadata_load'](self.out);name='state/replication-jobs/'+job+'/gate.json'
        self.assertEqual(files[name],(self.state/'replication-jobs'/job/'gate.json').read_bytes())
        target=self.root/'staged-jobs'
        with contextlib.redirect_stdout(io.StringIO()):M['metadata_unpack'](str(self.out),str(target))
        self.assertEqual((target/name).read_bytes(),files[name])
        report=M['metadata_compare_archive'](str(self.out))
        self.assertEqual(next(x for x in report['entries'] if x['name']==name)['comparison'],'match')
        with M['replication_jobs_locked']() as jobs:
            with M['replication_job_record'](jobs,job) as state:
                row=M['replication_job_read'](state,job);row['state']='abandoned';M['replication_job_write'](state,row)
        report=M['metadata_compare_archive'](str(self.out))
        self.assertEqual(next(x for x in report['entries'] if x['name']==name)['comparison'],'different')

    def test_manifest_pinned_replication_journal_survives_metadata_export(self):
        job=self.create_replication_record()
        expected={'format':'owo-image-manifest','version':1,'size_bytes':3,'sha256':'a'*64}
        with M['replication_jobs_locked']() as jobs:
            with M['replication_job_record'](jobs,job) as state:
                row=M['replication_job_read'](state,job);row['version']=6
                row['temporary_files']=[];row['scope']={'kind':'snapshot','path':['image'],'destination':['staged']}
                row['expected_manifest']=expected;M['replication_job_write'](state,row)
        self.export();_,files=M['metadata_load'](self.out)
        name='state/replication-jobs/'+job+'/gate.json'
        self.assertEqual(json.loads(files[name])['expected_manifest'],expected)

    def test_metadata_export_refuses_active_replication_job(self):
        with M['replication_jobs_locked'](create=True):
            with self.assertRaisesRegex(RuntimeError,'another copy job'):self.export()
        self.assertFalse(self.out.exists())

    def test_legacy_archive_cannot_claim_to_include_replication_journal(self):
        self.create_replication_record();self.export();doc=json.loads(self.out.read_text());doc['version']=2
        self.out.write_text(json.dumps(doc))
        with self.assertRaises(RuntimeError):M['metadata_load'](self.out)

    def test_version_two_archive_remains_readable(self):
        self.export();doc=json.loads(self.out.read_text());doc['version']=2;self.out.write_text(json.dumps(doc))
        self.assertEqual(M['metadata_load'](self.out)[0]['version'],2)
        job=self.create_replication_record()
        rows=M['metadata_compare_archive'](str(self.out))['entries']
        self.assertEqual(next(row for row in rows if job in row['name'])['comparison'],'not_captured')

    def test_corrupt_replication_journal_denies_export(self):
        job=self.create_replication_record();(self.state/'replication-jobs'/job/'gate.json').write_text('{bad')
        with self.assertRaisesRegex(RuntimeError,'missing or invalid'):self.export()
        self.assertFalse(self.out.exists())

    def test_journal_changed_during_capture_denies_export(self):
        self.create_replication_record();cls=M['SimulationSecureState'];original=cls.read;count=[0]
        def changing(state):
            count[0]+=1;data=original(state)
            return b'{}' if count[0]==4 else data
        with mock.patch.object(cls,'read',changing):
            with self.assertRaisesRegex(RuntimeError,'changed during metadata capture'):self.export()
        self.assertFalse(self.out.exists())

if __name__=='__main__':unittest.main()
