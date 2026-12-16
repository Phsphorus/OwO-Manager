# SPDX-License-Identifier: Apache-2.0
import importlib.machinery, importlib.util, json, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
loader=importlib.machinery.SourceFileLoader('owo_exports_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)
class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); root=Path(tmp.name)
        state=root/'state'; state.mkdir(); self.apps=root/'apps'; self.apps.mkdir(); self.bin=root/'bin'
        for k,v in {'H':root,'STATE':state,'MAN':state/'exports.json','BIN':self.bin,'APPS':self.apps,'STORE':root/'store','BOX':'arch-apps','UUID':'test-uuid','ISOLATED':False,'MARK':'# pkg-managed arch-apps\n'}.items():
            p=patch.object(m,k,v); p.start(); self.addCleanup(p.stop)
        self.versions={'alpha':'1-1','beta':'2-1'}; self.rows={'alpha':[['B','/usr/bin/alpha'],['A','/usr/share/applications/alpha.desktop']],'beta':[['B','/usr/bin/beta']]}
        self.data={'packages':['alpha','beta'],'apps':[]}
        self.scan=[]; self.export=[]; self.kde=[]; self.container_id='a'*64
        def capture(*args):
            if args==('pacman','-Q'): return ''.join(f'{p} {v}\n' for p,v in self.versions.items())
            self.assertEqual(args[:2],('/bin/bash','-ec')); names=list(args[4:]); self.scan.append(names)
            return ''.join(f'{p}\t{k}\t{f}\n' for p in names for k,f in self.rows[p])
        def box(*args):
            self.assertEqual(args[:2],('distrobox-export','--app')); name=Path(args[2]).name; self.export.append(name)
            (self.apps/('arch-apps-'+name)).write_text('[Desktop Entry]\nName=Example\nExec=example\n')
        def call(*args,**kw):
            self.assertEqual(args[:3],('podman','inspect','--type')); return self.container_id+'\n'
        for key,side_effect in [('capture',capture),('box',box),('call',call)]:
            p=patch.object(m,key,side_effect=side_effect); p.start(); self.addCleanup(p.stop)
        p=patch.object(m.shutil,'which',side_effect=lambda name,**kw:'/usr/bin/kbuildsycoca6' if name=='kbuildsycoca6' else None); p.start(); self.addCleanup(p.stop)
        p=patch.object(m.sp,'run',side_effect=lambda *a,**kw:self.kde.append(a)); p.start(); self.addCleanup(p.stop)
    def sync(self,force=False):
        self.scan.clear(); self.export.clear(); self.kde.clear(); m.sync(self.data,force=force)
        self.data=json.loads(m.MAN.read_text())
    def test_cold_batch_and_warm_noop(self):
        self.sync(); self.assertEqual(self.scan,[['alpha','beta']]); self.assertEqual(self.export,['alpha.desktop']); self.assertEqual(len(self.kde),1)
        self.sync(); self.assertEqual(self.scan,[]); self.assertEqual(self.export,[]); self.assertEqual(self.kde,[])
    def test_new_package_only(self):
        self.sync(); self.versions['gamma']='1-1'; self.rows['gamma']=[['B','/usr/bin/gamma']]; self.data['packages'].append('gamma')
        self.sync(); self.assertEqual(self.scan,[['gamma']]); self.assertEqual(self.export,[]); self.assertEqual(self.kde,[]); self.assertTrue((self.bin/'gamma').is_file())
    def test_upgrade_only_changed_and_remove_stale(self):
        self.sync(); self.versions['alpha']='2-1'; self.rows['alpha']=[['A','/usr/share/applications/alpha.desktop']]
        self.sync(); self.assertEqual(self.scan,[['alpha']]); self.assertEqual(self.export,['alpha.desktop']); self.assertFalse((self.bin/'alpha').exists())
    def test_removed_package_no_rescan_and_cleanup(self):
        self.sync(); del self.versions['alpha']; self.sync(); self.assertEqual(self.scan,[]); self.assertEqual(self.export,[]); self.assertFalse((self.bin/'alpha').exists()); self.assertFalse((self.apps/'arch-apps-alpha.desktop').exists()); self.assertEqual(len(self.kde),1)
    def test_missing_and_modified_managed_launcher(self):
        self.sync(); launcher=self.apps/'arch-apps-alpha.desktop'; launcher.unlink()
        self.sync(); self.assertEqual(self.scan,[]); self.assertEqual(self.export,['alpha.desktop'])
        launcher.write_text(launcher.read_text()+'Comment=changed\n'); self.sync(); self.assertEqual(self.export,['alpha.desktop'])
    def test_unmanaged_collision_not_overwritten(self):
        launcher=self.apps/'arch-apps-alpha.desktop'; launcher.write_text('unmanaged')
        self.sync(); self.assertEqual(self.export,[]); self.assertEqual(launcher.read_text(),'unmanaged'); self.assertEqual(self.kde,[])
    def test_same_version_invalidation(self):
        self.sync(); m.invalidate_export_packages(self.data,['alpha']); self.sync(); self.assertEqual(self.scan,[['alpha']]); self.assertEqual(self.export,['alpha.desktop'])
    def test_explicit_full_rebuild(self):
        self.sync(); self.sync(force=True); self.assertEqual(self.scan,[['alpha','beta']]); self.assertEqual(self.export,['alpha.desktop'])
    def test_changed_container_invalidates(self):
        self.sync(); self.container_id='b'*64; self.sync(); self.assertEqual(self.scan,[['alpha','beta']]); self.assertEqual(self.export,['alpha.desktop'])
    def test_bad_cache_rescanned_not_used(self):
        self.sync(); self.data['export_cache']['packages']['alpha']['rows']=[['B','/etc/alpha']]; self.sync(); self.assertEqual(self.scan,[['alpha']]); self.assertTrue((self.bin/'alpha').exists())
    def test_failed_scan_preserves_existing_exports(self):
        self.sync(); self.versions['alpha']='3-1'
        with patch.object(m,'scan_package_exports',side_effect=RuntimeError('failed')):
            with self.assertRaises(RuntimeError): self.sync()
        self.assertTrue((self.bin/'alpha').exists()); self.assertTrue((self.apps/'arch-apps-alpha.desktop').exists())
    def test_failed_launcher_retried_without_rescanning(self):
        with patch.object(m,'box',side_effect=RuntimeError('failed')): self.sync()
        self.sync(); self.assertEqual(self.scan,[]); self.assertEqual(self.export,['alpha.desktop'])
if __name__=='__main__': unittest.main()
