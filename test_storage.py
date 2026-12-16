# SPDX-License-Identifier: Apache-2.0
import importlib.machinery, importlib.util, os, subprocess, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
loader=importlib.machinery.SourceFileLoader('owo_storage_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

class SharedStorageTests(unittest.TestCase):
    def setUp(self):
        for key,value in {'STORAGE_ROOT':Path('/mnt/Linux'),'ISOLATED':False,'UUID':'expected'}.items():
            p=patch.object(m,key,value); p.start(); self.addCleanup(p.stop)
        p=patch.object(m,'storage_identity',return_value=('/var/mnt/Linux','7:42')); self.identity=p.start(); self.addCleanup(p.stop)
    def test_existing_alias(self):
        with patch.object(m,'container_storage_probe',return_value='match'),patch.object(m,'rootbox') as root:
            self.assertEqual(m.shared_storage_path(True),('/var/mnt/Linux','')); root.assert_not_called()
    def test_missing_alias_readonly_check(self):
        with patch.object(m,'container_storage_probe',side_effect=['match','missing']),patch.object(m,'rootbox') as root:
            path,note=m.shared_storage_path(); self.assertEqual(path,'/var/mnt/Linux'); self.assertIn('missing',note); root.assert_not_called()
    def test_repair_alias(self):
        with patch.object(m,'container_storage_probe',side_effect=['match','missing','match']),patch.object(m,'rootbox') as root:
            self.assertEqual(m.shared_storage_path(True),('/var/mnt/Linux','')); root.assert_called_once_with('/bin/sh','-ec',m.LEGACY_ALIAS_SCRIPT)
    def test_conflict_is_not_overwritten(self):
        with patch.object(m,'container_storage_probe',side_effect=['match','conflict']),patch.object(m,'rootbox') as root:
            self.assertIn('conflicts',m.shared_storage_path(True)[1]); root.assert_not_called()
    def test_failed_repair_keeps_canonical(self):
        with patch.object(m,'container_storage_probe',side_effect=['match','missing','missing']),patch.object(m,'rootbox',side_effect=subprocess.CalledProcessError(1,'ln')):
            path,note=m.shared_storage_path(True); self.assertEqual(path,'/var/mnt/Linux'); self.assertIn('missing',note)
    def test_no_matching_storage(self):
        with patch.object(m,'container_storage_probe',return_value='conflict'),patch.object(m,'rootbox') as root:
            with self.assertRaisesRegex(RuntimeError,'No matching writable'): m.shared_storage_path(True)
            root.assert_not_called()
    def test_custom_path_never_creates_alias(self):
        self.identity.return_value=('/custom/data/OwO','7:42')
        with patch.object(m,'ISOLATED',True),patch.object(m,'STORAGE_ROOT',Path('/custom/data/OwO')),patch.object(m,'container_storage_probe',return_value='match'),patch.object(m,'rootbox') as root:
            self.assertEqual(m.shared_storage_path(True),('/custom/data/OwO','')); root.assert_not_called()
    def test_probe_requires_exact_identity_and_user(self):
        for output,expected in [('7:42\n','match'),('8:42\n','conflict'),('7:43\n','conflict'),('missing\n','missing'),('inaccessible\n','conflict')]:
            with self.subTest(output=output),patch.object(m.sp,'run',return_value=SimpleNamespace(returncode=0,stdout=output,stderr='')) as run:
                self.assertEqual(m.container_storage_probe('/custom/data','7:42'),expected)
                self.assertEqual(run.call_args.args[0][:5],['podman','exec','--user',f'{os.getuid()}:{os.getgid()}',m.BOX])
    def test_probe_failure_not_treated_as_missing(self):
        with patch.object(m.sp,'run',return_value=SimpleNamespace(returncode=125,stdout='',stderr='container error')):
            with self.assertRaisesRegex(RuntimeError,'Cannot inspect'): m.container_storage_probe('/mnt/Linux','7:42')
    def test_alias_script_syntax_and_non_overwrite(self):
        subprocess.run(['/bin/sh','-n','-c',m.LEGACY_ALIAS_SCRIPT],check=True)
        self.assertIn('ln -sT --',m.LEGACY_ALIAS_SCRIPT); self.assertIn('= overlay',m.LEGACY_ALIAS_SCRIPT)
        self.assertNotIn('ln -sf',m.LEGACY_ALIAS_SCRIPT)

if __name__=='__main__': unittest.main()
