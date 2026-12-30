import contextlib, importlib.machinery, importlib.util, io, json, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
loader=importlib.machinery.SourceFileLoader('owo_protection_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

class ProtectionTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.scope={'uuid':'verified','graph_root':'/graph','primary':'arch-apps'}; self.ident='a'*64
        for k,v in {'STATE':self.root,'STORE':self.root,'MAN':self.root/'exports.json','BOX':'arch-apps'}.items():
            p=patch.object(m,k,v); p.start(); self.addCleanup(p.stop)
    def record(self,**changes):
        r={'schema':1,'id':'b'*16,'scope':self.scope,'environment':'default','container_id':self.ident,'state':'pending','protected':True,'before':{'htop':'1'},'after':None,'action':'install','targets':['vim'],'snapshot':None,'tracked_before':['htop']}
        r.update(changes); m.write_transaction(r); return r
    def test_pending_blocks_only_original_identity(self):
        self.record()
        with self.assertRaisesRegex(RuntimeError,'Unresolved'): m.transaction_barrier(self.scope,self.ident)
        m.transaction_barrier(self.scope,'c'*64)
    def test_legacy_failed_does_not_block_but_new_failure_does(self):
        self.record(state='failed',protected=False)
        m.transaction_barrier(self.scope,self.ident)
        self.record(state='failed',protected=True)
        with self.assertRaises(RuntimeError): m.transaction_barrier(self.scope,self.ident)
    def test_resolved_record_retains_history(self):
        self.record(state='failed',resolution='unchanged-inventory-verified')
        m.transaction_barrier(self.scope,self.ident)
        self.assertEqual(m.read_transaction('b'*16)['state'],'failed')
    def test_space_floor(self):
        with patch.object(m,'guard'),patch.object(m,'growth_identity',return_value=None),patch.object(m,'settings',return_value={'auto_grow':True}),patch.object(m.shutil,'disk_usage',return_value=SimpleNamespace(free=m.MIN_FREE_BYTES-1)):
            with self.assertRaisesRegex(RuntimeError,'Insufficient'): m.storage_preflight()
    def test_estimate_is_in_addition_to_reserve(self):
        with patch.object(m,'guard'),patch.object(m,'growth_identity',return_value=None),patch.object(m,'settings',return_value={'auto_grow':True}),patch.object(m.shutil,'disk_usage',return_value=SimpleNamespace(free=m.MIN_FREE_BYTES)):
            with self.assertRaisesRegex(RuntimeError,'Insufficient'): m.storage_preflight(1)
    def test_plan_inventory_must_match(self):
        plan={'status':'compatible','add':{'vim':'1'},'remove':{}}
        m.validate_planned_result({'htop':'1'},{'htop':'1','vim':'1'},plan)
        for after in ({'vim':'1'},{'htop':'1','vim':'2'},{'htop':'1','vim':'1','other':'1'}):
            with self.assertRaises(RuntimeError): m.validate_planned_result({'htop':'1'},after,plan)
    def test_plan_baseline_drift_prevents_mutation(self):
        with self.assertRaisesRegex(RuntimeError,'changed after planning'):
            m.validate_plan_before({'htop':'2'},{'status':'compatible','add':{},'remove':{},'_before':{'htop':'1'}})
    def test_invalid_size_metadata(self):
        import json
        for size in (-1,True,2**64):
            with self.assertRaisesRegex(RuntimeError,'storage estimate'):
                m.parse_dependency_plan(json.dumps({'status':'compatible','detail':'test','add':{},'remove':{},'required_bytes':size}))
    def test_primary_journal_written_before_mutation(self):
        data={'packages':['htop'],'apps':[]}
        with patch.object(m,'environment_scope',return_value=self.scope),patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'storage_preflight'),patch.object(m,'guard'),patch.object(m,'package_health',return_value=[]),patch.object(m,'package_versions',side_effect=[{'htop':'1'},{'htop':'1','vim':'1'}]),patch.object(m,'sync'):
            with m.primary_transaction(data,'install',['vim']):
                rows=list(m.transaction_dir().glob('*.json'))
                self.assertEqual(len(rows),1)
                self.assertEqual(m.read_transaction(rows[0].stem)['state'],'pending')
                data['packages'].append('vim')
        self.assertEqual(m.read_transaction(rows[0].stem)['state'],'complete')
    def test_interruption_blocks_retry(self):
        data={'packages':['htop'],'apps':[]}
        with patch.object(m,'environment_scope',return_value=self.scope),patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'storage_preflight'),patch.object(m,'package_health',return_value=[]),patch.object(m,'package_versions',return_value={'htop':'1'}):
            with self.assertRaises(KeyboardInterrupt):
                with m.primary_transaction(data,'install',['vim']): raise KeyboardInterrupt()
            with self.assertRaisesRegex(RuntimeError,'Unresolved'):
                with m.primary_transaction(data,'install',['vim']): self.fail('mutation started')
    def test_checkpoint_inventory_drift_blocks_mutation(self):
        with patch.object(m,'environment_scope',return_value=self.scope),patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'storage_preflight'),patch.object(m,'package_health',return_value=[]),patch.object(m,'package_versions',return_value={'htop':'2'}):
            with self.assertRaisesRegex(RuntimeError,'changed after checkpoint'):
                with m.primary_transaction({'packages':['htop']},'install',['vim'],('c'*16,{'container_id':self.ident,'versions':{'htop':'1'}})): self.fail('mutation started')
    def test_changed_recovery_requires_explicit_acceptance(self):
        r=self.record()
        with patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'box'),patch.object(m,'package_health',return_value=[]),patch.object(m,'package_versions',return_value={'htop':'1','vim':'1'}):
            with self.assertRaisesRegex(RuntimeError,'inventory changed'): m.transaction_verify(r,{'scope':self.scope,'environments':{}})
    def test_verify_does_not_accept_missing_tracked_package(self):
        r=self.record()
        with patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'box'),patch.object(m,'package_health',return_value=[]),patch.object(m,'package_versions',return_value={'vim':'1'}):
            with self.assertRaisesRegex(RuntimeError,'tracked packages'): m.transaction_verify(r,{'scope':self.scope,'environments':{}},True)
    def test_transaction_diff_is_read_only_and_reports_changed_inventory(self):
        r=self.record(state='failed',before={'htop':'1','old':'1','updated':'1'})
        before=m.read_transaction(r['id'])
        after={'htop':'1','added':'2','updated':'3'}
        with patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'environment_scope',return_value=self.scope),patch.object(m,'box'),patch.object(m,'package_versions',return_value=after),patch.object(m,'write_transaction') as write,contextlib.redirect_stdout(io.StringIO()) as output:
            m.transaction_diff(r,{'scope':self.scope,'environments':{}})
        result=json.loads(output.getvalue())
        self.assertEqual(result['added'],[{'package':'added','version':'2'}])
        self.assertEqual(result['removed'],[{'package':'old','version':'1'}])
        self.assertEqual(result['changed'],[{'package':'updated','before':'1','after':'3'}])
        self.assertFalse(result['transaction_resolved']);write.assert_not_called()
        self.assertEqual(m.read_transaction(r['id']),before)

    def test_transaction_diff_rejects_changed_container(self):
        r=self.record(state='failed')
        with patch.object(m,'environment_id',return_value='c'*64),patch.object(m,'box') as box:
            with self.assertRaisesRegex(RuntimeError,'identity'):m.transaction_diff(r,{'scope':self.scope,'environments':{}})
        box.assert_not_called()

    def test_old_transaction_state_kept_after_verification(self):
        r=self.record(state='failed')
        with patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'environment_scope',return_value=self.scope),patch.object(m,'box'),patch.object(m,'package_health',return_value=[]),patch.object(m,'package_versions',return_value={'htop':'1'}),patch.object(m,'sync'):
            m.transaction_verify(r,{'scope':self.scope,'environments':{}})
        self.assertEqual(m.read_transaction(r['id'])['state'],'failed')
        m.transaction_barrier(self.scope,self.ident)

if __name__=='__main__': unittest.main()
