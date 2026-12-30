import gzip
import hashlib
import os
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M = runpy.run_path(str(Path(__file__).with_name('owo')), run_name='content_tests')['audit_package_contents'].__globals__
DIGEST = hashlib.sha256(b'expected').hexdigest()
MODE = {'type': 'file', 'mode': '644', 'uid': '0', 'gid': '0', 'sha256digest': DIGEST}


def observation(**changes):
    return {'status': 'ok', 'type': 'file', 'mode': 0o644, 'uid': 0, 'gid': 0, 'value': DIGEST, **changes}


class ContentAuditTests(unittest.TestCase):
    def test_timeout_error_omits_embedded_command_source(self):
        detail=M['concise_error'](subprocess.TimeoutExpired(['podman','-c','private implementation text'],30))
        self.assertIn('podman timed out after 30 seconds',detail)
        self.assertNotIn('private implementation text',detail)

    def test_inventory_and_metadata_path_validation(self):
        files, backups = M['parse_package_file_inventory']('%FILES%\netc/example.conf\nusr/share/\n\n%BACKUP%\netc/example.conf\t(null)\netc/old\t' + 'a'*32)
        self.assertEqual(files, {'/etc/example.conf', '/usr/share'})
        self.assertEqual(backups, {'/etc/example.conf'})
        with self.assertRaisesRegex(RuntimeError, 'Unsafe'):
            M['parse_package_file_inventory']('%FILES%\nusr/../etc/secret\n')
        raw = gzip.compress(b'#mtree\n/set type=file uid=0 gid=0 mode=644\n./caf\\303\\251\\040file sha256digest=' + DIGEST.encode() + b'\n')
        self.assertIn('/caf\u00e9 file', M['parse_package_mtree'](raw))

    def test_actual_probe_and_nul_framing(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root).resolve()
            regular = root/'file with spaces'; regular.write_bytes(b'expected')
            link = root/'link'; link.symlink_to('file with spaces\n')
            directory = root/'directory'; directory.mkdir()
            redirect = root/'redirect'; redirect.symlink_to(root)
            paths = [regular, link, directory, root/'missing', redirect/regular.name]
            result = subprocess.run(['/usr/bin/bash', '-c', M['PACKAGE_CONTENT_PROBE']], input=b'\0'.join(os.fsencode(p) for p in paths)+b'\0', capture_output=True, check=True, timeout=20)
            rows = result.stdout.decode().split('\0')[:-1]
            self.assertEqual(len(rows), 35)
            rows = [rows[i:i+7] for i in range(0,len(rows),7)]
            self.assertEqual(rows[0][1:3], ['ok','file']); self.assertEqual(rows[0][-1], DIGEST)
            self.assertEqual(rows[1][1:3], ['ok','link']); self.assertEqual(rows[1][-1], 'file with spaces\n')
            self.assertEqual(rows[2][1:3], ['ok','dir'])
            self.assertEqual(rows[3][1], 'missing'); self.assertEqual(rows[4][1], 'redirected')

    def test_attributes_content_and_backup_policy(self):
        f = M['package_content_finding']
        path = '/etc/example.conf'; entries = {path: MODE}
        self.assertIsNone(f('example',path,MODE,observation(),{path},entries))
        change = observation(value='f'*64)
        self.assertEqual(f('example',path,MODE,change,{path},entries)['category'],'modified-configuration')
        self.assertFalse(f('example',path,MODE,change,{path},entries)['critical'])
        for path in ('/etc/ssh/sshd_config','/etc/libexample.so','/usr/bin/example'):
            self.assertTrue(f('example',path,MODE,change,{path},{path:MODE})['critical'])
        self.assertTrue(f('example','/etc/example.conf',MODE,observation(mode=0o4755),{'/etc/example.conf'},entries)['critical'])
        link = dict(MODE,type='link',mode='777',link='target\\012')
        self.assertIsNone(f('example','/usr/bin/link',link,observation(type='link',mode=0o777,value='target\n'),set(),{}))
        self.assertTrue(f('example','/usr/bin/link',link,observation(type='link',mode=0o777,value='target'),set(),{})['critical'])

    def test_scoped_content_gate_preserves_journal_on_failure(self):
        class Baseline(list):
            patterns=[]
            evidence={}
        record={'id':'a'*16,'stage':'verification','integrity_before':[],'integrity_no_extract':[],
                'integrity_content_required':True,'targets':['example'],'before':{}}
        audit=mock.Mock(return_value={'healthy':False})
        with mock.patch.dict(M,{'package_health':lambda **_:Baseline(),'write_transaction':mock.Mock(),'transaction_content_audit':audit}):
            with self.assertRaisesRegex(RuntimeError,'Scoped package content audit failed'):
                M['verify_transaction_files'](record)
            audit.assert_called_once_with(record)
            M['write_transaction'].assert_called_once_with(record)
        record['stage']='build-preparation'
        audit.reset_mock()
        with mock.patch.dict(M,{'package_health':lambda **_:Baseline(),'write_transaction':mock.Mock(),'transaction_content_audit':audit}):
            M['verify_transaction_files'](record)
            audit.assert_not_called()

    def test_optional_omission_never_excuses_executable(self):
        path='/usr/share/locale/zh_Hant/LC_MESSAGES/example.mo'
        f=M['package_content_finding']; missing=observation(status='missing')
        self.assertFalse(f('example',path,MODE,missing,set(),{path:MODE})['critical'])
        executable=dict(MODE,mode='755')
        self.assertTrue(f('example',path,executable,missing,set(),{path:executable})['critical'])
        self.assertTrue(f('example','/usr/lib/libexample.so',MODE,missing,set(),{'/usr/lib/libexample.so':MODE})['critical'])

    def test_metadata_disagreement_retains_verified_intersection(self):
        mtree=b'#mtree\n/set type=file uid=0 gid=0 mode=644\n./usr/bin/example sha256digest='+DIGEST.encode()+b'\n./.PKGINFO\n./usr/bin/mtree-only\n'
        inventory='%FILES%\nusr/bin/example\nusr/bin/inventory-only\n'
        with mock.patch.dict(M,{'read_package_mtree':lambda *_:mtree,'read_package_file_inventory':lambda *_:inventory,'probe_package_content':mock.Mock(return_value={'/usr/bin/example':observation()})}):
            result=M['verify_package_contents']('example','1-1')
            M['probe_package_content'].assert_called_once_with(['/usr/bin/example'])
        self.assertEqual(result['files'],1)
        self.assertEqual(len(result['findings']),2)
        self.assertTrue(all(row['critical'] for row in result['findings']))

    def test_scoped_audit_and_changed_inventory(self):
        versions={'example':'1-1','other':'2-1'}
        record={'before':{'example':'1-0','other':'2-1'},'targets':['example']}
        self.assertEqual(M['affected_content_packages'](record,versions),['example'])
        verify=mock.Mock(return_value={'package':'example','version':'1-1','files':1,'findings':[{'category':'content-mismatch','critical':True}]})
        with mock.patch.dict(M,{'package_versions':lambda:versions,'capture':mock.Mock(),'verify_package_contents':verify,'write_transaction':mock.Mock()}):
            report=M['transaction_content_audit'](record,versions)
            self.assertFalse(report['healthy']); self.assertEqual(report['critical_findings'],1)
            self.assertEqual(record['content_integrity']['affected_packages'],['example'])
            M['write_transaction'].assert_called_once_with(record)
        verify.assert_called_once_with('example','1-1')
        with mock.patch.dict(M,{'package_versions':lambda:{},'capture':mock.Mock(),'verify_package_contents':lambda *_:{'files':1,'findings':[]}}):
            with self.assertRaisesRegex(RuntimeError,'inventory changed'):
                M['audit_package_contents'](versions,['example'])


if __name__=='__main__':
    unittest.main()
