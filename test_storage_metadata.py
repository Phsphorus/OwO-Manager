import contextlib
import base64
import fcntl
import hashlib
import io
import json
import os
import runpy
import shutil
import sys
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
        self.podman=self.root/'podman'/'storage.conf';self.podman.parent.mkdir()
        self.podman.write_text('[storage]\ngraphroot = \"/home/deck/storage\"\n')
        self.fstab=self.root/'fstab' # absent unless a test specifically models a system fstab
        self.out=self.root/'backup.owo-meta'
        self.ns=M['metadata_export'].__globals__
        self.patch=mock.patch.dict(self.ns,{'STATE':self.state,'CONFIG':self.config/'config.json',
                                           'METADATA_PODMAN_CONFIG':self.podman,'METADATA_FSTAB':self.fstab})
        self.patch.start();self.addCleanup(self.patch.stop)

    def export(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            M['metadata_export'](str(self.out))
        return json.loads(output.getvalue())

    def test_recovery_archive_v5_preserves_recipe_modes_and_excludes_artifacts(self):
        tid='a'*16;source_id='b'*16
        base=self.state/'build-recovery'/tid
        recipe=base/'sample'/'working'/'tool.sh';recipe.parent.mkdir(parents=True);recipe.write_bytes(b'#!/bin/sh\nexit 0\n');recipe.chmod(0o755)
        original=base/'source-files'/source_id/'original';original.parent.mkdir(parents=True);original.write_bytes(b'original');original.chmod(0o400)
        log=base/('makepkg-'+'c'*16+'.log');log.write_text('build log')
        artifacts=base/'artifacts'/('owo-build-'+tid+'-'+'d'*16);artifacts.mkdir(parents=True);(artifacts/'sample.pkg.tar.zst').write_bytes(b'archive')
        gpu=self.state/'gpu-readiness'/'default.json';gpu.parent.mkdir();gpu.write_text('{"ready":true}')
        with contextlib.redirect_stdout(io.StringIO()):M['metadata_export'](str(self.out),include_recovery=True)
        doc,files=M['metadata_load'](self.out)
        name='state/'+recipe.relative_to(self.state).as_posix();source_name='state/'+original.relative_to(self.state).as_posix()
        self.assertEqual(doc['version'],5);self.assertEqual(doc['files'][name]['mode'],0o700)
        self.assertEqual(doc['files'][source_name]['mode'],0o400)
        self.assertEqual(doc['recovery_excluded'],['state/build-recovery/'+tid+'/artifacts/'])
        self.assertFalse(any('/artifacts/' in entry for entry in files))
        self.assertEqual(files['state/gpu-readiness/default.json'],gpu.read_bytes())
        unpacked=self.root/'staged'
        with contextlib.redirect_stdout(io.StringIO()):M['metadata_unpack'](str(self.out),str(unpacked))
        self.assertEqual((unpacked/name).stat().st_mode&0o777,0o700)
        self.assertEqual((unpacked/source_name).stat().st_mode&0o777,0o400)
        recipe.unlink()
        self.assertTrue(M['metadata_restore_file'](str(self.out),name)['modified'])
        self.assertEqual(recipe.stat().st_mode&0o777,0o700)
        recipe.chmod(0o600)
        with self.assertRaisesRegex(RuntimeError,'refusing to overwrite'):M['metadata_restore_file'](str(self.out),name)
        rows={row['name']:row for row in M['metadata_compare_archive'](str(self.out))['entries']}
        self.assertEqual(rows[name]['comparison'],'different')

    def test_recovery_archive_rejects_unsafe_modes_paths_and_path_collisions(self):
        tid='a'*16;recipe=self.state/'build-recovery'/tid/'sample'/'working'/'tool';recipe.parent.mkdir(parents=True);recipe.write_bytes(b'data')
        with contextlib.redirect_stdout(io.StringIO()):M['metadata_export'](str(self.out),include_recovery=True)
        doc,_=M['metadata_load'](self.out);name='state/'+recipe.relative_to(self.state).as_posix()
        for invalid in (0o777,0o4755,'700'):
            modified=json.loads(json.dumps(doc));modified['files'][name]['mode']=invalid
            with self.assertRaisesRegex(RuntimeError,'mode'):M['metadata_validate'](modified)
        modified=json.loads(json.dumps(doc));modified['files'][name+'/child']=dict(modified['files'][name])
        with self.assertRaisesRegex(RuntimeError,'collision'):M['metadata_validate'](modified)
        modified=json.loads(json.dumps(doc));modified['files']['state/build-recovery/'+tid+'/sample/working/../outside']=dict(modified['files'][name])
        with self.assertRaises(RuntimeError):M['metadata_validate'](modified)

    def test_recovery_archive_restore_all_preserves_existing_state_and_modes(self):
        (self.state/'transactions'/('a'*16+'.json')).unlink()
        path=self.state/'recipe-overrides'/'example'/('a'*40)/'working'/'script'
        path.parent.mkdir(parents=True);path.write_bytes(b'script');path.chmod(0o700)
        with contextlib.redirect_stdout(io.StringIO()):M['metadata_export'](str(self.out),include_recovery=True)
        path.unlink()
        with contextlib.redirect_stderr(io.StringIO()):result=M['metadata_restore_all'](str(self.out))
        self.assertEqual(result['result'],'restored')
        self.assertEqual(path.stat().st_mode&0o777,0o700)
        self.assertEqual(path.read_bytes(),b'script')

    def test_roundtrip_preserves_exact_files_and_absences(self):
        result=self.export();doc,files=M['metadata_load'](self.out)
        self.assertEqual(result['result'],'exported');self.assertEqual(doc['version'],3)
        self.assertEqual(files['config/containers/storage.conf'],self.podman.read_bytes())
        self.assertIn('system/fstab',doc['absent'])
        self.assertEqual(files['config/config.json'],b'{"storage_uuid":"test"}')
        self.assertIn('state/transactions/'+('a'*16)+'.json',files)
        self.assertIn('state/storage-growth.json',doc['absent'])
        self.assertEqual(self.out.stat().st_mode & 0o777,0o600)
        self.assertNotIn('image',files)

    def test_sync_journals_export_unpack_compare_and_restore(self):
        job_id='b'*16
        record={'version':1,'id':job_id,'state':'failed','identity':{'source':{'mountpoint':'/source'},'replica':{'mountpoint':'/replica'},'active_software_image':{}},
                'attempts':[{'backup':job_id+'-1','state':'failed','returncode':23}],'error':'rsync failed','prune':False}
        directory=self.state/'sync-jobs';directory.mkdir(mode=0o700);path=directory/(job_id+'.json');path.write_text(json.dumps(record))
        self.export();doc,files=M['metadata_load'](self.out);name='state/sync-jobs/'+job_id+'.json'
        self.assertEqual(doc['version'],4);self.assertEqual(json.loads(files[name]),record)
        destination=self.root/'recovery'
        with contextlib.redirect_stdout(io.StringIO()):M['metadata_unpack'](str(self.out),str(destination))
        self.assertEqual(json.loads((destination/name).read_text()),record)
        rows={row['name']:row for row in M['metadata_compare_archive'](str(self.out))['entries']}
        self.assertEqual(rows[name]['comparison'],'match')
        path.unlink();result=M['metadata_restore_file'](str(self.out),name)
        self.assertTrue(result['modified']);self.assertEqual(json.loads(path.read_text()),record)

    def test_preparation_workflow_survives_metadata_export_and_restore(self):
        job_id='d'*16
        record={'version':3,'id':job_id,'state':'complete',
                'identity':{'source':{'mountpoint':'/source'},'replica':{'mountpoint':'/replica'},'active_software_image':{}},
                'attempts':[{'backup':job_id+'-1','state':'complete','returncode':0,'verified':True}],
                'error':'','prune':True,'offline':True,
                'workflow':{'image_job':'e'*16,'source_image':'path/software.img','destination':'path/prepared.img'}}
        directory=self.state/'sync-jobs';directory.mkdir(mode=0o700);path=directory/(job_id+'.json');path.write_text(json.dumps(record))
        self.export();doc,files=M['metadata_load'](self.out);name='state/sync-jobs/'+job_id+'.json'
        self.assertEqual(doc['version'],4);self.assertEqual(json.loads(files[name]),record)
        path.unlink();result=M['metadata_restore_file'](str(self.out),name)
        self.assertTrue(result['modified']);self.assertEqual(json.loads(path.read_text()),record)

    def test_sync_journal_full_restore_and_old_archive_comparison(self):
        job_id='c'*16
        record={'version':1,'id':job_id,'state':'failed','identity':{'source':{'mountpoint':'/source'},'replica':{'mountpoint':'/replica'},'active_software_image':{}},
                'attempts':[{'backup':job_id+'-1','state':'failed','returncode':23}],'error':'rsync failed','prune':False}
        (self.state/'transactions'/('a'*16+'.json')).unlink()
        self.export()
        directory=self.state/'sync-jobs';directory.mkdir(mode=0o700);path=directory/(job_id+'.json');path.write_text(json.dumps(record))
        rows={row['name']:row for row in M['metadata_compare_archive'](str(self.out))['entries']}
        self.assertEqual(rows['state/sync-jobs/'+job_id+'.json']['comparison'],'not_captured')
        with self.assertRaisesRegex(RuntimeError,'sync records'):M['metadata_restore_all'](str(self.out))
        path.unlink();self.out.unlink();path.write_text(json.dumps(record));self.export();path.unlink()
        with contextlib.redirect_stderr(io.StringIO()):result=M['metadata_restore_all'](str(self.out))
        self.assertEqual(result['result'],'restored');self.assertEqual(json.loads(path.read_text()),record)

    def test_unpack_is_staged_and_never_overwrites(self):
        self.export();destination=self.root/'recovery'
        with contextlib.redirect_stdout(io.StringIO()): M['metadata_unpack'](str(self.out),str(destination))
        self.assertEqual((destination/'config/config.json').read_bytes(),(self.config/'config.json').read_bytes())
        self.assertEqual((destination/'config/containers/storage.conf').read_bytes(),self.podman.read_bytes())
        self.assertEqual((destination/'state/transactions'/('a'*16+'.json')).read_bytes(),b'{\"state\":\"pending\"}')
        self.assertEqual((destination/'config/config.json').stat().st_mode & 0o777,0o600)
        with self.assertRaisesRegex(RuntimeError,'already exists'):M['metadata_unpack'](str(self.out),str(destination))
        self.assertEqual((self.config/'config.json').read_text(),'{\"storage_uuid\":\"test\"}')

    def test_restore_missing_file_into_live_state_and_retry(self):
        self.export();target=self.state/'exports.json';expected=target.read_bytes();target.unlink()
        result=M['metadata_restore_file'](str(self.out),'state/exports.json')
        self.assertEqual(result['result'],'restored');self.assertEqual(target.read_bytes(),expected)
        self.assertEqual(target.stat().st_mode&0o777,0o600)
        self.assertEqual(M['metadata_restore_file'](str(self.out),'state/exports.json')['result'],'already_present')

    def test_restore_preserves_conflicting_file_and_rejects_system_fstab(self):
        self.export();target=self.state/'exports.json';target.write_text('{"newer":true}')
        with self.assertRaisesRegex(RuntimeError,'refusing to overwrite'):M['metadata_restore_file'](str(self.out),'state/exports.json')
        self.assertEqual(target.read_text(),'{"newer":true}')
        with self.assertRaisesRegex(RuntimeError,'root-owned'):M['metadata_restore_file'](str(self.out),'system/fstab')

    def test_restore_refuses_invalid_archived_json(self):
        target=self.state/'exports.json';target.write_text('{broken');self.export();target.unlink()
        with self.assertRaisesRegex(RuntimeError,'invalid'):M['metadata_restore_file'](str(self.out),'state/exports.json')
        self.assertFalse(target.exists())

    def test_restore_rejects_invalid_configuration_values(self):
        target=self.config/'config.json';target.write_text('{"auto_update":"yes"}')
        self.export();target.unlink()
        with self.assertRaisesRegex(RuntimeError,'invalid'):M['metadata_restore_file'](str(self.out),'config/config.json')
        self.assertFalse(target.exists())

    def test_restore_rejects_duplicate_json_keys(self):
        target=self.state/'exports.json';target.write_text('{"packages":[],"packages":["example"]}')
        self.export();target.unlink()
        with self.assertRaisesRegex(RuntimeError,'invalid'):M['metadata_restore_file'](str(self.out),'state/exports.json')
        self.assertFalse(target.exists())
    def test_restore_refuses_existing_symlink(self):
        target=self.state/'exports.json';self.export();target.unlink()
        alias=self.root/'other';alias.write_bytes(b'untouched');target.symlink_to(alias)
        with self.assertRaises(RuntimeError):M['metadata_restore_file'](str(self.out),'state/exports.json')
        self.assertEqual(alias.read_bytes(),b'untouched')

    def test_restore_failure_does_not_publish_partial_file_and_can_retry(self):
        self.export();target=self.state/'exports.json';expected=target.read_bytes();target.unlink()
        original=os.write
        def fail_restore(fd,data):
            try:path=os.readlink('/proc/self/fd/'+str(fd))
            except OSError:path=''
            if '.owo-restore-' in path:raise OSError('injected failure')
            return original(fd,data)
        with mock.patch.object(os,'write',side_effect=fail_restore):
            with self.assertRaisesRegex(RuntimeError,'restore failed'):M['metadata_restore_file'](str(self.out),'state/exports.json')
        self.assertFalse(target.exists())
        self.assertEqual(list(self.state.glob('.owo-restore-*')),[])
        self.assertEqual(M['metadata_restore_file'](str(self.out),'state/exports.json')['result'],'restored')
        self.assertEqual(target.read_bytes(),expected)

    def test_restore_requires_uncontended_operation_lock(self):
        self.export();target=self.state/'exports.json';target.unlink()
        with (self.state/'lock').open('r+') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError,'operation is running'):M['metadata_restore_file'](str(self.out),'state/exports.json')
        self.assertFalse(target.exists())

    def test_restore_replication_journal_and_parse_afterward(self):
        job=self.create_replication_record();self.export()
        path=self.state/'replication-jobs'/job/'gate.json';original=path.read_bytes();path.unlink()
        name='state/replication-jobs/'+job+'/gate.json'
        self.assertEqual(M['metadata_restore_file'](str(self.out),name)['result'],'restored')
        self.assertEqual(path.read_bytes(),original)
        self.assertEqual(M['replication_job_observe'](job)['state'],'failed')

    def test_restore_cli_requires_explicit_apply(self):
        self.export();target=self.state/'exports.json';target.unlink()
        argv=['owo','storage','metadata','restore-file',str(self.out),'state/exports.json']
        with mock.patch.object(sys,'argv',argv):
            with self.assertRaisesRegex(RuntimeError,'Usage'):M['main']()
        self.assertFalse(target.exists())
        with mock.patch.object(sys,'argv',argv+['--apply']),contextlib.redirect_stdout(io.StringIO()) as out:
            M['main']()
        self.assertEqual(json.loads(out.getvalue())['result'],'restored')
        self.assertTrue(target.is_file())

    def test_restore_destination_race_never_replaces_new_file(self):
        self.export();target=self.state/'exports.json';target.unlink();real_link=os.link
        def race(source,destination,*args,**kwargs):
            if destination=='exports.json':
                fd=os.open(destination,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600,dir_fd=kwargs['dst_dir_fd'])
                try:os.write(fd,b'newer')
                finally:os.close(fd)
            return real_link(source,destination,*args,**kwargs)
        with mock.patch.object(os,'link',side_effect=race):
            with self.assertRaisesRegex(RuntimeError,'appeared'):M['metadata_restore_file'](str(self.out),'state/exports.json')
        self.assertEqual(target.read_bytes(),b'newer')
        self.assertEqual(list(self.state.glob('.owo-restore-*')),[])

    def prepare_full_archive(self):
        transaction=self.state/'transactions'/('a'*16+'.json')
        transaction.write_text(json.dumps({'schema':1,'id':'a'*16,'state':'pending'}))
        self.create_replication_record();self.export()
        return M['metadata_load'](self.out)[1]

    def test_full_restore_recovers_all_missing_user_files(self):
        archived=self.prepare_full_archive()
        shutil.rmtree(self.state);shutil.rmtree(self.config);shutil.rmtree(self.podman.parent)
        result=M['metadata_restore_all'](str(self.out))
        self.assertEqual(result['result'],'restored')
        for name in archived:
            if name=='system/fstab':continue
            self.assertEqual(M['metadata_restore_target'](name).read_bytes(),archived[name])
        self.assertFalse((self.state/'metadata-restore.json').exists())
        self.assertEqual(M['replication_job_observe']('c'*16)['state'],'failed')

    def test_full_restore_never_writes_captured_root_fstab(self):
        actual=Path('/etc/fstab')
        if not actual.is_file() or actual.is_symlink() or actual.stat().st_uid!=0:self.skipTest('root-owned fstab unavailable')
        before=actual.read_bytes()
        with mock.patch.dict(self.ns,{'METADATA_FSTAB':actual}):
            self.prepare_full_archive();(self.state/'exports.json').unlink()
            result=M['metadata_restore_all'](str(self.out))
        self.assertIn('system/fstab',result['skipped']);self.assertEqual(actual.read_bytes(),before)

    def test_full_restore_conflict_prevents_any_file_restoration(self):
        self.prepare_full_archive();(self.config/'config.json').unlink()
        (self.state/'exports.json').write_text('{"packages":["newer"]}')
        with self.assertRaisesRegex(RuntimeError,'differs'):M['metadata_restore_all'](str(self.out))
        self.assertFalse((self.config/'config.json').exists())
        self.assertFalse((self.state/'metadata-restore.json').exists())
        self.assertEqual((self.state/'exports.json').read_text(),'{"packages":["newer"]}')

    def test_interrupted_full_restore_blocks_use_then_resumes(self):
        archived=self.prepare_full_archive();(self.config/'config.json').unlink();(self.state/'exports.json').unlink()
        original=M['metadata_restore_file'];calls=[0]
        def interrupt(*args,**kwargs):
            result=original(*args,**kwargs);calls[0]+=1
            if calls[0]==1:raise RuntimeError('injected interruption')
            return result
        with mock.patch.dict(self.ns,{'metadata_restore_file':interrupt}):
            with self.assertRaisesRegex(RuntimeError,'injected interruption'):M['metadata_restore_all'](str(self.out))
        self.assertTrue((self.state/'metadata-restore.json').exists())
        with mock.patch.object(sys,'argv',['owo','install','example']):
            with self.assertRaisesRegex(RuntimeError,'restore is unfinished'):M['main']()
        report=M['system_update_advisory']({'update_path':{},'host_storage_recovery':{}})
        self.assertIn('METADATA_RESTORE_UNFINISHED',[item['code'] for item in report['findings']])
        result=M['metadata_restore_all'](str(self.out));self.assertEqual(result['result'],'restored')
        self.assertFalse((self.state/'metadata-restore.json').exists())
        self.assertEqual((self.config/'config.json').read_bytes(),archived['config/config.json'])
        self.assertEqual((self.state/'exports.json').read_bytes(),archived['state/exports.json'])

    def test_full_restore_can_resume_from_identical_archive_at_new_path(self):
        self.prepare_full_archive();(self.state/'exports.json').unlink()
        original=M['metadata_restore_file']
        def interrupt(*args,**kwargs):
            result=original(*args,**kwargs)
            if args[1]=='state/exports.json':raise RuntimeError('interrupted')
            return result
        with mock.patch.dict(self.ns,{'metadata_restore_file':interrupt}):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):M['metadata_restore_all'](str(self.out))
        status=M['metadata_restore_status']();self.assertEqual(status['result'],'unfinished')
        self.assertEqual(status['archive_hint'],str(self.out))
        moved=self.root/'moved.owo-meta';shutil.copyfile(self.out,moved);self.out.unlink()
        self.assertEqual(M['metadata_restore_all'](str(moved))['result'],'restored')
        self.assertEqual(M['metadata_restore_status']()['result'],'no_unfinished_restore')

    def test_full_restore_refuses_newer_uncaptured_transaction(self):
        self.prepare_full_archive();(self.state/'exports.json').unlink()
        newer=self.state/'transactions'/('b'*16+'.json');newer.write_text('{}')
        with self.assertRaisesRegex(RuntimeError,'not present in the archive'):M['metadata_restore_all'](str(self.out))
        self.assertFalse((self.state/'exports.json').exists())
        self.assertFalse((self.state/'metadata-restore.json').exists())

    def test_full_restore_checks_for_new_transaction_again_before_completion(self):
        self.prepare_full_archive();(self.state/'exports.json').unlink();original=M['metadata_restore_file']
        newer=self.state/'transactions'/('b'*16+'.json')
        def race(*args,**kwargs):
            result=original(*args,**kwargs)
            if args[1]=='config/config.json':newer.write_text('{}')
            return result
        with mock.patch.dict(self.ns,{'metadata_restore_file':race}):
            with self.assertRaisesRegex(RuntimeError,'not present in the archive'):M['metadata_restore_all'](str(self.out))
        self.assertTrue((self.state/'metadata-restore.json').exists())
        self.assertEqual(newer.read_text(),'{}')

    def test_full_restore_refuses_busy_operation_lock_before_writing(self):
        self.prepare_full_archive();target=self.state/'exports.json';target.unlink()
        with (self.state/'lock').open('r+') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError,'operation is running'):M['metadata_restore_all'](str(self.out))
        self.assertFalse(target.exists());self.assertFalse((self.state/'metadata-restore.json').exists())

    def test_status_and_abandon_cli_are_available_during_restore(self):
        self.prepare_full_archive();(self.state/'exports.json').unlink()
        original=M['metadata_restore_file']
        def interrupt(*args,**kwargs):
            result=original(*args,**kwargs)
            if args[1]=='state/exports.json':raise RuntimeError('interrupted')
            return result
        with mock.patch.dict(self.ns,{'metadata_restore_file':interrupt}):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):M['metadata_restore_all'](str(self.out))
        with mock.patch.object(sys,'argv',['owo','storage','metadata','restore-status']),contextlib.redirect_stdout(io.StringIO()) as out:M['main']()
        self.assertEqual(json.loads(out.getvalue())['result'],'unfinished')
        with mock.patch.object(sys,'argv',['owo','storage','metadata','restore-abandon','--keep-files']),contextlib.redirect_stdout(io.StringIO()) as out:M['main']()
        self.assertEqual(json.loads(out.getvalue())['result'],'abandoned')
        self.assertTrue((self.state/'exports.json').exists())

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_full_restore_resumes_after_process_crash(self):
        archived=self.prepare_full_archive();(self.state/'exports.json').unlink();pid=os.fork()
        if pid==0:
            original=os.link
            def crash(source,destination,*args,**kwargs):
                result=original(source,destination,*args,**kwargs)
                if destination=='exports.json':os._exit(77)
                return result
            try:
                with mock.patch.object(os,'link',side_effect=crash):M['metadata_restore_all'](str(self.out))
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        self.assertTrue((self.state/'metadata-restore.json').exists())
        self.assertEqual(M['metadata_restore_all'](str(self.out))['result'],'restored')
        self.assertEqual((self.state/'exports.json').read_bytes(),archived['state/exports.json'])
        self.assertFalse((self.state/'metadata-restore.json').exists())

    def test_full_restore_rejects_different_archive_and_abandon_keeps_files(self):
        self.prepare_full_archive();(self.state/'exports.json').unlink()
        original=M['metadata_restore_file']
        def interrupt(*args,**kwargs):
            result=original(*args,**kwargs)
            if args[1]=='state/exports.json':raise RuntimeError('interrupted')
            return result
        with mock.patch.dict(self.ns,{'metadata_restore_file':interrupt}):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):M['metadata_restore_all'](str(self.out))
        altered=self.root/'different.owo-meta';doc=json.loads(self.out.read_text())
        content=b'{"packages":["other"]}';doc['files']['state/exports.json']={'data':base64.b64encode(content).decode(),'sha256':hashlib.sha256(content).hexdigest()}
        altered.write_text(json.dumps(doc))
        with self.assertRaisesRegex(RuntimeError,'different metadata archive'):M['metadata_restore_all'](str(altered))
        saved=(self.state/'exports.json').read_bytes()
        result=M['metadata_restore_abandon']();self.assertEqual(result['result'],'abandoned')
        self.assertEqual((self.state/'exports.json').read_bytes(),saved)
        self.assertFalse((self.state/'metadata-restore.json').exists())

    def test_full_restore_cli_requires_apply(self):
        self.prepare_full_archive();(self.state/'exports.json').unlink()
        argv=['owo','storage','metadata','restore-all',str(self.out)]
        with mock.patch.object(sys,'argv',argv):
            with self.assertRaisesRegex(RuntimeError,'Usage'):M['main']()
        self.assertFalse((self.state/'exports.json').exists())
        with mock.patch.object(sys,'argv',argv+['--apply']),contextlib.redirect_stdout(io.StringIO()) as out:M['main']()
        self.assertEqual(json.loads(out.getvalue())['result'],'restored')

    @unittest.skipUnless(hasattr(os,'fork'),'requires POSIX fork')
    def test_restore_after_crash_immediately_after_publication_is_idempotent(self):
        self.export();target=self.state/'exports.json';expected=target.read_bytes();target.unlink();pid=os.fork()
        if pid==0:
            original=os.link
            def crash(source,destination,*args,**kwargs):
                result=original(source,destination,*args,**kwargs)
                if destination=='exports.json':os._exit(77)
                return result
            try:
                with mock.patch.object(os,'link',side_effect=crash):M['metadata_restore_file'](str(self.out),'state/exports.json')
            finally:os._exit(78)
        _,status=os.waitpid(pid,0);self.assertEqual(os.waitstatus_to_exitcode(status),77)
        self.assertEqual(target.read_bytes(),expected)
        self.assertEqual(M['metadata_restore_file'](str(self.out),'state/exports.json')['result'],'already_present')

    def test_version_one_archive_remains_readable_and_unpackable(self):
        self.export();doc=json.loads(self.out.read_text())
        doc['version']=1
        doc['files'].pop('config/containers/storage.conf')
        doc['absent'].remove('system/fstab')
        self.out.write_text(json.dumps(doc))
        old,files=M['metadata_load'](self.out)
        self.assertEqual(old['version'],1)
        self.assertNotIn('config/containers/storage.conf',files)
        destination=self.root/'v1-restore'
        with contextlib.redirect_stdout(io.StringIO()): M['metadata_unpack'](str(self.out),str(destination))
        self.assertEqual((destination/'config/config.json').read_bytes(),(self.config/'config.json').read_bytes())

    def test_version_one_rejects_version_two_fields(self):
        self.export();doc=json.loads(self.out.read_text())
        doc['version']=1;doc['absent'].remove('system/fstab')
        self.out.write_text(json.dumps(doc))
        with self.assertRaises(RuntimeError):M['metadata_load'](self.out)

    def test_root_owned_system_fstab_is_backed_up_when_readable(self):
        actual=Path('/etc/fstab')
        if not actual.is_file() or actual.is_symlink() or actual.stat().st_uid!=0: self.skipTest('root-owned fstab unavailable')
        with mock.patch.dict(self.ns,{'METADATA_FSTAB':actual}): self.export()
        doc,files=M['metadata_load'](self.out)
        self.assertEqual(files['system/fstab'],actual.read_bytes())
        destination=self.root/'system-staging'
        with contextlib.redirect_stdout(io.StringIO()): M['metadata_unpack'](str(self.out),str(destination))
        self.assertEqual((destination/'system/fstab').read_bytes(),actual.read_bytes())

    def test_system_fstab_is_copied_with_root_requirement(self):
        self.fstab.write_text('UUID=example /mnt/data ext4 defaults 0 2\n')
        original=M['metadata_read_file']; calls=[]
        def read(path,require_root=False):
            if path==self.fstab:
                calls.append(require_root)
                return self.fstab.read_bytes()
            return original(path,require_root=require_root)
        with mock.patch.dict(self.ns,{'metadata_read_file':read}): self.export()
        doc,files=M['metadata_load'](self.out)
        self.assertEqual(calls,[True])
        self.assertEqual(files['system/fstab'],self.fstab.read_bytes())
        destination=self.root/'fstab-staging'
        with contextlib.redirect_stdout(io.StringIO()): M['metadata_unpack'](str(self.out),str(destination))
        self.assertEqual((destination/'system/fstab').read_bytes(),self.fstab.read_bytes())

    def test_symlinked_podman_config_is_rejected(self):
        self.podman.unlink();self.podman.symlink_to(self.config/'config.json')
        with self.assertRaises(OSError): self.export()
        self.assertFalse(self.out.exists())

    def test_compare_reports_differences_missing_and_newer_records(self):
        self.export()
        (self.state/'exports.json').write_text('{"packages":["changed"]}')
        (self.state/'transactions'/('a'*16+'.json')).unlink()
        (self.state/'transactions'/('b'*16+'.json')).write_text('{"state":"complete"}')
        report=M['metadata_compare_archive'](str(self.out))
        rows={row['name']:row for row in report['entries']}
        self.assertEqual(report['operation_lock'],'held')
        self.assertEqual(rows['state/exports.json']['comparison'],'different')
        self.assertEqual(rows['state/transactions/'+('a'*16)+'.json']['comparison'],'archive_only')
        self.assertEqual(rows['state/transactions/'+('b'*16)+'.json']['comparison'],'not_captured')
        self.assertEqual(rows['config/config.json']['comparison'],'match')
        self.assertEqual((self.state/'exports.json').read_text(),'{"packages":["changed"]}')

    def test_compare_refuses_busy_lock_without_writes(self):
        self.export();fd=os.open(self.state/'lock',os.O_RDWR)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError,'in progress'):M['metadata_compare_archive'](str(self.out))
        finally:os.close(fd)

    def test_recovery_plan_matches_image_uuid_but_never_activates(self):
        self.export()
        fake={'image_signature':{'status':'observed','uuid':'test'}}
        with mock.patch.dict(self.ns,{'storage_adoption_inspect':lambda path:fake}):
            result=M['metadata_recovery_plan'](str(self.out),'/candidate.img')
        self.assertTrue(result['image_uuid_matches'])
        self.assertFalse(result['activation_implemented'])
        self.assertEqual(result['decision'],'blocked')
        fake['image_signature']['uuid']='different'
        with mock.patch.dict(self.ns,{'storage_adoption_inspect':lambda path:fake}):
            result=M['metadata_recovery_plan'](str(self.out),'/candidate.img')
        self.assertFalse(result['image_uuid_matches'])

    def test_plan_cannot_infer_uuid_from_invalid_config_or_unobserved_image(self):
        (self.config/'config.json').write_text('{invalid')
        self.export()
        fake={'image_signature':{'status':'unavailable'}}
        with mock.patch.dict(self.ns,{'storage_adoption_inspect':lambda path:fake}):
            result=M['metadata_recovery_plan'](str(self.out),'/candidate.img')
        self.assertIsNone(result['archive_image_uuid'])
        self.assertIsNone(result['image_uuid_matches'])
        self.assertEqual(result['decision'],'blocked')

    def test_old_archive_does_not_claim_new_fields_were_absent(self):
        self.export();doc=json.loads(self.out.read_text());doc['version']=1
        doc['files'].pop('config/containers/storage.conf');doc['absent'].remove('system/fstab')
        self.out.write_text(json.dumps(doc))
        report=M['metadata_compare_archive'](str(self.out))
        rows={row['name']:row for row in report['entries']}
        self.assertEqual(rows['config/containers/storage.conf']['comparison'],'not_captured')
        self.assertEqual(rows['system/fstab']['comparison'],'not_captured')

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

    def create_replication_record(self):
        job='c'*16
        identity={'source':{'mountpoint':'/mnt/source'},'replica':{'mountpoint':'/mnt/replica'},'active_software_image':{}}
        record={'version':1,'id':job,'state':'failed','attempt':1,'identity':identity,'statistics':{},'error':'interrupted','updated':''}
        with M['replication_jobs_locked'](create=True) as jobs:
            with M['replication_job_record'](jobs,job,create=True) as state:M['replication_job_write'](state,record)
        return job

    def test_replication_journal_export_and_staged_recovery(self):
        job=self.create_replication_record(); self.export()
        doc,files=M['metadata_load'](self.out);name='state/replication-jobs/'+job+'/gate.json'
        self.assertEqual(files[name],(self.state/'replication-jobs'/job/'gate.json').read_bytes())
        target=self.root/'staged-jobs'
        with contextlib.redirect_stdout(io.StringIO()):M['metadata_unpack'](str(self.out),str(target))
        self.assertEqual((target/name).read_bytes(),files[name])
        report=M['metadata_compare_archive'](str(self.out))
        self.assertEqual(next(x for x in report['entries'] if x['name']==name)['comparison'],'match')
        with M['replication_jobs_locked']() as jobs:
            with M['replication_job_record'](jobs,job) as state:
                row=M['replication_job_read'](state,job);row['state']='abandoned';M['replication_job_write'](state,row)
        report=M['metadata_compare_archive'](str(self.out))
        self.assertEqual(next(x for x in report['entries'] if x['name']==name)['comparison'],'different')

    def test_manifest_pinned_replication_journal_survives_metadata_export(self):
        job=self.create_replication_record()
        expected={'format':'owo-image-manifest','version':1,'size_bytes':3,'sha256':'a'*64}
        with M['replication_jobs_locked']() as jobs:
            with M['replication_job_record'](jobs,job) as state:
                row=M['replication_job_read'](state,job);row['version']=6
                row['temporary_files']=[];row['scope']={'kind':'snapshot','path':['image'],'destination':['staged']}
                row['expected_manifest']=expected;M['replication_job_write'](state,row)
        self.export();_,files=M['metadata_load'](self.out)
        name='state/replication-jobs/'+job+'/gate.json'
        self.assertEqual(json.loads(files[name])['expected_manifest'],expected)

    def test_filesystem_checked_replication_journal_survives_metadata_export(self):
        job=self.create_replication_record()
        expected={'format':'owo-image-manifest','version':1,'size_bytes':3,'sha256':'a'*64}
        with M['replication_jobs_locked']() as jobs:
            with M['replication_job_record'](jobs,job) as state:
                row=M['replication_job_read'](state,job);row['version']=7
                row['temporary_files']=[];row['scope']={'kind':'snapshot','path':['image'],'destination':['staged']}
                row['expected_manifest']=expected;row['filesystem_check']=True;M['replication_job_write'](state,row)
        self.export();_,files=M['metadata_load'](self.out)
        record=json.loads(files['state/replication-jobs/'+job+'/gate.json'])
        self.assertEqual(record['expected_manifest'],expected);self.assertTrue(record['filesystem_check'])

    def test_metadata_export_refuses_active_replication_job(self):
        with M['replication_jobs_locked'](create=True):
            with self.assertRaisesRegex(RuntimeError,'another copy job'):self.export()
        self.assertFalse(self.out.exists())

    def test_legacy_archive_cannot_claim_to_include_replication_journal(self):
        self.create_replication_record();self.export();doc=json.loads(self.out.read_text());doc['version']=2
        self.out.write_text(json.dumps(doc))
        with self.assertRaises(RuntimeError):M['metadata_load'](self.out)

    def test_version_two_archive_remains_readable(self):
        self.export();doc=json.loads(self.out.read_text());doc['version']=2;self.out.write_text(json.dumps(doc))
        self.assertEqual(M['metadata_load'](self.out)[0]['version'],2)
        job=self.create_replication_record()
        rows=M['metadata_compare_archive'](str(self.out))['entries']
        self.assertEqual(next(row for row in rows if job in row['name'])['comparison'],'not_captured')

    def test_corrupt_replication_journal_denies_export(self):
        job=self.create_replication_record();(self.state/'replication-jobs'/job/'gate.json').write_text('{bad')
        with self.assertRaisesRegex(RuntimeError,'missing or invalid'):self.export()
        self.assertFalse(self.out.exists())

    def test_journal_changed_during_capture_denies_export(self):
        self.create_replication_record();cls=M['SimulationSecureState'];original=cls.read;count=[0]
        def changing(state):
            count[0]+=1;data=original(state)
            return b'{}' if count[0]==4 else data
        with mock.patch.object(cls,'read',changing):
            with self.assertRaisesRegex(RuntimeError,'changed during metadata capture'):self.export()
        self.assertFalse(self.out.exists())

if __name__=='__main__':unittest.main()
