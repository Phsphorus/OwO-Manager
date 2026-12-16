# SPDX-License-Identifier: Apache-2.0
import importlib.machinery, importlib.util, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
loader=importlib.machinery.SourceFileLoader('owo_resource_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

class ResourceTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        for k,v in {'STATE':root/'state','H':root,'APPS':root/'apps','BIN':root/'bin','BOX':'arch-apps'}.items():
            p=patch.object(m,k,v); p.start(); self.addCleanup(p.stop)
        self.scope={'uuid':'verified','graph_root':'/graph','primary':'arch-apps'}
        self.ident='a'*64; self.container='owo-env-'+'b'*16; self.image='c'*64; self.sid='d'*16
        self.entry={'state':'ready','container':self.container,'container_id':self.ident,'packages':['htop']}
        self.envs={'schema':1,'scope':self.scope,'environments':{'test':self.entry}}
        self.snap={'state':'ready','tag':m.snapshot_tag(self.sid),'image_id':self.image,'container_id':self.ident,'environment':'test','created':'2026-12-16T00:00:00Z','packages':['htop'],'versions':{'htop':'1'}}
        self.snaps={'schema':1,'scope':self.scope,'snapshots':{self.sid:self.snap}}
    def test_default_cannot_be_deleted(self):
        with patch.object(m,'call') as run:
            with self.assertRaisesRegex(RuntimeError,'primary'): m.environment_delete(self.envs,'default',True)
            run.assert_not_called()
    def test_environment_deletion_exact_id(self):
        with patch.object(m,'resource_exists',side_effect=[True,False,False]),patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'stopped_environment'),patch.object(m,'call') as run,patch.object(m,'reconcile_environment_exports',return_value=False):
            m.environment_delete(self.envs,'test',True)
        run.assert_called_once_with('podman','rm',self.ident)
        self.assertEqual(m.environment_registry(self.scope)['environments'],{})
    def test_running_container_refused(self):
        with patch.object(m,'resource_exists',return_value=True),patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'stopped_environment',side_effect=RuntimeError('running')),patch.object(m,'call') as run:
            with self.assertRaisesRegex(RuntimeError,'running'): m.environment_delete(self.envs,'test',True)
            run.assert_not_called()
        self.assertEqual(self.entry['state'],'ready')
    def test_replaced_container_refused(self):
        with patch.object(m,'resource_exists',return_value=True),patch.object(m,'environment_id',return_value='e'*64),patch.object(m,'call') as run:
            with self.assertRaisesRegex(RuntimeError,'identity changed'): m.environment_delete(self.envs,'test',True)
            run.assert_not_called()
    def test_failed_delete_keeps_recoverable_registry(self):
        with patch.object(m,'resource_exists',return_value=True),patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'stopped_environment'),patch.object(m,'call',side_effect=RuntimeError('failure')):
            with self.assertRaisesRegex(RuntimeError,'failure'): m.environment_delete(self.envs,'test',True)
        self.assertEqual(m.environment_registry(self.scope)['environments']['test']['state'],'deleting')
    def test_resume_deleted_container(self):
        self.entry['state']='deleting'
        with patch.object(m,'resource_exists',return_value=False),patch.object(m,'call') as run,patch.object(m,'reconcile_environment_exports',return_value=False):
            m.environment_delete(self.envs,'test',True)
            run.assert_not_called()
        self.assertEqual(self.envs['environments'],{})
    def test_snapshot_delete_no_force_no_prune(self):
        with patch.object(m,'resource_exists',side_effect=[True,False]),patch.object(m,'snapshot_inspect_image',return_value=self.image),patch.object(m,'snapshot_dependents',return_value=[]),patch.object(m,'call') as run:
            m.snapshot_delete(self.snaps,self.sid,True)
        run.assert_called_once_with('podman','rmi','--no-prune',self.snap['tag'])
        self.assertEqual(m.snapshot_registry(self.scope)['snapshots'],{})
    def test_snapshot_in_use_preserved(self):
        with patch.object(m,'resource_exists',return_value=True),patch.object(m,'snapshot_inspect_image',return_value=self.image),patch.object(m,'snapshot_dependents',return_value=[self.ident]),patch.object(m,'call') as run:
            with self.assertRaisesRegex(RuntimeError,'existing container'): m.snapshot_delete(self.snaps,self.sid,True)
            run.assert_not_called()
    def test_failed_transaction_snapshot_protected(self):
        with patch.object(m,'snapshot_journal_references',return_value={self.sid:[{'state':'failed'}]}),patch.object(m,'resource_exists') as exists:
            with self.assertRaisesRegex(RuntimeError,'failed or pending'): m.snapshot_delete(self.snaps,self.sid,True,True)
            exists.assert_not_called()
    def test_completed_transaction_requires_explicit_history_retirement(self):
        with patch.object(m,'snapshot_journal_references',return_value={self.sid:[{'state':'complete'}]}):
            with self.assertRaisesRegex(RuntimeError,'--history'): m.snapshot_delete(self.snaps,self.sid,True)
    def test_retention_keeps_manual_and_failure_points(self):
        ids=[str(i)*16 for i in range(1,6)]
        self.snaps['snapshots']={sid:dict(self.snap,created='2026-12-1'+str(i)+'T00:00:00Z') for i,sid in enumerate(ids)}
        refs={ids[0]:[{'state':'complete'}],ids[1]:[{'state':'failed'}],ids[2]:[{'state':'complete'}],ids[4]:[{'state':'complete'}]}
        self.assertEqual(m.retention_candidates(self.snaps,1,refs),[ids[0],ids[2]])
    def test_retention_preview_never_deletes(self):
        with patch.object(m,'retention_candidates',return_value=[self.sid]),patch.object(m,'ready_snapshot',return_value=self.snap),patch.object(m,'snapshot_dependents',return_value=[]),patch.object(m,'snapshot_delete') as delete:
            m.snapshot_retention(self.snaps,1)
            delete.assert_not_called()
    def test_retention_range(self):
        for value in (0,1001,True):
            with self.assertRaises(RuntimeError): m.retention_candidates(self.snaps,value,{})


    def test_scoped_arguments_exclude_primary(self):
        self.assertEqual(m.scoped_placement_args(['test','--new','other','--','vim']),(['test'],'other',False,['vim']))
        for args in (['default','--','vim'],['test','--new','default','--','vim'],['test','test','--','vim']):
            with self.assertRaises(RuntimeError): m.scoped_placement_args(args)
    def test_scoped_preview_does_not_create_or_install(self):
        with patch.object(m,'snapshot_tracked',return_value=[]),patch.object(m,'ready_environment'),patch.object(m,'dependency_plan',return_value={'status':'conflict','detail':'conflict'}),patch.object(m,'create_environment') as create,patch.object(m,'environment_mutation') as mutate:
            m.scoped_placement(self.envs,['test'],'other',False,['vim'])
            create.assert_not_called(); mutate.assert_not_called()
    def test_scoped_unknown_failure_not_conflict(self):
        with patch.object(m,'snapshot_tracked',return_value=[]),patch.object(m,'ready_environment'),patch.object(m,'dependency_plan',return_value={'status':'blocked','detail':'missing Python'}),patch.object(m,'create_environment') as create:
            with self.assertRaisesRegex(RuntimeError,'not a confirmed conflict'): m.scoped_placement(self.envs,['test'],'other',False,['vim'])
            create.assert_not_called()
    def test_scoped_candidate_reuse(self):
        self.envs['environments']['other']=dict(self.entry,packages=[])
        with patch.object(m,'snapshot_tracked',return_value=[]),patch.object(m,'ready_environment'),patch.object(m,'dependency_plan',side_effect=[{'status':'conflict','detail':'conflict'},{'status':'compatible','detail':'ok'}]) as plan,patch.object(m,'environment_mutation') as mutate,patch.object(m,'create_environment') as create:
            m.scoped_placement(self.envs,['test','other'],None,False,['vim'])
            self.assertEqual([x.args[1] for x in plan.call_args_list],['test','other'])
            mutate.assert_not_called(); create.assert_not_called()

if __name__=='__main__': unittest.main()
