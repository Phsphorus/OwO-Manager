import contextlib, importlib.machinery, importlib.util, io, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
loader=importlib.machinery.SourceFileLoader('owo_aur_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

class AurTests(unittest.TestCase):
    def row(self,name,**extra):
        return dict({'Name':name,'PackageBase':name,'Version':'1-1','Description':'Example','Maintainer':'maintainer','OutOfDate':None},**extra)
    def test_rank_exact_then_variants(self):
        rows=[self.row('foo-extra'),self.row('foo-git'),self.row('foo'),self.row('unrelated')]
        with patch.object(m,'aur_rpc',return_value=rows):
            self.assertEqual([x['name'] for x in m.aur_matches('foo')],['foo','foo-git','foo-extra'])
    def test_invalid_names_and_control_chars(self):
        rows=[self.row('foo-evil;rm'),self.row('foo-git',Description='x\x1b[31m\nabc')]
        with patch.object(m,'aur_rpc',return_value=rows):
            result=m.aur_matches('foo')
        self.assertEqual(len(result),1); self.assertNotIn('\x1b',result[0]['description']); self.assertNotIn('\n',result[0]['description'])
    def test_only_missing_targets_suggest(self):
        with patch.object(m,'show_aur_matches') as show:
            m.suggest_missing_aur({'status':'blocked','missing':['foo']},['foo'])
            m.suggest_missing_aur({'status':'missing','missing':['other']},['foo'])
            show.assert_not_called()
            m.suggest_missing_aur({'status':'missing','missing':['foo']},['foo'])
            show.assert_called_once_with('foo')
    def test_aur_network_error_does_not_override_missing(self):
        with patch.object(m,'show_aur_matches',side_effect=OSError('offline')):
            m.suggest_missing_aur({'status':'missing','missing':['foo']},['foo'])
    def test_explicit_missing_aur_rejected(self):
        with patch.object(m,'aur_rpc',return_value=[]),patch.object(m,'suggest_missing_aur') as suggest:
            with self.assertRaisesRegex(RuntimeError,'no package mutation'):
                m.validate_aur_request(['aur:foo'])
            suggest.assert_called_once()
    def test_exact_aur_preflight(self):
        with patch.object(m,'aur_rpc',return_value=[self.row('foo')]) as lookup:
            m.validate_aur_request(['aur:foo'])
            lookup.assert_called_once_with('info','foo')
    def test_split_aur_returns_exact_recipe_base(self):
        with patch.object(m,'aur_rpc',return_value=[self.row('foo',PackageBase='bar')]):
            self.assertEqual(m.validate_aur_request(['aur:foo']),{'foo':'bar'})
    def test_invalid_recipe_base_is_rejected(self):
        for base in ('../evil','bad/name','','bad;command'):
            with self.subTest(base=base),patch.object(m,'aur_rpc',return_value=[self.row('foo',PackageBase=base)]):
                with self.assertRaisesRegex(RuntimeError,'invalid package base'):m.validate_aur_request(['aur:foo'])
    def test_aur_prefix_is_case_insensitive_but_package_name_is_not_changed(self):
        self.assertEqual(m.normalize_aur_arguments(['AUR:Notepad++','Aur:otepad++','aur:foo','normal']),['aur:Notepad++','aur:otepad++','aur:foo','normal'])
    def test_suggestions_provide_exact_quoted_split_package_command(self):
        row={'name':'notepad++','base':'notepadpp','version':'1-1','description':'Editor','orphan':False,'outdated':False}
        with patch.object(m,'aur_matches',return_value=[row]),contextlib.redirect_stdout(io.StringIO()) as output:
            m.show_aur_matches('notepad++')
        text=output.getvalue()
        self.assertIn("'aur:notepad++'",text)
        self.assertIn("owo install 'aur:notepad++'",text)
        self.assertIn('Recipe base: notepadpp',text)
        self.assertNotIn('manually',text)
    def test_install_help_does_not_start_storage_or_package_work(self):
        import sys
        with patch.object(sys,'argv',['owo','install','--help']),patch.object(m,'settings',return_value={'storage_uuid':None}),patch.object(m,'setup_if_needed') as setup,contextlib.redirect_stdout(io.StringIO()) as output:
            m.main()
        setup.assert_not_called()
        self.assertIn("owo install 'aur:PACKAGE'",output.getvalue())

    def test_non_aur_does_not_call_rpc(self):
        with patch.object(m,'aur_rpc') as lookup:
            m.validate_aur_request(['foo'])
            lookup.assert_not_called()
    def test_docs_only_exception(self):
        self.assertEqual(len(m.documentation_missing_rows('ncurses /usr/share/man/man3/curses.3.gz\npopt /usr/share/locale/fr/LC_MESSAGES/popt.mo\nnpth /usr/share/doc/npth/README\nnettle /usr/share/info/nettle.info.gz\n')),4)
    def test_gtk_html_documentation_directory(self):
        rows=m.documentation_missing_rows('libidn2 /usr/share/gtk-doc/html/libidn2/\nlibidn2 /usr/share/gtk-doc/html/libidn2/index.html\n')
        self.assertEqual(len(rows),2)
        for path in ('/usr/share/gtk-doc/plugins/foo.so','/usr/share/gtk-doc/html/../plugins/foo.so','/usr/share/gtk-doc/html-other/foo'):
            with self.assertRaises(RuntimeError): m.documentation_missing_rows('libidn2 '+path+'\n')
    def test_missing_binary_or_library_is_fatal(self):
        for path in ('/usr/bin/foo','/usr/lib/libfoo.so','/etc/foo','/usr/share/locale/foo/LC_MESSAGES/foo.so','/usr/share/doc/../foo'):
            with self.assertRaises(RuntimeError): m.documentation_missing_rows('foo '+path+'\n')
    def test_unexpected_verification_error_is_fatal(self):
        with patch.object(m,'capture'),patch.object(m.sp,'run',return_value=SimpleNamespace(returncode=1,stdout='foo /usr/share/man/foo.1\n',stderr='database error')):
            with self.assertRaises(RuntimeError): m.package_health(full=True,allow_missing_docs=True)
    def test_strict_verification_remains_default(self):
        with patch.object(m,'capture') as capture,patch.object(m.sp,'run') as run:
            m.package_health(full=True)
        capture.assert_any_call('pacman','-Qk'); run.assert_not_called()

if __name__=='__main__': unittest.main()
