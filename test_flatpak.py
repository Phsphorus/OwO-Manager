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
    def info(self,path):
        return {'uuid':'host' if path in (self.system,Path('/var')) else 'offload','options':'rw,relatime'}
    def test_verified_destinations(self):
        with patch.object(m,'mount_info',side_effect=self.info):
            self.assertEqual(m.flatpak_destination(self.data),'--user')
            self.assertEqual(m.flatpak_destination(self.data,True),'--system')
    def test_local_user_directory_rejected(self):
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
        with patch.object(m,'settings',return_value=self.data),patch.object(m.shutil,'which',return_value='/usr/bin/flatpak'),patch.object(m,'mount_info',side_effect=self.info),patch.object(m,'call',return_value='flathub\\n') as run:
            # Real Flatpak prints one remote name per line.
            run.return_value='flathub\n'
            m.flatpak_command(['setup'])
            self.assertEqual(run.call_args_list[-2:],[call('flatpak','remote-modify','--user','--title=OwOffload','flathub'),call('sudo','flatpak','remote-modify','--system','--title=Host','flathub')])
            m.flatpak_command(['install','org.videolan.VLC'])
            run.assert_called_with('flatpak','install','--user','flathub','org.videolan.VLC')
            m.flatpak_command(['install','-C:','org.videolan.VLC'])
            run.assert_called_with('flatpak','install','--system','flathub','org.videolan.VLC')
    def test_bad_app_id_rejected(self):
        with patch.object(m,'settings',return_value=self.data),patch.object(m.shutil,'which',return_value='/usr/bin/flatpak'),patch.object(m,'call') as run:
            with self.assertRaises(RuntimeError): m.flatpak_command(['install','--system'])
            run.assert_not_called()

if __name__=='__main__': unittest.main()
