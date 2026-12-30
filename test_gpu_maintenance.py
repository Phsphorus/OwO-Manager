import hashlib
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import gpu_artifact_root as root

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='gpu_maintenance_tests')['gpu_profile_evidence'].__globals__


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        directory=Path(temp.name);self.runtime=directory/'runtime';self.state=directory/'state';self.unit=directory/'nvidia-auto.service'
        self.auto=self.runtime/'auto';self.auto.mkdir(parents=True)
        self.unit.write_text('[Service]\nType=oneshot\n')
        for name in root.MAINTENANCE_INPUTS:
            (self.auto/name).write_text(name+'\n')
        (self.auto/'SHA256SUMS').write_text(''.join(hashlib.sha256((self.auto/name).read_bytes()).hexdigest()+'  '+name+'\n' for name in ('source.tar.gz','rethunk.patch')))
        self.owner=os.getuid()
        self.service={'Id':'nvidia-auto.service','LoadState':'loaded','Type':'oneshot','FragmentPath':str(self.unit),
                      'DropInPaths':'','User':'','Group':'','ActiveState':'inactive',
                      'ExecStart':'{ path='+str(self.auto/'maintain.sh')+' ; argv[]='+str(self.auto/'maintain.sh')+' ; }'}
        self.candidate=lambda plan:{'status':'missing'}

    def plan(self):
        return root.inspect_maintenance(self.runtime,self.unit,self.owner,lambda _:self.service.copy())

    def test_manifest_and_service_identity(self):
        plan=self.plan()
        self.assertEqual(len(plan['identity']['inputs_sha256']),7)
        self.service['DropInPaths']='/unexpected'
        with self.assertRaisesRegex(ValueError,'definition'):self.plan()
        self.service['DropInPaths']=''
        (self.auto/'rethunk.patch').write_text('changed without manifest')
        with self.assertRaisesRegex(ValueError,'integrity mismatch'):self.plan()

    def test_approval_bound_to_source_and_service_survives_kernel_change(self):
        plan=self.plan()
        self.assertIsNone(root.maintenance_approval(plan,self.state,self.owner))
        approval=root.maintenance_approval(plan,self.state,self.owner,create=True)
        self.assertEqual(approval['fingerprint'],plan['fingerprint'])
        other={**plan,'kernel':'next-kernel'}
        self.assertEqual(root.maintenance_approval(other,self.state,self.owner),approval)
        (self.auto/'maintain.sh').write_text('different reviewed script')
        changed=self.plan()
        self.assertNotEqual(changed['fingerprint'],plan['fingerprint'])
        self.assertIsNone(root.maintenance_approval(changed,self.state,self.owner))

    def test_request_requires_approval_and_retains_interrupted_transaction(self):
        plan=self.plan();start=mock.Mock(side_effect=OSError('interrupted'))
        with self.assertRaisesRegex(ValueError,'approval'):root.request_maintenance(plan,self.state,self.owner,self.candidate,start)
        start.assert_not_called()
        root.maintenance_approval(plan,self.state,self.owner,create=True)
        with self.assertRaises(OSError):root.request_maintenance(plan,self.state,self.owner,self.candidate,start)
        recorded=root.read_state(self.state/'current.json',self.owner)
        self.assertEqual(recorded['phase'],'requested')
        retry=mock.Mock()
        result=root.request_maintenance(plan,self.state,self.owner,self.candidate,retry)
        self.assertEqual(result['last_request']['id'],recorded['id'])
        self.assertEqual(result['last_request']['phase'],'submitted')
        self.assertEqual(result['last_request']['attempts'],2)
        retry.assert_called_once()

    def test_refuses_quarantined_or_already_approved_candidate(self):
        plan=self.plan();root.maintenance_approval(plan,self.state,self.owner,create=True)
        start=mock.Mock()
        for status in ('quarantined','invalid-approved','verified'):
            with self.subTest(status=status):
                with self.assertRaises(ValueError):root.request_maintenance(plan,self.state,self.owner,lambda _:{'status':status},start)
        start.assert_not_called()

    def test_active_service_is_not_started_again(self):
        self.service['ActiveState']='activating';plan=self.plan()
        root.maintenance_approval(plan,self.state,self.owner,create=True)
        start=mock.Mock()
        result=root.request_maintenance(plan,self.state,self.owner,self.candidate,start)
        self.assertEqual(result['request'],'already-running');start.assert_not_called()

    def test_modinfo_multicall_entrypoint_preserved(self):
        # modinfo commonly resolves to kmod; its invocation name determines
        # which subcommand kmod runs.
        with mock.patch.object(Path,'resolve',return_value=Path('/usr/bin/kmod')),mock.patch.object(Path,'stat',return_value=SimpleNamespace(st_uid=0,st_mode=0o755)),mock.patch.object(Path,'lstat',return_value=SimpleNamespace(st_uid=0)),mock.patch.object(root.subprocess,'run',return_value=SimpleNamespace(stdout='verified')):
            root.module_info(Path('/fixture/nvidia.ko'))
            args=root.subprocess.run.call_args.args[0]
        self.assertEqual(args[0],'/usr/bin/modinfo')


