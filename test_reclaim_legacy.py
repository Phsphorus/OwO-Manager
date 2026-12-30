import contextlib
import io
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='reclaim_legacy_tests')['storage_reclaim_plan'].__globals__
SNAPSHOT_BASELINE=M['snapshot_optional_baseline']
GRAPH='/verified/graph'
ID='a'*64
OTHER='b'*64
IMAGE='c'*64
SID='d'*16


def layer(letter):return GRAPH+'/overlay/'+letter*64+'/diff'


def graph_info(ident,upper,lower='',kind='container'):
    return {'Id':ident,'GraphDriver':{'Name':'overlay','Data':{'UpperDir':upper,'LowerDir':lower}},
            'State':{'Running':False},'RepoTags':[M['snapshot_tag'](SID)] if kind=='image' else None}


class ReclaimTests(unittest.TestCase):
    def test_unique_allocated_layers_exclude_all_shared_graph_resources(self):
        resources={('container',ID):{'upper':layer('1'),'layers':{layer('1'),layer('2')}},
                   ('container',OTHER):{'upper':layer('3'),'layers':{layer('3'),layer('2')}},
                   ('image',IMAGE):{'upper':layer('2'),'layers':{layer('2'),layer('4')}}}
        allocated=mock.Mock(return_value=1024)
        with mock.patch.dict(M,{'allocated_overlay_bytes':allocated}):
            result=M['reclaim_estimate'](resources,('container',ID),only_upper=True)
            self.assertEqual(result['estimated_reclaimable_bytes'],1024)
            allocated.assert_called_once_with(layer('1'));allocated.reset_mock()
            result=M['reclaim_estimate'](resources,('image',IMAGE))
            self.assertEqual(result['shared_overlay_layers'],1);allocated.assert_called_once_with(layer('4'))

    def test_layer_path_must_stay_in_verified_overlay_graph(self):
        self.assertEqual(M['overlay_layer_paths'](graph_info(ID,layer('1'),layer('2')),GRAPH),(layer('1'),{layer('1'),layer('2')}))
        for path in ('/outside/overlay/'+'1'*64+'/diff',GRAPH+'/overlay/../diff',GRAPH+'/overlay/'+'1'*64+'/merged'):
            with self.assertRaises(RuntimeError):M['overlay_layer_paths'](graph_info(ID,path),GRAPH)

    def test_allocated_size_uses_verified_rootless_path(self):
        target=layer('1')
        call=mock.Mock(side_effect=[target+'\n','4096\t'+target+'\n'])
        with mock.patch.dict(M,{'call':call}):self.assertEqual(M['allocated_overlay_bytes'](target),4096)
        self.assertIn('unshare',call.call_args.args);self.assertIn('--block-size=1',call.call_args.args)
        with mock.patch.dict(M,{'call':mock.Mock(return_value='/unexpected\n')}):
            with self.assertRaisesRegex(RuntimeError,'symlinks'):M['allocated_overlay_bytes'](target)

    def test_environment_cannot_delete_unresolved_mutation_even_with_yes(self):
        data={'scope':{'graph_root':GRAPH},'environments':{'audio':{'container_id':ID,'container':'owo-env-'+'1'*16,'state':'ready'}}}
        remove=mock.Mock()
        with mock.patch.dict(M,{'pending_transactions':lambda *_:[{'id':'1'*16}], 'call':remove}):
            with self.assertRaisesRegex(RuntimeError,'unresolved package transaction'):M['environment_delete'](data,'audio',yes=True)
        remove.assert_not_called()

    def test_reclaim_plan_accounts_for_running_and_unresolved_environment(self):
        entry={'container_id':ID,'container':'box','state':'ready'};envs={'environments':{'audio':entry}};scope={'graph_root':GRAPH}
        info=graph_info(ID,layer('1'));info['State']['Running']=True
        resources={('container',ID):{'upper':layer('1'),'layers':{layer('1')},'info':info}}
        with mock.patch.dict(M,{'ready_environment':lambda *_:'box','environment_id':lambda _:ID,'pending_transactions':lambda *_:[{'id':'1'*16}],
                                'graph_inspect':lambda *_:info,'graph_layer_inventory':lambda _:resources,'allocated_overlay_bytes':lambda _:4096}):
            result=M['storage_reclaim_plan'](scope,envs,{},'env','audio')
        self.assertFalse(result['eligible']);self.assertEqual(len(result['blockers']),2)
        self.assertEqual(result['estimated_reclaimable_bytes'],4096)

    def test_completed_or_aborted_snapshot_reference_eligible_only_after_review(self):
        self.assertTrue(M['resolved_snapshot_reference']({'state':'complete'}))
        self.assertTrue(M['resolved_snapshot_reference']({'state':'failed','stage':'aborted-without-mutation','mutation_started':False,'resolution':'unchanged-inventory-and-integrity-verified'}))
        self.assertFalse(M['resolved_snapshot_reference']({'state':'failed','mutation_started':True}))

    def test_observed_reclaim_delta_logged_even_if_negative(self):
        log=mock.Mock()
        with mock.patch.dict(M,{'storage_free_observation':lambda:98,'operation_event':log}),contextlib.redirect_stdout(io.StringIO()):
            M['report_reclaim_delta']('snapshot',SID,100)
        self.assertEqual(log.call_args.kwargs['observed_delta'],-2)


