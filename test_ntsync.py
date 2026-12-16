# SPDX-License-Identifier: Apache-2.0
import importlib.machinery, importlib.util, tempfile, unittest, tarfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, call
loader=importlib.machinery.SourceFileLoader('owo_ntsync_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

class NTSyncTests(unittest.TestCase):
    def test_unrelated_package_is_untouched(self):
        with patch.object(m,'local_packages',return_value={'htop'}),patch.object(m,'ntsync_access') as access:
            m.ensure_ntsync(['element']); access.assert_not_called()

    def test_missing_host_or_container_device_refuses(self):
        for detail in ['Host device unavailable','Container device inaccessible']:
            with self.subTest(detail=detail),patch.object(m,'local_packages',return_value=set()),patch.object(m,'ntsync_access',return_value=(False,detail)),patch.object(m,'stage') as stage:
                with self.assertRaisesRegex(RuntimeError,detail): m.ensure_ntsync(['wine'])
                stage.assert_not_called()

    def test_existing_provider_and_upgrade(self):
        with patch.object(m,'local_packages',return_value={'wine'}),patch.object(m,'ntsync_access',return_value=(True,'ok')) as access,patch.object(m,'ntsync_provided',return_value=True),patch.object(m,'stage') as stage:
            m.ensure_ntsync(); access.assert_called_once(); stage.assert_not_called()

    def test_package_metadata_only(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'package.pkg.tar.gz'; m.ntsync_archive(p)
            with tarfile.open(p) as a:
                self.assertEqual(a.getnames(),['.PKGINFO'])
                meta=a.extractfile('.PKGINFO').read().decode()
                self.assertIn('pkgname = owo-host-ntsync\n',meta)
                self.assertIn('provides = NTSYNC-MODULE\n',meta)
                self.assertIn('arch = any\n',meta)
                self.assertNotIn('depend =',meta)

    def test_provider_install_and_cleanup(self):
        d='/usr/local/share/pkg-inputs/job.TEST'; dest=d+'/owo-host-ntsync-1.0-1-any.pkg.tar.gz'
        with patch.object(m,'local_packages',return_value=set()),patch.object(m,'ntsync_access',return_value=(True,'ok')),patch.object(m,'ntsync_provided',side_effect=[False,True]),patch.object(m,'stage',return_value=d),patch.object(m,'cp_into') as copy,patch.object(m,'package_names',return_value=[m.NTSYNC_PROVIDER]),patch.object(m,'box') as box,patch.object(m,'cleanup_stage') as cleanup:
            m.ensure_ntsync(['yabridge']); self.assertEqual(copy.call_args.args[1],dest)
            box.assert_called_once_with('sudo','pacman','-U','--asdeps','--noconfirm','--',dest)
            cleanup.assert_called_once_with(d)

    def test_failed_install_verification_cleans_up(self):
        with patch.object(m,'local_packages',return_value=set()),patch.object(m,'ntsync_access',return_value=(True,'ok')),patch.object(m,'ntsync_provided',side_effect=[False,False]),patch.object(m,'stage',return_value='/stage'),patch.object(m,'cp_into'),patch.object(m,'package_names',return_value=[m.NTSYNC_PROVIDER]),patch.object(m,'box'),patch.object(m,'cleanup_stage') as cleanup:
            with self.assertRaisesRegex(RuntimeError,'did not satisfy'): m.ensure_ntsync(['wine'])
            cleanup.assert_called_once_with('/stage')

    def test_deptest_distinguishes_failure(self):
        for code,out,err,expected in [(0,'','',True),(127,'NTSYNC-MODULE\n','',False),(1,'','database error',None),(127,'','podman error',None)]:
            with self.subTest(code=code,out=out),patch.object(m.sp,'run',return_value=SimpleNamespace(returncode=code,stdout=out,stderr=err)):
                if expected is None:
                    with self.assertRaises(RuntimeError): m.ntsync_provided()
                else: self.assertIs(m.ntsync_provided(),expected)

    def test_host_open_failure_never_probes_container(self):
        with patch.object(m.os,'open',side_effect=PermissionError('denied')),patch.object(m.sp,'run') as run:
            self.assertFalse(m.ntsync_access()[0]); run.assert_not_called()

    def test_container_probe_uses_nonroot_user(self):
        with patch.object(m.os,'open',return_value=10),patch.object(m.os,'fstat',return_value=SimpleNamespace(st_mode=m.stat.S_IFCHR)),patch.object(m.os,'close') as close,patch.object(m.os,'getuid',return_value=1000),patch.object(m.os,'getgid',return_value=1000),patch.object(m.sp,'run',return_value=SimpleNamespace(returncode=1)) as run:
            self.assertFalse(m.ntsync_access()[0]); close.assert_called_once_with(10)
            self.assertEqual(run.call_args.args[0][:5],['podman','exec','--user','1000:1000',m.BOX])

if __name__=='__main__': unittest.main()
