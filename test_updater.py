import hashlib, importlib.machinery, importlib.util, json, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
loader=importlib.machinery.SourceFileLoader('owo_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)
class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        p=Path(self.tmp.name); exe=p/'owo'; exe.write_bytes(Path(__file__).with_name('owo').read_bytes())
        self.old=exe.read_bytes(); major,minor,patch_no=m.semver(m.VERSION); self.next_version=f'{major}.{minor}.{patch_no+1}'; self.new=self.old.replace(f"VERSION = '{m.VERSION}'".encode(),f"VERSION = '{self.next_version}'".encode(),1)
        self.release={'tag_name':'v'+self.next_version,'draft':False,'prerelease':False,'assets':[{'name':'owo','state':'uploaded','size':len(self.new),'digest':'sha256:'+hashlib.sha256(self.new).hexdigest(),'browser_download_url':'https://github.com/Phsphorus/OwO-Manager/releases/download/v'+self.next_version+'/owo'}]}
        for k,v in {'EXE':exe,'STATE':p/'state','CONFIG':p/'config.json','__file__':str(exe)}.items():
            pt=patch.object(m,k,v); pt.start(); self.addCleanup(pt.stop)
    def fake(self,url,limit): return json.dumps(self.release).encode() if 'api.github.com' in url else self.new
    def test_default_on(self): self.assertTrue(m.settings()['auto_update'])
    def test_developer_mode(self):
        m.configure(['auto-update','off'])
        with patch.object(m,'fetch') as f: self.assertFalse(m.update_manager()); f.assert_not_called()
        self.assertEqual(m.EXE.read_bytes(),self.old)
    def test_success_and_throttle(self):
        with patch.object(m,'fetch',side_effect=self.fake) as f:
            self.assertTrue(m.update_manager()); self.assertFalse(m.update_manager()); self.assertEqual(f.call_count,2)
        self.assertEqual(m.EXE.read_bytes(),self.new); self.assertEqual(m.EXE.with_name('owo.previous').read_bytes(),self.old)
    def test_manual_while_off(self):
        m.configure(['auto-update','off'])
        with patch.object(m,'fetch',side_effect=self.fake): self.assertTrue(m.update_manager(manual=True))
        self.assertFalse(m.settings()['auto_update'])
    def test_bad_hash(self):
        self.release['assets'][0]['digest']='sha256:'+'0'*64
        with patch.object(m,'fetch',side_effect=self.fake): self.assertFalse(m.update_manager())
        self.assertEqual(m.EXE.read_bytes(),self.old)
    def test_check_only_validates_stable_without_writing_or_installing(self):
        with patch.object(m,'fetch',side_effect=self.fake),patch.object(m,'atomic_bytes',side_effect=AssertionError('unexpected write')):
            result=m.check_manager_update('stable')
        self.assertEqual(result['status'],'available');self.assertFalse(result['installed'])
        self.assertEqual(m.EXE.read_bytes(),self.old);self.assertFalse(m.STATE.exists())
    def test_check_only_rejects_bad_digest_without_changes(self):
        self.release['assets'][0]['digest']='sha256:'+'0'*64
        with patch.object(m,'fetch',side_effect=self.fake):
            with self.assertRaisesRegex(RuntimeError,'SHA-256 mismatch'):m.check_manager_update('stable')
        self.assertEqual(m.EXE.read_bytes(),self.old);self.assertFalse(m.STATE.exists())
    def test_update_check_does_not_write_operation_log(self):
        with patch.object(m.sys,'argv',['owo','self-update','check','nightly']),patch.object(m,'main',return_value=None),patch.object(m,'operation_event') as event:
            m.logged_main()
        event.assert_not_called()
    def test_no_downgrade(self):
        self.release['tag_name']='v2.2.0'
        with patch.object(m,'fetch',side_effect=self.fake) as f: self.assertFalse(m.update_manager()); self.assertEqual(f.call_count,1)
    def test_offline(self):
        with patch.object(m,'fetch',side_effect=OSError('offline')): self.assertFalse(m.update_manager())
        self.assertEqual(m.EXE.read_bytes(),self.old)
    def test_bad_version(self):
        with self.assertRaises(RuntimeError): m.validate_asset(self.new,'2.6.6','sha256:'+hashlib.sha256(self.new).hexdigest())
    def test_prerelease(self):
        self.release['prerelease']=True
        with patch.object(m,'fetch',side_effect=self.fake): self.assertFalse(m.update_manager())
        self.assertEqual(m.EXE.read_bytes(),self.old)
    def test_same_version_stable_manual_migration(self):
        self.new=self.old+b'\n# stable asset\n'
        self.release['tag_name']='v'+m.VERSION
        self.release['assets'][0].update(size=len(self.new),digest='sha256:'+hashlib.sha256(self.new).hexdigest(),browser_download_url='https://github.com/Phsphorus/OwO-Manager/releases/download/v'+m.VERSION+'/owo')
        with patch.object(m,'fetch',side_effect=self.fake):
            self.assertFalse(m.update_manager())
            self.assertTrue(m.update_manager(manual=True))
        self.assertEqual(m.EXE.read_bytes(),self.new)
    def test_verified_rollback(self):
        self.new=self.old+b'\n# different same version\n'
        m.STATE.mkdir(parents=True)
        m.install_manager_content(self.new)
        with patch.object(m.sys.stdin,'isatty',return_value=True),patch('builtins.input',return_value='y'):
            m.manager_rollback([])
        self.assertEqual(m.EXE.read_bytes(),self.old)
        self.assertEqual(m.EXE.with_name('owo.previous').read_bytes(),self.new)
    def test_rollback_rejects_tampered_backup(self):
        m.STATE.mkdir(parents=True)
        m.install_manager_content(self.new)
        m.EXE.with_name('owo.previous').write_bytes(self.old+b'\n# tampered\n')
        with self.assertRaisesRegex(RuntimeError,'digest or version'):
            m.manager_rollback([])
        self.assertEqual(m.EXE.read_bytes(),self.new)
if __name__=='__main__': unittest.main()

