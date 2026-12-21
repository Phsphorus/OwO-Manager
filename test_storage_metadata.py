import contextlib
import fcntl
import io
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_metadata_test')

class MetadataBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.state=self.root/'state'; self.config=self.root/'config'
        self.state.mkdir(); self.config.mkdir(); (self.state/'lock').touch(mode=0o600)
        (self.config/'config.json').write_text('{"storage_uuid":"test"}')
        (self.state/'exports.json').write_text('{"packages":["example"]}')
        (self.state/'transactions').mkdir()
        (self.state/'transactions'/('a'*16+'.json')).write_text('{"state":"pending"}')
        self.out=self.root/'backup.owo-meta'
        self.ns=M['metadata_export'].__globals__
        self.patch=mock.patch.dict(self.ns,{'STATE':self.state,'CONFIG':self.config/'config.json'})
        self.patch.start();self.addCleanup(self.patch.stop)

    def export(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            M['metadata_export'](str(self.out))
        return json.loads(output.getvalue())

    def test_roundtrip_preserves_exact_files_and_absences(self):
        result=self.export();doc,files=M['metadata_load'](self.out)
        self.assertEqual(result['result'],'exported')
        self.assertEqual(files['config/config.json'],b'{"storage_uuid":"test"}')
        self.assertIn('state/transactions/'+('a'*16)+'.json',files)
        self.assertIn('state/storage-growth.json',doc['absent'])
        self.assertEqual(self.out.stat().st_mode & 0o777,0o600)
        self.assertNotIn('image',files)

    def test_unpack_is_staged_and_never_overwrites(self):
        self.export();destination=self.root/'recovery'
        with contextlib.redirect_stdout(io.StringIO()): M['metadata_unpack'](str(self.out),str(destination))
        self.assertEqual((destination/'config/config.json').read_bytes(),(self.config/'config.json').read_bytes())
        self.assertEqual((destination/'state/transactions'/('a'*16+'.json')).read_bytes(),b'{\"state\":\"pending\"}')
        self.assertEqual((destination/'config/config.json').stat().st_mode & 0o777,0o600)
        with self.assertRaisesRegex(RuntimeError,'already exists'):M['metadata_unpack'](str(self.out),str(destination))
        self.assertEqual((self.config/'config.json').read_text(),'{\"storage_uuid\":\"test\"}')

    def test_no_overwrite_and_integrity_failure(self):
        self.export();before=self.out.read_bytes()
        with self.assertRaisesRegex(RuntimeError,'already exists'):self.export()
        self.assertEqual(self.out.read_bytes(),before)
        doc=json.loads(before);doc['files']['config/config.json']['sha256']='0'*64
        self.out.write_text(json.dumps(doc))
        with self.assertRaises(RuntimeError):M['metadata_load'](self.out)

    def test_symlink_and_bad_output_do_not_overwrite(self):
        (self.state/'exports.json').unlink();(self.state/'exports.json').symlink_to(self.config/'config.json')
        with self.assertRaises(OSError):self.export()
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.root.glob('.owo-metadata-*')))

    def test_missing_config_refuses_to_publish(self):
        (self.config/'config.json').unlink()
        with self.assertRaisesRegex(RuntimeError,'configuration is missing'): self.export()
        self.assertFalse(self.out.exists())

    def test_busy_lock_fails_without_creating_archive(self):
        fd=os.open(self.state/'lock',os.O_RDWR)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError,'lock'):self.export()
        finally:os.close(fd)
        self.assertFalse(self.out.exists())

    def test_archive_disallows_paths_and_duplicate_keys(self):
        self.export();doc=json.loads(self.out.read_text())
        doc['files']['../../bad']=doc['files'].pop('state/exports.json')
        self.out.write_text(json.dumps(doc))
        with self.assertRaises(RuntimeError):M['metadata_load'](self.out)
        self.out.write_text('{"format":"a","format":"b"}')
        with self.assertRaises(RuntimeError):M['metadata_load'](self.out)

if __name__=='__main__':unittest.main()
