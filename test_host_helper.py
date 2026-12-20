import importlib.machinery
import importlib.util
import subprocess
import unittest
import contextlib
import io
from pathlib import Path
from unittest.mock import patch

loader=importlib.machinery.SourceFileLoader('owo_host_helper_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
owo=importlib.util.module_from_spec(spec)
loader.exec_module(owo)


class HostHelperTests(unittest.TestCase):
    def invoke(self, args, callback=None):
        settings={'storage_uuid':None,'auto_isolate':False,'checkpoints':False}
        with patch.object(owo.os,'geteuid',return_value=1000), \
             patch.object(owo.Path,'exists',return_value=False), \
             patch.object(owo.Path,'is_file',return_value=False), \
             patch.object(owo,'settings',return_value=settings), \
             patch.object(owo,'update_manager',return_value=False), \
             patch.object(owo,'call',side_effect=callback) as call, \
             patch.object(owo.sys,'argv',['owo',*args]):
            owo.main()
        return call

    def test_root_only_helper_is_invoked_through_sudo(self):
        call=self.invoke(['install','--host','ntfsprogs'])
        call.assert_called_once_with('sudo','--',owo.HOST,'install','ntfsprogs')

    def test_all_host_management_commands_use_privileged_helper(self):
        for args,expected in [(['host-list'],('list',)),(['host-track','gimp'],('track','gimp')),
                              (['host-forget','gimp'],('forget','gimp')),(['restore'],('restore',)),
                              (['remove','--host','gimp'],('remove','gimp'))]:
            with self.subTest(args=args):
                call=self.invoke(args)
                call.assert_called_once_with('sudo','--',owo.HOST,*expected)

    def test_sudo_or_helper_failure_propagates_without_fallback(self):
        failure=subprocess.CalledProcessError(1,['sudo'])
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke(['install','--host','ntfsprogs'],callback=failure)

    def test_invalid_package_never_invokes_sudo(self):
        with patch.object(owo.os,'geteuid',return_value=1000), \
             patch.object(owo.Path,'exists',return_value=False), \
             patch.object(owo,'settings',return_value={'storage_uuid':None,'auto_isolate':False,'checkpoints':False}), \
             patch.object(owo,'update_manager',return_value=False),patch.object(owo,'call') as call, \
             patch.object(owo.sys,'argv',['owo','install','--host','../bad']):
            with self.assertRaises(RuntimeError): owo.main()
            call.assert_not_called()

    def test_status_does_not_claim_invisible_helper_is_missing(self):
        output=io.StringIO()
        with patch.object(owo,'ISOLATED',True),patch.object(owo,'guard'), \
             patch.object(owo,'settings',return_value={'offload_path':'/example','auto_update':False}), \
             patch.object(owo,'call'),patch.object(owo.Path,'is_file',return_value=False), \
             contextlib.redirect_stdout(output):
            owo.status()
        self.assertIn('not verified; may be root-only',output.getvalue())
        self.assertNotIn('not installed',output.getvalue())


if __name__=='__main__': unittest.main()
