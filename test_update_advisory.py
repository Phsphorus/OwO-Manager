import base64
import contextlib
import io
import json
import os
import runpy
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_update_advisory_test')


def readiness():
    return {'update_path':{'rauc_operation':{'status':'observed','operation':'idle'},
                           'timer_marker':{'status':'not_present'},
                           'running_rauc':{'status':'observed','configuration_argument':'not_observed'},
                           'private':'secret-token'},
            'host_storage_recovery':{'growth':{'status':'not_present'},
                                     'transactions':{'status':'observed','unresolved':[]},
                                     'replication_jobs':{'status':'observed','unresolved':[]}}}


class UpdateAdvisoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.ns=M['system_update_advisory'].__globals__

    def test_warning_preserves_user_choice_without_starting_an_update(self):
        with mock.patch.object(M['sp'],'run',side_effect=AssertionError('unexpected subprocess')):
            result=M['system_update_advisory'](readiness())
        self.assertEqual(result['severity'],'warning')
        self.assertEqual([a['id'] for a in result['actions']],['continue_standard','check_updates','cancel'])
        self.assertFalse(result['starts_update']);self.assertFalse(result['intercepts_updates'])
        self.assertNotIn('secret-token',str(result))
        self.assertIn('owo self-update check nightly',result['actions'][1]['commands'])

    def test_error_reports_specific_transaction_and_log_action(self):
        report=readiness();report['host_storage_recovery']['transactions']['unresolved']=[{'id':'a'*16,'state':'failed'}]
        result=M['system_update_advisory'](report)
        self.assertEqual(result['severity'],'error');self.assertEqual(result['actions'][2]['id'],'view_log')
        finding=next(x for x in result['findings'] if x['code']=='PACKAGE_TRANSACTION_UNRESOLVED')
        self.assertEqual(finding['next_steps'],['owo transaction info '+'a'*16])
        self.assertIn('continue_standard',[x['id'] for x in result['actions']])

    def test_unresolved_sync_is_advisory_and_points_to_logs(self):
        with mock.patch.dict(self.ns,{'sync_job_entries':lambda:[{'id':'b'*16,'state':'failed'}]}):
            result=M['system_update_advisory'](readiness())
        finding=next(x for x in result['findings'] if x['code']=='REPLICATION_SYNC_UNRESOLVED')
        self.assertEqual(finding['severity'],'error')
        self.assertIn('owo replication sync-log '+'b'*16,finding['next_steps'])
        self.assertIn('continue_standard',[a['id'] for a in result['actions']])
        self.assertFalse(result['intercepts_updates'])

    def test_timer_and_growth_findings_do_not_restart_timers(self):
        report=readiness();report['update_path']['timer_marker']={'status':'present'}
        report['host_storage_recovery']['growth']={'status':'pending'}
        with mock.patch.object(M['sp'],'run',side_effect=AssertionError('unexpected subprocess')):
            result=M['system_update_advisory'](report)
        self.assertEqual(result['severity'],'error')
        codes={x['code']:x for x in result['findings']}
        self.assertIn('owo system-update timers',codes['RAUC_TIMER_RECORD_PRESENT']['next_steps'])
        self.assertIn('owo storage',codes['IMAGE_GROWTH_PENDING']['next_steps'])

    def test_inspection_exception_is_reported_without_secret_text(self):
        with mock.patch.dict(self.ns,{'system_update_readiness':mock.Mock(side_effect=RuntimeError('private-secret'))}):
            result=M['system_update_advisory']()
        self.assertEqual(result['severity'],'error');self.assertNotIn('private-secret',str(result))
        self.assertTrue(any(x['code']=='INSPECTION_FAILED' for x in result['findings']))

    def test_baseline_change_is_warning_and_invalid_baseline_is_error(self):
        with mock.patch.dict(self.ns,{'load_update_inspection':lambda path:{},
                                     'compare_update_inspections':mock.Mock(side_effect=RuntimeError('Comparison denied: changed RAUC version'))}):
            result=M['system_update_advisory'](readiness(),baseline='/baseline')
        self.assertEqual(result['severity'],'warning')
        finding=next(x for x in result['findings'] if x['code']=='UPDATE_PATH_CHANGED')
        self.assertIn('RAUC version',finding['summary'])
        with mock.patch.dict(self.ns,{'load_update_inspection':mock.Mock(side_effect=RuntimeError('private-secret'))}):
            result=M['system_update_advisory'](readiness(),baseline='/baseline')
        self.assertEqual(result['severity'],'error');self.assertNotIn('private-secret',str(result))

    def test_log_save_is_private_and_never_overwrites(self):
        target=self.root/'update-log.json';report=M['system_update_advisory'](readiness())
        M['save_system_update_log'](str(target),report)
        self.assertEqual(target.stat().st_mode & 0o777,0o600);self.assertEqual(json.loads(target.read_text()),report)
        with self.assertRaisesRegex(RuntimeError,'already exists'):M['save_system_update_log'](str(target),report)
        self.assertEqual(json.loads(target.read_text()),report)

    def test_log_rejects_symlink_parent_and_existing_symlink(self):
        report=M['system_update_advisory'](readiness());alias=self.root/'alias';alias.symlink_to(self.root,target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError,'non-symlinked parent'):M['save_system_update_log'](str(alias/'log.json'),report)
        out=self.root/'link';out.symlink_to(self.root/'absent')
        with self.assertRaisesRegex(RuntimeError,'already exists'):M['save_system_update_log'](str(out),report)
        self.assertTrue(out.is_symlink())

    def test_log_command_saves_advisory_without_running_updater(self):
        target=self.root/'report.json'
        with mock.patch.dict(self.ns,{'system_update_readiness':lambda:readiness()}),mock.patch.object(M['sp'],'run',side_effect=AssertionError('unexpected subprocess')),contextlib.redirect_stdout(io.StringIO()) as output:
            M['system_update_report_command']('log',['--save',str(target)])
        self.assertEqual(json.loads(output.getvalue())['result'],'saved')
        self.assertEqual(json.loads(target.read_text())['severity'],'warning')

    def test_desktop_continue_is_only_a_preview(self):
        report=M['system_update_advisory'](readiness())
        replies=[mock.Mock(returncode=0,stdout='continue_standard\n'),mock.Mock(returncode=0,stdout='')]
        with mock.patch.dict(self.ns,{'system_update_advisory':lambda:report}),mock.patch.dict(os.environ,{'DISPLAY':':0'}),mock.patch.object(M['shutil'],'which',return_value='/usr/bin/kdialog'),mock.patch.object(M['sp'],'run',side_effect=replies) as run:
            result=M['system_update_prompt_preview']()
        self.assertEqual(result,{'decision':'continue_standard','preview':True,'update_started':False})
        self.assertEqual(run.call_count,2)
        self.assertTrue(all(call.args[0][0]=='/usr/bin/kdialog' for call in run.call_args_list))
        self.assertNotIn('Cancel',run.call_args_list[0].args[0])
        self.assertIn('No update was started',run.call_args.args[0][-1])

    def test_desktop_header_contains_external_question_mark_and_safe_text(self):
        report=M['system_update_advisory'](readiness())
        markup=M['update_warning_markup'](report)
        data=re.search(r'data:image/svg\+xml;base64,([^" ]+)',markup).group(1)
        svg=base64.b64decode(data).decode()
        self.assertIn('M30 5 C30 2',svg)
        self.assertIn('stroke="#ffffff"',svg)
        self.assertNotIn('M5 27L27 5',svg)
        self.assertIn('Preview only',markup)
        report['title']='<unsafe>'
        self.assertIn('&lt;unsafe&gt;',M['update_warning_markup'](report))

    def test_desktop_error_log_then_cancel(self):
        state=readiness();state['host_storage_recovery']['transactions']['unresolved']=[{'id':'b'*16,'state':'failed'}]
        report=M['system_update_advisory'](state)
        replies=[mock.Mock(returncode=0,stdout='view_log\n'),mock.Mock(returncode=0,stdout=''),mock.Mock(returncode=1,stdout='')]
        with mock.patch.dict(self.ns,{'system_update_advisory':lambda:report}),mock.patch.dict(os.environ,{'DISPLAY':':0'}),mock.patch.object(M['shutil'],'which',return_value='/usr/bin/kdialog'),mock.patch.object(M['sp'],'run',side_effect=replies) as run:
            result=M['system_update_prompt_preview']()
        self.assertEqual(result['decision'],'cancel')
        self.assertIn('owo transaction info '+'b'*16,run.call_args_list[1].args[0][-1])

    def test_desktop_update_check_is_check_only(self):
        report=M['system_update_advisory'](readiness())
        replies=[mock.Mock(returncode=0,stdout='check_updates'),mock.Mock(returncode=0,stdout='nightly'),
                 mock.Mock(returncode=0,stdout=''),mock.Mock(returncode=1,stdout='')]
        check=mock.Mock(return_value={'status':'available','installed_version':'3.1.0','candidate_version':'3.1.0'})
        with mock.patch.dict(self.ns,{'system_update_advisory':lambda:report,'check_manager_update':check}),mock.patch.dict(os.environ,{'DISPLAY':':0'}),mock.patch.object(M['shutil'],'which',return_value='/usr/bin/kdialog'),mock.patch.object(M['sp'],'run',side_effect=replies):
            result=M['system_update_prompt_preview']()
        check.assert_called_once_with('nightly');self.assertFalse(result['update_started'])

    def test_desktop_rejects_unexpected_choice(self):
        report=M['system_update_advisory'](readiness())
        with mock.patch.dict(self.ns,{'system_update_advisory':lambda:report}),mock.patch.dict(os.environ,{'DISPLAY':':0'}),mock.patch.object(M['shutil'],'which',return_value='/usr/bin/kdialog'),mock.patch.object(M['sp'],'run',return_value=mock.Mock(returncode=0,stdout='unexpected')):
            with self.assertRaisesRegex(RuntimeError,'Invalid desktop dialog selection'):M['system_update_prompt_preview']()

    def test_real_dialog_cancel_never_invokes_the_updater(self):
        report=M['system_update_advisory'](readiness());host=mock.Mock(side_effect=AssertionError('updater was selected'))
        with mock.patch.dict(self.ns,{'system_update_advisory':lambda:report,'system_update_host_program':host}),mock.patch.dict(os.environ,{'DISPLAY':':0'}),mock.patch.object(M['shutil'],'which',return_value='/usr/bin/kdialog'),mock.patch.object(M['sp'],'run',return_value=mock.Mock(returncode=1,stdout='')):
            result=M['system_update_prompt']()
        self.assertEqual(result['decision'],'cancel');self.assertFalse(result['update_started']);host.assert_not_called()

    def test_real_dialog_does_not_start_second_update(self):
        report=M['system_update_advisory'](readiness());host=mock.Mock(side_effect=AssertionError('started another update'))
        replies=[mock.Mock(returncode=0,stdout='continue_standard'),mock.Mock(returncode=0,stdout='')]
        with mock.patch.dict(self.ns,{'system_update_advisory':lambda:report,'system_update_host_program':host,'inspect_rauc_operation':lambda:{'status':'observed','operation':'installing'}}),mock.patch.dict(os.environ,{'DISPLAY':':0'}),mock.patch.object(M['shutil'],'which',return_value='/usr/bin/kdialog'),mock.patch.object(M['sp'],'run',side_effect=replies):
            result=M['system_update_prompt']()
        self.assertEqual(result['decision'],'already_in_progress');host.assert_not_called()

    def test_update_dialog_runs_real_child_only_after_continue(self):
        dialog=self.root/'kdialog';manager=self.root/'atomupd-manager';marker=self.root/'invoked'
        dialog.write_text('#!/usr/bin/python3\nimport sys\nif "--menu" in sys.argv: print("continue_standard")\n')
        manager.write_text('#!/usr/bin/python3\nimport os,sys\nopen(os.environ["OWO_TEST_MARKER"],"w").write(" ".join(sys.argv[1:]))\n')
        dialog.chmod(0o755);manager.chmod(0o755)
        report=M['system_update_advisory'](readiness())
        env={'DISPLAY':':0','OWO_TEST_MARKER':str(marker)}
        patches={'system_update_advisory':lambda:report,'system_update_host_program':lambda:str(manager),'inspect_rauc_operation':lambda:{'status':'observed','operation':'idle'}}
        with mock.patch.dict(self.ns,patches),mock.patch.dict(os.environ,env),mock.patch.object(M['shutil'],'which',return_value=str(dialog)),mock.patch.object(sys,'argv',['owo','system-update','start']),contextlib.redirect_stdout(io.StringIO()) as out,contextlib.redirect_stderr(io.StringIO()):
            M['main']()
        self.assertEqual(marker.read_text(),'update')
        result=json.loads(out.getvalue());self.assertTrue(result['update_requested']);self.assertEqual(result['manager_exit_code'],0)

    def test_real_dialog_reports_updater_failure(self):
        report=M['system_update_advisory'](readiness())
        replies=[mock.Mock(returncode=0,stdout='continue_standard'),mock.Mock(returncode=7),mock.Mock(returncode=0,stdout='')]
        patches={'system_update_advisory':lambda:report,'system_update_host_program':lambda:'/usr/bin/atomupd-manager','inspect_rauc_operation':lambda:{'status':'observed','operation':'idle'}}
        with mock.patch.dict(self.ns,patches),mock.patch.dict(os.environ,{'DISPLAY':':0'}),mock.patch.object(M['shutil'],'which',return_value='/usr/bin/kdialog'),mock.patch.object(M['sp'],'run',side_effect=replies) as run:
            with self.assertRaisesRegex(RuntimeError,'exit 7'):M['system_update_prompt']()
        self.assertEqual(run.call_args_list[1].args[0],['/usr/bin/atomupd-manager','update'])

    def test_real_dialog_can_install_manager_update_and_restart_itself(self):
        report=M['system_update_advisory'](readiness())
        replies=[mock.Mock(returncode=0,stdout='check_updates'),mock.Mock(returncode=0,stdout='nightly'),
                 mock.Mock(returncode=0,stdout=''),mock.Mock(returncode=0,stdout='')]
        check=mock.Mock(return_value={'status':'available','installed_version':'3.1.0','candidate_version':'3.1.0'})
        install=mock.Mock(return_value=True)
        class Restarted(BaseException):pass
        patches={'system_update_advisory':lambda:report,'check_manager_update':check,'nightly_update':install}
        with mock.patch.dict(self.ns,patches),mock.patch.dict(os.environ,{'DISPLAY':':0'}),mock.patch.object(M['shutil'],'which',return_value='/usr/bin/kdialog'),mock.patch.object(M['sp'],'run',side_effect=replies),mock.patch.object(os,'execv',side_effect=Restarted) as restart:
            with self.assertRaises(Restarted):M['system_update_prompt']()
        install.assert_called_once_with();restart.assert_called_once()
        self.assertEqual(restart.call_args.args[1][-2:],['system-update','start'])

    def test_declining_manager_update_never_installs_or_starts_os_update(self):
        report=M['system_update_advisory'](readiness())
        replies=[mock.Mock(returncode=0,stdout='check_updates'),mock.Mock(returncode=0,stdout='nightly'),
                 mock.Mock(returncode=1,stdout=''),mock.Mock(returncode=1,stdout='')]
        check=mock.Mock(return_value={'status':'available','installed_version':'3.1.0','candidate_version':'3.1.0'})
        install=mock.Mock(side_effect=AssertionError('install declined'));host=mock.Mock(side_effect=AssertionError('no OS update chosen'))
        patches={'system_update_advisory':lambda:report,'check_manager_update':check,'nightly_update':install,'system_update_host_program':host}
        with mock.patch.dict(self.ns,patches),mock.patch.dict(os.environ,{'DISPLAY':':0'}),mock.patch.object(M['shutil'],'which',return_value='/usr/bin/kdialog'),mock.patch.object(M['sp'],'run',side_effect=replies):
            result=M['system_update_prompt']()
        self.assertEqual(result['decision'],'cancel');install.assert_not_called();host.assert_not_called()

    def test_launcher_install_is_idempotent_and_preserves_collisions(self):
        exe=self.root/'owo';exe.write_text('#!/usr/bin/python3\n');apps=self.root/'applications'
        with mock.patch.dict(self.ns,{'EXE':exe,'APPS':apps}):
            result=M['system_update_install_launcher']();self.assertEqual(result['result'],'installed')
            path=Path(result['path']);text=path.read_text()
            self.assertIn('Terminal=true',text);self.assertIn('system-update start',text)
            self.assertEqual(M['system_update_install_launcher']()['result'],'already_installed')
            path.write_text('unrelated')
            with self.assertRaisesRegex(RuntimeError,'differs'):M['system_update_install_launcher']()
            self.assertEqual(path.read_text(),'unrelated')


if __name__=='__main__':unittest.main()
