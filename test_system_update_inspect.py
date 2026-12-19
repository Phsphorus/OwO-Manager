import importlib.machinery
import importlib.util
import tempfile
import unittest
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


if __name__ == '__main__':
    unittest.main()