class LegacyBaselineTests(unittest.TestCase):
    def setUp(self):
        self.scope={'uuid':'fixture','primary':'arch-apps','graph_root':GRAPH}
        self.before={'demo':'1-1'};self.row=['demo','/usr/share/locale/zh_Hant/']
        self.baseline=M['PackageIntegrityBaseline']([self.row],['usr/share/locale/*'])
        self.current=M['PackageIntegrityBaseline']([self.row],['usr/share/locale/*'],{'demo':{'mtree_sha256':'a'*64}})
        self.record={'schema':1,'id':'1'*16,'state':'failed','scope':self.scope,'environment':'audio','container_id':ID,
                     'before':self.before,'snapshot':SID,'action':'install','targets':['missing']}
        self.envs={'scope':self.scope,'environments':{'audio':{}}}
        self.entry={'container_id':ID,'environment':'audio','versions':self.before,'image_id':IMAGE}
        self.verify=mock.Mock(side_effect=lambda record,*args,**kwargs:record.update(resolution='unchanged-inventory-verified'))
        self.journal=mock.Mock()
        self.patch=mock.patch.dict(M,{'ready_environment':lambda *_:'box','environment_id':lambda _:ID,'environment_scope':lambda:self.scope,
            'pending_transactions':lambda *_:[self.record],'snapshot_registry':lambda _: {},'ready_snapshot':lambda *_:self.entry,
            'snapshot_versions':lambda _:self.before,'snapshot_optional_baseline':lambda _:self.baseline,
            'snapshot_inspect_image':lambda _:IMAGE,'package_versions':lambda:self.before,'package_health':lambda **kw:self.current,
            'box':mock.Mock(),'write_transaction':self.journal,'transaction_verify':self.verify})
        self.patch.start();self.addCleanup(self.patch.stop)

    def test_legacy_baseline_explicit_resolution_preserves_unknown_mutation_stage(self):
        with mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='y'),contextlib.redirect_stdout(io.StringIO()):
            M['transaction_verify_legacy_baseline'](self.record,self.envs)
        self.assertEqual(self.record['schema'],1);self.assertNotIn('mutation_started',self.record)
        self.assertEqual(self.record['resolution'],'legacy-checkpoint-inventory-and-integrity-verified')
        self.assertEqual(self.record['legacy_checkpoint_evidence']['image_id'],IMAGE)
        self.verify.assert_called_once()

    def test_legacy_baseline_refuses_new_omission_or_inventory_change(self):
        self.current.append(['demo','/usr/share/locale/fr/'])
        with self.assertRaisesRegex(RuntimeError,'differs'):M['transaction_verify_legacy_baseline'](self.record,self.envs)
        self.verify.assert_not_called();self.journal.assert_not_called()
        self.current.pop()
        with mock.patch.dict(M,{'package_versions':lambda:{'demo':'2-1'}}):
            with self.assertRaisesRegex(RuntimeError,'differs'):M['transaction_verify_legacy_baseline'](self.record,self.envs)

    def test_snapshot_baseline_uses_readonly_networkless_image(self):
        output='OWO_NOEXTRACT\nusr/share/locale/*\nOWO_MISSING\ndemo /usr/share/locale/zh_Hant/\nOWO_STATUS_1\n'
        call=mock.Mock(return_value=output)
        with mock.patch.dict(M,{'call':call}):
            result=SNAPSHOT_BASELINE(IMAGE)
        self.assertEqual(result,[self.row]);self.assertIn('--read-only',call.call_args.args);self.assertIn('--network=none',call.call_args.args)


if __name__=='__main__':unittest.main()
