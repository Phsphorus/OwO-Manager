# SPDX-License-Identifier: Apache-2.0
import importlib.machinery, importlib.util, json, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, call
loader=importlib.machinery.SourceFileLoader('owo_env_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.store=self.root/'graph'; self.store.mkdir()
        self.scope={'uuid':'verified','graph_root':str(self.store),'primary':'arch-apps'}
        self.box='owo-env-'+'a'*16; self.ident='b'*64
        for k,v in {'STATE':self.root/'state','STORE':self.store,'BOX':'arch-apps','UUID':'verified'}.items():
            p=patch.object(m,k,v); p.start(); self.addCleanup(p.stop)
        self.data=m.environment_registry(self.scope)
        p=patch.object(m,'storage_preflight'); p.start(); self.addCleanup(p.stop)
        p=patch.object(m,'direct_package_preflight'); p.start(); self.addCleanup(p.stop)
        p=patch.object(m,'record_package_origins'); p.start(); self.addCleanup(p.stop)
        p=patch.object(m,'package_versions',return_value={}); p.start(); self.addCleanup(p.stop)
        p=patch.object(m,'guarded_pacman',side_effect=lambda *a:m.box('sudo','pacman',*a)); p.start(); self.addCleanup(p.stop)
    def ready(self):
        self.data['environments']['audio']={'container':self.box,'container_id':self.ident,'state':'ready','packages':['vlc']}
    def test_empty_registry_does_not_create_or_adopt_containers(self):
        self.assertEqual(self.data,{'schema':1,'scope':self.scope,'environments':{}})
        self.assertFalse((m.STATE/'environments.json').exists())
    def test_scope_verifies_graph_root(self):
        with patch.object(m,'setup_for_launch'),patch.object(m,'call',return_value=str(self.store)),patch.object(m,'mount_info',return_value={'uuid':'verified'}):
            self.assertEqual(m.environment_scope(),self.scope)
        with patch.object(m,'setup_for_launch'),patch.object(m,'call',return_value=str(self.root)),patch.object(m,'mount_info',return_value={'uuid':'verified'}):
            with self.assertRaisesRegex(RuntimeError,'graph root'): m.environment_scope()
    def test_registry_roundtrip_and_backup(self):
        self.ready(); m.save_environments(self.data)
        self.assertEqual(m.environment_registry(self.scope),self.data)
        self.data['environments']['audio']['packages'].append('htop'); m.save_environments(self.data)
        previous=json.loads((m.STATE/'environments.json.previous').read_text())
        self.assertEqual(previous['environments']['audio']['packages'],['vlc'])
    def test_registry_wrong_storage_rejected(self):
        self.ready(); m.save_environments(self.data)
        with self.assertRaisesRegex(RuntimeError,'identity mismatch'): m.environment_registry(dict(self.scope,uuid='other'))
    def test_duplicate_container_rejected(self):
        self.ready(); self.data['environments']['other']=dict(self.data['environments']['audio'])
        m.save_environments(self.data)
        with self.assertRaisesRegex(RuntimeError,'duplicate'): m.environment_registry(self.scope)
    def test_replaced_container_rejected(self):
        self.ready()
        with patch.object(m,'environment_id',return_value='c'*64):
            with self.assertRaisesRegex(RuntimeError,'identity changed'): m.ready_environment(self.data,'audio')
    def test_create_new_environment_without_modifying_primary(self):
        with patch.object(m.os,'urandom',return_value=bytes.fromhex('a'*16)),patch.object(m.sp,'run',return_value=SimpleNamespace(returncode=1)),patch.object(m,'call') as invoke,patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'box') as box:
            m.create_environment(self.data,'audio')
        self.assertEqual(invoke.call_args.args,('distrobox','create','--yes','--name',self.box,'--image','docker.io/library/archlinux:latest'))
        box.assert_called_once_with('true')
        self.assertEqual(m.BOX,'arch-apps')
        self.assertEqual(m.environment_registry(self.scope)['environments']['audio']['state'],'ready')
    def test_interrupted_create_stays_pending(self):
        with patch.object(m.os,'urandom',return_value=bytes.fromhex('a'*16)),patch.object(m.sp,'run',return_value=SimpleNamespace(returncode=1)),patch.object(m,'call',side_effect=RuntimeError('download failed')):
            with self.assertRaisesRegex(RuntimeError,'download failed'): m.create_environment(self.data,'audio')
        self.assertEqual(m.environment_registry(self.scope)['environments']['audio']['state'],'pending')
        with self.assertRaisesRegex(RuntimeError,'incomplete'): m.ready_environment(self.data,'audio')
    def test_no_overwrite_existing_container(self):
        with patch.object(m.sp,'run',return_value=SimpleNamespace(returncode=0)),patch.object(m,'call') as invoke:
            with self.assertRaisesRegex(RuntimeError,'unused'): m.create_environment(self.data,'audio')
            invoke.assert_not_called()
        self.assertEqual(self.data['environments'],{})
    def test_install_scopes_ntsync_and_package_manager(self):
        self.ready(); observed=[]
        def box(*args): observed.append((m.BOX,args))
        with patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'box',side_effect=box),patch.object(m,'ensure_ntsync') as ntsync,patch.object(m,'local_packages',return_value={'vlc','htop'}):
            m.install_in_environment(self.data,'audio',['htop'])
        self.assertEqual(observed,[(self.box,('true',)),(self.box,('sudo','pacman','-Su','--needed','--','htop'))])
        ntsync.assert_called_once_with(['htop'])
        self.assertEqual(m.BOX,'arch-apps')
        self.assertEqual(self.data['environments']['audio']['packages'],['htop','vlc'])
    def test_failed_install_restores_primary_context(self):
        self.ready()
        with patch.object(m,'environment_id',return_value=self.ident),patch.object(m,'box',side_effect=RuntimeError('failed')):
            with self.assertRaisesRegex(RuntimeError,'failed'): m.install_in_environment(self.data,'audio',['htop'])
        self.assertEqual(m.BOX,'arch-apps')
        self.assertEqual(self.data['environments']['audio']['packages'],['vlc'])
    def test_run_does_not_mutate_primary(self):
        self.ready(); m.save_environments(self.data)
        with patch.object(m,'environment_scope',return_value=self.scope),patch.object(m,'environment_id',return_value=self.ident),patch.object(m.os,'execvp') as launch:
            m.environment_command(['run','audio','vlc','/some path'])
        launch.assert_called_once_with('distrobox',m.environment_launch_argv(self.box,['vlc','/some path']))
    def test_bare_command_uses_container_system_path(self):
        argv=m.environment_launch_argv(self.box,['gvim','argument with spaces','$(not-executed)'])
        self.assertEqual(argv[:7],['distrobox','enter',self.box,'--','/bin/sh','-c','PATH='+m.CONTAINER_COMMAND_PATH+'; export PATH; exec "$@"'])
        self.assertEqual(argv[7:],['owo-container','gvim','argument with spaces','$(not-executed)'])
        self.assertNotIn('.local/bin',m.CONTAINER_COMMAND_PATH)
    def test_explicit_path_is_preserved(self):
        self.assertEqual(m.environment_launch_argv(self.box,['/usr/bin/gvim','file']),['distrobox','enter',self.box,'--','/usr/bin/gvim','file'])
        self.assertEqual(m.environment_launch_argv(self.box,['./custom-script']),['distrobox','enter',self.box,'--','./custom-script'])
    def test_invalid_launch_command(self):
        for args in ([],[''],['--bad']):
            with self.assertRaises(RuntimeError): m.environment_launch_argv(self.box,args)
    def test_invalid_names(self):
        for name in ('default','../audio','AUDIO','-name','a'*33):
            with self.subTest(name=name),self.assertRaises(RuntimeError): m.create_environment(self.data,name)

if __name__=='__main__': unittest.main()
