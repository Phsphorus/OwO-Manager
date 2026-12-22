import os
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from switch_root import render_fstab, transaction_stage, transaction_cancel
import switch_root
from unittest import mock

FSTAB=(b'# preserved\n'
 b'UUID=AAAA /run/media/deck/FilesA ntfs3 rw,nosuid,nodev,uid=1000,nofail 0 0\n'
 b'UUID=BBBB /run/media/deck/FilesB ntfs3 ro,nosuid,nodev,uid=1000,nofail 0 0\n'
 b'/run/media/deck/FilesA/db/Software.img /var/mnt/Linux ext4 loop,rw,nofail,x-systemd.requires-mounts-for=/run/media/deck/FilesA 0 0\n'
 b'/var/mnt/Linux/Containers/storage /home/deck/.local/share/containers/storage none bind,nofail,x-systemd.automount 0 0\n')
ARGS=('/var/mnt/Linux','/run/media/deck/FilesA','/run/media/deck/FilesB','/run/media/deck/FilesB/db/Software.img','AAAA','BBBB')


class FstabSwitchTests(unittest.TestCase):
    def test_switch_changes_only_selected_fields(self):
        result=render_fstab(FSTAB,*ARGS)
        self.assertIn(b'UUID=AAAA /run/media/deck/FilesA ntfs3 ro,nosuid,nodev,uid=1000,nofail',result)
        self.assertIn(b'UUID=BBBB /run/media/deck/FilesB ntfs3 rw,nosuid,nodev,uid=1000,nofail',result)
        self.assertIn(b'/run/media/deck/FilesB/db/Software.img /var/mnt/Linux ext4 loop,rw,nofail,x-systemd.requires-mounts-for=/run/media/deck/FilesB',result)
        self.assertIn(b'x-systemd.requires=var-mnt-Linux.mount',result.splitlines()[-1]);self.assertTrue(result.startswith(b'# preserved\n'))

    def test_both_real_layout_binds_get_hard_dependency(self):
        extra=(b'/var/mnt/Linux/Flatpak /home/deck/.local/share/flatpak none '
               b'bind,nofail,x-systemd.automount,x-systemd.requires-mounts-for=/var/mnt/Linux 0 0\n')
        result=render_fstab(FSTAB+extra,*ARGS)
        self.assertEqual(result.count(b'x-systemd.requires=var-mnt-Linux.mount'),2)
        self.assertIn(b'x-systemd.requires-mounts-for=/var/mnt/Linux',result)
    def test_failback_reverses_direction(self):
        forward=render_fstab(FSTAB,*ARGS)
        back=render_fstab(forward,ARGS[0],ARGS[2],ARGS[1],'/run/media/deck/FilesA/db/Software.img','BBBB','AAAA')
        self.assertEqual(back,FSTAB.replace(b'x-systemd.automount 0 0',b'x-systemd.automount,x-systemd.requires=var-mnt-Linux.mount 0 0'))

    @unittest.skipUnless(Path('/usr/lib/systemd/system-generators/systemd-fstab-generator').is_file(),'systemd generator unavailable')
    def test_systemd_generator_binds_depend_on_image_mount(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);fstab=root/'fstab';fstab.write_bytes(render_fstab(FSTAB,*ARGS))
            for name in ('normal','early','late'):(root/name).mkdir()
            env=dict(os.environ,SYSTEMD_FSTAB=str(fstab),SYSTEMD_SYSFS_CHECK='0')
            subprocess.run(['/usr/lib/systemd/system-generators/systemd-fstab-generator',str(root/'normal'),str(root/'early'),str(root/'late')],env=env,check=True,capture_output=True)
            bind=(root/'normal/home-deck-.local-share-containers-storage.mount').read_text()
            image=(root/'normal/var-mnt-Linux.mount').read_text()
            self.assertIn('Requires=var-mnt-Linux.mount',bind)
            self.assertIn('RequiresMountsFor=/run/media/deck/FilesB',image)
            self.assertIn('What=/run/media/deck/FilesB/db/Software.img',image)

    def test_duplicate_or_unexpected_entries_are_rejected(self):
        for value in (FSTAB+FSTAB.splitlines(keepends=True)[1],FSTAB.replace(b'UUID=BBBB',b'UUID=OTHER'),
                      FSTAB.replace(b'requires-mounts-for=/run/media/deck/FilesA',b'requires-mounts-for=/unexpected'),
                      FSTAB.replace(b'loop,rw,nofail',b'loop,rw,ro,nofail')):
            with self.subTest(value=value),self.assertRaises(ValueError):render_fstab(value,*ARGS)

    def test_unsafe_paths_or_ambiguous_uuids_are_rejected(self):
        for values in ((ARGS[0],ARGS[1],ARGS[2],'/run/media/deck/FilesB/../FilesA/image','AAAA','BBBB'),
                       (ARGS[0],ARGS[1],ARGS[2],ARGS[3],'AAAA','AAAA'),
                       (ARGS[0],ARGS[1],ARGS[2],'/elsewhere/image','AAAA','BBBB')):
            with self.subTest(values=values),self.assertRaises(ValueError):render_fstab(FSTAB,*values)

