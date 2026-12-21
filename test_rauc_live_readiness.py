import copy
import json
import runpy
import subprocess
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_test')
BASE={'booted':'A','boot_primary':'rootfs.0','slots':[
    {'rootfs.0':{'state':'booted','bootname':'A'}},
    {'rootfs.1':{'state':'inactive','bootname':'B'}}]}

class RaucLiveReadinessTests(unittest.TestCase):
    def status(self,data):
        result=mock.Mock(returncode=0,stdout=json.dumps(data))
        with mock.patch.object(M['shutil'],'which',return_value='/usr/bin/rauc'), mock.patch.object(M['sp'],'run',return_value=result) as command:
            result=M['inspect_rauc_slot_status']()
            command.assert_called_once_with(['/usr/bin/rauc','status','--output-format=json'],capture_output=True,text=True,timeout=15,check=False)
            return result

    def test_real_status_projection(self):
        result=self.status(BASE)
        self.assertEqual(result['status'],'observed')
        self.assertEqual(result['booted_slot'],'rootfs.0')
        self.assertEqual(result['boot_primary'],'rootfs.0')

    def test_ambiguous_or_malformed_evidence_rejected(self):
        cases=[]
        for change in ('duplicate','two_boots','mismatch','missing','unknown_primary'):
            data=copy.deepcopy(BASE)
            if change=='duplicate': data['slots'].append(copy.deepcopy(data['slots'][0]))
            elif change=='two_boots': data['slots'][1]['rootfs.1']['state']='booted'
            elif change=='mismatch': data['booted']='B'
            elif change=='missing': del data['slots']
            else: data['boot_primary']='rootfs.9'
            cases.append(data)
        for data in cases:
            with self.subTest(data=data): self.assertEqual(self.status(data)['status'],'unavailable')

    def test_errors_and_timeout_do_not_grant_readiness(self):
        with mock.patch.object(M['shutil'],'which',return_value='/usr/bin/rauc'), mock.patch.object(M['sp'],'run',side_effect=subprocess.TimeoutExpired('rauc',15)):
            self.assertEqual(M['inspect_rauc_slot_status']()['status'],'unavailable')
        with mock.patch.dict(M['system_update_readiness'].__globals__,{'inspect_system_update':lambda:{}, 'inspect_rauc_slot_status':lambda:{'status':'observed'},'inspect_update_boot_identity':lambda:{'status':'observed'}}):
            result=M['system_update_readiness']()
            self.assertEqual(result['readiness'],'blocked')
            self.assertFalse(result['real_update_blocking_enabled'])
            self.assertTrue(result['reasons'])

    def test_json_duplicate_keys_are_rejected(self):
        response=mock.Mock(returncode=0,stdout='{"booted":"A","booted":"B","slots":[]}')
        with mock.patch.object(M['shutil'],'which',return_value='/usr/bin/rauc'), mock.patch.object(M['sp'],'run',return_value=response):
            self.assertEqual(M['inspect_rauc_slot_status']()['status'],'unavailable')

    def test_storage_recovery_is_reported_without_claiming_update_enforcement(self):
        inventory={'growth':{'status':'pending'},'transactions':{'status':'observed','unresolved':[]},
                   'replication_jobs':{'status':'observed','unresolved':[{'id':'a'*16,'state':'failed'}]}}
        overrides={'inspect_system_update':lambda:{},'inspect_rauc_slot_status':lambda:{'status':'observed'},
                   'inspect_update_boot_identity':lambda:{'status':'observed'},'adoption_host_recovery_inventory':lambda:inventory}
        with mock.patch.dict(M['system_update_readiness'].__globals__,overrides):result=M['system_update_readiness']()
        self.assertFalse(result['real_update_blocking_enabled'])
        self.assertTrue(any('image growth' in reason for reason in result['reasons']))
        self.assertTrue(any('Replication jobs' in reason for reason in result['reasons']))
        self.assertEqual(result['host_storage_recovery'],inventory)

    def test_explicit_running_config_is_reported_as_a_blocker(self):
        running={'status':'observed','configuration_argument':'present'}
        overrides={'inspect_system_update':lambda:{'running_rauc':running},'inspect_rauc_slot_status':lambda:{'status':'observed'},
                   'inspect_update_boot_identity':lambda:{'status':'observed'}}
        with mock.patch.dict(M['system_update_readiness'].__globals__,overrides):result=M['system_update_readiness']()
        self.assertTrue(any('explicit configuration argument' in reason for reason in result['reasons']))
        self.assertFalse(result['real_update_blocking_enabled'])

    def test_present_timer_marker_is_attention_not_proof_of_failure(self):
        marker={'status':'present','timer_count':2}
        running={'status':'observed','configuration_argument':'not_observed'}
        overrides={'inspect_system_update':lambda:{'running_rauc':running,'timer_marker':marker},
                   'inspect_rauc_slot_status':lambda:{'status':'observed'},'inspect_update_boot_identity':lambda:{'status':'observed'}}
        with mock.patch.dict(M['system_update_readiness'].__globals__,overrides):result=M['system_update_readiness']()
        self.assertTrue(any('update may be active' in reason for reason in result['reasons']))
        self.assertEqual(result['update_path']['timer_marker'],marker)
        self.assertFalse(result['real_update_blocking_enabled'])

    def test_operation_query_only_reads_fixed_rauc_property(self):
        for value in ('idle','installing'):
            response=mock.Mock(returncode=0,stdout='s "'+value+'"\n')
            with mock.patch.object(M['shutil'],'which',return_value='/usr/bin/busctl'),mock.patch.object(M['sp'],'run',return_value=response) as run:
                result=M['inspect_rauc_operation']()
            self.assertEqual(result['status'],'observed');self.assertEqual(result['operation'],value)
            self.assertEqual(run.call_args.args[0],['/usr/bin/busctl','--system','--no-pager','get-property',
                             'de.pengutronix.rauc','/','de.pengutronix.rauc.Installer','Operation'])
            self.assertIn('does not fence',result['warning'])

    def test_operation_unavailable_or_unknown_never_means_idle(self):
        with mock.patch.object(M['shutil'],'which',return_value=None):
            self.assertEqual(M['inspect_rauc_operation']()['status'],'unavailable')
        with mock.patch.object(M['shutil'],'which',return_value='/usr/bin/busctl'):
            for response in (mock.Mock(returncode=1,stdout='s "idle"'),mock.Mock(returncode=0,stdout='s "unknown"'),
                             mock.Mock(returncode=0,stdout='s "idle"\ns "installing"')):
                with mock.patch.object(M['sp'],'run',return_value=response):
                    self.assertEqual(M['inspect_rauc_operation']()['status'],'unavailable')
            with mock.patch.object(M['sp'],'run',side_effect=subprocess.TimeoutExpired('busctl',10)):
                self.assertEqual(M['inspect_rauc_operation']()['status'],'unavailable')

    def test_installing_operation_is_reported_without_enforcement_claim(self):
        overrides={'inspect_system_update':lambda:{},'inspect_rauc_slot_status':lambda:{'status':'observed'},
                   'inspect_update_boot_identity':lambda:{'status':'observed'},
                   'inspect_rauc_operation':lambda:{'status':'observed','operation':'installing'}}
        with mock.patch.dict(M['system_update_readiness'].__globals__,overrides):result=M['system_update_readiness']()
        self.assertTrue(any('installation in progress' in reason for reason in result['reasons']))
        self.assertFalse(result['real_update_blocking_enabled'])

if __name__=='__main__': unittest.main()
