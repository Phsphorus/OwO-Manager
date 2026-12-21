import contextlib
import copy
import io
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_compare_test')
SRC='/run/media/deck/FilesA'; DST='/run/media/deck/FilesB'
INVENTORY={'source':{'uuid':'A','mode':'rw'},'replica':{'uuid':'B','mode':'ro'},
 'active_software_image':{'status':'observed','backing_uuid':'A','backing_mountpoint':SRC,
                          'backing_file':SRC+'/db/Software/Software/Linux/Software.img'}}

class ComparisonTests(unittest.TestCase):
    def run_compare(self,inventory=None,nested=(),exit_code=0,after=None):
        child=mock.Mock()
        child.stdout=io.StringIO('*deleting   old/file.txt\n>f+++++++++ new/file.txt\n')
        child.wait.return_value=exit_code
        fake_run=mock.Mock(return_value=child)
        inspect=mock.Mock(side_effect=[inventory or INVENTORY,after or inventory or INVENTORY])
        ns=M['replication_compare'].__globals__
        with mock.patch.dict(ns,{'replication_inspect':inspect,'replication_nested_mounts':lambda roots:list(nested)}), mock.patch.object(M['shutil'],'which',return_value='/usr/bin/rsync'), mock.patch.object(M['sp'],'Popen',fake_run), contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()) as output:
            M['replication_compare'](SRC,DST)
        fake_run.output=output.getvalue()
        return fake_run

    def test_command_is_always_dry_run_and_excludes_active_image(self):
        run=self.run_compare(); args=run.call_args.args[0]
        self.assertIn('PREVIEW: WOULD DELETE old/file.txt',run.output)
        self.assertIn('PREVIEW: WOULD CHANGE >f+++++++++ new/file.txt',run.output)
        self.assertIn('--dry-run',args);self.assertIn('--checksum',args)
        self.assertIn('--delete',args);self.assertIn('--one-file-system',args)
        self.assertIn('--exclude=/db/Software/Software/Linux/Software.img',args)
        self.assertEqual(args[-3:],['--',SRC+'/',DST+'/'])

    def test_readonly_source_can_be_compared_without_writes(self):
        inventory=copy.deepcopy(INVENTORY);inventory['source']['mode']='ro'
        run=self.run_compare(inventory=inventory)
        self.assertIn('--dry-run',run.call_args.args[0])

    def test_unknown_source_mode_is_denied(self):
        inventory=copy.deepcopy(INVENTORY);inventory['source']['mode']='unknown'
        with self.assertRaisesRegex(RuntimeError,'source mount mode is unknown'):self.run_compare(inventory=inventory)

    def test_nested_mount_or_unknown_active_image_denies_before_running(self):
        with self.assertRaisesRegex(RuntimeError,'nested mounts'): self.run_compare(nested=[SRC+'/mounted'])
        bad=copy.deepcopy(INVENTORY);bad['active_software_image']['status']='unavailable'
        with self.assertRaisesRegex(RuntimeError,'image is not verified'): self.run_compare(inventory=bad)
        bad=copy.deepcopy(INVENTORY);bad['active_software_image']['backing_file']=SRC+'/dir[*]/Software.img'
        with self.assertRaisesRegex(RuntimeError,'safely excluded'): self.run_compare(inventory=bad)

    def test_errors_and_mount_changes_invalidate_comparison(self):
        with self.assertRaisesRegex(RuntimeError,'incomplete'): self.run_compare(exit_code=23)
        altered=copy.deepcopy(INVENTORY);altered['replica']['uuid']='changed'
        with self.assertRaisesRegex(RuntimeError,'changed during'): self.run_compare(after=altered)

    def test_mountinfo_nested_bind_and_invalid_input(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'mountinfo'
            path.write_text('20 1 8:1 / /mnt/a rw - ext4 /dev/a rw\n21 20 8:1 /foo /mnt/a/child rw - ext4 /dev/a rw\n22 1 8:2 / /mnt/b rw - ext4 /dev/b rw\n')
            self.assertEqual(M['replication_nested_mounts'](('/mnt/a','/mnt/b'),path),['/mnt/a/child'])
            path.write_text('bad line\n')
            with self.assertRaises(RuntimeError): M['replication_nested_mounts'](('/mnt/a',),path)

if __name__=='__main__': unittest.main()
