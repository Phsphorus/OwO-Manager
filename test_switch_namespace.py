"""Exercise the real switch journal and fstab with private temporary mounts.

UUID block nodes, filesystem checking, loop enumeration, and systemd reload are
substituted; the host's fstab, storage, and running systemd are never touched.
"""
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path


def namespace_case():
    import stat
    from types import SimpleNamespace
    import switch_root as switch

    subprocess.run(['mount','-t','tmpfs','tmpfs','/tmp'],check=True)
    for name in ('old','new','etc','home','software','consumer'):
        Path('/tmp',name).mkdir()
    for name in ('old','new'):
        subprocess.run(['mount','-t','tmpfs','tmpfs','/tmp/'+name],check=True)
        Path('/tmp',name,'image').write_bytes(b'detached software image fixture')
        subprocess.run(['mount','-o','remount,bind,ro','/tmp/'+name],check=True)
    old=Path('/tmp/old');new=Path('/tmp/new');fstab=Path('/tmp/etc/fstab')
    original=(b'UUID=AAAA /tmp/old ext4 rw,nofail 0 0\n'
              b'UUID=BBBB /tmp/new ext4 ro,nofail 0 0\n'
              b'/tmp/old/image /tmp/software ext4 loop,rw,nofail,x-systemd.requires-mounts-for=/tmp/old 0 0\n'
              b'/tmp/software/apps /tmp/consumer none bind,nofail,x-systemd.automount 0 0\n')
    fstab.write_bytes(original)
    original_stat=os.stat;original_open=switch.open_switch_image
    nodes={'/dev/disk/by-uuid/AAAA':old.stat().st_dev,'/dev/disk/by-uuid/BBBB':new.stat().st_dev}
    def fake_uuid_node(path,*args,**kwargs):
        if str(path) in nodes:return SimpleNamespace(st_mode=stat.S_IFBLK|0o600,st_rdev=nodes[str(path)])
        return original_stat(path,*args,**kwargs)
    os.stat=fake_uuid_node
    # Namespace root owns the test files; no host user data is accessed.
    switch.open_switch_image=lambda path,mount,device,uid:original_open(path,mount,device,0)
    switch.switch_loops=lambda infos:None
    switch.check_image_fs=lambda fd,uuid:None
    switch.check_update_idle=lambda:None
    switch.check_backing_types=lambda *args,**kwargs:None
    switch.switch_reload=lambda:None
    os.environ['SUDO_UID']='1000'
    kwargs={'home':Path('/tmp/home'),'fstab':fstab,'etcdir':Path('/tmp/etc')}
    result=switch.run_switch('stage',[str(old),str(new),'/tmp/new/image','/tmp/software','fixture'],**kwargs)
    assert result['result']=='scheduled'
    changed=fstab.read_bytes()
    assert b'/tmp/new/image /tmp/software' in changed
    assert b'x-systemd.requires=tmp-software.mount' in changed
    assert switch.run_switch('status',[],**kwargs)['fstab_state']=='switched'
    assert switch.run_switch('cancel',[],**kwargs)['result']=='cancelled'
    assert fstab.read_bytes()==original
    assert Path('/tmp/old/image').read_bytes()==Path('/tmp/new/image').read_bytes()
    result=switch.run_switch('stage-relocate',[str(old),str(new),'/tmp/new/image','/tmp/software','fixture'],**kwargs)
    assert result['selection']=='relocation'
    status=switch.run_switch('status',[],**kwargs)
    assert status['original_role']=='rw' and status['destination_role']=='rw'
    proposed=fstab.read_bytes()
    assert proposed.splitlines()[0]==original.splitlines()[0]
    assert b'UUID=BBBB /tmp/new ext4 rw,nofail' in proposed
    assert switch.run_switch('cancel',[],**kwargs)['result']=='cancelled'
    assert fstab.read_bytes()==original
    assert Path('/tmp/old/image').read_bytes()==Path('/tmp/new/image').read_bytes()
    print('namespace independent relocation passed')
    subprocess.run(['mount','-o','remount,bind,rw','/tmp/new'],check=True)
    Path('/tmp/new/image').write_bytes(b'older copy with different content')
    subprocess.run(['mount','-o','remount,bind,ro','/tmp/new'],check=True)
    result=switch.run_switch('stage-selected-copy',[str(old),str(new),'/tmp/new/image','/tmp/software','fixture'],**kwargs)
    assert result['selection']=='explicit_copy'
    assert switch.run_switch('status',[],**kwargs)['selection']=='explicit_copy'
    assert switch.run_switch('cancel',[],**kwargs)['result']=='cancelled'
    assert fstab.read_bytes()==original
    assert Path('/tmp/old/image').read_bytes()==b'detached software image fixture'
    assert Path('/tmp/new/image').read_bytes()==b'older copy with different content'
    subprocess.run(['umount','/tmp/old'],check=True)
    old_run=subprocess.run
    def fake_findmnt(args,*a,**kwargs):
        if args[:2]==['/usr/bin/findmnt','--json']:
            import json
            device=nodes['/dev/disk/by-uuid/BBBB']
            return SimpleNamespace(stdout=json.dumps({'filesystems':[{'uuid':'BBBB','maj:min':f'{os.major(device)}:{os.minor(device)}'}]}).encode())
        return old_run(args,*a,**kwargs)
    switch.subprocess.run=fake_findmnt
    switch.check_program=lambda path:path
    result=switch.run_switch('stage-disconnected-copy',[str(old),str(new),'/tmp/new/image','/tmp/software','fixture'],**kwargs)
    assert result['selection']=='disconnected_copy'
    assert switch.run_switch('status',[],**kwargs)['selection']=='disconnected_copy'
    assert switch.run_switch('cancel',[],**kwargs)['result']=='cancelled'
    assert fstab.read_bytes()==original
    print('namespace switch passed')


class NamespaceSwitchTests(unittest.TestCase):
    def test_stage_and_cancel_with_real_readonly_mounts(self):
        unshare=shutil.which('unshare')
        if not unshare or not shutil.which('mount'):
            self.skipTest('user namespaces or mount unavailable')
        probe=subprocess.run([unshare,'-Urnm','true'],capture_output=True)
        if probe.returncode:self.skipTest('user/mount namespace creation unavailable')
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent))
        result=subprocess.run([unshare,'-Urnm',sys.executable,str(Path(__file__).resolve()),'--namespace-case'],
                              env=env,capture_output=True,text=True,timeout=60)
        self.assertEqual(result.returncode,0,result.stdout+'\n'+result.stderr)
        self.assertIn('namespace switch passed',result.stdout)


if __name__=='__main__':
    if sys.argv[1:]==['--namespace-case']:namespace_case()
    else:unittest.main()
