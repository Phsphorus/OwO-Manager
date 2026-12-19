import contextlib
import importlib.machinery
import importlib.util
import io
import json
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


if __name__ == '__main__':
    unittest.main()