class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.dir=Path(self.tmp.name);self.fstab=self.dir/'fstab';self.journal=self.dir/'journal';self.journal.mkdir(mode=0o700)
        self.original=b'# original fstab\n';self.proposed=b'# switched fstab\n';self.fstab.write_bytes(self.original)
        import hashlib
        self.record={'boot_id':'first','original_sha256':hashlib.sha256(self.original).hexdigest(),'proposed_sha256':hashlib.sha256(self.proposed).hexdigest()}
    def stage(self,**kw):
        return transaction_stage(self.journal,self.fstab,self.original,self.proposed,self.record,os.getuid(),**kw)
    def test_stage_and_cancel_restore_exact_bytes(self):
        self.stage();self.assertEqual(self.fstab.read_bytes(),self.proposed)
        self.assertEqual(transaction_cancel(self.journal,self.fstab,self.record,'first',os.getuid()),'restored')
        self.assertEqual(self.fstab.read_bytes(),self.original)
    def test_crash_before_fstab_replace_can_cancel(self):
        def interrupt():raise RuntimeError('simulated crash')
        with self.assertRaisesRegex(RuntimeError,'simulated crash'):self.stage(precommit=interrupt)
        self.assertEqual(self.fstab.read_bytes(),self.original)
        self.assertEqual(transaction_cancel(self.journal,self.fstab,self.record,'first',os.getuid()),'unchanged')
    def test_interrupted_reload_leaves_recoverable_journal(self):
        def interrupt():raise RuntimeError('reload failed')
        with self.assertRaisesRegex(RuntimeError,'reload failed'):self.stage(reload_units=interrupt)
        self.assertEqual(self.fstab.read_bytes(),self.proposed)
        self.assertEqual(transaction_cancel(self.journal,self.fstab,self.record,'first',os.getuid()),'restored')
    def test_retry_after_failed_reload_reloads_even_if_fstab_is_already_original(self):
        self.stage()
        with self.assertRaisesRegex(RuntimeError,'reload failed'):
            transaction_cancel(self.journal,self.fstab,self.record,'first',os.getuid(),reload_units=mock.Mock(side_effect=RuntimeError('reload failed')))
        self.assertEqual(self.fstab.read_bytes(),self.original)
        reload=mock.Mock()
        self.assertEqual(transaction_cancel(self.journal,self.fstab,self.record,'first',os.getuid(),reload_units=reload),'unchanged')
        reload.assert_called_once()
    def test_cancel_after_reboot_or_external_edit_refused(self):
        self.stage()
        with self.assertRaisesRegex(ValueError,'after reboot'):transaction_cancel(self.journal,self.fstab,self.record,'second',os.getuid())
        self.fstab.write_bytes(b'someone else edited fstab')
        with self.assertRaisesRegex(ValueError,'changed since'):transaction_cancel(self.journal,self.fstab,self.record,'first',os.getuid())
        self.assertEqual(self.fstab.read_bytes(),b'someone else edited fstab')
    def test_precommit_external_change_never_overwritten(self):
        def modify():self.fstab.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'changed'):self.stage(precommit=modify)
        self.assertEqual(self.fstab.read_bytes(),b'changed')
    def test_bad_journal_refused(self):
        self.stage();(self.journal/'original').write_bytes(b'bad')
        with self.assertRaisesRegex(ValueError,'journal is damaged'):transaction_cancel(self.journal,self.fstab,self.record,'first',os.getuid())
        self.assertEqual(self.fstab.read_bytes(),self.proposed)

class SwitchWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.home=Path(self.tmp.name);self.fstab=self.home/'fstab';self.fstab.write_bytes(FSTAB)
        self.uid=os.getuid();self.marker=self.home/'.owo-switch-pending.json'
        self.kw={'home':self.home,'fstab':self.fstab,'etcdir':self.home,'owner':self.uid}
        self.boot=['11111111-1111-1111-1111-111111111111']
        self.fakefile=self.home/'fake';self.fakefile.write_bytes(b'fixture');self.fd=os.open(self.fakefile,os.O_RDONLY);self.addCleanup(os.close,self.fd)
        st=os.fstat(self.fd)
        self.patches=[mock.patch.object(switch_root.os,'geteuid',return_value=0),mock.patch.dict(os.environ,{'SUDO_UID':str(self.uid)}),
                      mock.patch.object(switch_root,'boot_id',side_effect=lambda:self.boot[0]),
                      mock.patch.object(switch_root,'verify_pair',return_value=('a'*64,[st,st])),
                      mock.patch.object(switch_root,'switch_mounts',return_value=('1:1','2:2')),
                      mock.patch.object(switch_root,'open_switch_image',side_effect=lambda *a:(os.dup(self.fd),st)),
                      mock.patch.object(switch_root,'stable_file'),mock.patch.object(switch_root,'switch_loops'),mock.patch.object(switch_root,'switch_reload'),mock.patch.object(switch_root,'check_update_idle'),mock.patch.object(switch_root,'check_backing_types')]
        for patch in self.patches:patch.start();self.addCleanup(patch.stop)
    def run_action(self,name,*args):return switch_root.run_switch(name,list(args),**self.kw)
    def stage(self):return self.run_action('stage',ARGS[1],ARGS[2],ARGS[3],ARGS[0],'inner-uuid')
    def test_pinned_stage_rejects_changed_fstab_identity_before_any_write(self):
        args=(ARGS[1],ARGS[2],ARGS[3],ARGS[0],'inner-uuid','WRONG','BBBB','/run/media/deck/FilesA/db/Software.img')
        with self.assertRaisesRegex(ValueError,'changed since'):self.run_action('stage-pinned',*args)
        self.assertFalse(self.marker.exists());self.assertEqual(self.fstab.read_bytes(),FSTAB)
        args=(ARGS[1],ARGS[2],ARGS[3],ARGS[0],'inner-uuid','AAAA','BBBB','/run/media/deck/FilesA/db/Software.img')
        self.assertEqual(self.run_action('stage-pinned',*args)['result'],'scheduled')
        self.assertEqual(self.run_action('cancel')['result'],'cancelled')

    def test_stage_status_cancel_real_journal_and_fstab(self):
        value=self.stage();self.assertEqual(value['result'],'scheduled');self.assertTrue(self.marker.exists())
        self.assertEqual(self.run_action('status')['fstab_state'],'switched')
        self.assertEqual(self.run_action('cancel')['result'],'cancelled')
        self.assertEqual(self.fstab.read_bytes(),FSTAB);self.assertFalse(self.marker.exists())
    def test_selected_copy_is_recorded_and_can_be_cancelled(self):
        st=os.fstat(self.fd)
        with mock.patch.object(switch_root,'verify_selected_copy',return_value=('b'*64,[st,st])) as verify:
            result=self.run_action('stage-selected-copy',ARGS[1],ARGS[2],ARGS[3],ARGS[0],'inner-uuid')
        verify.assert_called_once();self.assertEqual(result['selection'],'explicit_copy')
        self.assertEqual(self.run_action('status')['selection'],'explicit_copy')
        self.assertEqual(self.run_action('cancel')['result'],'cancelled');self.assertEqual(self.fstab.read_bytes(),FSTAB)
    def test_bad_selected_copy_does_not_change_fstab(self):
        with mock.patch.object(switch_root,'verify_selected_copy',side_effect=ValueError('bad filesystem')):
            with self.assertRaisesRegex(ValueError,'bad filesystem'):
                self.run_action('stage-selected-copy',ARGS[1],ARGS[2],ARGS[3],ARGS[0],'inner-uuid')
        self.assertEqual(self.fstab.read_bytes(),FSTAB);self.assertFalse(self.marker.exists())
    def test_finalize_requires_new_boot_and_verified_active_image(self):
        self.stage()
        with self.assertRaisesRegex(ValueError,'Reboot'):self.run_action('finalize')
        self.boot[0]='22222222-2222-2222-2222-222222222222'
        with self.assertRaisesRegex(ValueError,'after reboot'):self.run_action('cancel')
        with mock.patch.object(switch_root,'verify_active',side_effect=ValueError('wrong image')):
            with self.assertRaisesRegex(ValueError,'wrong image'):self.run_action('finalize')
        self.assertTrue(self.marker.exists())
        with mock.patch.object(switch_root,'verify_active') as check:self.assertEqual(self.run_action('finalize')['result'],'finalized')
        check.assert_called_once();self.assertFalse(self.marker.exists())
    def test_precommit_failure_keeps_pending_and_original_fstab(self):
        with mock.patch.object(switch_root,'stable_file',side_effect=ValueError('image changed')):
            with self.assertRaisesRegex(ValueError,'image changed'):self.stage()
        self.assertTrue(self.marker.exists());self.assertEqual(self.fstab.read_bytes(),FSTAB)
        self.assertEqual(self.run_action('cancel')['result'],'cancelled')
    def test_process_crash_after_fstab_replace_recovers(self):
        pid=os.fork()
        if pid==0:
            try:
                with mock.patch.object(switch_root,'switch_reload',side_effect=lambda:os._exit(77)):
                    self.stage()
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        self.assertEqual(self.run_action('status')['fstab_state'],'switched')
        self.assertEqual(self.run_action('cancel')['result'],'cancelled')
        self.assertEqual(self.fstab.read_bytes(),FSTAB)
    def test_process_crash_after_marker_before_replace_recovers(self):
        pid=os.fork()
        if pid==0:
            try:
                with mock.patch.object(switch_root,'stable_file',side_effect=lambda *a:os._exit(77)):
                    self.stage()
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        self.assertEqual(self.run_action('status')['fstab_state'],'original')
        self.assertEqual(self.run_action('cancel')['result'],'cancelled')
        self.assertEqual(self.fstab.read_bytes(),FSTAB)
    def test_reload_failure_keeps_recovery_marker(self):
        with mock.patch.object(switch_root,'switch_reload',side_effect=ValueError('reload failed')):
            with self.assertRaisesRegex(ValueError,'reload failed'):self.stage()
        self.assertEqual(self.run_action('status')['fstab_state'],'switched')
        self.assertEqual(self.run_action('cancel')['result'],'cancelled')

