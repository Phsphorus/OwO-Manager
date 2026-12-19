import unittest
from unittest.mock import Mock
from rauc_handler_model import evaluate


class RaucHandlerModelTests(unittest.TestCase):
    def test_gate_denial_does_not_run_stock(self):
        for result in (False, None, 1, 'yes'):
            with self.subTest(result=result):
                stock = Mock(return_value=0)
                outcome=evaluate(lambda: result, stock)
                self.assertFalse(outcome.allowed)
                self.assertFalse(outcome.stock_called)
                self.assertFalse(outcome.stock_cleanup_verification_required)
                stock.assert_not_called()

    def test_gate_exception_denies(self):
        stock = Mock(return_value=0)
        def fail(): raise OSError('gate unavailable')
        self.assertFalse(evaluate(fail, stock).allowed)
        stock.assert_not_called()

    def test_stock_failure_denies_and_runs_once(self):
        for value in (1, -1, None, False):
            stock = Mock(return_value=value)
            outcome=evaluate(lambda: True, stock)
            self.assertFalse(outcome.allowed)
            self.assertTrue(outcome.stock_called)
            self.assertTrue(outcome.stock_cleanup_verification_required)
            stock.assert_called_once_with()
        stock = Mock(side_effect=OSError('missing'))
        outcome=evaluate(lambda: True, stock)
        self.assertFalse(outcome.allowed)
        self.assertTrue(outcome.stock_cleanup_verification_required)
        stock.assert_called_once_with()

    def test_both_pass_runs_stock_once(self):
        stock = Mock(return_value=0)
        outcome=evaluate(lambda: True, stock)
        self.assertTrue(outcome.allowed)
        self.assertTrue(outcome.stock_cleanup_verification_required)
        stock.assert_called_once_with()


if __name__ == '__main__': unittest.main()
