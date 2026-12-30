import contextlib
import io
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import switch_root
import test_switch_root as old

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='relocation_service_tests')['relocation_user_service_plan'].__globals__
FINGERPRINT='a'*64


class RelocationRootServiceTests(unittest.TestCase):
    def test_service_plan_and_stop_are_root_journaled_before_mount_preparation(self):
        fixture=old.SwitchWorkflowTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        args=(*old.ARGS[1:4],old.ARGS[0],'inner-uuid')
        mounts={old.ARGS[1]:{'uuid':'AAAA','fsroot':'/','maj:min':'1:1'},old.ARGS[2]:{'uuid':'BBBB','fsroot':'/','maj:min':'2:2'}}
        with mock.patch.multiple(switch_root,find_mount=mock.Mock(side_effect=mounts.__getitem__),
                                 verify_relocation_source_active=mock.Mock(),check_backing_types=mock.Mock(),
                                 shutil_disk_free=mock.Mock(return_value=100*1024**3)):
            fixture.run_action('relocate-begin',*args)
        unit={'unit':'hush.service','fingerprint':FINGERPRINT}
        fixture.run_action('relocate-service-plan',json.dumps([unit]))
        status=fixture.run_action('status');self.assertEqual(status['user_services'],[unit]);self.assertEqual(status['quiesced_services'],[])
        with mock.patch.object(switch_root,'relocation_prepare_mounts') as prepare:
            with self.assertRaisesRegex(ValueError,'not all been quiesced'):fixture.run_action('relocate-prepare')
            prepare.assert_not_called()
        with self.assertRaisesRegex(ValueError,'identity changed'):
            fixture.run_action('relocate-service-plan',json.dumps([{'unit':'hush.service','fingerprint':'b'*64}]))
        with self.assertRaises(ValueError):fixture.run_action('relocate-service-stopped','hush.service','b'*64)
        fixture.run_action('relocate-service-stopped','hush.service',FINGERPRINT)
        with mock.patch.object(switch_root,'relocation_prepare_mounts',side_effect=lambda original,record,save:save('copy-ready')):
            fixture.run_action('relocate-prepare')
        self.assertEqual(fixture.run_action('status')['quiesced_services'],['hush.service'])
        fixture.run_action('cancel');self.assertEqual(fixture.fstab.read_bytes(),old.FSTAB)

    def test_root_forbids_nonunit_or_duplicate_identity(self):
        self.assertEqual(switch_root.relocation_service_plan_valid([{'unit':r'app-owo\x2dservice.service','fingerprint':FINGERPRINT}]),{r'app-owo\x2dservice.service'})
        for unit in ('../service','-bad','hush.service\nmalicious','hush.mount'):
            with self.assertRaises(ValueError):switch_root.relocation_service_plan_valid([{'unit':unit,'fingerprint':FINGERPRINT}])


class UserServiceQuiescenceTests(unittest.TestCase):
    def test_wrapper_identity_detects_owo_without_disclosing_script_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp);wrapper=home/'.local/bin/audio-hush';wrapper.parent.mkdir(parents=True)
            wrapper.write_text('#!/bin/sh\nexec "$HOME/.local/bin/owo" env run audio-dsp hushd\n')
            unit=home/'hush.service';unit.write_text('[Service]\n')
            def props(state):
                return ('Id=hush.service\nLoadState=loaded\nActiveState='+state+'\nFragmentPath='+str(unit)+'\n'
                        'ExecStart={ path='+str(wrapper)+' ; argv[]='+str(wrapper)+' ; ignore_errors=no ; start_time='+state+' ; }\nTriggeredBy=hush.timer\n')
            call=mock.Mock(side_effect=[props('active'),props('inactive')])
            with mock.patch.dict(M,{'H':home,'BIN':home/'bin','call':call}):
                active=M['relocation_user_service_observation']('hush.service','/var/mnt/Linux')
                inactive=M['relocation_user_service_observation']('hush.service','/var/mnt/Linux')
            self.assertTrue(active['evidence']);self.assertEqual(active['fingerprint'],inactive['fingerprint'])
            self.assertNotIn('hushd',json.dumps(active));self.assertEqual(active['triggers'],['hush.timer'])

    def test_activation_trigger_reviewed_before_service(self):
        hush={'unit':'hush.service','fingerprint':FINGERPRINT,'state':'active','evidence':['OwO wrapper'],'triggers':['hush.timer']}
        timer={'unit':'hush.timer','fingerprint':'b'*64,'state':'active','evidence':[],'triggers':[]}
        with mock.patch.dict(M,{'call':mock.Mock(return_value='hush.service loaded active running HUSH\n'),
                                'relocation_user_service_observation':lambda unit,root:hush.copy() if unit=='hush.service' else timer.copy()}):
            plan=M['relocation_user_service_plan']('/var/mnt/Linux')
        self.assertEqual([row['unit'] for row in plan],['hush.timer','hush.service'])

    def test_user_service_stop_planned_before_action_and_completion_recorded(self):
        service={'unit':'hush.service','fingerprint':FINGERPRINT,'state':'active','evidence':['OwO wrapper'],'triggers':[]}
        plan=mock.Mock(side_effect=[[service],[]]);observed=mock.Mock(side_effect=[service,{**service,'state':'inactive'}]);call=mock.Mock()
        with mock.patch.dict(M,{'relocation_user_service_plan':plan,'relocation_user_service_observation':observed,'call':call}),mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='y'),contextlib.redirect_stdout(io.StringIO()):
            M['relocation_quiesce_user_services']({'root':'/var/mnt/Linux'})
        self.assertIn('relocate-service-plan',call.call_args_list[0].args)
        self.assertEqual(call.call_args_list[1].args,('systemctl','--user','stop','--','hush.service'))
        self.assertIn('relocate-service-stopped',call.call_args_list[2].args)

    def test_graphical_application_must_be_closed_by_user(self):
        service={'unit':'app-notepad.service','fingerprint':FINGERPRINT,'state':'active','evidence':['OwO launcher'],'manual_close':True}
        call=mock.Mock()
        with mock.patch.dict(M,{'relocation_user_service_plan':lambda _: [service],'call':call}):
            with self.assertRaisesRegex(RuntimeError,'save their work'):M['relocation_quiesce_user_services']({'root':'/var/mnt/Linux'})
        call.assert_not_called()

    def test_declined_service_quiescence_performs_no_stop(self):
        service={'unit':'hush.service','fingerprint':FINGERPRINT,'state':'active','evidence':['OwO wrapper'],'triggers':[]}
        call=mock.Mock()
        with mock.patch.dict(M,{'relocation_user_service_plan':lambda _: [service],'call':call}),mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='n'),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'declined'):M['relocation_quiesce_user_services']({'root':'/var/mnt/Linux'})
        call.assert_not_called()


if __name__=='__main__':unittest.main()
