# SPDX-License-Identifier: Apache-2.0
import base64, hashlib, importlib.machinery, importlib.util, json, os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
loader=importlib.machinery.SourceFileLoader('owo_doctor_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)
class NightlyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); exe=self.root/'owo'; exe.write_bytes(Path(__file__).with_name('owo').read_bytes())
        for k,v in {'EXE':exe,'STATE':self.root/'state','CONFIG':self.root/'config.json','__file__':str(exe)}.items():
            p=patch.object(m,k,v); p.start(); self.addCleanup(p.stop)
        self.old=exe.read_bytes(); self.new=self.old+b'\n# nightly change\n'; self.commit='a'*40
        m.persist_settings({'auto_update':False})
    def fake(self,url,limit):
        if '/git/ref/heads/main?' in url: return json.dumps({'ref':'refs/heads/main','object':{'sha':self.commit,'type':'commit'}}).encode()
        self.assertTrue(url.endswith('/contents/owo?ref='+self.commit))
        return json.dumps({'type':'file','path':'owo','encoding':'base64','size':len(self.new),'sha':hashlib.sha1(b'blob '+str(len(self.new)).encode()+b'\0'+self.new).hexdigest(),'content':base64.b64encode(self.new).decode()}).encode()
    def test_same_version_nightly_and_rollback(self):
        with patch.object(m,'fetch',side_effect=self.fake): self.assertTrue(m.nightly_update()); self.assertFalse(m.nightly_update())
        self.assertEqual(m.EXE.read_bytes(),self.new); self.assertEqual(m.EXE.with_name('owo.previous').read_bytes(),self.old); self.assertFalse(m.settings()['auto_update'])
    def test_each_nightly_ref_request_has_a_distinct_cache_key(self):
        with patch.object(m,'fetch',side_effect=self.fake) as fetch:
            m.fetch_nightly_candidate();m.fetch_nightly_candidate()
        urls=[c.args[0] for c in fetch.call_args_list if '/git/ref/heads/main?' in c.args[0]]
        self.assertEqual(len(urls),2);self.assertNotEqual(urls[0],urls[1])
        for url in urls:self.assertRegex(url,r'\?owo_nonce=[a-f0-9]{24}$')
    def test_nightly_check_detects_same_version_change_without_installing(self):
        with patch.object(m,'fetch',side_effect=self.fake),patch.object(m,'atomic_bytes',side_effect=AssertionError('unexpected write')):
            result=m.check_manager_update('nightly')
        self.assertEqual(result['status'],'available');self.assertEqual(result['commit'],self.commit)
        self.assertEqual(m.EXE.read_bytes(),self.old);self.assertFalse(m.EXE.with_name('owo.previous').exists())
    def test_nightly_check_rejects_concurrent_executable_change(self):
        def changing(url,limit):
            data=self.fake(url,limit)
            if '/contents/owo?' in url:m.EXE.write_bytes(self.new)
            return data
        with patch.object(m,'fetch',side_effect=changing):
            with self.assertRaisesRegex(RuntimeError,'changed during update check'):m.check_manager_update('nightly')
    def test_hash_mismatch(self):
        def corrupt(url,limit):
            d=json.loads(self.fake(url,limit))
            if 'content' in d: d['sha']='0'*40
            return json.dumps(d).encode()
        with patch.object(m,'fetch',side_effect=corrupt):
            with self.assertRaisesRegex(RuntimeError,'blob mismatch'): m.nightly_update()
        self.assertEqual(m.EXE.read_bytes(),self.old); self.assertFalse(m.EXE.with_name('owo.previous').exists())
    def test_downgrade_rejected(self):
        self.new=self.old.replace(f"VERSION = '{m.VERSION}'".encode(),b"VERSION = '2.4.0'",1)
        with patch.object(m,'fetch',side_effect=self.fake):
            with self.assertRaisesRegex(RuntimeError,'downgrade'): m.nightly_update()
        self.assertEqual(m.EXE.read_bytes(),self.old)
    def test_offline(self):
        with patch.object(m,'fetch',side_effect=OSError('offline')):
            with self.assertRaises(OSError): m.nightly_update()
        self.assertEqual(m.EXE.read_bytes(),self.old)
class LogDoctorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.store=self.root/'storage'; self.store.mkdir(); self.apps=self.root/'apps'; self.apps.mkdir(); self.exe=self.root/'.local/bin/owo'; self.exe.parent.mkdir(parents=True); self.exe.write_text('test')
        for k,v in {'H':self.root,'EXE':self.exe,'STATE':self.root/'state','CONFIG':self.root/'config.json','STORE':self.store,'MAN':self.root/'state/exports.json','APPS':self.apps,'ISOLATED':False,'BOX':'arch-apps','HOST':str(self.root/'no-helper')}.items():
            p=patch.object(m,k,v); p.start(); self.addCleanup(p.stop)
        p=patch.object(m,'shared_storage_path',return_value=('/var/mnt/Linux','')); p.start(); self.addCleanup(p.stop)
        m.persist_settings({'storage_uuid':'good','auto_update':False}); m.STATE.mkdir(); m.save({'packages':['htop'],'apps':[]}); (self.exe.parent/'pkg').symlink_to('owo')
    def test_log_operation(self):
        with patch.object(m.sys,'argv',['owo','install','htop','/secret/path']),patch.object(m,'main',return_value=None): m.logged_main()
        rows=[json.loads(x) for x in (m.STATE/'operations.jsonl').read_text().splitlines()]; self.assertEqual([x['event'] for x in rows],['start','complete']); self.assertEqual(rows[0]['targets'],['htop']); self.assertNotIn('/secret/path',str(rows))
    def test_failed_operation(self):
        with patch.object(m.sys,'argv',['owo','update']),patch.object(m,'main',side_effect=RuntimeError('private')):
            with self.assertRaises(RuntimeError): m.logged_main()
        rows=(m.STATE/'operations.jsonl').read_text(); self.assertIn('failed',rows); self.assertNotIn('private',rows)
    def test_rotation(self):
        with patch.object(m,'LOG_LIMIT',1): m.operation_event('install','start'); m.operation_event('install','complete')
        self.assertTrue((m.STATE/'operations.jsonl.1').is_file()); self.assertTrue((m.STATE/'operations.jsonl').is_file())
    def test_missing_drive_no_repair(self):
        with patch.object(m,'mount_info',return_value={'uuid':'wrong','options':'rw'}),patch.object(m,'call',return_value='wrong /Containers/storage ext4 rw'),patch.object(m,'box') as box,patch.object(m,'sync') as sync:
            with self.assertRaises(RuntimeError): m.doctor(['--repair'])
        box.assert_not_called(); sync.assert_not_called()

    def test_root_only_helper_does_not_hide_restore_timer(self):
        from types import SimpleNamespace
        from contextlib import redirect_stdout
        import io
        output=io.StringIO()
        def call(*args,**kwargs): return 'good /Containers/storage ext4 rw' if args[0]=='findmnt' else 'running'
        def systemctl(args,**kwargs):
            if args[1]=='show': return SimpleNamespace(returncode=0,stdout='loaded\n')
            if args[1]=='is-active': return SimpleNamespace(returncode=0,stdout='active\n')
            raise AssertionError('unexpected systemctl call')
        with patch.object(m,'mount_info',return_value={'uuid':'good','options':'rw'}), \
             patch.object(m,'call',side_effect=call),patch.object(m,'capture',return_value='ok'), \
             patch.object(m,'local_packages',return_value={'htop'}),patch.object(m.sp,'run',side_effect=systemctl), \
             redirect_stdout(output):
            m.doctor([])
        self.assertIn('Native host restore timer: active',output.getvalue())
    def test_corrupt_registry_no_repair(self):
        m.MAN.write_text('{bad')
        with patch.object(m,'call') as call:
            with self.assertRaises(RuntimeError): m.doctor(['--repair'])
        call.assert_not_called()
    def test_check_no_sync_or_start(self):
        def call(*args,**kwargs): return 'good /Containers/storage ext4 rw' if args[0]=='findmnt' else 'running'
        with patch.object(m,'mount_info',return_value={'uuid':'good','options':'rw'}),patch.object(m,'call',side_effect=call),patch.object(m,'capture',return_value='ok'),patch.object(m,'local_packages',return_value={'htop'}),patch.object(m,'box') as box,patch.object(m,'sync') as sync: m.doctor([])
        box.assert_not_called(); sync.assert_not_called(); self.assertFalse((m.STATE/'exports.json.doctor-backup').exists())
    def test_optional_alias_warning_is_not_fatal(self):
        with patch.object(m,'mount_info',return_value={'uuid':'good','options':'rw'}),patch.object(m,'call',side_effect=['good /Containers/storage ext4 rw','running']),patch.object(m,'capture',return_value='ok'),patch.object(m,'local_packages',return_value={'htop'}),patch.object(m,'shared_storage_path',return_value=('/var/mnt/Linux','missing alias')):
            m.doctor([])
    def test_unverified_shared_storage_is_fatal(self):
        with patch.object(m,'mount_info',return_value={'uuid':'good','options':'rw'}),patch.object(m,'call',side_effect=['good /Containers/storage ext4 rw','running']),patch.object(m,'capture',return_value='ok'),patch.object(m,'local_packages',return_value={'htop'}),patch.object(m,'shared_storage_path',side_effect=RuntimeError('no matching storage')):
            with self.assertRaisesRegex(RuntimeError,'Shared storage path'): m.doctor([])
    def test_repair_existing_container_and_exports(self):
        (self.exe.parent/'pkg').unlink()
        with patch.object(m,'mount_info',return_value={'uuid':'good','options':'rw'}),patch.object(m,'call',side_effect=['good /Containers/storage ext4 rw','exited','running']),patch.object(m,'capture',return_value='ok'),patch.object(m,'local_packages',return_value={'htop'}),patch.object(m,'box') as box,patch.object(m,'sync') as sync: m.doctor(['--repair'])
        box.assert_called_once_with('true'); sync.assert_called_once(); self.assertTrue((m.STATE/'exports.json.doctor-backup').is_file()); self.assertEqual((self.exe.parent/'pkg').resolve(),self.exe)
    def test_missing_tracked_package_reported_not_reinstalled(self):
        with patch.object(m,'mount_info',return_value={'uuid':'good','options':'rw'}),patch.object(m,'call',side_effect=['good /Containers/storage ext4 rw','running']),patch.object(m,'capture',return_value='ok'),patch.object(m,'local_packages',return_value=set()),patch.object(m,'box') as box,patch.object(m,'sync'):
            with self.assertRaisesRegex(RuntimeError,'Tracked packages'): m.doctor(['--repair'])
        box.assert_not_called()
if __name__=='__main__': unittest.main()
