import contextlib
import io
import shutil
import tempfile
import importlib.machinery
import importlib.util
import subprocess
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path

loader=importlib.machinery.SourceFileLoader('owo_aur_key_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec);loader.exec_module(m)
FPR='14BCE4362749B2B51F8C71226C429F1D8D84F46E'
KEYID='6C429F1D8D84F46E'
def listing(fpr=FPR):return ('pub:::::::::\nfpr:::::::::'+fpr+':\nuid:::::::::Example:\n').encode()

class AurKeyReviewTests(unittest.TestCase):
    def test_srcinfo_extracts_only_full_fingerprints(self):
        with patch.object(m,'aur_container_command',return_value=('pkgbase = foo\n  validpgpkeys = '+FPR+'\n').encode()):
            self.assertEqual(m.aur_declared_fingerprints('/stage'),[FPR])
        with patch.object(m,'aur_container_command',return_value=('validpgpkeys = '+KEYID+'\n').encode()):
            with self.assertRaisesRegex(RuntimeError,'unsupported'):m.aur_declared_fingerprints('/stage')
    def test_missing_key_must_uniquely_match_recipe(self):
        self.assertEqual(m.aur_match_missing_keys([KEYID],[FPR]),[FPR])
        for missing,declared in (([KEYID],[]),([KEYID],['A'*24+KEYID,'B'*24+KEYID]),(['ABCD'],[FPR])):
            with self.subTest(missing=missing,declared=declared),self.assertRaises(RuntimeError):m.aur_match_missing_keys(missing,declared)
    def test_real_gpg_show_only_outputs_primary_fingerprint(self):
        sample=Path('/etc/apt/trusted.gpg.d/debian-archive-bookworm-stable.asc')
        if not shutil.which('gpg') or not sample.is_file():self.skipTest('GPG test fixture unavailable')
        with tempfile.TemporaryDirectory() as home:
            result=subprocess.run(['gpg','--no-options','--homedir',home,'--batch','--no-tty','--with-colons','--import-options','show-only','--dry-run','--import'],input=sample.read_bytes(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10)
        self.assertEqual(result.returncode,0)
        self.assertRegex(m.aur_primary_fingerprint(result.stdout),r'^[0-9A-F]{40,64}$')

    def test_primary_fingerprint_must_be_exact_and_unique(self):
        self.assertEqual(m.aur_primary_fingerprint(listing()),FPR)
        with self.assertRaises(RuntimeError):m.aur_primary_fingerprint(listing()+listing())
        with self.assertRaises(RuntimeError):m.aur_primary_fingerprint(b'pub:::::::::\nsub:::::::::\nfpr:::::::::'+FPR.encode()+b':\n')
    def test_key_is_reviewed_before_import_and_exact_bytes_used(self):
        responses=[b'',listing(),b'public-key',listing(),b'',listing()]
        with patch.object(m,'box') as box,patch.object(m,'aur_container_command',side_effect=responses) as cmd,patch.object(m.sys.stdin,'isatty',return_value=True),patch('builtins.input',return_value='y'),contextlib.redirect_stdout(io.StringIO()) as output:
            m.aur_review_import_key('/stage',FPR)
        calls=cmd.call_args_list
        self.assertIn('--recv-keys',calls[0].args[0]);self.assertEqual(calls[0].args[0][-1],FPR)
        self.assertIn('show-only',calls[3].args[0]);self.assertEqual(calls[3].kwargs['input_bytes'],b'public-key')
        self.assertEqual(calls[4].args[0],['gpg','--batch','--no-tty','--import'])
        self.assertEqual(calls[4].kwargs['input_bytes'],b'public-key')
        self.assertIn('Independently verify',output.getvalue());box.assert_called_once()
    def test_keyserver_fallback_uses_fresh_keyring_and_still_requires_review(self):
        responses=[b'',RuntimeError('No public key'),b'',listing(),b'public-key',listing(),b'',listing()]
        with patch.object(m,'box') as box,patch.object(m,'aur_container_command',side_effect=responses) as cmd,patch.object(m.sys.stdin,'isatty',return_value=True),patch('builtins.input',return_value='y') as approve,contextlib.redirect_stdout(io.StringIO()) as out,contextlib.redirect_stderr(io.StringIO()) as err:
            m.aur_review_import_key('/stage',FPR)
        calls=cmd.call_args_list
        self.assertEqual(box.call_count,2);approve.assert_called_once()
        self.assertIn(m.AUR_KEYSERVERS[0],calls[0].args[0])
        self.assertIn(m.AUR_KEYSERVERS[1],calls[2].args[0])
        self.assertNotEqual(calls[0].args[0][3],calls[2].args[0][3])
        self.assertEqual(calls[6].args[0],['gpg','--batch','--no-tty','--import'])
        self.assertIn('could not be listed',err.getvalue().lower())
        self.assertIn(m.AUR_KEYSERVERS[1],out.getvalue())

    def test_all_failed_key_sources_do_not_prompt_or_import(self):
        with patch.object(m,'box'),patch.object(m,'aur_container_command',side_effect=RuntimeError('offline')) as cmd,patch.object(m.sys.stdin,'isatty',return_value=True),patch('builtins.input') as approve,contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'configured sources'):m.aur_review_import_key('/stage',FPR)
        self.assertEqual(cmd.call_count,len(m.AUR_KEYSERVERS));approve.assert_not_called()
        self.assertFalse(any('--import' in c.args[0] for c in cmd.call_args_list))

    def test_decline_or_wrong_fingerprint_never_imports_to_user_keyring(self):
        for answers,response,expected_calls in [('n',listing(),4),('y',listing('A'*40),2)]:
            with self.subTest(answers=answers),patch.object(m,'box'),patch.object(m,'aur_container_command',side_effect=[b'',response,b'key',listing()]) as cmd,patch.object(m.sys.stdin,'isatty',return_value=True),patch('builtins.input',return_value=answers),contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(RuntimeError):m.aur_review_import_key('/stage',FPR)
                self.assertEqual(cmd.call_count,expected_calls)
                self.assertFalse(any(c.args[0]==['gpg','--batch','--no-tty','--import'] for c in cmd.call_args_list))
    def test_mismatched_export_is_never_imported(self):
        responses=[b'',listing(),b'public-key',listing('B'*40)]
        with patch.object(m,'box'),patch.object(m,'aur_container_command',side_effect=responses) as cmd,patch.object(m.sys.stdin,'isatty',return_value=True),patch('builtins.input') as ask,contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'differs'):m.aur_review_import_key('/stage',FPR)
        self.assertEqual(cmd.call_count,4);ask.assert_not_called()

    def test_noninteractive_review_does_not_fetch_or_import(self):
        with patch.object(m.sys.stdin,'isatty',return_value=False),patch.object(m,'aur_container_command') as cmd:
            with self.assertRaisesRegex(RuntimeError,'interactive'):m.aur_review_import_key('/stage',FPR)
        cmd.assert_not_called()

    def test_recipe_change_after_import_prevents_retry(self):
        with patch.object(m,'aur_makepkg_once',return_value=(1,[KEYID],['makepkg'])) as build,patch.object(m,'capture',side_effect=['digest PKGBUILD','changed PKGBUILD']),patch.object(m,'aur_declared_fingerprints',return_value=[FPR]),patch.object(m,'aur_review_import_key'):
            with self.assertRaisesRegex(RuntimeError,'changed before retry'):m.aur_makepkg_with_key_review('/work','/out','/stage','digest',True)
        self.assertEqual(build.call_count,1)

    def test_retry_once_only_for_missing_matching_key(self):
        cmd=['makepkg']; rounds=[(1,[KEYID],cmd),(0,[],cmd)]
        with patch.object(m,'aur_makepkg_once',side_effect=rounds) as build,patch.object(m,'capture',return_value='digest PKGBUILD'),patch.object(m,'aur_declared_fingerprints',return_value=[FPR]),patch.object(m,'aur_review_import_key') as review,contextlib.redirect_stdout(io.StringIO()):
            m.aur_makepkg_with_key_review('/work','/out','/stage','digest',True)
        self.assertEqual(build.call_count,2);review.assert_called_once_with('/stage',FPR)
    def test_other_errors_and_unmatched_keys_never_retry(self):
        for missing,allow in (([],True),([KEYID],False)):
            with self.subTest(missing=missing),patch.object(m,'aur_makepkg_once',return_value=(1,missing,['makepkg'])) as build,patch.object(m,'aur_review_import_key') as review:
                with self.assertRaises(subprocess.CalledProcessError):m.aur_makepkg_with_key_review('/work','/out','/stage','digest',allow)
                self.assertEqual(build.call_count,1);review.assert_not_called()
        with patch.object(m,'aur_makepkg_once',return_value=(1,[KEYID],['makepkg'])) as build,patch.object(m,'capture',return_value='digest PKGBUILD'),patch.object(m,'aur_declared_fingerprints',return_value=['A'*40]),patch.object(m,'aur_review_import_key') as review:
            with self.assertRaises(RuntimeError):m.aur_makepkg_with_key_review('/work','/out','/stage','digest',True)
            self.assertEqual(build.call_count,1);review.assert_not_called()
    def test_retry_command_preserves_verification_and_stdin(self):
        process=SimpleNamespace(stdout=io.StringIO('FAILED (unknown public key '+KEYID+')\n'),wait=lambda:1)
        with patch.object(m.sp,'Popen',return_value=process) as popen,contextlib.redirect_stdout(io.StringIO()):
            code,missing,command=m.aur_makepkg_once('/work','/out')
        self.assertEqual(code,1);self.assertEqual(missing,[KEYID])
        self.assertNotIn('--skippgpcheck',' '.join(command));self.assertNotIn('--skipchecksums',' '.join(command))
        self.assertNotIn('stdin',popen.call_args.kwargs)

if __name__=='__main__':unittest.main()
