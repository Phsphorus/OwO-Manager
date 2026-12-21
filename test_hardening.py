import importlib.machinery, importlib.util, tempfile, unittest
from pathlib import Path
from unittest.mock import patch, call
loader=importlib.machinery.SourceFileLoader('owo_hardening_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

class HardeningTests(unittest.TestCase):
    def test_no_removal_hook_retains_configured_dirs(self):
        d='/var/tmp/owo-hook.abcdefgh'
        with patch.object(m,'capture',return_value='/etc/pacman.d/hooks/\n/custom/hooks/\n'),patch.object(m,'rootbox',side_effect=['present','present',d,None,None]) as root,patch.object(m,'box') as box:
            m.guarded_pacman('-Su','--needed','--','htop')
        box.assert_called_once_with('sudo','pacman','--hookdir','/etc/pacman.d/hooks/','--hookdir','/custom/hooks/','--hookdir',d,'-Su','--needed','--','htop')
        self.assertIn('Operation = Remove',m.NO_REMOVE_HOOK)
        self.assertIn('When = PreTransaction',m.NO_REMOVE_HOOK)
        self.assertIn('AbortOnFail',m.NO_REMOVE_HOOK)
        root.assert_called_with('rm','-rf','--',d)
    def test_hook_failure_aborts_and_cleans(self):
        d='/var/tmp/owo-hook.abcdefgh'
        with patch.object(m,'capture',return_value=''),patch.object(m,'rootbox',side_effect=['absent',d,None,None]) as root,patch.object(m,'box',side_effect=RuntimeError('transaction aborted')):
            with self.assertRaisesRegex(RuntimeError,'aborted'): m.guarded_pacman('-Su')
        root.assert_called_with('rm','-rf','--',d)
    def test_missing_default_hook_dir_is_not_passed_explicitly(self):
        d='/var/tmp/owo-hook.abcdefgh'
        with patch.object(m,'capture',return_value='/etc/pacman.d/hooks/\n/custom/hooks/\n'),patch.object(m,'rootbox',side_effect=['absent','present',d,None,None]),patch.object(m,'box') as box:
            m.guarded_pacman('-Su','--needed','--','figlet')
        box.assert_called_once_with('sudo','pacman','--hookdir','/custom/hooks/','--hookdir',d,'-Su','--needed','--','figlet')
    def test_missing_custom_hook_dir_fails_closed(self):
        with patch.object(m,'capture',return_value='/custom/hooks/\n'),patch.object(m,'rootbox',return_value='absent'),patch.object(m,'box') as box:
            with self.assertRaisesRegex(RuntimeError,'Configured pacman hook directory is unavailable'): m.guarded_pacman('-Su')
        box.assert_not_called()
    def test_invalid_default_hook_dir_fails_closed(self):
        with patch.object(m,'capture',return_value='/etc/pacman.d/hooks/\n'),patch.object(m,'rootbox',return_value='invalid'),patch.object(m,'box') as box:
            with self.assertRaisesRegex(RuntimeError,'Configured pacman hook directory is unavailable'): m.guarded_pacman('-Su')
        box.assert_not_called()
    def test_guard_refuses_remove_command(self):
        with patch.object(m,'box') as box:
            with self.assertRaises(RuntimeError): m.guarded_pacman('-R','htop')
            box.assert_not_called()
    def test_aur_declined_before_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            def fake(*args,**kw):
                if args[0]=='git' and 'clone' in args:
                    p=args[-1]; p.mkdir(); (p/'PKGBUILD').write_text('pkgname=foo\n')
                else: return 'a'*40
            with patch.object(m,'STATE',Path(tmp)),patch.object(m,'validate_aur_request',return_value={'foo':'foo'}),patch.object(m.shutil,'which',return_value='/usr/bin/git'),patch.object(m.sys.stdin,'isatty',return_value=True),patch.object(m,'call',side_effect=fake),patch('builtins.input',return_value='n'),patch.object(m,'box') as box,patch.object(m,'start_record') as journal:
                with self.assertRaisesRegex(RuntimeError,'no package mutation'):
                    with m.approved_aur_recipes(['aur:foo']): self.fail('Declined recipe approved')
                box.assert_not_called(); journal.assert_not_called()
    def test_provenance_does_not_relabel_unchanged_package(self):
        data={'origins':{'foo':{'kind':'aur','version':'1'}}}
        with patch.object(m,'package_versions',return_value={'foo':'1','bar':'2','baz':'3'}):
            m.record_package_origins(data,['foo','bar','baz'],'repository',prior={'foo':'1','bar':'2'})
        self.assertEqual(data['origins']['foo']['kind'],'aur')
        self.assertNotIn('bar',data['origins'])
        self.assertEqual(data['origins']['baz']['kind'],'repository')
    def test_aur_provenance_records_commit(self):
        data={}
        with patch.object(m,'package_versions',return_value={'foo':'1'}):
            m.record_package_origins(data,['foo'],'aur','foo-git','a'*40)
        self.assertEqual(data['origins']['foo'],{'kind':'aur','version':'1','source':'foo-git','commit':'a'*40})
if __name__=='__main__': unittest.main()
