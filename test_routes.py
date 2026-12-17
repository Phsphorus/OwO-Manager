# SPDX-License-Identifier: Apache-2.0
import importlib.machinery, importlib.util, hashlib, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
loader=importlib.machinery.SourceFileLoader('owo_routes_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

class RouteTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.bin=self.root/'.local/bin'; self.apps=self.root/'apps'
        self.primary=self.root/'primary'; self.ident='b'*64; self.container='owo-env-'+'a'*16
        for k,v in {'H':self.root,'BIN':self.primary,'APPS':self.apps,'STATE':self.root/'state','EXE':self.bin/'owo','BOX':'arch-apps'}.items():
            p=patch.object(m,k,v); p.start(); self.addCleanup(p.stop)
        p=patch.object(m.shutil,'which',return_value=None); p.start(); self.addCleanup(p.stop)
        self.entry={'container':self.container,'container_id':self.ident,'state':'ready','packages':['htop']}
        self.scope={'uuid':'verified','graph_root':'/test/graph','primary':'arch-apps'}
        self.data={'schema':1,'scope':self.scope,'environments':{'audio':self.entry}}
    def desired(self):
        return {'bin':{'htop':m.route_wrapper('audio',self.ident,'/usr/bin/htop')},'desktop':{}}
    def test_generated_wrapper_routes_identity_and_arguments(self):
        raw=self.desired()['bin']['htop']
        self.assertIn('env-exec audio '+self.ident+' /usr/bin/htop "$@"',raw)
        self.assertIn(m.ROUTE_MARK,raw)
    def test_desktop_preserves_exec_codes_and_disables_dbus(self):
        raw='[Desktop Entry]\nType=Application\nName=VLC\nName[de]=VLC\nExec=vlc -- %U\nTryExec=vlc\nPath=/tmp\nDBusActivatable=true\nIcon=vlc\nActions=Foo;\n[Desktop Action Foo]\nExec=other\n'
        text=m.desktop_route('audio',self.ident,raw)
        self.assertIn('env-exec audio '+self.ident+' vlc -- %U',text)
        self.assertIn('DBusActivatable=false',text)
        self.assertIn('Name[de]=VLC',text)
        for x in ('TryExec=','Path=','Actions=','Desktop Action','Exec=other'):
            self.assertNotIn(x,text)
    def test_duplicate_or_nonapplication_desktop_rejected(self):
        for raw in ('[Desktop Entry]\nType=Link\nName=x\nExec=x\n','[Desktop Entry]\nType=Application\nName=x\nExec=x\nExec=y\n'):
            with self.assertRaises(RuntimeError): m.desktop_route('audio',self.ident,raw)
    def test_reconcile_and_remove_only_owned(self):
        m.reconcile_environment_exports(self.entry,self.desired())
        self.assertTrue((self.bin/'htop').is_file())
        self.assertTrue(m.route_owned(self.bin/'htop',self.entry['exports']['bin']['htop'],'bin'))
        m.reconcile_environment_exports(self.entry,{'bin':{},'desktop':{}})
        self.assertFalse((self.bin/'htop').exists())
    def test_unmanaged_and_modified_files_preserved(self):
        self.bin.mkdir(parents=True); p=self.bin/'htop'; p.write_text('unmanaged')
        m.reconcile_environment_exports(self.entry,self.desired())
        self.assertEqual(p.read_text(),'unmanaged'); self.assertEqual(self.entry['exports']['bin'],{})
        p.unlink(); m.reconcile_environment_exports(self.entry,self.desired())
        p.write_text('user changed it')
        m.reconcile_environment_exports(self.entry,{'bin':{},'desktop':{}})
        self.assertEqual(p.read_text(),'user changed it')
    def test_existing_primary_command_wins(self):
        self.primary.mkdir(); (self.primary/'htop').write_text('primary')
        m.reconcile_environment_exports(self.entry,self.desired())
        self.assertFalse((self.bin/'htop').exists())
    def test_native_path_command_wins(self):
        with patch.object(m.shutil,'which',return_value='/usr/bin/htop'):
            m.reconcile_environment_exports(self.entry,self.desired())
        self.assertFalse((self.bin/'htop').exists())
    def test_two_environments_cannot_overwrite_cli_alias(self):
        m.reconcile_environment_exports(self.entry,self.desired())
        raw=(self.bin/'htop').read_text()
        other=dict(self.entry,container='owo-env-'+'c'*16,container_id='d'*64,exports={'bin':{},'desktop':{}})
        m.reconcile_environment_exports(other,{'bin':{'htop':m.route_wrapper('other','d'*64,'/usr/bin/htop')},'desktop':{}})
        self.assertEqual((self.bin/'htop').read_text(),raw)
        self.assertEqual(other['exports']['bin'],{})
    def test_stale_route_blocked(self):
        with patch.object(m,'environment_scope',return_value=self.scope),patch.object(m,'environment_registry',return_value=self.data),patch.object(m,'environment_id',return_value=self.ident),patch.object(m.os,'execvp') as invoke:
            with self.assertRaisesRegex(RuntimeError,'Stale environment launcher'): m.environment_exec(['audio','d'*64,'htop'])
            invoke.assert_not_called()
    def test_route_uses_named_container(self):
        with patch.object(m,'environment_scope',return_value=self.scope),patch.object(m,'environment_registry',return_value=self.data),patch.object(m,'environment_id',return_value=self.ident),patch.object(m.os,'execvp') as invoke:
            m.environment_exec(['audio',self.ident,'/usr/bin/htop','argument with spaces'])
        invoke.assert_called_once_with('distrobox',['distrobox','enter',self.container,'--','/usr/bin/htop','argument with spaces'])
    def test_registry_rejects_unsafe_export(self):
        self.entry['exports']={'bin':{'../file':'a'*64},'desktop':{}}
        with self.assertRaises(RuntimeError): m.validate_environment_exports(self.entry)

    def test_bare_desktop_command_uses_container_path(self):
        with patch.object(m,'environment_scope',return_value=self.scope),patch.object(m,'environment_registry',return_value=self.data),patch.object(m,'environment_id',return_value=self.ident),patch.object(m.os,'execvp') as invoke:
            m.environment_exec(['audio',self.ident,'gvim','file with spaces'])
        argv=invoke.call_args.args[1]
        self.assertEqual(argv[4:6],['/bin/sh','-c'])
        self.assertEqual(argv[-2:],['gvim','file with spaces'])
        self.assertNotIn('.local/bin',argv[6])

if __name__=='__main__': unittest.main()
