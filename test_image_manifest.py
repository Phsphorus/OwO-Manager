import contextlib
import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_image_manifest_test')


class ImageManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.original=self.root/'original.img';self.copy=self.root/'copy.img'
        self.manifest=self.root/'original.owo-image.json'
        self.original.write_bytes(b'prepared image contents');self.copy.write_bytes(self.original.read_bytes())

    def command(self,action,image=None,manifest=None):
        with contextlib.redirect_stderr(io.StringIO()):
            return M['image_manifest_command'](action,str(image or self.original),str(manifest or self.manifest))

    def test_create_and_verify_portable_copy_without_mutation(self):
        result=self.command('create');self.assertEqual(result['result'],'created')
        self.assertEqual(self.manifest.stat().st_mode&0o777,0o600)
        original_manifest=self.manifest.read_bytes();result=self.command('verify',self.copy)
        self.assertEqual(result['result'],'matching');self.assertFalse(result['activation_implemented'])
        self.assertEqual(self.original.read_bytes(),self.copy.read_bytes());self.assertEqual(self.manifest.read_bytes(),original_manifest)

    def test_modified_image_is_rejected_and_existing_manifest_is_preserved(self):
        self.command('create');saved=self.manifest.read_bytes()
        self.copy.write_bytes(b'corrupted data')
        with self.assertRaisesRegex(RuntimeError,'does not match'):self.command('verify',self.copy)
        with self.assertRaisesRegex(RuntimeError,'already exists'):self.command('create')
        self.assertEqual(self.manifest.read_bytes(),saved)
        self.assertEqual(self.copy.read_bytes(),b'corrupted data')

    def test_malformed_duplicate_oversized_and_symlink_manifest_are_denied(self):
        for value in ('{"version":1,"version":1}', '{bad', 'x'*4097):
            self.manifest.write_text(value)
            with self.subTest(size=len(value)),self.assertRaisesRegex(RuntimeError,'manifest'):
                self.command('verify')
        self.manifest.unlink();self.manifest.symlink_to(self.original)
        with self.assertRaisesRegex(RuntimeError,'symlink'):self.command('verify')

    def test_source_changes_while_reading_no_manifest_created(self):
        self.original.write_bytes(b'a'*(1024*1024+9));real_read=os.read;mutated=[False]
        def read(fd,n):
            data=real_read(fd,n)
            if not mutated[0] and data:
                mutated[0]=True
                with self.original.open('ab') as stream:stream.write(b'change')
            return data
        with mock.patch.object(os,'read',side_effect=read):
            with self.assertRaisesRegex(RuntimeError,'changed'):self.command('create')
        self.assertFalse(self.manifest.exists())

    def test_invalid_manifest_is_rejected_before_image_read(self):
        self.manifest.write_text(json.dumps({'unexpected':'input'}))
        fn=mock.Mock(side_effect=AssertionError('image was read'))
        with mock.patch.dict(M['image_manifest_command'].__globals__,{'image_manifest_hash':fn}):
            with self.assertRaisesRegex(RuntimeError,'invalid'):self.command('verify')
        fn.assert_not_called()

    def test_changed_manifest_after_checksum_does_not_report_success(self):
        self.command('create');read=M['image_manifest_read'];first=read(str(self.manifest))
        second=dict(first,sha256='0'*64)
        with mock.patch.dict(M['image_manifest_command'].__globals__,{'image_manifest_read':mock.Mock(side_effect=[first,second])}):
            with self.assertRaisesRegex(RuntimeError,'manifest changed'):self.command('verify')

    def test_bad_image_and_destination_are_rejected(self):
        alias=self.root/'alias';alias.symlink_to(self.original)
        for image in (str(alias),'relative',str(self.root)):
            with self.subTest(image=image),self.assertRaises(RuntimeError):
                M['image_manifest_command']('create',image,str(self.manifest))
        missing=self.root/'missing'/'manifest'
        with self.assertRaisesRegex(RuntimeError,'parent directory'):
            M['image_manifest_command']('create',str(self.original),str(missing))
        self.assertFalse(self.manifest.exists())

    def test_cli_routes_create_and_rejects_bad_arguments(self):
        main=M['main'];fn=mock.Mock(return_value={'result':'created'})
        ns=main.__globals__
        with mock.patch.dict(ns,{'image_manifest_command':fn}),mock.patch.object(sys,'argv',['owo','storage','image-manifest','create',str(self.original),str(self.manifest)]),contextlib.redirect_stdout(io.StringIO()):
            main()
        fn.assert_called_once_with('create',str(self.original),str(self.manifest))
        fn.reset_mock()
        with mock.patch.dict(ns,{'image_manifest_command':fn}),mock.patch.object(sys,'argv',['owo','storage','image-manifest','invalid',str(self.original),str(self.manifest)]):
            with self.assertRaisesRegex(RuntimeError,'Usage'):main()
        fn.assert_not_called()

if __name__=='__main__':unittest.main()
