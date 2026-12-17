# SPDX-License-Identifier: Apache-2.0
import importlib.machinery, importlib.util, tempfile, unittest
from pathlib import Path
from unittest.mock import patch, call
loader=importlib.machinery.SourceFileLoader('owo_flatpak_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

class FlatpakTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'chosen'; self.root.mkdir()
        self.expected=self.root/'Flatpak'; self.expected.mkdir()
        self.user=Path(self.tmp.name)/'user'; self.user.symlink_to(self.expected,target_is_directory=True)
        self.system=Path(self.tmp.name)/'system'; self.system.mkdir()
        self.data={'storage_uuid':'offload','storage_root':str(self.root)}
        p=patch.object(m,'flatpak_paths',return_value=(self.user,self.system)); p.start(); self.addCleanup(p.stop)
        for k in ('activate_storage','storage_preflight'):
            p=patch.object(m,k); p.start(); self.addCleanup(p.stop)
    def info(self,path):
        return {'uuid':'host' if path in (self.system,Path('/var')) else 'offload','target':'/var' if path in (self.system,Path('/var')) else str(self.root),'options':'rw,relatime'}
    def test_verified_destinations(self):
        with patch.object(m,'mount_info',side_effect=self.info):
            self.assertEqual(m.flatpak_destination(self.data),'--user')
            self.assertEqual(m.flatpak_destination(self.data,True),'--system')
    def steamos_info(self,path):
        if path==self.system:
            return {'uuid':'home-uuid','target':str(self.system),'fsroot':'/.steamos/offload/var/lib/flatpak','fstype':'ext4','options':'rw,relatime'}
        if path==Path('/home'):
            return {'uuid':'home-uuid','target':'/home','fsroot':'/','fstype':'ext4','options':'rw,relatime'}
        if path==Path('/var'):
            return {'uuid':'var-uuid','target':'/var','fsroot':'/','fstype':'ext4','options':'rw,relatime'}
        return self.info(path)
    def test_steamos_native_home_bind(self):
        with patch.object(m,'mount_info',side_effect=self.steamos_info):
            self.assertEqual(m.flatpak_destination(self.data,True),'--system')
    def test_steamos_native_home_bind_wrong_source_rejected(self):
        for field,value in [('uuid','external-uuid'),('fsroot','/OwO/Flatpak'),('options','ro'),('fstype','ntfs3')]:
            def info(path):
                row=self.steamos_info(path)
                if path==self.system: row[field]=value
                return row
            with self.subTest(field=field),patch.object(m,'mount_info',side_effect=info):
                with self.assertRaisesRegex(RuntimeError,'Cannot verify native Host'):
                    m.flatpak_destination(self.data,True)

        self.user.unlink(); self.user.mkdir()
        with patch.object(m,'mount_info',side_effect=self.info):
            with self.assertRaisesRegex(RuntimeError,'not mounted'):
                m.flatpak_destination(self.data)
    def test_missing_storage_rejected(self):
        self.expected.rmdir()
        with self.assertRaisesRegex(RuntimeError,'no local fallback'):
            m.flatpak_destination(self.data)
    def test_wrong_uuid_rejected(self):
        with patch.object(m,'mount_info',return_value={'uuid':'wrong','options':'rw'}):
            with self.assertRaisesRegex(RuntimeError,'unavailable'):
                m.flatpak_destination(self.data)
    def test_host_works_without_offload(self):
        self.expected.rmdir()
        with patch.object(m,'mount_info',side_effect=self.info):
            self.assertEqual(m.flatpak_destination(self.data,True),'--system')
    def test_labels_and_install_routing(self):
        with patch.object(m,'settings',return_value=self.data),patch.object(m,'persist_settings'),patch.object(m.shutil,'which',return_value='/usr/bin/flatpak'),patch.object(m,'mount_info',side_effect=self.info),patch.object(m,'call',return_value='flathub\\n') as run:
            # Real Flatpak prints one remote name per line.
            run.return_value='flathub\n'
            m.flatpak_command(['setup'])
            self.assertEqual(run.call_args_list[-2:],[call('sudo','flatpak','remote-modify','--system','--title=Host','flathub'),call('flatpak','remote-modify','--user','--title=OwOffload','flathub')])
            m.flatpak_command(['install','org.videolan.VLC'])
            run.assert_called_with('flatpak','install','--user','flathub','org.videolan.VLC')
            for flag in ('--host','-C:'):
                m.flatpak_command(['install',flag,'org.videolan.VLC'])
                run.assert_called_with('flatpak','install','--system','flathub','org.videolan.VLC')
            m.flatpak_command(['install','--offload','org.videolan.VLC'])
            run.assert_called_with('flatpak','install','--user','flathub','org.videolan.VLC')
    def test_bad_app_id_rejected(self):
        with patch.object(m,'settings',return_value=self.data),patch.object(m.shutil,'which',return_value='/usr/bin/flatpak'),patch.object(m,'call') as run:
            with self.assertRaises(RuntimeError): m.flatpak_command(['install','--system'])
            run.assert_not_called()

    def test_conflicting_destinations(self):
        with self.assertRaisesRegex(RuntimeError,'Choose either'):
            m.destination_args(['--host','--offload','vlc'])
        self.assertEqual(m.destination_args(['--host','vlc']),(True,['vlc']))
        self.assertEqual(m.destination_args(['-C:','vlc']),(True,['vlc']))
        self.assertEqual(m.destination_args(['--offload','vlc']),(False,['vlc']))
    def test_no_fallback_on_install(self):
        self.expected.rmdir()
        with patch.object(m,'settings',return_value=self.data),patch.object(m.shutil,'which',return_value='/usr/bin/flatpak'),patch.object(m,'call') as run:
            with self.assertRaisesRegex(RuntimeError,'no local fallback'): m.flatpak_command(['install','org.videolan.VLC'])
            run.assert_not_called()
    def test_new_mount_units(self):
        with patch.object(m,'call',return_value='home-test-.local-share-flatpak.mount\n'):
            auto,unit,units=m.flatpak_units(self.expected,self.user,'offload')
        self.assertEqual(auto,unit.removesuffix('.mount')+'.automount')
        self.assertIn('Options=bind',units[unit])
        self.assertIn('UUID=offload',next(v for k,v in units.items() if k.endswith('.service')))
        compile(m.ROOT_FLATPAK_SETUP,'flatpak-root-setup','exec')
        self.assertNotIn('/etc/fstab',m.ROOT_FLATPAK_SETUP)
    def test_populated_local_repository_is_not_migrated(self):
        self.user.unlink(); self.user.mkdir(); (self.user/'keep').write_text('original')
        d=dict(self.data,storage_mode='isolated',image_backed=False)
        with patch.object(m,'source_guard'),patch.object(m,'mount_info',return_value={'uuid':'offload','options':'rw'}),patch.object(m,'call') as run:
            with self.assertRaisesRegex(RuntimeError,'migration must be explicit'): m.provision_flatpak(d)
        self.assertEqual((self.user/'keep').read_text(),'original')
        run.assert_not_called()

if __name__=='__main__': unittest.main()
