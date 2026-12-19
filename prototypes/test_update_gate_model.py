import unittest
from update_gate_model import Gate, GateError, Phase, REQUIRED


def checks():
    return {k: True for k in REQUIRED}


class UpdateGateModelTests(unittest.TestCase):
    def test_successful_update_requires_all_steps(self):
        g = Gate().start('txn').preparation_result(checks()).applying().staged().booted().verified(checks())
        self.assertEqual(g.phase, Phase.IDLE)

    def test_missing_and_nonboolean_checks_block(self):
        for key in REQUIRED:
            for value in (None, False, 1, 'true'):
                c = checks(); c[key] = value
                g = Gate().start('txn').preparation_result(c)
                self.assertEqual(g.phase, Phase.BLOCKED)
                self.assertIn(key, g.error)
                with self.assertRaises(GateError): g.applying()

    def test_interrupt_blocks_all_nonidle_transitions(self):
        for g in (Gate().start('x'), Gate().start('x').preparation_result(checks()),
                  Gate().start('x').preparation_result(checks()).applying(),
                  Gate().start('x').preparation_result(checks()).applying().staged(),
                  Gate().start('x').preparation_result(checks()).applying().staged().booted()):
            blocked = g.interrupted()
            self.assertEqual(blocked.phase, Phase.BLOCKED)
            self.assertIn('not safe', blocked.message)
            with self.assertRaises(GateError): blocked.start('new')

    def test_failed_postboot_is_sticky(self):
        g = Gate().start('x').preparation_result(checks()).applying().staged().booted().verified({})
        self.assertEqual(g.phase, Phase.BLOCKED)
        with self.assertRaises(GateError): g.verified(checks())
        with self.assertRaises(GateError): g.start('another')

    def test_illegal_transitions_fail(self):
        for action in ('applying', 'staged', 'booted'):
            with self.assertRaises(GateError): getattr(Gate(), action)()
        with self.assertRaises(GateError): Gate().start('')


if __name__ == '__main__':
    unittest.main()
