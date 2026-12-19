import copy
import unittest
from boot_reconcile_model import decide,Decision


ORIGIN='11111111-1111-4111-8111-111111111111'
AFTER='22222222-2222-4222-8222-222222222222'


def examples():
    plan={'transaction':'tx-1','origin_boot_id':ORIGIN,'origin_slot':'A','target_slot':'B','target_build':'20261208.2'}
    observed={'transaction':'tx-1','boot_id':AFTER,'slot':'B','build':'20261208.2','staging_succeeded':True,'journal_consistent':True}
    return plan,observed


class BootDecisionTests(unittest.TestCase):
    def test_confirmed_target_requires_further_checks(self):
        p,o=examples()
        self.assertEqual(decide(p,o).decision,Decision.VERIFY)

    def test_same_boot_never_allows_verification(self):
        p,o=examples(); o.update(boot_id=ORIGIN,slot='A')
        self.assertEqual(decide(p,o).decision,Decision.WAIT)
        o['slot']='B'
        self.assertEqual(decide(p,o).decision,Decision.BLOCK)

    def test_rollback_and_wrong_build_are_blocked(self):
        p,o=examples(); o['slot']='A'
        self.assertEqual(decide(p,o).decision,Decision.BLOCK)
        o['slot']='B'; o['build']='other'
        self.assertEqual(decide(p,o).decision,Decision.BLOCK)

    def test_missing_or_nonboolean_success_never_passes(self):
        for key in ('staging_succeeded','journal_consistent'):
            for value in (False,None,1,'true'):
                p,o=examples(); o[key]=value
                self.assertEqual(decide(p,o).decision,Decision.BLOCK)
            p,o=examples(); del o[key]
            self.assertEqual(decide(p,o).decision,Decision.BLOCK)

    def test_transaction_and_boot_identity_must_match_plan(self):
        p,o=examples(); o['transaction']='other'
        self.assertEqual(decide(p,o).decision,Decision.BLOCK)
        p,o=examples(); o['boot_id']='invalid'
        self.assertEqual(decide(p,o).decision,Decision.BLOCK)
        p,o=examples(); p['target_slot']='A'
        self.assertEqual(decide(p,o).decision,Decision.BLOCK)

    def test_unexpected_fields_block_schema_evolution(self):
        p,o=examples(); o['extra']=True
        self.assertEqual(decide(p,o).decision,Decision.BLOCK)


if __name__=='__main__': unittest.main()
