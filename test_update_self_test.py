import contextlib
import io
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

OWO=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_test')

class UpdateSelfTest(unittest.TestCase):
    def test_scenarios_and_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(tempfile,'tempdir',temp), contextlib.redirect_stdout(io.StringIO()) as out:
                OWO['system_update_self_test']()
            report=json.loads(out.getvalue())
            self.assertTrue(report['simulation_only'])
            self.assertFalse(report['real_update_blocking_enabled'])
            self.assertEqual([x['phase'] for x in report['scenarios']],['awaiting_boot','blocked','blocked','blocked'])
            self.assertEqual(report['scenarios'][1]['fake_handler_calls'],0)
            self.assertEqual(list(Path(temp).iterdir()),[])

    def test_journal_creation_failure_does_not_report_success(self):
        with mock.patch.object(OWO['SimulationSecureState'],'write',side_effect=OWO['SimulationStateError']('failure')):
            with self.assertRaises(OWO['SimulationJournalError']):
                OWO['system_update_self_test']()

if __name__=='__main__': unittest.main()
