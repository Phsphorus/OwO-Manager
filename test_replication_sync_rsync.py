"""Optional real-rsync integration in a disposable user/PID/mount/network namespace.

Set OWO_TEST_RSYNC_BINARY to a static Linux rsync binary. It is copied into an
isolated chroot; only temporary files and mounts are accessible to the test.
"""
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path


def namespace_case(scenario,rsync_fd):
    import encodings.ascii, encodings.utf_8, encodings.idna
    import runpy
    import switch_root as rootmod
    module=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='isolated_rsync_test')
    subprocess.run(['mount','-t','tmpfs','tmpfs','/tmp'],check=True)
    for name in ('usr/bin','proc','source','replica','state','dev','scratch','etc','guard','home'):
        Path('/tmp/jail',name).mkdir(parents=True,exist_ok=True)
    with open('/tmp/jail/usr/bin/rsync','wb') as target:
        while True:
            block=os.read(rsync_fd,1024*1024)
            if not block:break
            target.write(block)
    os.close(rsync_fd);os.chmod('/tmp/jail/usr/bin/rsync',0o755)
    import re
    bash=shutil.which('bash')
    if not bash:raise RuntimeError('bash unavailable')
    shutil.copy2(bash,'/tmp/jail/usr/bin/bash')
    libraries=subprocess.run(['ldd',bash],capture_output=True,text=True,check=True).stdout
    for library in re.findall(r'(/[^\s()]+)',libraries):
        source=Path(library);target=Path('/tmp/jail')/library.lstrip('/')
        target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target)
    Path('/tmp/jail/dev/null').touch()
    subprocess.run(['mount','-t','proc','proc','/tmp/jail/proc'],check=True)
    for name in ('source','replica','scratch'):
        subprocess.run(['mount','-t','tmpfs','tmpfs','/tmp/jail/'+name],check=True)
    source=Path('/tmp/jail/source');dest=Path('/tmp/jail/replica')
    (source/'image.img').write_bytes(b'active image')
    (source/'changed').write_bytes(b'new data');(source/'new').write_bytes(b'new file')
    (source/'link').symlink_to('new');(source/'.owo-replication-backups').write_bytes(b'reserved source filename')
    (source/'real-dir').mkdir();(source/'real-dir'/'file').write_bytes(b'new nested')
    (dest/'real-dir').symlink_to('/guard');Path('/tmp/jail/guard/sentinel').write_bytes(b'do not touch')
    (dest/'changed').write_bytes(b'old data');(dest/'deleted').write_bytes(b'deleted data')
    (dest/'Image.img').write_bytes(b'passive image');(dest/'old-dir').mkdir();(dest/'old-dir'/'child').write_bytes(b'nested data')
    (dest/'old-link').symlink_to('gone')
    reserved=dest/'.owo-replication-backups';reserved.mkdir(mode=0o700);(reserved/'prior').mkdir();(reserved/'prior'/'keep').write_bytes(b'prior backup')
    if scenario in ('prune','offline','workflow','workflow-root','workflow-mismatch'):subprocess.run(['mount','-o','remount,bind,ro','/tmp/jail/source'],check=True)
    os.chroot('/tmp/jail');os.chdir('/');os.environ['PATH']='/usr/bin'
    source=Path('/source');dest=Path('/replica')
    dev=lambda p:f'{os.major(p.stat().st_dev)}:{os.minor(p.stat().st_dev)}'
    inventory={'source':{'mountpoint':str(source),'mode':'ro' if scenario in ('prune','offline','workflow','workflow-root','workflow-mismatch') else 'rw','device':dev(source),'uuid':'old'},
               'replica':{'mountpoint':str(dest),'mode':'rw','device':dev(dest),'uuid':'new'},
               'active_software_image':{'status':'observed','backing_file':str(source/'image.img'),'backing_mountpoint':str(source),'backing_uuid':'old'}}
    ns=module['replication_sync_run'].__globals__
    ns.update(STATE=Path('/state'),replication_inspect=lambda *args:inventory,replication_update_guard=lambda:None)
    if scenario in ('offline','workflow','workflow-root','workflow-mismatch'):
        inventory['active_software_image']={'status':'unavailable'}
        Path('/etc/fstab').write_text('UUID=old /source ntfs3 rw 0 0\nUUID=new /replica ntfs3 ro 0 0\n/source/image.img /var/mnt/Linux ext4 loop,rw,x-systemd.requires-mounts-for=/source 0 0\n')
        ns.update(METADATA_FSTAB=Path('/etc/fstab'),settings=lambda:{'storage_uuid':'inner'},
                  adoption_probe_image=lambda path:{'status':'observed','filesystem':'ext4','uuid':'inner'},
                  image_check_loops=lambda info:None,
                  image_check=lambda path:{'result':'clean','filesystem_uuid':'inner'})
    if scenario in ('workflow','workflow-root','workflow-mismatch'):
        report=module['replication_prepare'](str(source),str(dest),'prepared.img')
        assert report['result']=='prepared' and (dest/'prepared.img').read_bytes()==(source/'image.img').read_bytes()
        module['replication_sync_run'](str(source),str(dest),prune=True,offline=True)
        assert (dest/'prepared.img').read_bytes()==(source/'image.img').read_bytes()
        if scenario=='workflow-mismatch':(dest/'changed').write_bytes(b'changed after sync')
        import ctypes
        libc=ctypes.CDLL(None,use_errno=True)
        if libc.mount(None,b'/replica',None,32|4096|1,None)!=0:
            error=ctypes.get_errno();raise OSError(error,os.strerror(error))
        inventory['replica']['mode']='ro';calls=[]
        if scenario=='workflow-root':
            from types import SimpleNamespace
            import stat
            original_stat=os.stat;original_open=rootmod.open_switch_image;original_run=rootmod.subprocess.run
            devices={'/dev/disk/by-uuid/old':source.stat().st_dev,'/dev/disk/by-uuid/new':dest.stat().st_dev}
            def fake_stat(path,*args,**kwargs):
                if str(path) in devices:return SimpleNamespace(st_mode=stat.S_IFBLK|0o600,st_rdev=devices[str(path)])
                return original_stat(path,*args,**kwargs)
            def systemd_escape(args,*a,**kw):
                if args[0]=='/usr/bin/systemd-escape':return SimpleNamespace(stdout='var-mnt-Linux.mount\n')
                return original_run(args,*a,**kw)
            os.stat=fake_stat;rootmod.subprocess.run=systemd_escape
            rootmod.open_switch_image=lambda path,mount,device,uid:original_open(path,mount,device,0)
            rootmod.switch_loops=lambda infos:None;rootmod.check_image_fs=lambda fd,uuid:None
            rootmod.check_update_idle=lambda:None;rootmod.check_backing_types=lambda *args:None;rootmod.switch_reload=lambda:None
            os.environ['SUDO_UID']='1000';original_fstab=Path('/etc/fstab').read_bytes()
            def actual_stage(args,expected_backing=None):
                calls.append((args,expected_backing))
                result=rootmod.run_switch('stage-pinned',[args[1],args[2],args[3],'/var/mnt/Linux','inner',*expected_backing])
                assert result['result']=='scheduled'
            ns['storage_switch_command']=actual_stage
        else:ns['storage_switch_command']=lambda args,expected_backing=None:calls.append((args,expected_backing))
        if scenario=='workflow-mismatch':
            try:module['preparation_finish'](report['sync_job'])
            except RuntimeError as exc:assert 'verification found differences' in str(exc)
            else:raise AssertionError('changed replica was not rejected')
            assert calls==[] and (dest/'changed').read_bytes()==b'changed after sync'
            return
        result=module['preparation_finish'](report['sync_job'])
        assert result['result']=='switch_scheduled'
        assert calls==[(['stage','/source','/replica','/replica/prepared.img','--apply'],('old','new','/source/image.img'))]
        assert (dest/'.owo-replication-backups/prior/keep').read_bytes()==b'prior backup'
        if scenario=='workflow-root':
            assert b'/replica/prepared.img /var/mnt/Linux' in Path('/etc/fstab').read_bytes()
            assert rootmod.run_switch('cancel',[])['result']=='cancelled'
            assert Path('/etc/fstab').read_bytes()==original_fstab
        return
    if scenario=='selftest':
        info={'mode':'rw','filesystem':'tmpfs','device':dev(Path('/scratch'))}
        ns['replication_mount_observation']=lambda path:info
        module['replication_sync_self_test']('/scratch')
        assert list(Path('/scratch').iterdir())==[]
        return
    if scenario=='resume':
        original=ns['sync_run_logged']
        def fail_after_success(argv,job,attempt,lock_fd=None):
            assert original(argv,job,attempt,lock_fd=lock_fd)==0
            return 23
        ns['sync_run_logged']=fail_after_success
        try:module['replication_sync_run'](str(source),str(dest))
        except RuntimeError as exc:assert 'status 23' in str(exc)
        else:raise AssertionError('simulated failure was not recorded')
        rows=module['sync_job_entries']();assert rows[0]['state']=='failed'
        first=dest/'.owo-replication-backups'/rows[0]['attempts'][0]['backup']
        assert (first/'changed').read_bytes()==b'old data'
        ns['sync_run_logged']=original
        module['replication_sync_run'](job_id=rows[0]['id'])
        rows=module['sync_job_entries']();assert rows[0]['state']=='complete' and len(rows[0]['attempts'])==2
        assert (first/'changed').read_bytes()==b'old data'
        return
    module['replication_sync_run'](str(source),str(dest),prune=scenario in ('prune','offline'),offline=scenario=='offline')
    row=module['sync_job_entries']()[0];backup=dest/'.owo-replication-backups'/row['attempts'][0]['backup']
    assert (dest/'changed').read_bytes()==b'new data' and (dest/'new').read_bytes()==b'new file'
    assert (backup/'changed').read_bytes()==b'old data' and (dest/'Image.img').read_bytes()==b'passive image'
    assert (dest/'link').is_symlink() and (dest/'.owo-replication-backups/prior/keep').read_bytes()==b'prior backup'
    assert (dest/'real-dir'/'file').read_bytes()==b'new nested' and Path('/guard/sentinel').read_bytes()==b'do not touch'
    assert (backup/'real-dir').is_symlink()
    if scenario in ('prune','offline'):
        assert not (dest/'deleted').exists() and (backup/'deleted').read_bytes()==b'deleted data'
        assert (backup/'old-dir/child').read_bytes()==b'nested data' and (backup/'old-link').is_symlink()
    else:assert (dest/'deleted').read_bytes()==b'deleted data'


class RealRsyncTests(unittest.TestCase):
    def test_real_rsync_in_private_namespace(self):
        binary=os.environ.get('OWO_TEST_RSYNC_BINARY');unshare=shutil.which('unshare')
        if not binary or not unshare:self.skipTest('optional static rsync integration not configured')
        probe=subprocess.run([unshare,'-Urpnm','--fork','true'],capture_output=True)
        if probe.returncode:self.skipTest('isolated namespaces unavailable')
        for scenario in ('online','offline','resume','selftest','workflow','workflow-root','workflow-mismatch'):
            with self.subTest(scenario=scenario),open(binary,'rb') as stream:
                result=subprocess.run([unshare,'-Urpnm','--fork',sys.executable,str(Path(__file__).resolve()),
                                       '--inside',scenario,str(stream.fileno())],pass_fds=(stream.fileno(),),
                                      capture_output=True,text=True,timeout=60)
                self.assertEqual(result.returncode,0,result.stdout+'\n'+result.stderr)


if __name__=='__main__':
    if len(sys.argv)==4 and sys.argv[1]=='--inside':namespace_case(sys.argv[2],int(sys.argv[3]))
    else:unittest.main()
