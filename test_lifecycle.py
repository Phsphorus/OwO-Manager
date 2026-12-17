# SPDX-License-Identifier: Apache-2.0
import importlib.machinery, importlib.util, tempfile, unittest
from pathlib import Path
from unittest.mock import patch, call
loader=importlib.machinery.SourceFileLoader('owo_lifecycle_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

class LifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.ident='b'*64; self.container='owo-env-'+'a'*16
        for k,v in {'STATE':self.root/'state','BOX':'arch-apps'}.items():
            p=patch.object(m,k,v); p.start(); self.addCleanup(p.stop)
        self.entry={'container':self.container,'container_id':self.ident,'state':'ready','packages':['htop']}
        self.scope={'uuid':'verified','graph_root':'/graph','primary':'arch-apps'}
        self.data={'schema':1,'scope':self.scope,'environments':{'audio':self.entry}}
        p=patch.object(m,'environment_id',return_value=self.ident); p.start(); self.addCleanup(p.stop)
        for k,v in {'storage_preflight':None,'direct_package_preflight':None,'guarded_pacman':None,'package_health':None,'guard':None,'environment_scope':self.scope}.items():
            p=patch.object(m,k,return_value=v); p.start(); self.addCleanup(p.stop)
    def test_named_owner(self):
        self.assertEqual(m.named_package_owner(self.data,{'packages':[]},['htop']),'audio')
        self.assertIsNone(m.named_package_owner(self.data,{'packages':['vlc']},['vlc']))
    def test_ambiguous_ownership_rejected(self):
        with self.assertRaisesRegex(RuntimeError,'Ambiguous'):
            m.named_package_owner(self.data,{'packages':['htop']},['htop'])
    def test_mixed_ownership_rejected(self):
        with self.assertRaisesRegex(RuntimeError,'Mixed'):
            m.named_package_owner(self.data,{'packages':['vlc']},['vlc','htop'])
        with self.assertRaisesRegex(RuntimeError,'Mixed'):
            m.named_package_owner(self.data,{'packages':[]},['htop','missing'])
    def test_untracked_removal_refused(self):
        with patch.object(m,'box') as box:
            with self.assertRaisesRegex(RuntimeError,'untracked'): m.environment_mutation(self.data,'audio','remove',['vlc'])
            box.assert_not_called()
    def test_remove_records_inventory_and_reconciles(self):
        with patch.object(m,'box') as box,patch.object(m,'local_packages',side_effect=[{'htop'},set()]),patch.object(m,'package_versions',side_effect=[{'htop':'1'},{}]),patch.object(m,'capture'),patch.object(m,'sync_environment_exports') as sync:
            tid=m.environment_mutation(self.data,'audio','remove',['htop'])
        self.assertIn(call('sudo','pacman','-R','--','htop'),box.call_args_list)
        self.assertEqual(self.entry['packages'],[])
        sync.assert_called_once_with(self.data,'audio')
        record=m.read_transaction(tid)
        self.assertEqual(record['state'],'complete')
        self.assertEqual(record['before'],{'htop':'1'})
        self.assertEqual(record['after'],{})
        self.assertEqual(m.BOX,'arch-apps')
    def test_failed_transaction_has_recovery_reference(self):
        sid='c'*16; snapshots={'snapshots':{sid:{'versions':{'htop':'1'}}}}
        with patch.object(m,'stopped_environment'),patch.object(m,'snapshot_registry',return_value=snapshots),patch.object(m,'create_snapshot',return_value=sid),patch.object(m,'box'),patch.object(m,'package_versions',return_value={'htop':'1'}),patch.object(m,'install_in_environment',side_effect=RuntimeError('failure')):
            with self.assertRaisesRegex(RuntimeError,'failure'):
                m.environment_mutation(self.data,'audio','install',['vlc'],checkpoint=True)
        paths=list(m.transaction_dir().glob('*.json'))
        self.assertEqual(len(paths),1)
        record=m.read_transaction(paths[0].stem)
        self.assertEqual(record['state'],'failed')
        self.assertEqual(record['snapshot'],sid)
        self.assertEqual(record['error'],'RuntimeError')
    def test_checkpoint_failure_blocks_mutation(self):
        with patch.object(m,'stopped_environment',side_effect=RuntimeError('running')),patch.object(m,'install_in_environment') as install:
            with self.assertRaisesRegex(RuntimeError,'running'):
                m.environment_mutation(self.data,'audio','install',['vlc'],checkpoint=True)
            install.assert_not_called()
        self.assertFalse(m.transaction_dir().exists())
    def test_checkpoint_inventory_drift_blocks_mutation(self):
        sid='c'*16; snapshots={'snapshots':{sid:{'versions':{'htop':'1'}}}}
        with patch.object(m,'stopped_environment'),patch.object(m,'snapshot_registry',return_value=snapshots),patch.object(m,'create_snapshot',return_value=sid),patch.object(m,'box'),patch.object(m,'package_versions',return_value={'htop':'2'}),patch.object(m,'install_in_environment') as install:
            with self.assertRaisesRegex(RuntimeError,'changed after checkpoint'):
                m.environment_mutation(self.data,'audio','install',['vlc'],checkpoint=True)
            install.assert_not_called()
    def test_update_checks_prior_tracked_packages(self):
        with patch.object(m,'box'),patch.object(m,'ensure_ntsync'),patch.object(m,'local_packages',return_value=set()),patch.object(m,'package_versions',side_effect=[{'htop':'1'},{}]),patch.object(m,'sync_environment_exports') as sync:
            with self.assertRaisesRegex(RuntimeError,'Previously tracked'):
                m.environment_mutation(self.data,'audio','update')
            sync.assert_not_called()
        record=m.read_transaction(next(m.transaction_dir().glob('*.json')).stem)
        self.assertEqual(record['state'],'failed')
    def test_update_all_prevalidates_identities(self):
        self.data['environments']['broken']={'state':'pending','packages':[]}
        with patch.object(m,'environment_mutation') as mutate:
            with self.assertRaisesRegex(RuntimeError,'incomplete'): m.update_named_environments(self.data)
            mutate.assert_not_called()
    def test_journal_path_validation(self):
        for tid in ('../escape','a'*15):
            with self.assertRaises(RuntimeError): m.transaction_path(tid)
    def test_checkpoint_config_blocks_batch_update(self):
        with patch.object(m,'configured_checkpoint',return_value=True),patch.object(m,'environment_mutation') as mutate:
            with self.assertRaisesRegex(RuntimeError,'individually'): m.update_named_environments(self.data)
            mutate.assert_not_called()

if __name__=='__main__': unittest.main()