class ImagePairTests(unittest.TestCase):
    def test_selected_copy_may_differ_but_must_pass_filesystem_check(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);old=root/'old';new=root/'new';old.mkdir();new.mkdir()
            a=old/'image';b=new/'image';a.write_bytes(b'newer');b.write_bytes(b'older copy')
            dev=f'{os.major(a.stat().st_dev)}:{os.minor(a.stat().st_dev)}'
            record={'old_mount':str(old),'new_mount':str(new),'root':'/mnt/software','dependents':[], 'old_uuid':'a','new_uuid':'b',
                    'old_image':str(a),'candidate':str(b),'uid':os.getuid(),'image_uuid':'inner'}
            with mock.patch.object(switch_root,'switch_mounts',return_value=(dev,dev)),mock.patch.object(switch_root,'switch_loops'),mock.patch.object(switch_root,'check_image_fs') as fs:
                digest,identities=switch_root.verify_selected_copy(record)
                self.assertEqual(digest,__import__('hashlib').sha256(b'older copy').hexdigest());self.assertEqual(len(identities),2)
                fs.assert_called_once()
                fs.side_effect=ValueError('invalid ext4')
                with self.assertRaisesRegex(ValueError,'invalid ext4'):switch_root.verify_selected_copy(record)
    def test_pair_uses_real_bytes_and_rejects_differences(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);old=root/'old';new=root/'new';old.mkdir();new.mkdir()
            a=old/'image';b=new/'image';a.write_bytes(b'valid image');b.write_bytes(b'valid image')
            dev=f'{os.major(a.stat().st_dev)}:{os.minor(a.stat().st_dev)}'
            record={'old_mount':str(old),'new_mount':str(new),'root':'/mnt/software','dependents':[], 'old_uuid':'a','new_uuid':'b',
                    'old_image':str(a),'candidate':str(b),'uid':os.getuid(),'image_uuid':'inner'}
            with mock.patch.object(switch_root,'switch_mounts',return_value=(dev,dev)),mock.patch.object(switch_root,'switch_loops'),mock.patch.object(switch_root,'check_image_fs'):
                digest,identities=switch_root.verify_pair(record)
                self.assertEqual(len(digest),64);self.assertEqual(len(identities),2)
                b.write_bytes(b'wrong image')
                with self.assertRaisesRegex(ValueError,'Images differ'):switch_root.verify_pair(record)

