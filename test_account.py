import contextlib
import importlib.machinery
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

loader = importlib.machinery.SourceFileLoader('owo_account_test', str(Path(__file__).with_name('owo')))
spec = importlib.util.spec_from_loader(loader.name, loader)
owo = importlib.util.module_from_spec(spec)
loader.exec_module(owo)


class AccountPreflightTests(unittest.TestCase):
    def test_invalid_names_are_rejected(self):
        for name in ('', '../root', 'space name', '-bad', 'x' * 33):
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                owo.account_preflight(name)

    def test_inventory_reports_account_and_has_no_mutation(self):
        output = io.StringIO()
        with patch.object(owo.sp, 'run', side_effect=AssertionError('unexpected subprocess')), \
             patch.object(owo, 'atomic_bytes', side_effect=AssertionError('unexpected write')), \
             contextlib.redirect_stdout(output):
            owo.account_preflight('Neamii')
        report = json.loads(output.getvalue())
        self.assertEqual(report['target'], 'Neamii')
        self.assertEqual(report['current']['uid'], owo.os.getuid())
        self.assertIn('no rename', report['limitations'][0])
        self.assertIn('visible_account_processes', report)

    def test_process_inventory_checks_all_four_uids_and_hides_command_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for pid,uidline in [('7','0 1000 0 0'),('8','2 2 2 2'),('9','0 0 1000 0')]:
                p=root/pid; p.mkdir(); (p/'status').write_text('Name:\tsecret-name\nUid:\t'+uidline+'\n')
            result=owo.scan_account_processes(1000,root)
        self.assertEqual(result['status'],'observed')
        self.assertEqual(result['visible_matches'],2)
        self.assertEqual(result['sample_pids'],[7,9])
        self.assertNotIn('secret-name',str(result))

    def test_missing_or_unreadable_process_status_is_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'10').mkdir()
            p=root/'11'; p.mkdir(); (p/'status').write_text('Uid: invalid\n')
            result=owo.scan_account_processes(1000,root)
        self.assertEqual(result['status'],'incomplete')
        self.assertEqual(result['unreadable_or_changed'],2)
        self.assertEqual(result['visible_matches'],0)

    def test_unavailable_proc_is_never_reported_as_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            result=owo.scan_account_processes(1000,Path(tmp)/'missing')
        self.assertEqual(result['status'],'unavailable')
        self.assertIsNone(result['visible_matches'])


if __name__ == '__main__':
    unittest.main()
