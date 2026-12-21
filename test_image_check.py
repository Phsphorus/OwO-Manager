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

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_image_check_test')


class ImageCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.image=self.root/'image.img';self.image.write_bytes(b'synthetic image')
        self.sysblock=self.root/'sysblock';self.sysblock.mkdir()
        self.loops=self.root/'loops.json';self.loops.write_text('{"loopdevices":[]}')
        self.marker=self.root/'ran';self.tools={}
        scripts={
            'losetup':'import os,sys\nsys.stdout.write(open(os.environ["OWO_TEST_LOOPS"]).read())\n',
            'blkid':'print("TYPE=ext4\\nUUID=test-uuid")\n',
            'e2fsck':('import json,os,sys,fcntl\n'
                      'assert sys.argv[1:3]==["-f","-n"]\n'
                      'fd=os.open(sys.argv[3],os.O_RDONLY); assert os.read(fd,100)==b"synthetic image"; os.close(fd)\n'
                      'open(os.environ["OWO_TEST_MARKER"],"w").write("called")\n'
                      'if os.environ.get("OWO_TEST_MUTATE"): open(os.environ["OWO_TEST_IMAGE"],"ab").write(b"changed")\n'
                      'if os.environ.get("OWO_TEST_ATTACH"):\n'
                      ' d=os.path.join(os.environ["OWO_TEST_SYSBLOCK"],"loop3","loop");os.makedirs(d);open(os.path.join(d,"backing_file"),"w").write("/image\\n")\n'
                      ' st=os.stat(os.environ["OWO_TEST_IMAGE"]);dev=str(os.major(st.st_dev))+":"+str(os.minor(st.st_dev))\n'
                      ' json.dump({"loopdevices":[{"name":"/dev/loop3","back-ino":st.st_ino,"back-maj:min":dev}]},open(os.environ["OWO_TEST_LOOPS"],"w"))\n'
                      'print("synthetic fsck output")\n'
                      'sys.exit(int(os.environ.get("OWO_TEST_RC","0")))\n')}
        for name,source in scripts.items():
            path=self.root/name;path.write_text('#!/usr/bin/python3\n'+source);path.chmod(0o755);self.tools[name]=str(path)
        self.ns=M['image_check'].__globals__
        self.env={'OWO_TEST_LOOPS':str(self.loops),'OWO_TEST_MARKER':str(self.marker),'OWO_TEST_IMAGE':str(self.image),'OWO_TEST_SYSBLOCK':str(self.sysblock)}

    def run_check(self,extra=None):
        env=dict(self.env,**(extra or {}))
        with mock.patch.dict(self.ns,{'IMAGE_SYS_BLOCK':self.sysblock}),mock.patch.dict(os.environ,env),mock.patch.object(M['shutil'],'which',side_effect=lambda name:self.tools.get(name)),contextlib.redirect_stderr(io.StringIO()):
            return M['image_check'](str(self.image))

    def test_detached_image_runs_real_child_readonly(self):
        before=self.image.read_bytes();result=self.run_check()
        self.assertEqual(result['result'],'clean');self.assertEqual(result['filesystem_uuid'],'test-uuid')
        self.assertFalse(result['repairs_made']);self.assertEqual(self.marker.read_text(),'called')
        self.assertEqual(self.image.read_bytes(),before)

    def test_reported_filesystem_errors_do_not_repair(self):
        before=self.image.read_bytes();result=self.run_check({'OWO_TEST_RC':'4'})
        self.assertEqual(result['result'],'issues_found');self.assertEqual(result['e2fsck_exit_code'],4)
        self.assertEqual(self.image.read_bytes(),before)

    def test_attached_loop_inode_is_rejected_before_fsck(self):
        loop=self.sysblock/'loop0'/'loop';loop.mkdir(parents=True);(loop/'backing_file').write_text('/different/path\n')
        st=self.image.stat();device=str(os.major(st.st_dev))+':'+str(os.minor(st.st_dev))
        self.loops.write_text(json.dumps({'loopdevices':[{'name':'/dev/loop0','back-ino':st.st_ino,'back-maj:min':device}]}))
        with self.assertRaisesRegex(RuntimeError,'attached to /dev/loop0'):self.run_check()
        self.assertFalse(self.marker.exists())

    def test_incomplete_loop_observation_denies_check(self):
        loop=self.sysblock/'loop1'/'loop';loop.mkdir(parents=True);(loop/'backing_file').write_text('/some/image\n')
        with self.assertRaisesRegex(RuntimeError,'reliably inspect'):self.run_check()
        self.assertFalse(self.marker.exists())

    def test_unconfigured_loop_with_empty_backing_is_ignored(self):
        loop=self.sysblock/'loop2'/'loop';loop.mkdir(parents=True);(loop/'backing_file').write_bytes(b'')
        self.assertEqual(self.run_check()['result'],'clean')

    def test_external_change_discards_check_result(self):
        with self.assertRaisesRegex(RuntimeError,'changed during filesystem check'):self.run_check({'OWO_TEST_MUTATE':'1'})
        self.assertTrue(self.marker.exists())

    def test_new_loop_attachment_discards_completed_check(self):
        with self.assertRaisesRegex(RuntimeError,'attached to /dev/loop3'):self.run_check({'OWO_TEST_ATTACH':'1'})
        self.assertTrue(self.marker.exists())

    def test_cli_fails_if_fsck_reported_issues(self):
        with mock.patch.dict(self.ns,{'image_check':lambda path:{'result':'issues_found'}}),mock.patch.object(sys,'argv',['owo','storage','image-check',str(self.image)]),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'did not pass'):M['main']()

    def test_symlink_and_non_ext4_images_are_refused(self):
        alias=self.root/'alias';alias.symlink_to(self.image)
        with self.assertRaisesRegex(RuntimeError,'symlink'):M['image_check'](str(alias))
        Path(self.tools['blkid']).write_text('#!/usr/bin/python3\nprint("TYPE=ntfs")\n')
        with self.assertRaisesRegex(RuntimeError,'ext4'):self.run_check()
        self.assertFalse(self.marker.exists())

if __name__=='__main__':unittest.main()
