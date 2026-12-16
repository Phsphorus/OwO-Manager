# SPDX-License-Identifier: Apache-2.0
import importlib.machinery, importlib.util, json, os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
loader=importlib.machinery.SourceFileLoader('owo_setup_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)
class SetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.drive=self.root/'drive with spaces'; self.drive.mkdir()
        self.info={'target':str(self.drive),'uuid':'1234abcd','fstype':'ext4','options':'rw,relatime'}
        for k,v in {'H':self.root,'CONFIG':self.root/'config/config.json','STATE':self.root/'state','MAN':self.root/'state/exports.json','ISOLATED':False,'STORAGE_ROOT':Path('/mnt/Linux'),'UUID':None,'STORE':self.root/'default-storage','PORTABLE':Path('/mnt/Linux/Applications/pkg-managed'),'BOX':'arch-apps','BIN':self.root/'legacy-bin','MARK':'# pkg-managed arch-apps\n'}.items():
            p=patch.object(m,k,v); p.start(); self.addCleanup(p.stop)
        p=patch.dict(os.environ,{},clear=False); p.start(); self.addCleanup(p.stop)
    def test_native_setup_preserves_existing_files(self):
        (self.drive/'keep').write_text('original')
        with patch.object(m,'mount_info',return_value=self.info):
            d=m.prepare_storage(str(self.drive/'db/Linux'),{'auto_update':False})
        self.assertEqual((self.drive/'keep').read_text(),'original')
        self.assertEqual(d['storage_root'],str(self.drive/'db/Linux/OwO'))
        self.assertEqual(d['storage_uuid'],'1234abcd'); self.assertFalse(d['auto_update'])
        self.assertFalse(d['image_backed']); self.assertFalse(d['initialized'])
        self.assertEqual(m.settings()['offload_path'],str(self.drive/'db/Linux'))
    def test_existing_directory_is_never_adopted(self):
        (self.drive/'OwO').mkdir(); (self.drive/'OwO/keep').write_text('original')
        with patch.object(m,'mount_info',return_value=self.info):
            with self.assertRaises(FileExistsError): m.prepare_storage(str(self.drive),{})
        self.assertEqual((self.drive/'OwO/keep').read_text(),'original')
        self.assertFalse(m.CONFIG.exists())
    def test_read_only_rejected(self):
        with patch.object(m,'mount_info',return_value=dict(self.info,options='ro')):
            with self.assertRaises(RuntimeError): m.prepare_storage(str(self.drive),{})
        self.assertFalse((self.drive/'OwO').exists())
    def test_root_fs_rejected(self):
        with patch.object(m,'mount_info',return_value=dict(self.info,target='/')):
            with self.assertRaises(RuntimeError): m.prepare_storage(str(self.drive),{})
    def test_missing_disk_rejected(self):
        with patch.object(m,'mount_info',return_value=dict(self.info,uuid='another')):
            with self.assertRaises(RuntimeError): m.source_guard({'source_mount':str(self.drive),'source_uuid':'1234abcd'})
    def test_unsupported_filesystem_rejected(self):
        with patch.object(m,'mount_info',return_value=dict(self.info,fstype='vfat')):
            with self.assertRaises(RuntimeError): m.prepare_storage(str(self.drive),{})
    def test_ntfs_uses_image_and_sudo_mount_setup(self):
        info=dict(self.info,fstype='ntfs3')
        with patch.object(m.shutil,'which',return_value='/mock/program'),patch.object(m,'mount_info',return_value=info),patch.object(m,'allocate_image',return_value='image-uuid') as alloc,patch.object(m,'image_units',return_value=('auto',{'unit':'text'})),patch.object(m,'call') as call:
            d=m.prepare_storage(str(self.drive),{})
        alloc.assert_called_once_with(self.drive/'OwO/Software.img'); self.assertEqual(d['storage_uuid'],'image-uuid'); self.assertTrue(d['image_backed'])
        self.assertEqual(call.call_args.args[:4],('sudo','/usr/bin/python3','-I','-c'))
    def test_unit_content_and_no_fstab_edit(self):
        with patch.object(m,'call',return_value='var-mnt-owo-test.mount\n'):
            name,units=m.image_units(self.drive/'OwO/Software.img',Path('/var/mnt/owo-test'),self.info)
        self.assertEqual(name,'var-mnt-owo-test.automount'); self.assertIn('Options=loop,rw,nosuid,nodev',units['var-mnt-owo-test.mount'])
        self.assertIn('What='+str(self.drive/'OwO/Software.img'),units['var-mnt-owo-test.mount'])
        self.assertIn('UUID=1234abcd',next(v for k,v in units.items() if k.endswith('.service')))
        compile(m.ROOT_SETUP,'root-setup','exec'); self.assertNotIn('/etc/fstab',m.ROOT_SETUP)
    def test_existing_legacy_config_never_prompts(self):
        m.persist_settings({'storage_uuid':'legacy','auto_update':False})
        with patch.object(m,'guard') as guard,patch('builtins.input') as prompt:
            m.setup_if_needed()
        guard.assert_called_once(); prompt.assert_not_called(); self.assertEqual(m.UUID,'legacy'); self.assertFalse(m.ISOLATED)
    def test_isolated_graphroot_never_changes_default_config(self):
        default=self.root/'.config/containers/storage.conf'; default.parent.mkdir(parents=True); default.write_text('keep')
        d={'storage_mode':'isolated','storage_root':str(self.drive/'OwO'),'storage_uuid':'1234abcd'}
        m.activate_storage(d)
        self.assertEqual(default.read_text(),'keep'); self.assertEqual(m.BOX,'owo-arch')
        self.assertEqual(m.STORE,self.drive/'OwO/Containers/storage'); self.assertEqual(os.environ['CONTAINERS_STORAGE_CONF'],str(m.CONFIG.parent/'storage.conf'))
        self.assertIn('graphroot = ',(m.CONFIG.parent/'storage.conf').read_text())
    def test_first_run_retry_does_not_ask_again(self):
        d={'storage_mode':'isolated','storage_root':str(self.drive/'OwO'),'storage_uuid':'1234abcd','auto_update':False,'initialized':False}
        m.persist_settings(d)
        with patch.object(m,'guard'),patch.object(m.sp,'run') as run,patch.object(m,'box'),patch('builtins.input') as prompt:
            run.return_value.returncode=0; m.setup_if_needed()
        prompt.assert_not_called(); self.assertTrue(m.settings()['initialized']); self.assertFalse(m.settings()['auto_update'])
    def test_no_default_graphroot_fallback(self):
        root=self.drive/'OwO'; root.mkdir(); d={'storage_mode':'isolated','storage_root':str(root),'storage_uuid':'1234abcd','source_uuid':'1234abcd','source_mount':str(self.drive),'image_backed':False}
        m.activate_storage(d)
        with patch.object(m,'mount_info',return_value=self.info),patch.object(m,'call',return_value=str(self.root/'default-storage')):
            with self.assertRaisesRegex(RuntimeError,'graph root mismatch'): m.isolated_guard(d)
if __name__=='__main__': unittest.main()
