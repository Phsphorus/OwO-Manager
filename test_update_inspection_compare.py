import copy
import importlib.machinery
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

loader=importlib.machinery.SourceFileLoader('owo_compare_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
owo=importlib.util.module_from_spec(spec)
loader.exec_module(owo)


def snapshot():
    fp={'status':'observed','sha256':'a'*64,'uid':0,'gid':0,'size':13,'mode':'0o755'}
    wrapper='/usr/lib/rauc/rauc-override.sh'
    unit='/usr/lib/systemd/system/rauc.service'
    dropin='/usr/lib/systemd/system/rauc.service.d/override.conf'
    return {'rauc_version':{'status':'observed','version':'rauc 1.15.2'},
            'rauc_service':{'status':'observed','exec_start_status':'observed',
                'exec_start_paths':[wrapper],'exec_start_metadata':{wrapper:fp},
                'unit_file_status':'observed','unit_file_metadata':{unit:copy.deepcopy(fp),dropin:copy.deepcopy(fp)},
                'properties':{'LoadState':'loaded','ActiveState':'inactive','SubState':'dead',
                              'FragmentPath':unit,'DropInPaths':dropin}},
            'candidate_configs':[{'path':'/etc/rauc/system.conf','status':'parsed','config_sha256':'b'*64,
                'handlers':{'pre-install':'/usr/lib/rauc/pre-install.sh'},'handler_metadata':{'pre-install':copy.deepcopy(fp)}}]}


class InspectionComparisonTests(unittest.TestCase):
    def test_matching_complete_inventory_is_not_authorization(self):
        a=snapshot()
        result=owo.compare_update_inspections(a,copy.deepcopy(a))
        self.assertEqual(result['comparison'],'partial_match')
        self.assertEqual(result['update_safety'],'unknown')
        self.assertIn('does not authorize',result['warning'])
        self.assertEqual(result['running_rauc_comparison'],'not_compared')

    def test_live_argument_change_is_detected_without_comparing_hidden_values(self):
        a=snapshot();a['running_rauc']={'status':'observed','configuration_argument':'not_observed',
                                      'configuration_candidate':None,'configuration_options_argument':'not_observed'}
        b=copy.deepcopy(a);b['running_rauc']['configuration_argument']='present'
        with self.assertRaisesRegex(RuntimeError,'running RAUC configuration argument'):owo.compare_update_inspections(a,b)
        a['running_rauc']['configuration_argument']='present'
        result=owo.compare_update_inspections(a,copy.deepcopy(a))
        self.assertEqual(result['running_rauc_comparison'],'argument_values_not_compared')
        self.assertEqual(result['comparison'],'partial_match')
        a['running_rauc']['configuration_candidate']='/etc/rauc/system.conf'
        result=owo.compare_update_inspections(a,copy.deepcopy(a))
        self.assertEqual(result['running_rauc_comparison'],'limited_observation_matches');self.assertEqual(result['comparison'],'match')

    def test_changed_config_handler_service_and_version_deny(self):
        a=snapshot()
        changes=[lambda x:x['candidate_configs'][0].__setitem__('config_sha256','c'*64),
                 lambda x:x['candidate_configs'][0]['handler_metadata']['pre-install'].__setitem__('sha256','d'*64),
                 lambda x:x['rauc_service']['unit_file_metadata']['/usr/lib/systemd/system/rauc.service.d/override.conf'].__setitem__('sha256','e'*64),
                 lambda x:x['rauc_service']['properties'].__setitem__('DropInPaths','/etc/systemd/system/new.conf'),
                 lambda x:x['rauc_version'].__setitem__('version','rauc 1.16')]
        for change in changes:
            b=copy.deepcopy(a); change(b)
            with self.assertRaisesRegex(RuntimeError,'Comparison denied'): owo.compare_update_inspections(a,b)

    def test_incomplete_or_malformed_never_matches(self):
        a=snapshot()
        mutations=[lambda x:x['candidate_configs'].clear(),
                   lambda x:x['candidate_configs'][0]['handler_metadata']['pre-install'].__setitem__('status','missing'),
                   lambda x:x['rauc_service'].__setitem__('exec_start_paths',[]),
                   lambda x:x['rauc_service'].__setitem__('status','unavailable'),
                   lambda x:x['rauc_service']['unit_file_metadata'].clear(),
                   lambda x:x['rauc_version'].__setitem__('status','unavailable')]
        for mutate in mutations:
            b=copy.deepcopy(a); mutate(b)
            with self.assertRaisesRegex(RuntimeError,'Comparison denied'): owo.compare_update_inspections(a,b)
            with self.assertRaisesRegex(RuntimeError,'Comparison denied'): owo.compare_update_inspections(b,b)

    def test_reports_which_inspection_is_incomplete(self):
        a=snapshot(); b=copy.deepcopy(a); b['rauc_version']['status']='unavailable'
        with self.assertRaisesRegex(RuntimeError,'current inspection incomplete or invalid: RAUC version unavailable'):
            owo.compare_update_inspections(a,b)
        with self.assertRaisesRegex(RuntimeError,'baseline incomplete or invalid: RAUC version unavailable'):
            owo.compare_update_inspections(b,a)

    def test_reports_all_changed_categories(self):
        a=snapshot(); b=copy.deepcopy(a)
        b['rauc_version']['version']='rauc 1.16'
        b['candidate_configs'][0]['config_sha256']='c'*64
        b['rauc_service']['unit_file_metadata']['/usr/lib/systemd/system/rauc.service']['sha256']='d'*64
        with self.assertRaises(RuntimeError) as caught: owo.compare_update_inspections(a,b)
        message=str(caught.exception)
        for category in ('RAUC version','systemd unit file identity','RAUC configuration or handler identity'):
            self.assertIn(category,message)

    def test_inactive_to_active_does_not_create_false_change(self):
        a=snapshot(); b=copy.deepcopy(a)
        b['rauc_service']['properties']['ActiveState']='active'
        self.assertEqual(owo.compare_update_inspections(a,b)['comparison'],'partial_match')

    def test_baseline_reader_denies_duplicate_json_symlink_and_oversize(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'baseline'
            p.write_text('{"x":1,"x":2}')
            with self.assertRaises(RuntimeError): owo.load_update_inspection(p)
            p.write_text('x'*(1024*1024+1))
            with self.assertRaises(RuntimeError): owo.load_update_inspection(p)
            p.unlink(); p.symlink_to('/etc/passwd')
            with self.assertRaises(RuntimeError): owo.load_update_inspection(p)
            p.unlink(); p.write_text(json.dumps(snapshot()))
            self.assertEqual(owo.load_update_inspection(p)['rauc_version']['version'],'rauc 1.15.2')


if __name__=='__main__': unittest.main()
