import importlib.machinery
import importlib.util
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

loader = importlib.machinery.SourceFileLoader('owo_system_update_test', str(Path(__file__).with_name('owo')))
spec = importlib.util.spec_from_loader(loader.name, loader)
owo = importlib.util.module_from_spec(spec)
loader.exec_module(owo)


class UpdateInspectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def config(self, location, text):
        p = self.root / location
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def test_empty_system_is_unknown_and_does_not_mutate_or_invoke(self):
        with patch.object(owo.sp, 'run', side_effect=AssertionError('subprocess called')), \
             patch.object(owo, 'atomic_bytes', side_effect=AssertionError('write called')):
            result = owo.inspect_rauc_configs(self.root)
        self.assertEqual(result['candidate_configs'], [])
        self.assertEqual(result['update_safety'], 'unknown')
        self.assertFalse(result['enforcement_installed_by_inspection'])
        self.assertTrue(any('custom config' in limitation for limitation in result['limitations']))

    def test_reports_candidate_files_in_search_order_without_unrelated_values(self):
        self.config('usr/lib/rauc/system.conf', '[handlers]\npre-install=/usr/lib/stock\n')
        self.config('etc/rauc/system.conf', '[handlers]\npre-install=/usr/lib/custom\npost-install=/usr/lib/post\n[keyring]\npassword=secret\n')
        result = owo.inspect_rauc_configs(self.root)
        entries = result['candidate_configs']
        self.assertEqual([e['path'] for e in entries], ['/etc/rauc/system.conf','/usr/lib/rauc/system.conf'])
        self.assertEqual(entries[0]['handlers']['pre-install'], '/usr/lib/custom')
        self.assertNotIn('secret', str(result))
        self.assertEqual(result['update_safety'], 'unknown')

    def test_rejects_malformed_duplicate_or_oversize(self):
        p = self.config('etc/rauc/system.conf', '[handlers]\npre-install=a\npre-install=b\n')
        self.assertEqual(owo.inspect_rauc_configs(self.root)['candidate_configs'][0]['status'], 'unreadable_or_invalid')
        p.write_text('x' * (1024*1024+1))
        self.assertEqual(owo.inspect_rauc_configs(self.root)['candidate_configs'][0]['status'], 'unreadable_or_invalid')

    def test_symlink_is_not_followed(self):
        p = self.root / 'etc/rauc/system.conf'
        p.parent.mkdir(parents=True)
        p.symlink_to('/etc/passwd')
        result = owo.inspect_rauc_configs(self.root)
        self.assertEqual(result['candidate_configs'][0]['status'], 'not_regular_or_symlink')

    def test_service_query_is_read_only_and_reports_only_expected_properties(self):
        stdout = ('LoadState=loaded\nActiveState=inactive\nSubState=dead\n'
                  'FragmentPath=/usr/lib/systemd/system/rauc.service\nDropInPaths=\n'
                  'ExecStart={ path=/usr/lib/rauc/rauc-override.sh ; argv[]=/usr/lib/rauc/rauc-override.sh --password=secret ; ignore_errors=no }\n')
        with patch.object(owo.shutil, 'which', return_value='/usr/bin/systemctl'), \
             patch.object(owo.sp, 'run', return_value=SimpleNamespace(returncode=0, stdout=stdout)) as run:
            result = owo.inspect_rauc_service()
        self.assertEqual(result['properties']['ActiveState'], 'inactive')
        self.assertEqual(result['exec_start_paths'], ['/usr/lib/rauc/rauc-override.sh'])
        self.assertNotIn('secret',str(result))
        self.assertEqual(run.call_args.args[0][1:3], ['show','rauc.service'])
        self.assertEqual(run.call_args.kwargs['timeout'], 5)

    def test_service_failure_timeout_and_invalid_data_are_unknown(self):
        responses = [SimpleNamespace(returncode=1,stdout=''),
                     SimpleNamespace(returncode=0,stdout='LoadState=loaded\n'),
                     SimpleNamespace(returncode=0,stdout='x' * 32769)]
        with patch.object(owo.shutil, 'which', return_value='/usr/bin/systemctl'):
            for response in responses:
                with patch.object(owo.sp, 'run', return_value=response):
                    self.assertEqual(owo.inspect_rauc_service()['status'], 'unavailable')
            with patch.object(owo.sp, 'run', side_effect=owo.sp.TimeoutExpired('systemctl', 5)):
                self.assertEqual(owo.inspect_rauc_service()['status'], 'unavailable')

    def test_handler_metadata_changes_when_content_changes(self):
        self.config('etc/rauc/system.conf', '[handlers]\npre-install=/usr/lib/rauc/pre\n')
        handler=self.config('usr/lib/rauc/pre', '#!/bin/sh\nexit 0\n')
        first=owo.inspect_rauc_configs(self.root)['candidate_configs'][0]['handler_metadata']['pre-install']
        handler.write_text('#!/bin/sh\nexit 1\n')
        second=owo.inspect_rauc_configs(self.root)['candidate_configs'][0]['handler_metadata']['pre-install']
        self.assertEqual(first['status'], 'observed')
        self.assertNotEqual(first['sha256'],second['sha256'])
        self.assertEqual(owo.inspect_rauc_configs(self.root)['update_safety'], 'unknown')

    def test_handler_metadata_rejects_traversal_symlink_and_missing(self):
        self.assertEqual(owo.inspect_rauc_handler(self.root, '/../../etc/passwd')['status'], 'unsupported_path')
        self.assertEqual(owo.inspect_rauc_handler(self.root, '/bad\x00name')['status'], 'unsupported_path')
        self.assertEqual(owo.inspect_rauc_handler(self.root, '/absent')['status'], 'missing')
        link=self.root/'link'
        link.symlink_to('/etc/passwd')
        self.assertEqual(owo.inspect_rauc_handler(self.root, '/link')['status'], 'unreadable_or_symlink')

    def test_rauc_version_query_does_not_start_service(self):
        with patch.object(owo.shutil, 'which', return_value='/usr/bin/rauc'), \
             patch.object(owo.sp, 'run', return_value=SimpleNamespace(returncode=0,stdout='rauc 1.12\n')) as run:
            result=owo.inspect_rauc_version()
        self.assertEqual(result['version'],'rauc 1.12')
        self.assertEqual(run.call_args.args[0],['/usr/bin/rauc','--version'])
        self.assertEqual(run.call_args.kwargs['timeout'],5)

    def test_empty_execstart_is_unknown(self):
        stdout=('LoadState=loaded\nActiveState=inactive\nSubState=dead\n'
                'FragmentPath=/usr/lib/systemd/system/rauc.service\nDropInPaths=\nExecStart=\n')
        with patch.object(owo.shutil, 'which', return_value='/usr/bin/systemctl'), \
             patch.object(owo.sp, 'run', return_value=SimpleNamespace(returncode=0,stdout=stdout)):
            self.assertEqual(owo.inspect_rauc_service()['exec_start_status'], 'unknown')

    def test_rauc_version_missing_timeout_or_unexpected_output_is_unknown(self):
        with patch.object(owo.shutil, 'which', return_value=None):
            self.assertEqual(owo.inspect_rauc_version()['status'],'unavailable')
        with patch.object(owo.shutil, 'which', return_value='/usr/bin/rauc'):
            for response in (SimpleNamespace(returncode=1,stdout='rauc 1.12'),
                             SimpleNamespace(returncode=0,stdout='untrusted\nextra lines')):
                with patch.object(owo.sp, 'run', return_value=response):
                    self.assertEqual(owo.inspect_rauc_version()['status'],'unavailable')
            with patch.object(owo.sp, 'run', side_effect=owo.sp.TimeoutExpired('rauc',5)):
                self.assertEqual(owo.inspect_rauc_version()['status'],'unavailable')

    def test_service_wrapper_metadata_is_observed_without_execution(self):
        service={'status':'observed','exec_start_paths':['/usr/lib/rauc/rauc-override.sh'],
                 'properties':{'FragmentPath':'/usr/lib/systemd/system/rauc.service',
                               'DropInPaths':'/usr/lib/systemd/system/rauc.service.d/override.conf'}}
        with patch.object(owo, 'inspect_rauc_configs', return_value={'update_safety':'unknown'}), \
             patch.object(owo, 'inspect_rauc_service', return_value=service), \
             patch.object(owo, 'inspect_rauc_version', return_value={'status':'unavailable'}), \
             patch.object(owo, 'inspect_rauc_handler', return_value={'status':'observed','sha256':'abc'}) as inspect:
            result=owo.inspect_system_update()
        self.assertEqual(inspect.call_count,3)
        self.assertEqual(result['rauc_service']['exec_start_metadata']['/usr/lib/rauc/rauc-override.sh']['sha256'],'abc')
        self.assertEqual(result['rauc_service']['unit_file_metadata']['/usr/lib/systemd/system/rauc.service.d/override.conf']['sha256'],'abc')
        self.assertEqual(result['update_safety'],'unknown')

    def test_unsupported_unit_path_is_unknown(self):
        service={'status':'observed','exec_start_paths':[],
                 'properties':{'FragmentPath':'relative','DropInPaths':''}}
        with patch.object(owo, 'inspect_rauc_configs', return_value={'update_safety':'unknown'}), \
             patch.object(owo, 'inspect_rauc_service', return_value=service), \
             patch.object(owo, 'inspect_rauc_version', return_value={'status':'unavailable'}):
            result=owo.inspect_system_update()
        self.assertEqual(result['rauc_service']['unit_file_status'],'unknown')


if __name__ == '__main__':
    unittest.main()
