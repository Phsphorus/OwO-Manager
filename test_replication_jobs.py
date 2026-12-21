import contextlib
import hashlib
import io
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_replication_jobs_test')

class ReplicationJobTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.state=self.root/'state';self.state.mkdir(mode=0o700)
        self.src=self.root/'source';self.dst=self.root/'replica';self.src.mkdir();self.dst.mkdir()
        self.image=self.src/'Software.img';self.image.write_bytes(b'active image')
        (self.src/'new.txt').write_bytes(b'new data')
        (self.dst/'existing.txt').write_bytes(b'keep this')
        mm=str(os.major(self.src.stat().st_dev))+':'+str(os.minor(self.src.stat().st_dev))
        self.inventory={'source':{'mountpoint':str(self.src),'mode':'rw','device':mm,'uuid':'source'},
             'replica':{'mountpoint':str(self.dst),'mode':'rw','device':mm,'uuid':'replica'},
             'active_software_image':{'status':'observed','backing_uuid':'source','backing_mountpoint':str(self.src),'backing_file':str(self.image)}}
        self.ns=M['replication_job_run'].__globals__
        self.patch=mock.patch.dict(self.ns,{'STATE':self.state,'replication_inspect':lambda a,b:self.inventory,
                                             'replication_nested_mounts':lambda roots:[],
                                             'replication_update_guard':lambda:None})
        self.patch.start();self.addCleanup(self.patch.stop)

    def job_rows(self):
        with M['replication_jobs_locked']() as jobs:return M['replication_job_entries'](jobs)

    def crash_with_partial(self):
        (self.src/'new.txt').write_bytes(b'A'*(2*1024*1024)+b'end')
        pid=os.fork()
        if pid==0:
            old_write=os.write
            def crash(fd,data):
                count=old_write(fd,data)
                try:name=os.readlink('/proc/self/fd/'+str(fd))
                except OSError:name=''
                if '.owo-copy-' in name:os._exit(77)
                return count
            try:
                with mock.patch.object(os,'write',side_effect=crash),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                    M['replication_job_run'](str(self.src),str(self.dst))
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        row=self.job_rows()[0];entry=row['temporary_files'][0]
        return row,self.dst.joinpath(*entry['directory'],entry['name'])

    def test_interrupted_copy_is_recorded_and_resumes_without_overwrite(self):
        original=M['replication_copy_tree']
        def interrupted(*args,**kwargs):
            original(*args,**kwargs)
            raise RuntimeError('simulated interruption')
        with mock.patch.dict(self.ns,{'replication_copy_tree':interrupted}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'simulated interruption'):M['replication_job_run'](str(self.src),str(self.dst))
        record=self.job_rows()[0];self.assertEqual(record['state'],'failed');self.assertIn('simulated interruption',record['error'])
        self.assertEqual((self.dst/'new.txt').read_bytes(),b'new data')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=record['id'])
        result=self.job_rows()[0]
        self.assertEqual(result['state'],'partial_complete');self.assertEqual(result['attempt'],2)
        self.assertEqual(result['statistics']['existing_matching'],1)
        self.assertEqual((self.dst/'existing.txt').read_bytes(),b'keep this')

    def test_changed_identity_blocks_resume_before_writes(self):
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('failed'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):M['replication_job_run'](str(self.src),str(self.dst))
        record=self.job_rows()[0];self.inventory['replica']['uuid']='different'
        with self.assertRaisesRegex(RuntimeError,'identity changed'):M['replication_job_run'](job_id=record['id'])
        self.assertFalse((self.dst/'new.txt').exists());self.assertEqual(self.job_rows()[0]['state'],'failed')

    def test_unresolved_job_blocks_new_and_abandon_preserves_files(self):
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('failed'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):M['replication_job_run'](str(self.src),str(self.dst))
        record=self.job_rows()[0]
        with self.assertRaisesRegex(RuntimeError,'Unresolved'):M['replication_job_run'](str(self.src),str(self.dst))
        with contextlib.redirect_stdout(io.StringIO()):M['replication_job_command']('abandon',record['id'])
        self.assertEqual(self.job_rows()[0]['state'],'abandoned')
        self.assertEqual((self.dst/'existing.txt').read_bytes(),b'keep this')

    def test_invalid_record_blocks_new_copy(self):
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('failed'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):M['replication_job_run'](str(self.src),str(self.dst))
        record=self.job_rows()[0];path=self.state/'replication-jobs'/record['id']/'gate.json';path.write_text('{bad')
        with self.assertRaisesRegex(RuntimeError,'missing or invalid'):M['replication_job_run'](str(self.src),str(self.dst))
        self.assertFalse((self.dst/'new.txt').exists())

    def test_global_copy_lock_prevents_concurrent_jobs(self):
        with M['replication_jobs_locked'](create=True):
            with self.assertRaisesRegex(RuntimeError,'another copy job'):M['replication_job_run'](str(self.src),str(self.dst))
        self.assertFalse((self.dst/'new.txt').exists())

    def test_update_guard_denial_prevents_job_and_copy(self):
        with mock.patch.dict(self.ns,{'replication_update_guard':mock.Mock(side_effect=RuntimeError('update state unavailable'))}):
            with self.assertRaisesRegex(RuntimeError,'update state unavailable'):M['replication_job_run'](str(self.src),str(self.dst))
        self.assertEqual(self.job_rows(),[]);self.assertFalse((self.dst/'new.txt').exists())

    def test_update_start_during_copy_stops_and_preserves_resumable_partial(self):
        content=b'A'*(2*1024*1024)+b'end';(self.src/'new.txt').write_bytes(content)
        guard=mock.Mock(side_effect=[None,RuntimeError('update started')])
        with mock.patch.dict(self.ns,{'replication_update_guard':guard,'progress':lambda label:contextlib.nullcontext()}),mock.patch.object(M['time'],'monotonic',side_effect=[0,6]),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'update started'):M['replication_job_run'](str(self.src),str(self.dst))
        row=self.job_rows()[0];self.assertEqual(row['state'],'failed');self.assertEqual(len(row['temporary_files']),1)
        self.assertFalse((self.dst/'new.txt').exists())
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        self.assertEqual((self.dst/'new.txt').read_bytes(),content)
        self.assertGreater(self.job_rows()[0]['statistics']['resumed_bytes'],0)

    def test_update_detected_after_copy_never_reports_success(self):
        guard=mock.Mock(side_effect=[None,RuntimeError('update started after copy')])
        with mock.patch.dict(self.ns,{'replication_update_guard':guard,'progress':lambda label:contextlib.nullcontext()}),mock.patch.object(M['time'],'monotonic',return_value=0),contextlib.redirect_stdout(io.StringIO()) as output,contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'update started after copy'):M['replication_job_run'](str(self.src),str(self.dst))
        self.assertEqual(guard.call_count,2);self.assertEqual(self.job_rows()[0]['state'],'failed')
        self.assertEqual((self.dst/'new.txt').read_bytes(),b'new data')
        self.assertNotIn('partial_bulk_copy_complete',output.getvalue())

    def test_job_can_be_observed_without_taking_active_copy_lock(self):
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('failed'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):M['replication_job_run'](str(self.src),str(self.dst))
        record=self.job_rows()[0]
        with M['replication_jobs_locked'](),contextlib.redirect_stdout(io.StringIO()) as output:
            M['replication_job_command']('job',record['id'])
        import json
        observed=json.loads(output.getvalue())
        self.assertEqual(observed['state'],'failed');self.assertEqual(observed['id'],record['id'])
        self.assertIn('stale',observed['observation'])

    def test_job_inventory_is_available_during_active_copy_lock(self):
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('failed'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):M['replication_job_run'](str(self.src),str(self.dst))
        expected=self.job_rows()[0]
        with M['replication_jobs_locked']():result=M['replication_jobs_observe']()
        self.assertEqual(result['status'],'observed')
        self.assertEqual(result['unresolved'][0]['id'],expected['id'])
        with M['replication_jobs_locked'](),contextlib.redirect_stdout(io.StringIO()) as out:M['replication_job_command']('jobs')
        self.assertIn(expected['id'],out.getvalue())

    def test_incomplete_or_unsafe_job_inventory_is_never_reported_clean(self):
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('failed'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):M['replication_job_run'](str(self.src),str(self.dst))
        job=self.job_rows()[0]['id'];path=self.state/'replication-jobs'/job/'gate.json'
        path.write_text('{invalid')
        result=M['replication_jobs_observe']()
        self.assertEqual(result['status'],'incomplete');self.assertEqual(result['jobs'][0]['state'],'unavailable')

    def test_observation_rejects_symlink_journal(self):
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('failed'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):M['replication_job_run'](str(self.src),str(self.dst))
        record=self.job_rows()[0];path=self.state/'replication-jobs'/record['id']/'gate.json'
        path.unlink();path.symlink_to(self.image)
        with self.assertRaisesRegex(RuntimeError,'observation unavailable'):M['replication_job_observe'](record['id'])

    def test_running_checkpoint_is_visible_while_copy_lock_is_held(self):
        seen=[]
        def copy(source,replica,expected,progress_hook,temporary_hook,defer_output):
            progress_hook({'copied_files':2,'copied_bytes':20,'inflight_copy_bytes':9})
            job=next(p.name for p in (self.state/'replication-jobs').iterdir() if p.is_dir())
            seen.append(M['replication_job_observe'](job))
            raise RuntimeError('stop')
        with mock.patch.dict(self.ns,{'replication_copy_missing':copy}),mock.patch.object(M['time'],'monotonic',side_effect=[0,6,6]),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()) as output:
            with self.assertRaisesRegex(RuntimeError,'stop'):M['replication_job_run'](str(self.src),str(self.dst))
        self.assertEqual(seen[0]['state'],'running');self.assertEqual(seen[0]['statistics']['inflight_copy_bytes'],9)
        self.assertIn('Published 2 files',output.getvalue())

    def test_pending_growth_blocks_new_and_resumed_jobs(self):
        with mock.patch.dict(self.ns,{'load_growth_record':lambda:{'state':'pending'}}):
            with self.assertRaisesRegex(RuntimeError,'image growth'):M['replication_job_run'](str(self.src),str(self.dst))
        self.assertEqual(self.job_rows(),[])
        self.assertFalse((self.dst/'new.txt').exists())

    def test_invalid_growth_journal_blocks_replication(self):
        (self.state/'storage-growth.json').write_text('{invalid')
        with self.assertRaises(RuntimeError):M['replication_job_run'](str(self.src),str(self.dst))
        self.assertFalse((self.dst/'new.txt').exists())

    def test_readonly_replica_does_not_create_job(self):
        self.inventory['replica']['mode']='ro'
        with self.assertRaisesRegex(RuntimeError,'read/write'):M['replication_job_run'](str(self.src),str(self.dst))
        self.assertEqual(self.job_rows(),[])

    def test_readonly_source_job_copies_and_records_mount_mode(self):
        self.inventory['source']['mode']='ro'
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            M['replication_job_run'](str(self.src),str(self.dst))
        row=self.job_rows()[0]
        self.assertEqual(row['identity']['source']['mode'],'ro')
        self.assertEqual(row['state'],'partial_complete')
        self.assertEqual((self.dst/'new.txt').read_bytes(),(self.src/'new.txt').read_bytes())

    def test_readonly_source_job_refuses_resume_after_mode_change(self):
        self.inventory['source']['mode']='ro'
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('interrupted'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):M['replication_job_run'](str(self.src),str(self.dst))
        row=self.job_rows()[0];self.inventory['source']['mode']='rw'
        with self.assertRaisesRegex(RuntimeError,'identity changed'):M['replication_job_run'](job_id=row['id'])
        self.assertEqual(self.job_rows()[0]['state'],'failed')

    def test_preflight_failure_does_not_leave_unresolved_job(self):
        self.inventory['active_software_image']['status']='unknown'
        with self.assertRaisesRegex(RuntimeError,'active software image'):M['replication_job_run'](str(self.src),str(self.dst))
        self.assertEqual(self.job_rows(),[])

    def test_journal_write_failure_prevents_copy(self):
        copy=mock.Mock()
        with mock.patch.dict(self.ns,{'replication_job_write':mock.Mock(side_effect=OSError('disk full')),'replication_copy_missing':copy}):
            with self.assertRaisesRegex(RuntimeError,'record is unavailable'):M['replication_job_run'](str(self.src),str(self.dst))
        copy.assert_not_called()

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_process_death_after_copy_can_be_resumed(self):
        original=M['replication_copy_tree']
        pid=os.fork()
        if pid==0:
            def crash(*args,**kwargs):
                original(*args,**kwargs)
                os._exit(77)
            try:
                with mock.patch.dict(self.ns,{'replication_copy_tree':crash}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                    M['replication_job_run'](str(self.src),str(self.dst))
            finally:os._exit(78)
        _,status=os.waitpid(pid,0)
        self.assertEqual(os.waitstatus_to_exitcode(status),77)
        record=self.job_rows()[0];self.assertEqual(record['state'],'running')
        self.assertEqual((self.dst/'new.txt').read_bytes(),b'new data')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=record['id'])
        self.assertEqual(self.job_rows()[0]['state'],'partial_complete')

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_process_death_resumes_matching_partial_without_rewriting_prefix(self):
        content=b'A'*(2*1024*1024)+b'end';(self.src/'new.txt').write_bytes(content)
        pid=os.fork()
        if pid==0:
            old_write=os.write
            def crash(fd,data):
                count=old_write(fd,data)
                try:name=os.readlink('/proc/self/fd/'+str(fd))
                except OSError:name=''
                if '.owo-copy-' in name:os._exit(77)
                return count
            try:
                with mock.patch.object(os,'write',side_effect=crash),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                    M['replication_job_run'](str(self.src),str(self.dst))
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        row=self.job_rows()[0];self.assertEqual(row['state'],'running');self.assertEqual(row['version'],5)
        self.assertEqual(len(row['temporary_files']),1)
        entry=row['temporary_files'][0];temporary=self.dst.joinpath(*entry['directory'],entry['name'])
        self.assertTrue(temporary.is_file());self.assertEqual(temporary.stat().st_ino,entry['inode'])
        old=temporary.read_bytes();self.assertEqual(old,content[:1024*1024])
        old_write=os.write;written=[0]
        def count_write(fd,data):
            try:name=os.readlink('/proc/self/fd/'+str(fd))
            except OSError:name=''
            count=old_write(fd,data)
            if '.owo-copy-' in name:written[0]+=count
            return count
        with mock.patch.object(os,'write',side_effect=count_write),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        result=self.job_rows()[0];self.assertEqual(result['state'],'partial_complete')
        self.assertEqual(result['temporary_files'],[]);self.assertFalse(temporary.exists())
        self.assertEqual(written[0],len(content)-len(old));self.assertEqual(result['statistics']['resumed_bytes'],len(old))
        self.assertEqual((self.dst/'new.txt').read_bytes(),content)

    def test_version_one_job_is_upgraded_when_resumed(self):
        import json
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('failed'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):M['replication_job_run'](str(self.src),str(self.dst))
        row=self.job_rows()[0];path=self.state/'replication-jobs'/row['id']/'gate.json'
        row['version']=1;row.pop('temporary_files');row.pop('scope');path.write_text(json.dumps(row))
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        result=self.job_rows()[0];self.assertEqual(result['version'],5);self.assertEqual(result['temporary_files'],[])

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_changed_partial_prefix_stops_without_deleting_or_publishing(self):
        row,temp=self.crash_with_partial();data=temp.read_bytes();temp.write_bytes(b'X'+data[1:]);changed=temp.read_bytes()
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'prefix differs'):M['replication_job_run'](job_id=row['id'])
        self.assertEqual(temp.read_bytes(),changed);self.assertFalse((self.dst/'new.txt').exists())
        self.assertEqual(self.job_rows()[0]['state'],'failed')

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_replaced_temporary_file_is_never_modified(self):
        row,temp=self.crash_with_partial();original=self.dst/'old-partial';temp.rename(original)
        temp.write_bytes(b'unrelated user file')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'identity changed'):M['replication_job_run'](job_id=row['id'])
        self.assertEqual(temp.read_bytes(),b'unrelated user file');self.assertTrue(original.exists())
        self.assertFalse((self.dst/'new.txt').exists())

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_hardlinked_temporary_is_not_resumed_or_removed(self):
        row,temp=self.crash_with_partial();extra=self.dst/'additional-link';extra.hardlink_to(temp)
        before=temp.read_bytes()
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'identity changed'):M['replication_job_run'](job_id=row['id'])
        self.assertEqual(temp.read_bytes(),before);self.assertEqual(extra.read_bytes(),before)
        self.assertFalse((self.dst/'new.txt').exists())

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_missing_recorded_temporary_stops_without_new_copy(self):
        row,temp=self.crash_with_partial();temp.unlink()
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'temporary file is unavailable'):M['replication_job_run'](job_id=row['id'])
        self.assertFalse((self.dst/'new.txt').exists());self.assertEqual(len(self.job_rows()[0]['temporary_files']),1)

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_changed_source_keeps_old_partial_and_copies_new_content(self):
        row,temp=self.crash_with_partial();before=temp.read_bytes()
        (self.src/'new.txt').write_bytes(b'new source contents')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        self.assertEqual(temp.read_bytes(),before)
        self.assertEqual((self.dst/'new.txt').read_bytes(),b'new source contents')
        self.assertEqual(len(self.job_rows()[0]['temporary_files']),1)

    def test_keyboard_interrupt_keeps_partial_for_verified_resume(self):
        content=b'A'*(2*1024*1024)+b'end';(self.src/'new.txt').write_bytes(content)
        old_write=os.write;interrupted=[False]
        def interrupt(fd,data):
            count=old_write(fd,data)
            try:name=os.readlink('/proc/self/fd/'+str(fd))
            except OSError:name=''
            if '.owo-copy-' in name and not interrupted[0]:interrupted[0]=True;raise KeyboardInterrupt()
            return count
        with mock.patch.object(os,'write',side_effect=interrupt),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):M['replication_job_run'](str(self.src),str(self.dst))
        row=self.job_rows()[0];entry=row['temporary_files'][0]
        temp=self.dst.joinpath(*entry['directory'],entry['name']);self.assertTrue(temp.exists())
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        result=self.job_rows()[0]
        self.assertEqual((self.dst/'new.txt').read_bytes(),content)
        self.assertGreater(result['statistics']['resumed_bytes'],0);self.assertFalse(temp.exists())

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_legacy_version_two_temporary_is_preserved_not_resumed(self):
        import json
        row,temp=self.crash_with_partial();before=temp.read_bytes()
        row['version']=2;row.pop('scope')
        for entry in row['temporary_files']:entry.pop('source');entry.pop('owner')
        (self.state/'replication-jobs'/row['id']/'gate.json').write_text(json.dumps(row))
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        result=self.job_rows()[0]
        self.assertEqual(result['version'],5);self.assertEqual(len(result['temporary_files']),1)
        self.assertEqual(temp.read_bytes(),before);self.assertEqual((self.dst/'new.txt').read_bytes(),b'A'*(2*1024*1024)+b'end')

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_crash_after_publication_preserves_temporary_and_published_file(self):
        pid=os.fork()
        if pid==0:
            old_link=os.link
            def crash(source,destination,*args,**kwargs):
                result=old_link(source,destination,*args,**kwargs)
                if destination=='new.txt':os._exit(77)
                return result
            try:
                with mock.patch.object(os,'link',side_effect=crash),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                    M['replication_job_run'](str(self.src),str(self.dst))
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        row=self.job_rows()[0];entry=row['temporary_files'][0]
        temporary=self.dst.joinpath(*entry['directory'],entry['name']);published=self.dst/'new.txt'
        self.assertEqual(temporary.stat().st_ino,published.stat().st_ino)
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        self.assertEqual(published.read_bytes(),b'new data');self.assertTrue(temporary.exists())
        self.assertEqual(self.job_rows()[0]['temporary_files'],[entry])

    def test_temporary_journal_failure_stops_before_copying_bytes(self):
        original=M['replication_job_write'];count=[0]
        def fail_second(state,record):
            count[0]+=1
            if count[0]==2:raise RuntimeError('journal unavailable')
            return original(state,record)
        with mock.patch.dict(self.ns,{'replication_job_write':fail_second}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'journal unavailable'):M['replication_job_run'](str(self.src),str(self.dst))
        self.assertFalse((self.dst/'new.txt').exists())
        self.assertFalse(list(self.dst.glob('.owo-copy-*')))
        self.assertEqual(self.job_rows()[0]['temporary_files'],[])

    def test_temporary_inventory_limit_stops_before_copy(self):
        import json
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('failed'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):M['replication_job_run'](str(self.src),str(self.dst))
        row=self.job_rows()[0]
        row['temporary_files']=[{'directory':[],'name':'.owo-copy-'+format(i,'032x'),'device':1,'inode':i+1} for i in range(64)]
        path=self.state/'replication-jobs'/row['id']/'gate.json';path.write_text(json.dumps(row))
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'Too many recorded temporary files'):M['replication_job_run'](job_id=row['id'])
        self.assertFalse((self.dst/'new.txt').exists());self.assertFalse(list(self.dst.glob('.owo-copy-*')))
        self.assertEqual(len(self.job_rows()[0]['temporary_files']),64)

    def test_forget_temporary_removes_only_record_not_the_file(self):
        import json
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('failed'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):M['replication_job_run'](str(self.src),str(self.dst))
        row=self.job_rows()[0];name='.owo-copy-'+'a'*32;temp=self.dst/name;temp.write_bytes(b'keep this')
        info=temp.stat();row['temporary_files']=[{'directory':[],'name':name,'device':info.st_dev,'inode':info.st_ino}]
        path=self.state/'replication-jobs'/row['id']/'gate.json';path.write_text(json.dumps(row))
        with contextlib.redirect_stdout(io.StringIO()):M['replication_job_command']('forget-temporary',row['id'],name)
        self.assertEqual(temp.read_bytes(),b'keep this');self.assertEqual(self.job_rows()[0]['temporary_files'],[])
        with self.assertRaisesRegex(RuntimeError,'missing or ambiguous'):M['replication_job_command']('forget-temporary',row['id'],name)

    def test_invalid_temporary_record_blocks_resume(self):
        import json
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('failed'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):M['replication_job_run'](str(self.src),str(self.dst))
        row=self.job_rows()[0]
        row['temporary_files']=[{'directory':['..'],'name':'.owo-copy-'+'a'*32,'device':1,'inode':1}]
        (self.state/'replication-jobs'/row['id']/'gate.json').write_text(json.dumps(row))
        with self.assertRaisesRegex(RuntimeError,'missing or invalid'):M['replication_job_run'](job_id=row['id'])
        self.assertFalse((self.dst/'new.txt').exists())

    def test_snapshot_copy_transfers_only_selected_file(self):
        folder=self.src/'snapshots';folder.mkdir();data=b'selected image bytes'
        (folder/'software.img').write_bytes(data);(folder/'other.img').write_bytes(b'not selected')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            M['replication_job_run'](str(self.src),str(self.dst),selection='snapshots/software.img')
        result=self.job_rows()[0]
        self.assertEqual(result['scope'],{'kind':'snapshot','path':['snapshots','software.img'],'destination':['snapshots','software.img']})
        self.assertEqual((self.dst/'snapshots/software.img').read_bytes(),data)
        self.assertFalse((self.dst/'snapshots/other.img').exists());self.assertFalse((self.dst/'new.txt').exists())
        self.assertFalse((self.dst/'Software.img').exists())

    def test_snapshot_manifest_matches_before_publication(self):
        content=b'known snapshot';(self.src/'snapshot.img').write_bytes(content)
        manifest=self.root/'manifest.json'
        manifest.write_text(json.dumps({'format':'owo-image-manifest','version':1,'size_bytes':len(content),'sha256':hashlib.sha256(content).hexdigest()}))
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest))
        row=self.job_rows()[0]
        self.assertEqual(row['version'],6);self.assertEqual(row['statistics']['manifest_matched'],1)
        self.assertEqual(row['expected_manifest']['sha256'],hashlib.sha256(content).hexdigest())
        self.assertEqual((self.dst/'snapshot.img').read_bytes(),content)

    def test_snapshot_filesystem_check_and_manifest_are_connected(self):
        content=b'known snapshot';(self.src/'snapshot.img').write_bytes(content)
        manifest=self.root/'manifest.json';manifest.write_text(json.dumps({'format':'owo-image-manifest','version':1,'size_bytes':len(content),'sha256':hashlib.sha256(content).hexdigest()}))
        check=mock.Mock(return_value={'result':'clean'})
        with mock.patch.dict(self.ns,{'image_check':check}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest),filesystem_check=True)
        row=self.job_rows()[0]
        self.assertEqual(row['version'],7);self.assertTrue(row['filesystem_check'])
        self.assertEqual(row['statistics']['filesystem_checked'],1);self.assertEqual(row['statistics']['manifest_matched'],1)
        self.assertEqual((self.dst/'snapshot.img').read_bytes(),content)
        check.assert_called_once_with(str(self.src/'snapshot.img'))

    def test_snapshot_filesystem_check_runs_real_child_before_copy(self):
        content=b'synthetic image';(self.src/'snapshot.img').write_bytes(content)
        manifest=self.root/'manifest.json';manifest.write_text(json.dumps({'format':'owo-image-manifest','version':1,'size_bytes':len(content),'sha256':hashlib.sha256(content).hexdigest()}))
        sysblock=self.root/'sysblock';sysblock.mkdir();marker=self.root/'fsck-ran';programs={}
        sources={'losetup':'print(\'{"loopdevices":[]}\')\n','blkid':'print("TYPE=ext4\\nUUID=test")\n',
                 'e2fsck':'import os,sys\nassert sys.argv[1:3]==["-f","-n"]\nassert open(sys.argv[3],"rb").read()==b"synthetic image"\nopen(os.environ["OWO_TEST_FSCK_MARKER"],"w").write("checked")\n'}
        for name,body in sources.items():
            path=self.root/name;path.write_text('#!/usr/bin/python3\n'+body);path.chmod(0o755);programs[name]=str(path)
        with mock.patch.dict(self.ns,{'IMAGE_SYS_BLOCK':sysblock}),mock.patch.dict(os.environ,{'OWO_TEST_FSCK_MARKER':str(marker)}),mock.patch.object(M['shutil'],'which',side_effect=lambda name:programs.get(name)),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest),filesystem_check=True)
        self.assertEqual(marker.read_text(),'checked');self.assertEqual((self.dst/'snapshot.img').read_bytes(),content)
        self.assertEqual(self.job_rows()[0]['statistics']['filesystem_checked'],1)

    def test_snapshot_failed_filesystem_check_creates_no_job(self):
        content=b'dirty';(self.src/'snapshot.img').write_bytes(content)
        manifest=self.root/'manifest.json';manifest.write_text(json.dumps({'format':'owo-image-manifest','version':1,'size_bytes':len(content),'sha256':hashlib.sha256(content).hexdigest()}))
        with mock.patch.dict(self.ns,{'image_check':lambda path:{'result':'issues_found'}}):
            with self.assertRaisesRegex(RuntimeError,'filesystem check did not pass'):
                M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest),filesystem_check=True)
        self.assertEqual(self.job_rows(),[]);self.assertFalse((self.dst/'snapshot.img').exists())

    def test_snapshot_filesystem_check_requires_manifest(self):
        (self.src/'snapshot.img').write_bytes(b'data')
        with self.assertRaisesRegex(RuntimeError,'requires a manifest'):
            M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',filesystem_check=True)
        self.assertEqual(self.job_rows(),[])

    def test_snapshot_resume_rechecks_filesystem_before_copy(self):
        content=b'known snapshot';(self.src/'snapshot.img').write_bytes(content)
        manifest=self.root/'manifest.json';manifest.write_text(json.dumps({'format':'owo-image-manifest','version':1,'size_bytes':len(content),'sha256':hashlib.sha256(content).hexdigest()}))
        check=mock.Mock(side_effect=[{'result':'clean'},{'result':'issues_found'},{'result':'clean'}])
        with mock.patch.dict(self.ns,{'image_check':check,'replication_copy_missing':mock.Mock(side_effect=RuntimeError('interrupted'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):
                M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest),filesystem_check=True)
        row=self.job_rows()[0]
        with mock.patch.dict(self.ns,{'image_check':check}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'filesystem check did not pass'):M['replication_job_run'](job_id=row['id'])
            self.assertFalse((self.dst/'snapshot.img').exists())
            M['replication_job_run'](job_id=row['id'])
        self.assertEqual(check.call_count,3);self.assertEqual((self.dst/'snapshot.img').read_bytes(),content)
        self.assertEqual(self.job_rows()[0]['statistics']['filesystem_checked'],1)

    def test_invalid_record_cannot_disable_required_filesystem_recheck(self):
        content=b'data';(self.src/'snapshot.img').write_bytes(content)
        manifest=self.root/'manifest.json';manifest.write_text(json.dumps({'format':'owo-image-manifest','version':1,'size_bytes':len(content),'sha256':hashlib.sha256(content).hexdigest()}))
        with mock.patch.dict(self.ns,{'image_check':lambda path:{'result':'clean'},'replication_copy_missing':mock.Mock(side_effect=RuntimeError('interrupted'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):
                M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest),filesystem_check=True)
        row=self.job_rows()[0];row['filesystem_check']=False
        (self.state/'replication-jobs'/row['id']/'gate.json').write_text(json.dumps(row))
        with self.assertRaisesRegex(RuntimeError,'journal is missing or invalid'):M['replication_job_run'](job_id=row['id'])
        self.assertFalse((self.dst/'snapshot.img').exists())

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_filesystem_checked_snapshot_rechecks_after_process_crash(self):
        content=b'X'*(2*1024*1024)+b'end';(self.src/'snapshot.img').write_bytes(content)
        manifest=self.root/'manifest.json';manifest.write_text(json.dumps({'format':'owo-image-manifest','version':1,'size_bytes':len(content),'sha256':hashlib.sha256(content).hexdigest()}))
        checks=self.root/'checks'
        def check(path):
            with checks.open('a') as output:output.write('checked\n')
            return {'result':'clean'}
        pid=os.fork()
        if pid==0:
            old_write=os.write
            def crash(fd,data):
                count=old_write(fd,data)
                try:name=os.readlink('/proc/self/fd/'+str(fd))
                except OSError:name=''
                if '.owo-copy-' in name:os._exit(77)
                return count
            try:
                with mock.patch.dict(self.ns,{'image_check':check}),mock.patch.object(os,'write',side_effect=crash),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                    M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest),filesystem_check=True)
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        row=self.job_rows()[0];self.assertEqual(row['version'],7)
        with mock.patch.dict(self.ns,{'image_check':check}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        self.assertEqual(checks.read_text().splitlines(),['checked','checked'])
        self.assertEqual((self.dst/'snapshot.img').read_bytes(),content)

    def test_update_start_during_filesystem_check_prevents_job_creation(self):
        content=b'data';(self.src/'snapshot.img').write_bytes(content)
        manifest=self.root/'manifest.json';manifest.write_text(json.dumps({'format':'owo-image-manifest','version':1,'size_bytes':len(content),'sha256':hashlib.sha256(content).hexdigest()}))
        guard=mock.Mock(side_effect=[None,RuntimeError('SteamOS update started')])
        with mock.patch.dict(self.ns,{'image_check':lambda path:{'result':'clean'},'replication_update_guard':guard}):
            with self.assertRaisesRegex(RuntimeError,'update started'):
                M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest),filesystem_check=True)
        self.assertEqual(self.job_rows(),[]);self.assertFalse((self.dst/'snapshot.img').exists())

    def test_snapshot_wrong_manifest_never_publishes(self):
        content=b'known snapshot';(self.src/'snapshot.img').write_bytes(content)
        manifest=self.root/'manifest.json'
        manifest.write_text(json.dumps({'format':'owo-image-manifest','version':1,'size_bytes':len(content),'sha256':'0'*64}))
        with contextlib.redirect_stdout(io.StringIO()) as output,contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'checksum does not match'):
                M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest))
        self.assertNotIn('snapshot_copy_complete',output.getvalue())
        self.assertFalse((self.dst/'snapshot.img').exists())
        row=self.job_rows()[0];self.assertEqual(row['state'],'failed');self.assertEqual(len(row['temporary_files']),1)

    def test_snapshot_wrong_size_or_invalid_manifest_creates_no_job(self):
        (self.src/'snapshot.img').write_bytes(b'data');manifest=self.root/'manifest.json'
        manifest.write_text(json.dumps({'format':'owo-image-manifest','version':1,'size_bytes':99,'sha256':'0'*64}))
        with self.assertRaisesRegex(RuntimeError,'source size'):M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest))
        manifest.write_text('{bad')
        with self.assertRaisesRegex(RuntimeError,'manifest'):M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest))
        self.assertEqual(self.job_rows(),[]);self.assertFalse((self.dst/'snapshot.img').exists())

    def test_invalid_recorded_manifest_cannot_be_resumed(self):
        content=b'known snapshot';(self.src/'snapshot.img').write_bytes(content)
        manifest=self.root/'manifest.json'
        manifest.write_text(json.dumps({'format':'owo-image-manifest','version':1,'size_bytes':len(content),'sha256':hashlib.sha256(content).hexdigest()}))
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('interrupted'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):
                M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest))
        row=self.job_rows()[0];row['expected_manifest']['sha256']='invalid'
        (self.state/'replication-jobs'/row['id']/'gate.json').write_text(json.dumps(row))
        with self.assertRaisesRegex(RuntimeError,'journal is missing or invalid'):M['replication_job_run'](job_id=row['id'])
        self.assertFalse((self.dst/'snapshot.img').exists())

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_snapshot_manifest_is_pinned_across_crash_and_external_change(self):
        content=b'X'*(2*1024*1024)+b'end';(self.src/'snapshot.img').write_bytes(content)
        manifest=self.root/'manifest.json';expected={'format':'owo-image-manifest','version':1,'size_bytes':len(content),'sha256':hashlib.sha256(content).hexdigest()}
        manifest.write_text(json.dumps(expected));pid=os.fork()
        if pid==0:
            old_write=os.write
            def crash(fd,data):
                count=old_write(fd,data)
                try:name=os.readlink('/proc/self/fd/'+str(fd))
                except OSError:name=''
                if '.owo-copy-' in name:os._exit(77)
                return count
            try:
                with mock.patch.object(os,'write',side_effect=crash),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                    M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest))
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        row=self.job_rows()[0];self.assertEqual(row['expected_manifest'],expected)
        manifest.write_text(json.dumps(dict(expected,sha256='0'*64)))
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        self.assertEqual((self.dst/'snapshot.img').read_bytes(),content)
        self.assertEqual(self.job_rows()[0]['statistics']['manifest_matched'],1)

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_snapshot_manifest_checked_when_resuming_after_publication(self):
        content=b'known data';(self.src/'snapshot.img').write_bytes(content)
        manifest=self.root/'manifest.json';manifest.write_text(json.dumps({'format':'owo-image-manifest','version':1,'size_bytes':len(content),'sha256':hashlib.sha256(content).hexdigest()}))
        pid=os.fork()
        if pid==0:
            old_link=os.link
            def crash(source,destination,*args,**kwargs):
                result=old_link(source,destination,*args,**kwargs)
                if destination=='snapshot.img':os._exit(77)
                return result
            try:
                with mock.patch.object(os,'link',side_effect=crash),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                    M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',manifest=str(manifest))
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        row=self.job_rows()[0];target=self.dst/'snapshot.img';inode=target.stat().st_ino
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        self.assertEqual(target.stat().st_ino,inode);self.assertEqual(target.read_bytes(),content)
        self.assertEqual(self.job_rows()[0]['statistics']['manifest_matched'],1)

    def test_snapshot_can_copy_from_mount_without_active_image(self):
        active=self.root/'active.img';active.write_bytes(b'live image')
        self.inventory['active_software_image'].update(backing_uuid='elsewhere',backing_mountpoint=str(self.root),backing_file=str(active))
        (self.src/'offline.img').write_bytes(b'prepared offline snapshot')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            M['replication_job_run'](str(self.src),str(self.dst),selection='offline.img',destination='staged.img')
        self.assertEqual((self.dst/'staged.img').read_bytes(),b'prepared offline snapshot')
        self.assertEqual(active.read_bytes(),b'live image')
        self.assertEqual(self.job_rows()[0]['state'],'partial_complete')

    @unittest.skipUnless(Path('/dev/shm').is_dir() and os.access('/dev/shm',os.W_OK) and os.stat('/dev/shm').st_dev!=os.stat('/tmp').st_dev and os.statvfs('/dev/shm').f_bavail*os.statvfs('/dev/shm').f_frsize>2*1024**3+1024**2,'requires a second writable test filesystem with reserve')
    def test_snapshot_job_transfers_across_real_distinct_filesystems(self):
        def mm(path):
            dev=os.stat(path).st_dev
            return str(os.major(dev))+':'+str(os.minor(dev))
        with tempfile.TemporaryDirectory(dir='/tmp') as source,tempfile.TemporaryDirectory(dir='/dev/shm') as replica:
            Path(source,'offline.img').write_bytes(b'prepared snapshot')
            active=self.root/'active.img';active.write_bytes(b'live image')
            inventory={'source':{'mountpoint':source,'mode':'ro','device':mm(source),'uuid':'external'},
                       'replica':{'mountpoint':replica,'mode':'rw','device':mm(replica),'uuid':'replica'},
                       'active_software_image':{'status':'observed','backing_uuid':'elsewhere',
                                                'backing_mountpoint':str(self.root),'backing_file':str(active)}}
            with mock.patch.dict(self.ns,{'replication_inspect':lambda a,b:inventory}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                M['replication_job_run'](source,replica,selection='offline.img',destination='new.img')
            self.assertEqual(Path(replica,'new.img').read_bytes(),b'prepared snapshot')
            self.assertEqual(active.read_bytes(),b'live image')
            self.assertEqual(self.job_rows()[0]['state'],'partial_complete')

    def test_snapshot_still_rejects_live_image_alias_when_active_elsewhere(self):
        active=self.root/'active.img';active.write_bytes(b'live image')
        (self.src/'alias.img').hardlink_to(active)
        self.inventory['active_software_image'].update(backing_uuid='elsewhere',backing_mountpoint=str(self.root),backing_file=str(active))
        with self.assertRaisesRegex(RuntimeError,'active software image'):
            M['replication_job_run'](str(self.src),str(self.dst),selection='alias.img')
        self.assertEqual(self.job_rows(),[]);self.assertFalse((self.dst/'alias.img').exists())

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_snapshot_from_external_source_resumes_after_process_crash(self):
        active=self.root/'active.img';active.write_bytes(b'live image')
        self.inventory['active_software_image'].update(backing_uuid='elsewhere',backing_mountpoint=str(self.root),backing_file=str(active))
        content=b'E'*(2*1024*1024)+b'end';(self.src/'offline.img').write_bytes(content)
        pid=os.fork()
        if pid==0:
            old_write=os.write
            def crash(fd,data):
                count=old_write(fd,data)
                try:name=os.readlink('/proc/self/fd/'+str(fd))
                except OSError:name=''
                if '.owo-copy-' in name:os._exit(77)
                return count
            try:
                with mock.patch.object(os,'write',side_effect=crash),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                    M['replication_job_run'](str(self.src),str(self.dst),selection='offline.img',destination='staged.img')
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        row=self.job_rows()[0];self.assertEqual(row['state'],'running')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        self.assertEqual((self.dst/'staged.img').read_bytes(),content)
        self.assertEqual(self.job_rows()[0]['state'],'partial_complete')
        self.assertEqual(active.read_bytes(),b'live image')

    def test_bulk_copy_still_requires_source_to_contain_active_image(self):
        self.inventory['active_software_image'].update(backing_uuid='elsewhere',backing_mountpoint=str(self.root))
        with self.assertRaisesRegex(RuntimeError,'active software image'):
            M['replication_job_run'](str(self.src),str(self.dst))
        self.assertEqual(self.job_rows(),[]);self.assertFalse((self.dst/'new.txt').exists())

    def test_snapshot_reports_failure_if_active_image_inode_changes_during_copy(self):
        (self.src/'offline.img').write_bytes(b'snapshot')
        replacement=self.root/'replacement';replacement.write_bytes(b'replacement')
        original=M['replication_copy_tree']
        def swapped(*args,**kwargs):
            original(*args,**kwargs)
            os.replace(replacement,self.image)
        with mock.patch.dict(self.ns,{'replication_copy_tree':swapped}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'mount or image identity changed'):
                M['replication_job_run'](str(self.src),str(self.dst),selection='offline.img')
        self.assertEqual(self.job_rows()[0]['state'],'failed')
        self.assertEqual((self.dst/'offline.img').read_bytes(),b'snapshot')

    def test_snapshot_can_stage_at_new_path_without_replacing_existing_image(self):
        (self.src/'snapshots').mkdir();(self.src/'snapshots/software.img').write_bytes(b'new snapshot')
        (self.dst/'snapshots').mkdir();(self.dst/'snapshots/software.img').write_bytes(b'old replica')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            M['replication_job_run'](str(self.src),str(self.dst),selection='snapshots/software.img',destination='.owo-staging/new.img')
        row=self.job_rows()[0]
        self.assertEqual(row['scope']['destination'],['.owo-staging','new.img'])
        self.assertEqual((self.dst/'.owo-staging/new.img').read_bytes(),b'new snapshot')
        self.assertEqual((self.dst/'snapshots/software.img').read_bytes(),b'old replica')
        self.assertFalse((self.dst/'new.txt').exists())

    def test_snapshot_destination_rejects_traversal_symlinks_and_existing_file(self):
        (self.src/'snapshot.img').write_bytes(b'data')
        outside=self.root/'outside';outside.mkdir();(self.dst/'alias').symlink_to(outside,target_is_directory=True)
        for destination in ('../outside/new.img','/tmp/other','alias/new.img','existing.txt'):
            with self.subTest(destination=destination),self.assertRaises(RuntimeError):
                M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',destination=destination)
        self.assertEqual(self.job_rows(),[]);self.assertEqual(list(outside.iterdir()),[])
        self.assertEqual((self.dst/'existing.txt').read_bytes(),b'keep this')

    def test_snapshot_rejects_active_image_aliases_and_existing_destination(self):
        (self.src/'alias.img').hardlink_to(self.image)
        (self.src/'symlink.img').symlink_to(self.image)
        (self.src/'existing.txt').write_bytes(b'source')
        for selected in ('Software.img','alias.img','symlink.img','existing.txt','../other','missing.img'):
            with self.subTest(selected=selected),self.assertRaises(RuntimeError):
                M['replication_job_run'](str(self.src),str(self.dst),selection=selected)
        self.assertEqual(self.job_rows(),[])
        self.assertEqual((self.dst/'existing.txt').read_bytes(),b'keep this')

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_snapshot_scope_survives_crash_and_resumes_partial(self):
        content=b'S'*(2*1024*1024)+b'end';(self.src/'snapshot.img').write_bytes(content)
        pid=os.fork()
        if pid==0:
            old_write=os.write
            def crash(fd,data):
                count=old_write(fd,data)
                try:name=os.readlink('/proc/self/fd/'+str(fd))
                except OSError:name=''
                if '.owo-copy-' in name:os._exit(77)
                return count
            try:
                with mock.patch.object(os,'write',side_effect=crash),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                    M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',destination='.owo-staging/staged.img')
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        row=self.job_rows()[0];self.assertEqual(row['scope']['kind'],'snapshot')
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        result=self.job_rows()[0]
        self.assertEqual((self.dst/'.owo-staging/staged.img').read_bytes(),content)
        self.assertFalse((self.dst/'snapshot.img').exists())
        self.assertGreater(result['statistics']['resumed_bytes'],0)
        self.assertFalse((self.dst/'new.txt').exists())

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_snapshot_recovers_after_own_publication_without_replacing_it(self):
        (self.src/'snapshot.img').write_bytes(b'known data')
        pid=os.fork()
        if pid==0:
            old_link=os.link
            def crash(source,destination,*args,**kwargs):
                result=old_link(source,destination,*args,**kwargs)
                if destination=='staged.img':os._exit(77)
                return result
            try:
                with mock.patch.object(os,'link',side_effect=crash),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                    M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img',destination='.stage/staged.img')
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        row=self.job_rows()[0];published=self.dst/'.stage/staged.img';inode=published.stat().st_ino
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        result=self.job_rows()[0]
        self.assertEqual(result['state'],'partial_complete');self.assertEqual(published.stat().st_ino,inode)
        self.assertEqual(published.read_bytes(),b'known data');self.assertEqual(len(result['temporary_files']),1)

    def test_snapshot_preserves_destination_that_appears_during_copy(self):
        (self.src/'snapshot.img').write_bytes(b'source snapshot')
        real_link=os.link
        def race(source,destination,*args,**kwargs):
            if destination=='snapshot.img':
                fd=os.open(destination,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600,dir_fd=kwargs['dst_dir_fd'])
                try:os.write(fd,b'external data')
                finally:os.close(fd)
            return real_link(source,destination,*args,**kwargs)
        with mock.patch.object(os,'link',side_effect=race),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'destination appeared'):M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img')
        self.assertEqual((self.dst/'snapshot.img').read_bytes(),b'external data')
        self.assertEqual(self.job_rows()[0]['state'],'failed')
        self.assertEqual(len(self.job_rows()[0]['temporary_files']),1)

    def test_snapshot_never_prints_success_if_completion_journal_fails(self):
        (self.src/'snapshot.img').write_bytes(b'known data');original=M['replication_job_write']
        def fail_completion(state,record):
            if record['state']=='partial_complete':raise RuntimeError('completion journal unavailable')
            return original(state,record)
        with mock.patch.dict(self.ns,{'replication_job_write':fail_completion}),contextlib.redirect_stdout(io.StringIO()) as output,contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'completion journal unavailable'):
                M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img')
        self.assertNotIn('snapshot_copy_complete',output.getvalue())
        self.assertEqual((self.dst/'snapshot.img').read_bytes(),b'known data')
        self.assertEqual(self.job_rows()[0]['state'],'failed')

    def test_version_four_snapshot_resumes_at_original_path(self):
        import json
        (self.src/'snapshot.img').write_bytes(b'known data')
        with mock.patch.dict(self.ns,{'replication_copy_missing':mock.Mock(side_effect=RuntimeError('failed'))}),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):M['replication_job_run'](str(self.src),str(self.dst),selection='snapshot.img')
        row=self.job_rows()[0];row['version']=4;row['scope'].pop('destination')
        (self.state/'replication-jobs'/row['id']/'gate.json').write_text(json.dumps(row))
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):M['replication_job_run'](job_id=row['id'])
        self.assertEqual((self.dst/'snapshot.img').read_bytes(),b'known data')
        self.assertEqual(self.job_rows()[0]['scope']['destination'],['snapshot.img'])


class ReplicationUpdateGuardTests(unittest.TestCase):
    def test_idle_and_absent_marker_allow_copy_but_unknown_or_busy_deny(self):
        guard=M['replication_update_guard'];ns=guard.__globals__
        cases=[({'status':'unavailable'},{'status':'not_present'},'operation state is unavailable'),
               ({'status':'observed','operation':'installing'},{'status':'not_present'},'installation in progress'),
               ({'status':'observed','operation':'idle'},{'status':'present'},'timer recovery marker is present'),
               ({'status':'observed','operation':'idle'},{'status':'unavailable'},'could not be checked')]
        for operation,marker,message in cases:
            with self.subTest(operation=operation,marker=marker),mock.patch.dict(ns,{'inspect_rauc_operation':lambda:operation,'inspect_rauc_timer_marker':lambda:marker}):
                with self.assertRaisesRegex(RuntimeError,message):guard()
        with mock.patch.dict(ns,{'inspect_rauc_operation':lambda:{'status':'observed','operation':'idle'},
                                 'inspect_rauc_timer_marker':lambda:{'status':'not_present'}}):
            self.assertIsNone(guard())

if __name__=='__main__':unittest.main()
