import contextlib
import gzip
import io
import json
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='repair32_tests')['package_repair_command'].__globals__


class MtreeIntegrityTests(unittest.TestCase):
    def entries(self,extra=''):
        return M['parse_package_mtree'](gzip.compress(('''#mtree
/set type=file uid=0 gid=0 mode=644
./usr/share/doc/demo type=dir mode=755
./usr/share/doc/demo/readme
./usr/share/locale/zh_Hant type=dir mode=755
./usr/share/locale/zh_Hant/LC_MESSAGES type=dir mode=755
./usr/share/locale/zh_Hant/LC_MESSAGES/demo.mo
'''+extra).encode()))

    def test_optional_directories_and_message_catalog_with_mtree(self):
        entries=self.entries()
        for path in ('/usr/share/doc/demo/','/usr/share/locale/zh_Hant/','/usr/share/locale/zh_Hant/LC_MESSAGES/demo.mo'):
            M['mtree_optional_row']('demo',path,entries)

    def test_executable_under_optional_directory_is_never_exception(self):
        for extra in ('./usr/share/doc/demo/tool mode=755\n','./usr/share/doc/demo/libexample.so.1\n',
                      './usr/share/doc/demo/link type=link link=/usr/bin/example mode=777\n'):
            with self.subTest(extra=extra):
                with self.assertRaises(RuntimeError):M['mtree_optional_row']('demo','/usr/share/doc/demo/',self.entries(extra))
        with self.assertRaisesRegex(RuntimeError,'lacks package mtree'):M['mtree_optional_row']('demo','/usr/share/doc/demo/missing',self.entries())

    def test_compressed_library_manpage_is_not_a_library_binary(self):
        path='/usr/share/man/man8/libnss_myhostname.so.2.8.gz'
        rows=M['documentation_missing_rows']('systemd-libs '+path)
        self.assertEqual(rows,[('systemd-libs',path)])
        M['mtree_optional_row']('systemd-libs',path,{path:{'type':'file','mode':'644'}})
        with self.assertRaisesRegex(RuntimeError,'executable-mode'):
            M['mtree_optional_row']('systemd-libs',path,{path:{'type':'file','mode':'755'}})
        with self.assertRaises(RuntimeError):M['documentation_missing_rows']('systemd-libs /usr/share/doc/systemd-libs/libnss_myhostname.so.2')

    def test_mtree_default_modes_and_escaped_names(self):
        entries=self.entries('/set mode=755\n./usr/share/doc/demo/script\\040example\n')
        self.assertEqual(entries['/usr/share/doc/demo/script example']['mode'],'755')
        with self.assertRaisesRegex(RuntimeError,'executable-mode'):M['mtree_optional_row']('demo','/usr/share/doc/demo/script example',entries)

    def test_repair_baseline_does_not_allow_unrelated_critical_omission(self):
        missing='demo /usr/bin/demo\nother /usr/lib/other.so\n'
        with mock.patch.dict(M,{'capture':mock.Mock(),'optional_extraction_patterns':lambda:[]}),mock.patch.object(M['sp'],'run',return_value=SimpleNamespace(returncode=1,stdout=missing,stderr='')):
            with self.assertRaisesRegex(RuntimeError,'other /usr/lib/other.so'):M['repair_integrity_baseline']('demo')

    def test_repair_baseline_retains_target_critical_evidence(self):
        missing='demo /usr/bin/demo\nother /usr/share/locale/fr/LC_MESSAGES/other.mo\n'
        with mock.patch.dict(M,{'capture':mock.Mock(),'optional_extraction_patterns':lambda:['usr/share/locale/*'],
                                'optional_content_evidence':mock.Mock(return_value={'other':{'omissions':1}})}),mock.patch.object(M['sp'],'run',return_value=SimpleNamespace(returncode=1,stdout=missing,stderr='')):
            baseline,target=M['repair_integrity_baseline']('demo')
        self.assertEqual(target,[['demo','/usr/bin/demo']]);self.assertIn(target[0],baseline)
        self.assertEqual(baseline.evidence,{'other':{'omissions':1}})


class ExactRepairTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.state=Path(tmp.name);self.scope={'uuid':'inner','graph_root':'/graph','primary':'arch-apps'}
        self.ident='a'*64;self.inventory={'demo':'1-1'}
        self.baseline=M['PackageIntegrityBaseline']([['demo','/usr/bin/demo']],[])
        self.target=[['demo','/usr/bin/demo']]
        patch=mock.patch.dict(M,{'STATE':self.state,'MAN':self.state/'exports.json','BOX':'arch-apps',
                                 'environment_scope':lambda:self.scope,'environment_registry':lambda scope:{'scope':scope,'environments':{}},
                                 'environment_id':lambda *_:self.ident,'storage_preflight':mock.Mock(),
                                 'box':mock.Mock(),'capture':mock.Mock(return_value='1'),'package_versions':lambda:self.inventory.copy(),
                                 'repair_integrity_baseline':lambda package:(self.baseline,self.target),
                                 'package_health':mock.Mock(return_value=[]),'save':mock.Mock(),'sync':mock.Mock()})
        patch.start();self.addCleanup(patch.stop)

    def recorded(self):
        return M['read_transaction'](next((self.state/'transactions').glob('*.json')).stem)

    def test_absent_exact_cache_aborts_unchanged_target_without_barrier(self):
        with mock.patch.dict(M,{'exact_cached_package':mock.Mock(side_effect=M['ExactArchiveUnavailable']('cache missing'))}):
            with self.assertRaisesRegex(RuntimeError,'--fetch-archive'):M['package_repair_command'](['demo','--apply'])
        row=self.recorded()
        self.assertEqual(row['stage'],'aborted-without-mutation');self.assertFalse(row['mutation_started'])
        self.assertEqual(row['repair_target_missing_before'],self.target)
        self.assertEqual(M['pending_transactions'](self.scope,self.ident),[])

    def test_exact_repair_uses_one_inventory_and_completes(self):
        def install(*args,**kwargs):
            self.assertEqual(kwargs['exact_inventory'],self.inventory)
            M['transaction_stage']('package-mutation',mutation=True)
        with mock.patch.dict(M,{'exact_cached_package':lambda *a:('/archive.pkg.tar.zst','c'*64),'verify_exact_archive':lambda _: 'c'*64,'guarded_pacman':install}),mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='y'):
            M['package_repair_command'](['demo','--apply'])
        row=self.recorded()
        self.assertEqual(row['state'],'complete');self.assertEqual(row['after'],self.inventory)
        self.assertEqual(row['integrity_scope']['affected_packages'],['demo'])

    def test_post_mutation_failure_retains_barrier(self):
        def install(*args,**kwargs):
            M['transaction_stage']('package-mutation',mutation=True)
            raise RuntimeError('repair failed')
        with mock.patch.dict(M,{'exact_cached_package':lambda *a:('/archive.pkg.tar.zst','c'*64),'verify_exact_archive':lambda _: 'c'*64,'guarded_pacman':install}),mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='y'):
            with self.assertRaisesRegex(RuntimeError,'repair failed'):M['package_repair_command'](['demo','--apply'])
        row=self.recorded()
        self.assertEqual(row['stage'],'recoverable-failure');self.assertTrue(row['mutation_started'])
        self.assertEqual(M['pending_transactions'](self.scope,self.ident)[0]['id'],row['id'])

    def test_same_id_retry_after_cache_acquisition_failure(self):
        with mock.patch.dict(M,{'exact_cached_package':mock.Mock(side_effect=M['ExactArchiveUnavailable']('cache missing'))}):
            with self.assertRaises(RuntimeError):M['package_repair_command'](['demo','--apply'])
        row=self.recorded();ident=row['id']
        def install(*args,**kwargs):M['transaction_stage']('package-mutation',mutation=True)
        with mock.patch.dict(M,{'exact_cached_package':lambda *a:('/archive.pkg.tar.zst','c'*64),'verify_exact_archive':lambda _: 'c'*64,'guarded_pacman':install}),mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='y'):
            M['transaction_exact_repair'](row,{'scope':self.scope,'environments':{}},'demo')
        self.assertEqual(self.recorded()['id'],ident);self.assertEqual(self.recorded()['state'],'complete')


class HistoricalArchiveTests(unittest.TestCase):
    def test_candidate_paths_are_exact_and_https(self):
        urls=M['archive_package_urls']('demo','2:1.2-3','x86_64')
        self.assertEqual(len(urls),4);self.assertTrue(all(url.startswith('https://archive.archlinux.org/packages/d/demo/') for url in urls))
        self.assertIn('demo-1.2-3-x86_64.pkg.tar.zst',urls[0])
        self.assertTrue(any('2%3A1.2-3' in url for url in urls))
        for package,version,arch in (('../demo','1-1','any'),('demo','../1','any'),('demo','1-1','arm')):
            with self.assertRaises(RuntimeError):M['archive_package_urls'](package,version,arch)

    def test_fetch_verifies_signature_and_exact_archive_identity(self):
        record={'id':'1'*16,'environment':'default'}
        with tempfile.TemporaryDirectory() as tmp:
            directory='/var/cache/pacman/pkg/.owo-repair.ABCDEF12'
            def capture(*args):
                if args[:2]==('pacman','-Qn'):return 'demo 1-1'
                if args[:2]==('env','LC_ALL=C'):return 'Version : 1-1\nArchitecture : any\nValidated By : Signature\n'
                if args[:2]==('pacman','-Qp'):return 'demo 1-1'
                raise AssertionError(args)
            root=mock.Mock(side_effect=lambda *args,**kwargs: directory if kwargs.get('capture') else None)
            verify=mock.Mock(return_value='a'*64)
            with mock.patch.dict(M,{'MAN':Path(tmp)/'missing','capture':capture,'rootbox':root,'verify_exact_archive':verify,
                                     'storage_preflight':mock.Mock(),'growth_identity':lambda:None,'write_transaction':mock.Mock()}),mock.patch.object(M['shutil'],'disk_usage',return_value=SimpleNamespace(free=4*1024**3)),mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='y'):
                path,digest=M['fetch_exact_repository_archive'](record,{},'demo','1-1')
            self.assertEqual(digest,'a'*64);verify.assert_called_once_with(path)
            self.assertEqual(record['repair_downloads'][0]['status'],'verified')
            self.assertTrue(any('/usr/bin/curl' in str(call) and '.sig' in str(call) for call in root.call_args_list))

    def test_nonrepository_origin_and_unvalidated_package_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            man=Path(tmp)/'exports.json';man.write_text(json.dumps({'origins':{'demo':{'kind':'aur'}}}))
            root=mock.Mock()
            with mock.patch.dict(M,{'MAN':man,'rootbox':root}):
                with self.assertRaisesRegex(RuntimeError,'official repository'):M['fetch_exact_repository_archive']({'environment':'default'},{},'demo','1-1')
            root.assert_not_called()


if __name__=='__main__':unittest.main()
