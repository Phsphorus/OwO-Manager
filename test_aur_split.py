import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

loader=importlib.machinery.SourceFileLoader('owo_aur_split_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec);loader.exec_module(m)

class SplitAurTests(unittest.TestCase):
    def test_review_clones_recipe_base_and_preserves_requested_name(self):
        calls=[]
        with tempfile.TemporaryDirectory() as tmp:
            def fake_call(*args,**kwargs):
                calls.append(args)
                if args[0]=='git' and 'clone' in args:
                    destination=args[-1];destination.mkdir();(destination/'PKGBUILD').write_text('pkgname=(notepad++ extras)\n')
                    return None
                if args[0]=='git' and 'rev-parse' in args:return 'a'*40
                raise AssertionError(args)
            rpc=[{'Name':'notepad++','PackageBase':'notepadpp'}]
            with patch.object(m,'STATE',Path(tmp)),patch.object(m,'aur_rpc',return_value=rpc),patch.object(m.shutil,'which',return_value='/usr/bin/git'),patch.object(m.sys.stdin,'isatty',return_value=True),patch.object(m,'call',side_effect=fake_call),patch('builtins.input',return_value='y'),contextlib.redirect_stdout(io.StringIO()) as out:
                with m.approved_aur_recipes(['aur:notepad++']) as recipes:
                    self.assertEqual(recipes[0][0],'notepad++')
                    self.assertTrue(recipes[0][1].is_file())
            clone=next(row for row in calls if 'clone' in row)
            self.assertIn('https://aur.archlinux.org/notepadpp.git',clone)
            self.assertIn('recipe base notepadpp',out.getvalue())

    def run_build(self,names):
        with tempfile.TemporaryDirectory() as tmp:
            recipe=Path(tmp)/'PKGBUILD';recipe.write_bytes(b'test recipe\n')
            digest=hashlib.sha256(recipe.read_bytes()).hexdigest()
            def capture(*args):
                if args[0]=='sha256sum':return digest+'  /stage/recipe/PKGBUILD\n'
                if args[0]=='find':return '/stage/out/a.pkg.tar.zst\n/stage/out/b.pkg.tar.zst\n'
                raise AssertionError(args)
            with contextlib.ExitStack() as stack:
                for name in ('box','rootbox','cp_into','ensure_ntsync','direct_package_preflight','invalidate_export_packages','save','track','record_package_origins'):
                    stack.enter_context(patch.object(m,name))
                stack.enter_context(patch.object(m,'stage',return_value='/stage'))
                stack.enter_context(patch.object(m,'capture',side_effect=capture))
                stack.enter_context(patch.object(m,'package_names',return_value=names))
                stack.enter_context(patch.object(m,'aur_makepkg_with_key_review'))
                pacman=stack.enter_context(patch.object(m,'guarded_pacman'))
                stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
                error=None
                try:m.build_recipe({},recipe,approved=('notepad++','a'*40,digest))
                except RuntimeError as exc:error=exc
                return error,pacman.call_args_list

    def test_split_build_installs_only_requested_output(self):
        error,calls=self.run_build(['notepad++','extra-package'])
        self.assertIsNone(error)
        self.assertEqual(calls[-1].args,('-U','--','/stage/out/a.pkg.tar.zst'))
        self.assertNotIn('/stage/out/b.pkg.tar.zst',calls[-1].args)

    def test_missing_or_duplicate_requested_archive_refuses_install(self):
        for names in (['extra','other'],['notepad++','notepad++']):
            with self.subTest(names=names):
                error,calls=self.run_build(names)
                self.assertIn('exactly one archive',str(error))
                self.assertFalse(any(call.args[0]=='-U' for call in calls))

if __name__=='__main__':unittest.main()
