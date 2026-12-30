import contextlib
import io
import json
import runpy
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='rolling_compatibility_tests')['classify_build_output'].__globals__
LOCK=b'''version = 4
[[package]]
name = "openssl"
version = "0.10.71"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "test"
[[package]]
name = "openssl-sys"
version = "0.9.106"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "test"
'''
LOG=['Compiling openssl-sys v0.9.106','cargo:version_number=40100010',
     "thread 'main' panicked at /tmp/openssl-sys-0.9.106/build/main.rs:424:5:",
     'This crate is only compatible with OpenSSL (version 1.0.1 through 1.1.1, or 3), or LibreSSL 2.5',
     'through 4.0.x, but a different version of OpenSSL was found. The build is now aborting',
     'due to this version mismatch.']


class RollingCompatibilityTests(unittest.TestCase):
    def test_observed_openssl_failure_classified_with_exact_versions(self):
        results=M['classify_build_output'](LOG)
        diagnostic=results[0]
        self.assertEqual(diagnostic['category'],'native-library-incompatibility')
        self.assertEqual(diagnostic['binding_versions'],['0.9.106'])
        self.assertEqual(diagnostic['observed_library_version'],'4.1.1')
        self.assertIn('Cargo.lock',diagnostic['guidance'])
        self.assertFalse(M['classify_build_output'](LOG[:2]))
        self.assertFalse(M['classify_build_output'](['inflating: tests/ref/fate/copy-trac236']))
        self.assertEqual(M['classify_build_output'](['error: package example requires rustc 1.89 or newer'])[0]['category'],'rust-toolchain-incompatibility')

    def test_lock_check_is_registry_and_version_specific(self):
        findings=M['cargo_openssl_compatibility'](LOCK,'4.1.1')
        self.assertEqual([row['known_openssl4_minimum'] for row in findings],['0.10.78','0.9.114'])
        self.assertFalse(M['cargo_openssl_compatibility'](LOCK,'3.4.1'))
        updated=LOCK.replace(b'0.10.71',b'0.10.78').replace(b'0.9.106',b'0.9.114')
        self.assertFalse(M['cargo_openssl_compatibility'](updated,'4.1.1'))
        patched=LOCK.replace(b'registry+https://github.com/rust-lang/crates.io-index',b'git+https://example.invalid/openssl')
        self.assertFalse(M['cargo_openssl_compatibility'](patched,'4.1.1'))

    def test_git_source_lock_inspected_at_reviewed_tag(self):
        commit='a'*40
        command=mock.Mock(side_effect=[commit.encode(),str(len(LOCK)).encode(),LOCK])
        with mock.patch.dict(M,{'aur_container_command':command}):
            result=M['git_cargo_lock']('/work','app',{'source':'git+https://example.invalid/app.git#tag=v1.2'})
        self.assertEqual(result,(commit,LOCK))
        self.assertIn('refs/tags/v1.2^{commit}',command.call_args_list[0].args[0])
        self.assertEqual(command.call_args_list[-1].args[0][-1],commit+':Cargo.lock')

    def test_preflight_decline_is_durable_and_never_mutates_recipe(self):
        record={'id':'a'*16,'mutation_started':False}
        metadata='source = app::git+https://example.invalid/app.git#tag=v1\n'
        write=mock.Mock();source=Path('/example/PKGBUILD')
        with mock.patch.dict(M,{'build_review_metadata':lambda *_:metadata,'capture':lambda *_:'4.1.1',
                                'git_cargo_lock':lambda *_:('b'*40,LOCK),'write_transaction':write}),contextlib.redirect_stdout(io.StringIO()),mock.patch.object(M['sys'].stdin,'isatty',return_value=True),mock.patch('builtins.input',return_value='n'):
            with self.assertRaisesRegex(RuntimeError,'before compilation'):
                M['build_dependency_compatibility_preflight'](record,'app',source,'/work',['cargo'])
        self.assertFalse(record['mutation_started']);self.assertEqual(len(record['build_compatibility_preflight']['app']['findings']),1)
        self.assertNotIn('continued_after_review',record['build_compatibility_preflight']['app']);write.assert_called_once_with(record)
        with mock.patch.dict(M,{'build_review_metadata':lambda *_:metadata,'capture':lambda *_:'4.1.1',
                                'git_cargo_lock':lambda *_:('b'*40,LOCK),'write_transaction':write}),contextlib.redirect_stdout(io.StringIO()),mock.patch.object(M['sys'].stdin,'isatty',return_value=True),mock.patch('builtins.input',return_value='y'):
            M['build_dependency_compatibility_preflight'](record,'app',source,'/work',['cargo'])
        self.assertTrue(record['build_compatibility_preflight']['app']['continued_after_review'])

    def test_legacy_log_report_keeps_mutation_barrier_and_reports_inventory(self):
        record={'id':'a'*16,'schema':1,'state':'failed','action':'external-install','environment':'default',
                'targets':['app'],'container_id':'b'*64,'scope':{'id':1},'protected':True,'before':{'openssl':'4.1.0'}}
        def read(path,limit):
            if path.endswith('.SRCINFO'):return b'pkgbase = app\nmakedepends = cargo\npkgname = app\n'
            if path.endswith('PKGBUILD'):return b'pkgname=app\n'
            return '\n'.join(LOG).encode()
        def capture(*args):return 'app-1-1-x86_64-build.log\n' if args[0]=='find' else ''
        with mock.patch.dict(M,{'ready_environment':lambda *_:'arch-apps','environment_id':lambda *_:'b'*64,
                                'environment_scope':lambda :record['scope'],'box':mock.Mock(),'capture':capture,
                                'legacy_build_log_file':read,'package_versions':lambda:{'openssl':'4.1.1','cargo':'1'},'write_transaction':mock.Mock()}),contextlib.redirect_stdout(io.StringIO()) as out:
            M['transaction_legacy_build_logs'](record,{'scope':record['scope']},'job.Example')
            M['write_transaction'].assert_not_called()
        result=json.loads(out.getvalue());self.assertFalse(result['transaction_resolved']);self.assertTrue(record['protected'])
        self.assertEqual(result['observed_inventory_changes']['openssl'],{'before':'4.1.0','observed':'4.1.1'})
        self.assertEqual(result['diagnostics'][0]['observed_library_version'],'4.1.1')
        with self.assertRaisesRegex(RuntimeError,'exact retained job'):
            M['transaction_legacy_build_logs'](record,{'scope':record['scope']},'job.abc/../../tmp')


if __name__=='__main__':unittest.main()