class BackingTypeTests(unittest.TestCase):
    def test_real_fstab_filesystem_types_are_checked(self):
        def inspect(mount):return {'fstype':'ntfs3'}
        with mock.patch.object(switch_root,'find_mount',side_effect=inspect):
            switch_root.check_backing_types(FSTAB,ARGS[1],ARGS[2])
            with self.assertRaisesRegex(ValueError,'type differs'):
                switch_root.check_backing_types(FSTAB.replace(b'/run/media/deck/FilesB ntfs3',b'/run/media/deck/FilesB ext4'),ARGS[1],ARGS[2])

class ActiveVerificationTests(unittest.TestCase):
    def test_finalize_requires_the_exact_loop_backing_inode(self):
        with tempfile.TemporaryDirectory() as d:
            image=Path(d)/'image';image.write_bytes(b'fixture');st=image.stat()
            dev=f'{os.major(st.st_dev)}:{os.minor(st.st_dev)}'
            record={'new_mount':'/new','root':'/software','new_uuid':'NEW','old_uuid':'OLD','image_uuid':'INNER','candidate':str(image),'uid':os.getuid()}
            drive={'uuid':'NEW','fsroot':'/','options':'rw','maj:min':dev}
            mounted={'fstype':'ext4','uuid':'INNER','options':'rw','source':'/dev/loop9'}
            original_stat=os.stat;original_read=Path.read_text;original_exists=os.path.exists
            class Block:st_mode=0o060000;st_rdev=st.st_dev
            def fake_stat(path,*a,**kw):
                return Block() if str(path)=='/dev/disk/by-uuid/NEW' else original_stat(path,*a,**kw)
            def fake_read(path,*a,**kw):
                name=str(path)
                if name.endswith('/loop/offset') or name.endswith('/loop/sizelimit'):return '0\n'
                if name.endswith('/loop/backing_file'):return str(image)+'\n'
                return original_read(path,*a,**kw)
            def fake_exists(path):return False if str(path)=='/dev/disk/by-uuid/OLD' else original_exists(path)
            class Result:pass
            result=Result();result.stdout=json.dumps({'loopdevices':[{'name':'/dev/loop9','back-ino':st.st_ino,'back-maj:min':dev}]}).encode()
            def find(path):return drive if path=='/new' else mounted
            with mock.patch.object(switch_root,'find_mount',side_effect=find),mock.patch.object(Path,'read_text',fake_read),mock.patch.object(os,'stat',fake_stat),mock.patch.object(os.path,'exists',fake_exists),mock.patch.object(switch_root,'check_program',return_value='/usr/bin/losetup'),mock.patch.object(switch_root.subprocess,'run',return_value=result):
                switch_root.verify_active(record)
                result.stdout=json.dumps({'loopdevices':[{'name':'/dev/loop9','back-ino':st.st_ino+1,'back-maj:min':dev}]}).encode()
                with self.assertRaisesRegex(ValueError,'image inode'):switch_root.verify_active(record)

if __name__=='__main__':unittest.main()
