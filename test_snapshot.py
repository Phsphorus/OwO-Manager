# SPDX-License-Identifier: Apache-2.0
import importlib.machinery, importlib.util, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, call
loader=importlib.machinery.SourceFileLoader('owo_snapshot_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.scope={'uuid':'verified','graph_root':str(self.root),'primary':'arch-apps'}
        for k,v in {'STATE':self.root/'state','STORE':self.root,'MAN':self.root/'exports.json','BOX':'arch-apps'}.items():
            p=patch.object(m,k,v); p.start(); self.addCleanup(p.stop)
        self.envs=m.environment_registry(self.scope); self.data=m.snapshot_registry(self.scope)
        p=patch.object(m,'storage_preflight'); p.start(); self.addCleanup(p.stop)
        self.sid='a'*16; self.ident='b'*64; self.image='c'*64; self.tag=m.snapshot_tag(self.sid)
        self.versions={'htop':'3.4.0-1'}
        self.entry={'tag':self.tag,'environment':'default','container_id':self.ident,'image_id':self.image,
            'state':'ready','versions':self.versions,'packages':['htop'],'created':'2026-12-16T00:00:00Z'}
    def fake_call(self,*args,**kwargs):
        if args[:3]==('podman','container','inspect'):
            return '1048576\n' if '--size' in args else 'exited\n'
        if args[:2]==('podman','commit'): return self.image+'\n'
        raise AssertionError(args)
    def test_create_and_verify(self):
        with patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'call',side_effect=self.fake_call) as invoke,patch.object(m,'snapshot_inspect_image',return_value=self.image),patch.object(m,'snapshot_versions',return_value=self.versions),patch.object(m.os,'urandom',return_value=bytes.fromhex(self.sid)),patch.object(m.sp,'run',return_value=SimpleNamespace(returncode=1)),patch.object(m.shutil,'disk_usage',return_value=SimpleNamespace(free=2**30)):
            m.create_snapshot(self.envs,self.data,'default')
        self.assertIn(call('podman','commit','--quiet','--pause=true','--include-volumes=false',self.ident,self.tag,capture=True),invoke.call_args_list)
        self.assertEqual(m.snapshot_registry(self.scope)['snapshots'][self.sid]['state'],'ready')
    def test_running_source_refused(self):
        with patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'call',return_value='running\n') as invoke:
            with self.assertRaisesRegex(RuntimeError,'stop the environment'): m.create_snapshot(self.envs,self.data,'default')
        self.assertFalse((m.STATE/'snapshots.json').exists())
        self.assertEqual(invoke.call_count,1)
    def test_low_space_refused(self):
        with patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'call',side_effect=self.fake_call),patch.object(m,'storage_preflight',side_effect=RuntimeError('Insufficient free')),patch.object(m.sp,'run') as run:
            with self.assertRaisesRegex(RuntimeError,'Insufficient free'): m.create_snapshot(self.envs,self.data,'default')
        run.assert_not_called()
    def test_image_inventory_no_host_mounts(self):
        with patch.object(m,'call',return_value='htop 3.4.0-1\n') as invoke:
            self.assertEqual(m.snapshot_versions(self.image),self.versions)
        args=invoke.call_args.args
        self.assertIn('--network=none',args); self.assertIn('--read-only',args)
        self.assertIn('--pull=never',args); self.assertIn('--image-volume=ignore',args)
        self.assertNotIn('--volume',args); self.assertNotIn('--privileged',args)
    def test_pending_snapshot_not_restorable(self):
        self.data['snapshots'][self.sid]=dict(self.entry,state='pending')
        with patch.object(m,'create_environment') as create:
            with self.assertRaisesRegex(RuntimeError,'incomplete'): m.restore_snapshot(self.envs,self.data,self.sid,'recovered')
        create.assert_not_called()
    def test_changed_image_not_restorable(self):
        self.data['snapshots'][self.sid]=self.entry
        with patch.object(m,'snapshot_inspect_image',return_value='d'*64),patch.object(m,'create_environment') as create:
            with self.assertRaisesRegex(RuntimeError,'identity changed'): m.restore_snapshot(self.envs,self.data,self.sid,'recovered')
        create.assert_not_called()
    def test_restore_stages_new_environment(self):
        self.data['snapshots'][self.sid]=self.entry
        with patch.object(m,'snapshot_inspect_image',return_value=self.image),patch.object(m,'snapshot_versions',return_value=self.versions),patch.object(m,'create_environment') as create:
            m.restore_snapshot(self.envs,self.data,self.sid,'recovered')
        create.assert_called_once_with(self.envs,'recovered',image=self.tag,snapshot=self.entry)
    def test_restore_cannot_replace_primary_or_existing(self):
        self.envs['environments']['audio']={}
        with patch.object(m,'snapshot_inspect_image') as inspect:
            for name in ('default','audio'):
                with self.assertRaises(RuntimeError): m.restore_snapshot(self.envs,self.data,self.sid,name)
        inspect.assert_not_called()
    def test_registry_scope(self):
        self.data['snapshots'][self.sid]=self.entry; m.save_snapshots(self.data)
        self.assertEqual(m.snapshot_registry(self.scope),self.data)
        with self.assertRaisesRegex(RuntimeError,'identity mismatch'): m.snapshot_registry(dict(self.scope,uuid='other'))
    def test_inventory_mismatch_leaves_recovery_pending(self):
        with patch.object(m.os,'urandom',return_value=bytes.fromhex(self.sid)),patch.object(m.sp,'run',return_value=SimpleNamespace(returncode=1)),patch.object(m,'call',return_value=self.image),patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'box'),patch.object(m,'capture'),patch.object(m,'package_versions',return_value={'htop':'wrong'}):
            with self.assertRaisesRegex(RuntimeError,'inventory differs'): m.create_environment(self.envs,'recovered',image=self.tag,snapshot=self.entry)
        self.assertEqual(m.environment_registry(self.scope)['environments']['recovered']['state'],'pending')
        self.assertEqual(m.BOX,'arch-apps')

if __name__=='__main__': unittest.main()