class GPUProfileRecoveryTests(unittest.TestCase):
    def test_same_kernel_new_boot_requires_fresh_functional_verification(self):
        profile={'container_id':'a'*64,'capabilities':['cuda','nvenc']}
        report={'container_id':'a'*64,'host':{'kernel':'kernel','boot_id':'boot-one'},
                'ready':True,'capabilities':{'cuda':{'status':'passed'},'nvenc':{'status':'passed'}}}
        with mock.patch.dict(M,{'gpu_saved_report':lambda _:report}),mock.patch.object(M['os'],'uname',return_value=SimpleNamespace(release='kernel')):
            self.assertTrue(M['gpu_profile_evidence']({'audio':profile},'boot-one')['audio']['last_evidence_matches_boot_and_profile'])
            self.assertFalse(M['gpu_profile_evidence']({'audio':profile},'boot-two')['audio']['last_evidence_matches_boot_and_profile'])
            report['capabilities']['nvenc']['status']='failed'
            self.assertFalse(M['gpu_profile_evidence']({'audio':profile},'boot-one')['audio']['last_evidence_matches_boot_and_profile'])

    def test_probe_prerequisite_is_distinguished_from_runtime_failure(self):
        missing={'status':'failed','returncode':127,'stderr':'python3: command not found'}
        result=M['gpu_probe_diagnostics']('ai-cuda','cuda',missing)
        self.assertEqual(result['status'],'blocked')
        self.assertEqual(result['required_managed_packages'],['python'])
        self.assertIn('owo env install ai-cuda python',result['guidance'])
        runtime={'status':'failed','returncode':1,'stderr':'Cannot load libnvidia-encode.so.1'}
        self.assertEqual(M['gpu_probe_diagnostics']('ai-cuda','nvenc',runtime)['failure_category'],'runtime-library-missing')

    def test_explicit_application_health_command_uses_pinned_environment(self):
        ident='a'*64;plan={'container_id':ident,'capabilities':['cuda']};probe=mock.Mock(return_value={'status':'passed','returncode':0})
        with mock.patch.dict(M,{'gpu_nvidia_runtime_bridge':lambda *_:{'status':'verified-visible','container_path':'/verified'},'gpu_run_probe':probe}):
            result=M['gpu_application_command'](plan,['health-tool','--ready'],{})
        self.assertEqual(result['status'],'passed')
        self.assertEqual(probe.call_args.args[0][-3:],[ident,'health-tool','--ready'])
        self.assertIn('LD_LIBRARY_PATH=/verified',probe.call_args.args[0])

    def test_media_bridge_requires_same_version_for_every_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp);version='610.57.04'
            cuda=path/('libcuda.so.'+version);cuda.write_bytes(b'cuda');os.link(cuda,path/'libcuda.so.1')
            media=path/('libnvidia-encode.so.'+version);media.write_bytes(b'media');os.link(media,path/'libnvidia-encode.so.1')
            host={'nvidia':{'loaded_module_version':version,'kernel_module_compatible':True,'runtime_library_candidates':[{'path':tmp}]}}
            expected='\n'.join(f'{item.stat().st_dev}:{item.stat().st_ino}:{item.stat().st_size}' for item in sorted(path.iterdir()))
            probe=mock.Mock(return_value={'status':'passed','stdout':expected})
            with mock.patch.dict(M,{'gpu_trusted_runtime_path':lambda _:True,'gpu_run_probe':probe}):
                report=M['gpu_nvidia_runtime_bridge'](host,'a'*64)
                self.assertEqual(report['status'],'verified-visible');self.assertTrue(report['capability_libraries']['nvenc'])
                self.assertFalse(report['capability_libraries']['nvdec'])
                (path/'libnvidia-encode.so.1').unlink();(path/'libnvidia-encode.so.1').write_bytes(b'old')
                self.assertEqual(M['gpu_nvidia_runtime_bridge'](host,'a'*64)['status'],'unavailable')


if __name__=='__main__':unittest.main()
