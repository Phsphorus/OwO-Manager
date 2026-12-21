import runpy
import os
import shutil
import subprocess
import sys
import io
import contextlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_running_rauc_test')


class RunningRaucTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.proc=Path(self.tmp.name);self.pid=1234
        self.directory=self.proc/str(self.pid);self.directory.mkdir()
        self.directory.joinpath('stat').write_bytes(b'1234 (rauc service) S '+b'0 '*18+b'777 0\n')
        self.state=SimpleNamespace(returncode=0,stdout='ActiveState=active\nMainPID=1234\n')

    def inspect(self,args,states=None):
        self.directory.joinpath('cmdline').write_bytes(b'\0'.join(args)+b'\0')
        responses=states if states is not None else [self.state,self.state]
        with mock.patch.object(M['shutil'],'which',return_value='/usr/bin/systemctl'),mock.patch.object(M['sp'],'run',side_effect=responses):
            return M['inspect_running_rauc'](self.proc)

    def test_reads_argument_presence_without_disclosing_secrets(self):
        result=self.inspect([b'/usr/bin/rauc',b'--conf=/private/secret.conf',b'--confopt=casync:storepath=secret',b'service'])
        self.assertEqual(result['status'],'observed');self.assertEqual(result['configuration_argument'],'present')
        self.assertIsNone(result['configuration_candidate']);self.assertEqual(result['configuration_options_argument'],'present')
        self.assertNotIn('secret',str(result))

    def test_known_candidate_and_absent_override_are_distinct(self):
        result=self.inspect([b'/usr/bin/rauc',b'--conf',b'/etc/rauc/system.conf',b'service'])
        self.assertEqual(result['configuration_candidate'],'/etc/rauc/system.conf')
        result=self.inspect([b'/usr/bin/rauc',b'--mount=/run/rauc',b'--override-boot-slot=B',b'service'])
        self.assertEqual(result['configuration_argument'],'not_observed');self.assertIsNone(result['configuration_candidate'])
        self.assertIn('not attested',result['limitations'][0])

    def test_process_change_and_bad_options_return_unavailable(self):
        changed=SimpleNamespace(returncode=0,stdout='ActiveState=active\nMainPID=9999\n')
        self.assertEqual(self.inspect([b'/usr/bin/rauc',b'service'],[self.state,changed])['status'],'unavailable')
        for args in ([b'/usr/bin/rauc',b'--conf'],[b'/usr/bin/rauc',b'--conf=',b'service'],
                     [b'/usr/bin/rauc',b'--conf=/a',b'-c',b'/b'],[b'/usr/bin/unexpected',b'service']):
            with self.subTest(args=args):self.assertEqual(self.inspect(args)['status'],'unavailable')

    def test_reused_pid_start_time_is_not_trusted(self):
        self.directory.joinpath('cmdline').write_bytes(b'/usr/bin/rauc\0service\0')
        old_open=M['os'].open
        def change(path,*args,**kwargs):
            fd=old_open(path,*args,**kwargs)
            if str(path).endswith('/cmdline'):
                self.directory.joinpath('stat').write_bytes(b'1234 (rauc service) S '+b'0 '*18+b'888 0\n')
            return fd
        with mock.patch.object(M['shutil'],'which',return_value='/usr/bin/systemctl'),mock.patch.object(M['sp'],'run',return_value=self.state),mock.patch.object(M['os'],'open',side_effect=change):
            result=M['inspect_running_rauc'](self.proc)
        self.assertEqual(result['status'],'unavailable')

    def test_config_option_value_is_not_misread_as_an_option(self):
        result=self.inspect([b'/usr/bin/rauc',b'--confopt',b'-confidential-token',b'service'])
        self.assertEqual(result['status'],'observed');self.assertEqual(result['configuration_argument'],'not_observed')
        self.assertEqual(result['configuration_options_argument'],'present');self.assertNotIn('confidential',str(result))

    def test_inactive_and_unreadable_process_are_not_evidence(self):
        inactive=SimpleNamespace(returncode=0,stdout='ActiveState=inactive\nMainPID=0\n')
        with mock.patch.object(M['shutil'],'which',return_value='/usr/bin/systemctl'),mock.patch.object(M['sp'],'run',return_value=inactive):
            self.assertEqual(M['inspect_running_rauc'](self.proc)['status'],'inactive')
        with mock.patch.object(M['shutil'],'which',return_value='/usr/bin/systemctl'),mock.patch.object(M['sp'],'run',return_value=self.state):
            self.assertEqual(M['inspect_running_rauc'](self.proc)['status'],'unavailable')

    @unittest.skipUnless(Path('/proc/self/stat').is_file() and shutil.which('sleep'),'live proc or sleep unavailable')
    def test_reads_real_process_but_does_not_attest_executable(self):
        process=subprocess.Popen(['/usr/bin/rauc','15'],executable=shutil.which('sleep'),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            state=SimpleNamespace(returncode=0,stdout='ActiveState=active\nMainPID='+str(process.pid)+'\n')
            with mock.patch.object(M['shutil'],'which',return_value='/usr/bin/systemctl'),mock.patch.object(M['sp'],'run',return_value=state):
                result=M['inspect_running_rauc']()
            self.assertEqual(result['status'],'observed');self.assertEqual(result['configuration_argument'],'not_observed')
            self.assertIn('not attested',result['limitations'][0])
        finally:
            process.terminate();process.wait(timeout=2)


class RaucTimerMarkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'active-timers'

    def inspect(self):return M['inspect_rauc_timer_marker'](self.path,os.getuid())

    def test_absent_marker_does_not_claim_timers_are_running(self):
        result=self.inspect();self.assertEqual(result['status'],'not_present')
        self.assertIn('does not prove',result['warning'])

    def test_valid_marker_reports_count_without_reading_timer_state(self):
        self.path.write_text('example.timer\nunit@name.timer\n')
        result=self.inspect();self.assertEqual(result['status'],'present');self.assertEqual(result['timer_count'],2)
        self.assertIn('active update',result['warning']);self.assertNotIn('unit@name',str(result))
        self.assertEqual(self.path.read_text(),'example.timer\nunit@name.timer\n')

    def test_empty_marker_is_still_present(self):
        self.path.touch();result=self.inspect()
        self.assertEqual(result['status'],'present');self.assertEqual(result['timer_count'],0)

    def test_symlink_invalid_duplicate_and_unsafe_permissions_are_unavailable(self):
        self.path.symlink_to('/etc/passwd');self.assertEqual(self.inspect()['status'],'unavailable');self.path.unlink()
        for content in ('../bad.timer\n','one.timer\none.timer\n','unrelated.service\n'):
            self.path.write_text(content);self.assertEqual(self.inspect()['status'],'unavailable')
        self.path.write_text('one.timer\n');self.path.chmod(0o666)
        self.assertEqual(self.inspect()['status'],'unavailable')

    def test_disappearance_after_open_is_unavailable_not_absent(self):
        self.path.write_text('one.timer\n');original=M['os'].stat
        def disappear(path,*args,**kwargs):
            if Path(path)==self.path:raise FileNotFoundError('race')
            return original(path,*args,**kwargs)
        with mock.patch.object(M['os'],'stat',side_effect=disappear):result=self.inspect()
        self.assertEqual(result['status'],'unavailable')

    def test_timer_diagnostics_reports_states_without_mutating_units(self):
        self.path.write_text('one.timer\ntwo.timer\n')
        output='Id=one.timer\nLoadState=loaded\nActiveState=inactive\n\nId=two.timer\nLoadState=loaded\nActiveState=active\n'
        response=SimpleNamespace(returncode=0,stdout=output)
        with mock.patch.object(M['shutil'],'which',return_value='/usr/bin/systemctl'),mock.patch.object(M['sp'],'run',return_value=response) as run:
            result=M['inspect_rauc_timers'](self.path,os.getuid())
        self.assertEqual(result['status'],'observed')
        self.assertEqual(result['timers'],[{'unit':'one.timer','load':'loaded','active':'inactive'},
                                           {'unit':'two.timer','load':'loaded','active':'active'}])
        self.assertEqual(run.call_args.args[0],['/usr/bin/systemctl','show','--no-pager','--all',
                         '--property=Id,LoadState,ActiveState','--','one.timer','two.timer'])
        self.assertEqual(self.path.read_text(),'one.timer\ntwo.timer\n')
        self.assertIn('does not establish',result['warning'])

    def test_timer_diagnostics_refuses_marker_changes_and_ambiguous_status(self):
        self.path.write_text('one.timer\n')
        def change(*args,**kwargs):
            self.path.write_text('two.timer\n')
            return SimpleNamespace(returncode=0,stdout='Id=one.timer\nLoadState=loaded\nActiveState=active\n')
        with mock.patch.object(M['shutil'],'which',return_value='/usr/bin/systemctl'),mock.patch.object(M['sp'],'run',side_effect=change):
            result=M['inspect_rauc_timers'](self.path,os.getuid())
        self.assertEqual(result['status'],'unavailable');self.assertEqual(result['timers'],[])
        self.path.write_text('one.timer\n')
        response=SimpleNamespace(returncode=0,stdout='Id=other.timer\nLoadState=loaded\nActiveState=active\n')
        with mock.patch.object(M['shutil'],'which',return_value='/usr/bin/systemctl'),mock.patch.object(M['sp'],'run',return_value=response):
            self.assertEqual(M['inspect_rauc_timers'](self.path,os.getuid())['status'],'unavailable')

    def test_timer_diagnostics_with_missing_or_empty_marker_does_not_invoke_systemctl(self):
        with mock.patch.object(M['sp'],'run',side_effect=AssertionError('unexpected subprocess')):
            self.assertEqual(M['inspect_rauc_timers'](self.path,os.getuid())['status'],'not_present')
            self.path.touch()
            result=M['inspect_rauc_timers'](self.path,os.getuid())
        self.assertEqual(result['status'],'observed');self.assertEqual(result['timers'],[])

    def test_timer_command_dispatches_only_to_diagnostics(self):
        fn=mock.Mock(return_value={'status':'not_present','timers':[]})
        with mock.patch.object(sys,'argv',['owo','system-update','timers']),mock.patch.dict(M['main'].__globals__,{'inspect_rauc_timers':fn}),contextlib.redirect_stdout(io.StringIO()) as output:
            M['main']()
        fn.assert_called_once_with();self.assertIn('not_present',output.getvalue())


if __name__=='__main__':unittest.main()
