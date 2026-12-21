import contextlib
import io
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_replication_copy_test')

class CopyMissingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.src=self.root/'source';self.dst=self.root/'replica'
        self.src.mkdir();self.dst.mkdir()
        self.image=self.src/'Software.img';self.image.write_bytes(b'active image')
        (self.src/'image-alias').hardlink_to(self.image)
        (self.src/'new').mkdir();(self.src/'new'/'file.txt').write_bytes(b'new contents')
        (self.src/'existing.txt').write_bytes(b'source newer')
        (self.dst/'existing.txt').write_bytes(b'do not overwrite')
        (self.src/'link').symlink_to('/etc/passwd')
        self.sfd=os.open(self.src,os.O_RDONLY|os.O_DIRECTORY);self.addCleanup(os.close,self.sfd)
        self.dfd=os.open(self.dst,os.O_RDONLY|os.O_DIRECTORY);self.addCleanup(os.close,self.dfd)
        st=self.image.stat();self.identity=(st.st_dev,st.st_ino)
        self.report={'copied_files':0,'copied_bytes':0,'existing_skipped_unverified':0,'existing_matching':0,'existing_differing':0,'active_image_skipped':0,'unsupported_skipped':0}
    def copy(self):return M['replication_copy_tree'](self.sfd,self.dfd,self.identity,self.report,minimum_free=0)

    def test_copies_new_data_without_replacing_deleting_or_copying_image(self):
        report=self.copy()
        self.assertEqual((self.dst/'new/file.txt').read_bytes(),b'new contents')
        self.assertEqual((self.dst/'existing.txt').read_bytes(),b'do not overwrite')
        self.assertFalse((self.dst/'Software.img').exists());self.assertFalse((self.dst/'image-alias').exists())
        self.assertFalse((self.dst/'link').exists())
        self.assertEqual(report['copied_files'],1);self.assertEqual(report['active_image_skipped'],2)
        self.assertEqual(report['unsupported_skipped'],1);self.assertEqual(report['existing_differing'],1)
        self.assertEqual(self.copy()['copied_files'],1)

    def test_checksum_identifies_same_size_match_and_conflict(self):
        (self.src/'same.txt').write_bytes(b'1234');(self.dst/'same.txt').write_bytes(b'1234')
        (self.src/'changed.txt').write_bytes(b'1234');(self.dst/'changed.txt').write_bytes(b'1235')
        report=self.copy()
        self.assertEqual(report['existing_matching'],1)
        self.assertEqual(report['existing_differing'],2)
        self.assertEqual((self.dst/'changed.txt').read_bytes(),b'1235')

    def test_multi_chunk_and_empty_existing_files_are_compared(self):
        data=b'A'*(1024*1024)+b'B'
        for root in (self.src,self.dst):
            (root/'large.txt').write_bytes(data)
            (root/'empty.txt').write_bytes(b'')
        report=self.copy()
        self.assertEqual(report['existing_matching'],2)
        self.assertEqual((self.dst/'large.txt').read_bytes(),data)

    def test_progress_reports_chunks_before_publication_and_during_comparison(self):
        data=b'X'*(1024*1024+8)
        (self.src/'large-copy').write_bytes(data)
        (self.src/'large-existing').write_bytes(data);(self.dst/'large-existing').write_bytes(data)
        observations=[]
        def observe(row):observations.append(dict(row))
        M['replication_copy_tree'](self.sfd,self.dfd,self.identity,self.report,minimum_free=0,progress_hook=observe)
        self.assertTrue(any(0<r.get('inflight_copy_bytes',0)<len(data) for r in observations))
        self.assertTrue(any(r.get('inflight_verify_bytes',0)>0 for r in observations))
        self.assertTrue(any(r.get('inflight_compare_bytes',0)>0 for r in observations))
        self.assertEqual(self.report['inflight_copy_bytes'],0)
        self.assertEqual((self.dst/'large-copy').read_bytes(),data)

    def test_existing_symlink_is_not_followed_or_overwritten(self):
        (self.dst/'existing.txt').unlink();(self.dst/'existing.txt').symlink_to('/etc/passwd')
        report=self.copy()
        self.assertEqual(report['existing_skipped_unverified'],1)
        self.assertTrue((self.dst/'existing.txt').is_symlink())

    def test_existing_file_changes_during_verification_abort(self):
        source=self.src/'same.txt';target=self.dst/'same.txt'
        source.write_bytes(b'1234');target.write_bytes(b'1234')
        inode=target.stat().st_ino;old_read=os.read;changed=[False]
        def read(fd,size):
            data=old_read(fd,size)
            if not changed[0] and os.fstat(fd).st_ino==inode:
                changed[0]=True
                target.write_bytes(b'5678')
            return data
        with mock.patch.object(os,'read',side_effect=read):
            with self.assertRaisesRegex(RuntimeError,'changed during'):self.copy()
        self.assertEqual(target.read_bytes(),b'5678')

    def test_existing_symlink_directory_is_not_followed(self):
        outside=self.root/'outside';outside.mkdir();(self.dst/'new').symlink_to(outside)
        with self.assertRaises(OSError):self.copy()
        self.assertEqual(list(outside.iterdir()),[])
        self.assertTrue((self.dst/'new').is_symlink())

    def test_source_changes_do_not_publish_file(self):
        srcfile=self.src/'new/file.txt';inode=srcfile.stat().st_ino
        old_read=os.read; changed=[False]
        def read(fd,size):
            block=old_read(fd,size)
            if not changed[0] and os.fstat(fd).st_ino==inode:
                changed[0]=True
                with srcfile.open('ab') as f:f.write(b'changed')
            return block
        with mock.patch.object(os,'read',side_effect=read):
            with self.assertRaisesRegex(RuntimeError,'changed during'):self.copy()
        self.assertFalse((self.dst/'new/file.txt').exists())
        self.assertEqual(list((self.dst/'new').iterdir()),[])
        self.assertEqual((self.dst/'existing.txt').read_bytes(),b'do not overwrite')

    def test_destination_verification_failure_never_publishes(self):
        old_read=os.read; corrupted=[False]
        def read(fd,size):
            block=old_read(fd,size)
            try: name=os.readlink('/proc/self/fd/'+str(fd))
            except OSError: name=''
            if block and '.owo-copy-' in name and not corrupted[0]:
                corrupted[0]=True
                return b'X'+block[1:]
            return block
        with mock.patch.object(os,'read',side_effect=read):
            with self.assertRaisesRegex(RuntimeError,'verification failed'):self.copy()
        self.assertFalse((self.dst/'new/file.txt').exists())
        self.assertEqual(list((self.dst/'new').iterdir()),[])

    def test_destination_mutation_after_last_read_is_not_published(self):
        old_read=os.read;changed=[False]
        def modify_after_read(fd,size):
            block=old_read(fd,size)
            try:name=os.readlink('/proc/self/fd/'+str(fd))
            except OSError:name=''
            if not block and '.owo-copy-' in name and not changed[0]:
                changed[0]=True;os.pwrite(fd,b'X',0)
            return block
        with mock.patch.object(os,'read',side_effect=modify_after_read):
            with self.assertRaisesRegex(RuntimeError,'changed during verification'):self.copy()
        self.assertTrue(changed[0]);self.assertFalse((self.dst/'new/file.txt').exists())
        self.assertEqual(list((self.dst/'new').iterdir()),[])

    def test_source_mutation_during_destination_verification_is_not_published(self):
        old_read=os.read;changed=[False];source=self.src/'new/file.txt'
        def modify_source(fd,size):
            block=old_read(fd,size)
            try:name=os.readlink('/proc/self/fd/'+str(fd))
            except OSError:name=''
            if block and '.owo-copy-' in name and not changed[0]:
                changed[0]=True;source.write_bytes(b'new source data')
            return block
        with mock.patch.object(os,'read',side_effect=modify_source):
            with self.assertRaisesRegex(RuntimeError,'changed during verification'):self.copy()
        self.assertTrue(changed[0]);self.assertFalse((self.dst/'new/file.txt').exists())
        self.assertEqual(list((self.dst/'new').iterdir()),[])

    def test_late_destination_file_is_never_replaced(self):
        real_link=os.link; created=[False]
        def race(source,target,*args,**kwargs):
            if target=='file.txt' and not created[0]:
                created[0]=True
                fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600,dir_fd=kwargs['dst_dir_fd'])
                os.write(fd,b'new external file');os.close(fd)
            return real_link(source,target,*args,**kwargs)
        with mock.patch.object(os,'link',side_effect=race):report=self.copy()
        self.assertEqual((self.dst/'new/file.txt').read_bytes(),b'new external file')
        self.assertEqual(report['copied_files'],0)
        self.assertEqual(sorted(p.name for p in (self.dst/'new').iterdir()),['file.txt'])

    def test_published_file_mutation_is_reported_and_left_for_inspection(self):
        real_link=os.link;changed=[False]
        def mutate(source,target,*args,**kwargs):
            result=real_link(source,target,*args,**kwargs)
            if target=='file.txt':
                changed[0]=True
                fd=os.open(target,os.O_WRONLY|os.O_NOFOLLOW,dir_fd=kwargs['dst_dir_fd'])
                try:os.pwrite(fd,b'X',0)
                finally:os.close(fd)
            return result
        with mock.patch.object(os,'link',side_effect=mutate):
            with self.assertRaisesRegex(RuntimeError,'published file or source changed'):self.copy()
        self.assertTrue(changed[0]);self.assertEqual((self.dst/'new/file.txt').read_bytes(),b'Xew contents')
        self.assertEqual(self.report['copied_files'],0)

    def test_source_change_during_publication_is_reported(self):
        real_link=os.link
        def mutate(source,target,*args,**kwargs):
            result=real_link(source,target,*args,**kwargs)
            if target=='file.txt':(self.src/'new/file.txt').write_bytes(b'changed source')
            return result
        with mock.patch.object(os,'link',side_effect=mutate):
            with self.assertRaisesRegex(RuntimeError,'published file or source changed'):self.copy()
        self.assertEqual((self.dst/'new/file.txt').read_bytes(),b'new contents')
        self.assertEqual(self.report['copied_files'],0)

    def test_full_copy_entrypoint_uses_open_device_and_outputs_partial_status(self):
        mm=str(os.major(self.src.stat().st_dev))+':'+str(os.minor(self.src.stat().st_dev))
        inventory={'source':{'mode':'rw','device':mm,'uuid':'source'},
                   'replica':{'mode':'rw','device':mm,'uuid':'replica'},
                   'active_software_image':{'status':'observed','backing_uuid':'source',
                      'backing_mountpoint':str(self.src),'backing_file':str(self.image)}}
        ns=M['replication_copy_missing'].__globals__
        with mock.patch.dict(ns,{'replication_inspect':lambda a,b:inventory,'replication_nested_mounts':lambda roots:[]}), contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()) as out:
            M['replication_copy_missing'](str(self.src),str(self.dst))
        report=json.loads(out.getvalue())
        self.assertEqual(report['result'],'partial_bulk_copy_complete')
        self.assertFalse(report['replication_ready']);self.assertFalse(report['failover_ready'])
        self.assertEqual((self.dst/'new/file.txt').read_bytes(),b'new contents')

    def test_readonly_source_can_copy_without_modifying_source(self):
        mm=str(os.major(self.src.stat().st_dev))+':'+str(os.minor(self.src.stat().st_dev))
        inventory={'source':{'mode':'ro','device':mm,'uuid':'source'},
                   'replica':{'mode':'rw','device':mm,'uuid':'replica'},
                   'active_software_image':{'status':'observed','backing_uuid':'source',
                      'backing_mountpoint':str(self.src),'backing_file':str(self.image)}}
        original=(self.src/'new/file.txt').read_bytes()
        ns=M['replication_copy_missing'].__globals__
        with mock.patch.dict(ns,{'replication_inspect':lambda a,b:inventory,'replication_nested_mounts':lambda roots:[]}),contextlib.redirect_stderr(io.StringIO()),contextlib.redirect_stdout(io.StringIO()):
            M['replication_copy_missing'](str(self.src),str(self.dst))
        self.assertEqual((self.src/'new/file.txt').read_bytes(),original)
        self.assertEqual((self.dst/'new/file.txt').read_bytes(),original)

    def test_command_without_apply_does_not_call_copy(self):
        import sys
        ns=M['main'].__globals__;fn=mock.Mock()
        with mock.patch.object(sys,'argv',['owo','replication','copy-missing',str(self.src),str(self.dst)]),mock.patch.dict(ns,{'replication_copy_missing':fn}):
            with self.assertRaisesRegex(RuntimeError,'Usage'):M['main']()
        fn.assert_not_called()

    def test_snapshot_command_passes_explicit_destination_and_requires_apply(self):
        import sys
        ns=M['main'].__globals__;fn=mock.Mock()
        argv=['owo','replication','copy-snapshot','/source','/replica','snap/input.img','--to','stage/output.img','--apply']
        with mock.patch.object(sys,'argv',argv),mock.patch.dict(ns,{'replication_job_run':fn}):M['main']()
        fn.assert_called_once_with(source='/source',replica='/replica',selection='snap/input.img',destination='stage/output.img')
        fn.reset_mock()
        with mock.patch.object(sys,'argv',argv[:-1]),mock.patch.dict(ns,{'replication_job_run':fn}):
            with self.assertRaisesRegex(RuntimeError,'Usage'):M['main']()
        fn.assert_not_called()

    def test_snapshot_command_passes_manifest_and_rejects_ambiguous_flags(self):
        import sys
        ns=M['main'].__globals__;fn=mock.Mock()
        argv=['owo','replication','copy-snapshot','/source','/replica','input.img','--manifest','/manifest','--to','stage.img','--apply']
        with mock.patch.object(sys,'argv',argv),mock.patch.dict(ns,{'replication_job_run':fn}):M['main']()
        fn.assert_called_once_with(source='/source',replica='/replica',selection='input.img',destination='stage.img',manifest='/manifest')
        for args in (argv[:-1],argv[:-1]+['--manifest','/other','--apply'],argv[:-1]+['--unknown','x','--apply']):
            fn.reset_mock()
            with mock.patch.object(sys,'argv',args),mock.patch.dict(ns,{'replication_job_run':fn}):
                with self.assertRaisesRegex(RuntimeError,'Usage'):M['main']()
            fn.assert_not_called()

    def test_stage_image_command_enables_offline_checked_copy(self):
        import sys
        ns=M['main'].__globals__;fn=mock.Mock()
        argv=['owo','replication','stage-image','/source','/replica','db/image.img','--to','staged/image.img','--apply']
        with mock.patch.object(sys,'argv',argv),mock.patch.dict(ns,{'replication_job_run':fn}):M['main']()
        fn.assert_called_once_with(source='/source',replica='/replica',selection='db/image.img',destination='staged/image.img',offline=True,filesystem_check=True,auto_manifest=True)
        fn.reset_mock()
        with mock.patch.object(sys,'argv',argv[:-1]),mock.patch.dict(ns,{'replication_job_run':fn}):
            with self.assertRaisesRegex(RuntimeError,'Usage'):M['main']()
        fn.assert_not_called()

    def test_snapshot_command_passes_offline_flag(self):
        import sys
        ns=M['main'].__globals__
        argv=['owo','replication','copy-snapshot','/source','/replica','image.img','--offline','--check-filesystem','--manifest','/manifest','--apply']
        with mock.patch.object(sys,'argv',argv),mock.patch.dict(ns,{'replication_job_run':mock.Mock()}) as patched:
            M['main']()
            patched['replication_job_run'].assert_called_once_with(source='/source',replica='/replica',selection='image.img',manifest='/manifest',filesystem_check=True,offline=True)

    def test_snapshot_command_passes_filesystem_check_and_requires_apply(self):
        import sys
        ns=M['main'].__globals__;fn=mock.Mock()
        argv=['owo','replication','copy-snapshot','/source','/replica','input.img','--check-filesystem','--manifest','/manifest','--apply']
        with mock.patch.object(sys,'argv',argv),mock.patch.dict(ns,{'replication_job_run':fn}):M['main']()
        fn.assert_called_once_with(source='/source',replica='/replica',selection='input.img',manifest='/manifest',filesystem_check=True)
        fn.reset_mock()
        for args in (argv[:-1],argv[:-1]+['--check-filesystem','--apply']):
            with mock.patch.object(sys,'argv',args),mock.patch.dict(ns,{'replication_job_run':fn}):
                with self.assertRaisesRegex(RuntimeError,'Usage'):M['main']()
        fn.assert_not_called()

    def test_no_space_does_not_publish_or_modify_existing_files(self):
        with self.assertRaisesRegex(RuntimeError,'insufficient replica space'):
            M['replication_copy_tree'](self.sfd,self.dfd,self.identity,self.report,minimum_free=10**30)
        self.assertFalse((self.dst/'new/file.txt').exists())
        self.assertEqual((self.dst/'existing.txt').read_bytes(),b'do not overwrite')

    def test_synthetic_self_test_isolated_and_cleans_up(self):
        mm=str(os.major(self.src.stat().st_dev))+':'+str(os.minor(self.src.stat().st_dev))
        row={'mode':'rw','device':mm,'filesystem':'testfs'}
        ns=M['replication_self_test'].__globals__
        original=sorted(p.name for p in self.src.iterdir())
        with mock.patch.dict(ns,{'replication_mount_observation':lambda p:row}), contextlib.redirect_stdout(io.StringIO()) as out:
            M['replication_self_test'](str(self.src))
        result=json.loads(out.getvalue())
        self.assertEqual(result['result'],'passed')
        self.assertEqual(result['partial_resume_test'],'passed')
        self.assertEqual(result['snapshot_scope_test'],'passed')
        self.assertFalse(result['replication_ready']);self.assertFalse(result['failover_ready'])
        self.assertEqual(sorted(p.name for p in self.src.iterdir()),original)
        self.assertEqual((self.src/'new/file.txt').read_bytes(),b'new contents')

    def test_synthetic_self_test_rejects_readonly_without_creating_files(self):
        ns=M['replication_self_test'].__globals__
        before=sorted(p.name for p in self.src.iterdir())
        with mock.patch.dict(ns,{'replication_mount_observation':lambda p:{'mode':'ro'}}):
            with self.assertRaisesRegex(RuntimeError,'writable'):M['replication_self_test'](str(self.src))
        self.assertEqual(sorted(p.name for p in self.src.iterdir()),before)

    @unittest.skipUnless(Path('/dev/shm').is_dir() and os.access('/dev/shm',os.W_OK) and os.stat('/dev/shm').st_dev!=os.stat('/tmp').st_dev,'requires two writable test filesystems')
    def test_two_filesystem_synthetic_copy_and_cleanup(self):
        def observation(p):
            device=os.stat(p).st_dev
            return {'mode':'rw','device':str(os.major(device))+':'+str(os.minor(device)),
                    'uuid':'test-'+str(device),'filesystem':'testfs'}
        ns=M['replication_self_test'].__globals__
        with tempfile.TemporaryDirectory(dir='/tmp') as source,tempfile.TemporaryDirectory(dir='/dev/shm') as replica:
            with mock.patch.dict(ns,{'replication_mount_observation':observation}),contextlib.redirect_stdout(io.StringIO()) as out:
                M['replication_self_test'](source,replica)
            result=json.loads(out.getvalue())
            self.assertEqual(result['result'],'passed')
            self.assertEqual(result['partial_resume_test'],'passed')
            self.assertEqual(result['replica_filesystem'],'testfs')
            self.assertEqual(list(Path(source).iterdir()),[]);self.assertEqual(list(Path(replica).iterdir()),[])

    @unittest.skipUnless(Path('/dev/shm').is_dir() and os.access('/dev/shm',os.W_OK) and os.stat('/dev/shm').st_dev!=os.stat('/tmp').st_dev,'requires two writable test filesystems')
    def test_two_filesystem_failure_cleans_owned_test_files(self):
        def observation(p):
            device=os.stat(p).st_dev
            return {'mode':'rw','device':str(os.major(device))+':'+str(os.minor(device)),
                    'uuid':'test-'+str(device),'filesystem':'testfs'}
        ns=M['replication_self_test'].__globals__
        with tempfile.TemporaryDirectory(dir='/tmp') as source,tempfile.TemporaryDirectory(dir='/dev/shm') as replica:
            with mock.patch.dict(ns,{'replication_mount_observation':observation,'replication_copy_tree':mock.Mock(side_effect=RuntimeError('injected failure'))}):
                with self.assertRaisesRegex(RuntimeError,'injected failure'):M['replication_self_test'](source,replica)
            self.assertEqual(list(Path(source).iterdir()),[]);self.assertEqual(list(Path(replica).iterdir()),[])

    def test_two_filesystem_self_test_rejects_same_or_readonly_mount(self):
        ns=M['replication_self_test'].__globals__
        row={'mode':'rw','device':'1:1','uuid':'same','filesystem':'testfs'}
        with mock.patch.dict(ns,{'replication_mount_observation':lambda p:row}):
            with self.assertRaisesRegex(RuntimeError,'distinct'):M['replication_self_test'](str(self.src),str(self.dst))
        with mock.patch.dict(ns,{'replication_mount_observation':lambda p:dict(row,mode='ro') if p==str(self.dst) else row}):
            with self.assertRaisesRegex(RuntimeError,'writable'):M['replication_self_test'](str(self.src),str(self.dst))

    def test_synthetic_self_test_refuses_changed_mount_and_cleans_up(self):
        device=self.src.stat().st_dev
        row={'mode':'rw','device':str(os.major(device))+':'+str(os.minor(device)),'filesystem':'testfs'}
        before=sorted(p.name for p in self.src.iterdir())
        ns=M['replication_self_test'].__globals__
        inspect=mock.Mock(side_effect=[row,dict(row,mode='ro')])
        with mock.patch.dict(ns,{'replication_mount_observation':inspect}):
            with self.assertRaisesRegex(RuntimeError,'mount observation changed'):M['replication_self_test'](str(self.src))
        self.assertEqual(sorted(p.name for p in self.src.iterdir()),before)

    def test_replica_readonly_denied_before_copy(self):
        inv={'source':{'mode':'rw'},'replica':{'mode':'ro'},'active_software_image':{'status':'observed'}}
        ns=M['replication_copy_missing'].__globals__
        with mock.patch.dict(ns,{'replication_inspect':lambda a,b:inv,'replication_copy_tree':mock.Mock()}) as patched:
            with self.assertRaisesRegex(RuntimeError,'read/write'):M['replication_copy_missing'](str(self.src),str(self.dst))
            patched['replication_copy_tree'].assert_not_called()

    def test_changed_mount_id_is_denied(self):
        original=M['replication_fd_mount_id']; calls=[0]
        def mount_id(fd):
            calls[0]+=1
            return original(fd) if calls[0]<3 else -1
        ns=M['replication_copy_tree'].__globals__
        with mock.patch.dict(ns,{'replication_fd_mount_id':mount_id}):
            with self.assertRaisesRegex(RuntimeError,'nested or changed mount'):self.copy()
        self.assertEqual((self.dst/'existing.txt').read_bytes(),b'do not overwrite')

if __name__=='__main__':unittest.main()
