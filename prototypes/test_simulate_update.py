import unittest
from simulate_update import run


class SimulationTests(unittest.TestCase):
    def test_scenarios_are_isolated_and_deny_failures(self):
        for scenario in ('success', 'failed-check', 'interrupted', 'update-failed'):
            result = run(scenario)
            last = result['events'][-1]
            state = last.get('state', last)
            self.assertTrue(result['simulation_only'])
            self.assertEqual(state['phase'], 'complete' if scenario == 'success' else 'blocked')
            if scenario != 'success': self.assertTrue(state['error'])


if __name__ == '__main__':
    unittest.main()
