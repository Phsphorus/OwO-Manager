#!/usr/bin/python3
"""Privileged, offline SteamOS image switch primitives."""
import ctypes
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path


def render_fstab(original, root, old_mount, new_mount, candidate, old_uuid, new_uuid):
    """Render an fstab switching an unmounted image to a checked replica."""
    def clean_path(value):
        return (isinstance(value,str) and value.startswith('/') and value!='/' and
                not any(c.isspace() or c in '\\#%$' or ord(c)<32 for c in value) and
                all(x not in ('.','..','') for x in value.split('/')[1:]))
    if not all(clean_path(x) for x in (root,old_mount,new_mount,candidate)):
        raise ValueError('Unsupported or unsafe mount path')
    if old_mount==new_mount or root in (old_mount,new_mount) or not candidate.startswith(new_mount+'/'):
        raise ValueError('Candidate must reside on a distinct destination mount')
    if not all(isinstance(x,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}',x) for x in (old_uuid,new_uuid)) or old_uuid==new_uuid:
        raise ValueError('Invalid or ambiguous backing filesystem UUIDs')
    if not isinstance(original,bytes) or len(original)>1024*1024:raise ValueError('Invalid fstab')
    try:text=original.decode('utf-8')
    except UnicodeError as exc:raise ValueError('Invalid fstab encoding') from exc
    if '\x00' in text:raise ValueError('Invalid fstab content')
    unit=subprocess.run(['/usr/bin/systemd-escape','--path','--suffix=mount',root],capture_output=True,text=True,check=True).stdout.strip()
    if not re.fullmatch(r'[A-Za-z0-9_:.\\-]+\.mount',unit):raise ValueError('Invalid software mount unit')
    lines=text.splitlines(keepends=True);entries={};binds={};targets=set()
    for index,line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith('#'):continue
        words=list(re.finditer(r'\S+',line))
        if len(words)<4:raise ValueError('Invalid fstab entry')
        fields=[m.group() for m in words]
        target=fields[1]
        if target in targets:raise ValueError('Duplicate fstab target')
        targets.add(target)
        if fields[0]==root or fields[0].startswith(root+'/'):
            if not clean_path(fields[0]) or not clean_path(target):raise ValueError('Unsupported bind mount path')
            opts=fields[3].split(',')
            if 'bind' not in opts or len(opts)!=len(set(opts)) or not all(opts):
                raise ValueError('Unexpected software storage dependent mount')
            binds[target]=(index,words,fields)
        if target in (root,old_mount,new_mount):
            if target in entries:raise ValueError('Duplicate selected fstab target')
            entries[target]=(index,words,fields)
    if set(entries)!={root,old_mount,new_mount}:raise ValueError('Selected fstab entries are missing')
    old=entries[old_mount][2];new=entries[new_mount][2];image=entries[root][2]
    supported={'ntfs3','ntfs','ext4','btrfs','xfs'}
    if (old[0]!='UUID='+old_uuid or new[0]!='UUID='+new_uuid or old[2] not in supported or new[2] not in supported or
            image[2]!='ext4' or not clean_path(image[0]) or not image[0].startswith(old_mount+'/')):
        raise ValueError('Fstab backing or image identity differs from the selected storage')
    def options(value,mode):
        vals=value.split(',')
        if not all(vals) or len(vals)!=len(set(vals)) or len(set(vals)&{'rw','ro'})!=1:
            raise ValueError('Ambiguous mount options')
        return ','.join(mode if x in ('rw','ro') else x for x in vals)
    if 'rw' not in old[3].split(',') or 'ro' not in new[3].split(','):
        raise ValueError('Fstab does not designate the selected source as writable and destination as read-only')
    image_opts=image[3].split(',')
    if ('loop' not in image_opts or 'rw' not in image_opts or 'ro' in image_opts or
            len(image_opts)!=len(set(image_opts))):raise ValueError('Unexpected software image options')
    dependencies=[x for x in image_opts if x.startswith('x-systemd.requires-mounts-for=')]
    if dependencies!=['x-systemd.requires-mounts-for='+old_mount]:
        raise ValueError('Unexpected software image mount dependency')
    image_options=','.join('x-systemd.requires-mounts-for='+new_mount if x==dependencies[0] else x for x in image_opts)
    changes={old_mount:{3:options(old[3],'ro')},new_mount:{3:options(new[3],'rw')},
             root:{0:candidate,3:image_options}}
    for target,(_,_,fields) in binds.items():
        entry='x-systemd.requires='+unit
        opts=fields[3].split(',')
        if entry not in opts:opts.append(entry)
        changes[target]={3:','.join(opts)}
        entries[target]=binds[target]
    for target,replace in changes.items():
        index,words,_=entries[target];line=lines[index]
        for column,value in sorted(replace.items(),reverse=True):
            word=words[column];line=line[:word.start()]+value+line[word.end():]
        lines[index]=line
    return ''.join(lines).encode('utf-8')


def read_regular(path,owner=None,max_size=1024*1024):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    try:
        before=os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_size>max_size or
                (owner is not None and before.st_uid!=owner) or stat.S_IMODE(before.st_mode)&0o022):
            raise ValueError('Unsafe system file')
        data=bytearray()
        while len(data)<=max_size:
            part=os.read(fd,min(1024*1024,max_size+1-len(data)))
            if not part:break
            data.extend(part)
        after=os.fstat(fd);named=os.stat(path,follow_symlinks=False)
        fingerprint=lambda x:(x.st_dev,x.st_ino,x.st_size,x.st_mtime_ns,x.st_ctime_ns,x.st_mode,x.st_uid,x.st_gid)
        if len(data)!=before.st_size or fingerprint(before)!=fingerprint(after) or fingerprint(after)!=fingerprint(named):
            raise ValueError('System file changed during inspection')
        return bytes(data),before
    finally:os.close(fd)


def sync_directory(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:os.fsync(fd)
    finally:os.close(fd)


def atomic_publish(path,data,mode,uid,gid,replace=False,expected=None):
    """Durably publish bytes; replace only an unchanged expected regular file."""
    path=Path(path);fd,name=tempfile.mkstemp(prefix='.owo-switch-',dir=path.parent)
    try:
        os.fchmod(fd,mode);os.fchown(fd,uid,gid)
        with os.fdopen(fd,'wb') as stream:
            fd=None;stream.write(data);stream.flush();os.fsync(stream.fileno())
        if replace:
            current,_=read_regular(path,owner=uid)
            if current!=expected:raise ValueError('System file changed; refusing to replace it')
            os.replace(name,path);name=None
        else:
            libc=ctypes.CDLL(None,use_errno=True)
            rename=getattr(libc,'renameat2',None)
            if rename is None:raise ValueError('Atomic no-replace rename is unavailable')
            rename.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
            rename.restype=ctypes.c_int
            if rename(-100,os.fsencode(name),-100,os.fsencode(path),1)!=0:
                error=ctypes.get_errno();raise OSError(error,os.strerror(error),str(path))
            name=None
        sync_directory(path.parent)
    finally:
        if fd is not None:os.close(fd)
        if name is not None:
            try:os.unlink(name)
            except FileNotFoundError:pass


def encode_record(value):
    return (json.dumps(value,sort_keys=True,separators=(',',':'))+'\n').encode()


def check_owned_directory(path,uid,mode=None):
    path=Path(path)
    if os.path.realpath(str(path))!=str(path):raise ValueError('Unsafe switch state directory')
    st=path.stat()
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid!=uid or stat.S_IMODE(st.st_mode)&0o022 or
            (mode is not None and stat.S_IMODE(st.st_mode)!=mode)):
        raise ValueError('Unsafe switch state directory ownership or permissions')


def create_directory(path,uid,mode):
    path=Path(path)
    try:os.mkdir(path,mode);sync_directory(path.parent)
    except FileExistsError:pass
    check_owned_directory(path,uid,mode)


def transaction_stage(directory,fstab,original,proposed,record,owner,precommit=lambda:None,reload_units=lambda:None):
    """Stage a durable transaction and replace only the expected fstab bytes.

    The caller owns and serializes the directory and validates all device state.
    A record is published before any change; cancellation must use this record.
    """
    directory=Path(directory);fstab=Path(fstab)
    before,info=read_regular(fstab,owner=owner)
    if before!=original or original==proposed:raise ValueError('Fstab changed or switch has no effect')
    if os.listxattr(fstab,follow_symlinks=False):raise ValueError('Fstab has extended attributes; cannot preserve them safely')
    if record.get('original_sha256')!=hashlib.sha256(original).hexdigest() or record.get('proposed_sha256')!=hashlib.sha256(proposed).hexdigest():
        raise ValueError('Transaction hashes do not match')
    atomic_publish(directory/'original',original,0o600,owner,info.st_gid)
    atomic_publish(directory/'proposed',proposed,0o600,owner,info.st_gid)
    atomic_publish(directory/'record.json',encode_record(record),0o600,owner,info.st_gid)
    precommit()
    atomic_publish(fstab,proposed,stat.S_IMODE(info.st_mode),info.st_uid,info.st_gid,replace=True,expected=original)
    reload_units()


def transaction_cancel(directory,fstab,record,current_boot,owner,reload_units=lambda:None):
    """Restore original fstab before reboot; never roll back after a new boot."""
    if record.get('boot_id')!=current_boot:raise ValueError('Cannot cancel after reboot; the selected image may contain new data')
    directory=Path(directory);fstab=Path(fstab)
    original,_=read_regular(directory/'original',owner=owner)
    proposed,_=read_regular(directory/'proposed',owner=owner)
    if (hashlib.sha256(original).hexdigest()!=record.get('original_sha256') or
            hashlib.sha256(proposed).hexdigest()!=record.get('proposed_sha256')):
        raise ValueError('Switch journal is damaged')
    current,info=read_regular(fstab,owner=owner)
    if current==proposed:
        if os.listxattr(fstab,follow_symlinks=False):raise ValueError('Fstab has unexpected extended attributes')
        atomic_publish(fstab,original,stat.S_IMODE(info.st_mode),info.st_uid,info.st_gid,replace=True,expected=proposed)
    elif current!=original:raise ValueError('Fstab changed since scheduling; refusing automatic rollback')
    # A previous cancellation may have crashed after replacement but before reload.
    reload_units()
    return 'restored' if current==proposed else 'unchanged'


def selected_fstab(original,root,old_mount,new_mount):
    """Read only the exact explicitly selected fstab entries."""
    text=original.decode('utf-8');entries={};targets=set();dependents=[]
    for line in text.splitlines():
        fields=line.split()
        if not fields or fields[0].startswith('#'):continue
        if len(fields)<4 or fields[1] in targets:raise ValueError('Invalid or duplicate fstab target')
        targets.add(fields[1])
        if fields[1] in (root,old_mount,new_mount):entries[fields[1]]=fields
        if fields[0]==root or fields[0].startswith(root+'/'):dependents.append(fields[1])
    if set(entries)!={root,old_mount,new_mount}:raise ValueError('Selected fstab entries missing')
    a,b=entries[old_mount][0],entries[new_mount][0]
    if not a.startswith('UUID=') or not b.startswith('UUID='):raise ValueError('Backing mounts must use UUID=')
    return entries[root][0],a[5:],b[5:],dependents


def switch_mounts(old_mount,new_mount,root,dependents,old_uuid,new_uuid):
    raw=Path('/proc/self/mountinfo').read_bytes()
    if not raw or len(raw)>4*1024*1024:raise ValueError('Mount table unavailable')
    rows=[]
    for line in raw.decode('utf-8').splitlines():
        left,sep,right=line.partition(' - ');f=left.split()
        if not sep or len(f)<6 or len(right.split())<3:raise ValueError('Invalid mount table')
        if re.search(r'\\(?!040|011|012|134)',f[4]):raise ValueError('Invalid mount escape')
        target=re.sub(r'\\(040|011|012|134)',lambda m:{'040':' ','011':'\t','012':'\n','134':'\\'}[m.group(1)],f[4])
        rows.append((target,f[2],f[3],set(f[5].split(','))))
    for target,device,fsroot,mode in rows:
        if target==root or target in dependents:raise ValueError('Stop the software mount and its dependent mounts/automounts first')
        if target.startswith(old_mount+'/') or target.startswith(new_mount+'/'):raise ValueError('Backing filesystem contains nested mounts')
    result=[]
    for mount,uuid in ((old_mount,old_uuid),(new_mount,new_uuid)):
        found=[row for row in rows if row[0]==mount]
        if len(found)!=1 or found[0][2]!='/' or found[0][3]&{'rw','ro'}!={'ro'}:raise ValueError('Both selected filesystems must be mounted read-only')
        device=found[0][1]
        for _,d,_,mode in rows:
            if d==device and mode&{'rw','ro'}!={'ro'}:raise ValueError('A backing filesystem has a writable mount alias')
        node=os.stat('/dev/disk/by-uuid/'+uuid)
        if not stat.S_ISBLK(node.st_mode) or device!=str(os.major(node.st_rdev))+':'+str(os.minor(node.st_rdev)):
            raise ValueError('Mounted device does not match the fstab UUID')
        result.append(device)
    if result[0]==result[1]:raise ValueError('Backing filesystems are the same device')
    return tuple(result)


def switch_disconnected_mount(record):
    """Observe a disconnected original and one read-only destination mount."""
    old_node='/dev/disk/by-uuid/'+record['old_uuid']
    if os.path.lexists(old_node):raise ValueError('Original filesystem is still present; disconnect it before offline recovery')
    raw=Path('/proc/self/mountinfo').read_bytes()
    if not raw or len(raw)>4*1024*1024:raise ValueError('Mount table unavailable')
    rows=[]
    for line in raw.decode('utf-8').splitlines():
        left,sep,right=line.partition(' - ');f=left.split()
        if not sep or len(f)<6 or len(right.split())<3:raise ValueError('Invalid mount table')
        if re.search(r'\\(?!040|011|012|134)',f[4]):raise ValueError('Invalid mount escape')
        target=re.sub(r'\\(040|011|012|134)',lambda m:{'040':' ','011':'\t','012':'\n','134':'\\'}[m.group(1)],f[4])
        rows.append((target,f[2],f[3],set(f[5].split(','))))
    old,new,root=record['old_mount'],record['new_mount'],record['root']
    for target,_,_,_ in rows:
        if target==old or target.startswith(old+'/'):raise ValueError('Original mount or a nested mount is still active')
        if target==root or target in record['dependents']:raise ValueError('Stop the software mount and its dependent mounts/automounts first')
        if target.startswith(new+'/'):raise ValueError('Destination contains nested mounts')
    found=[row for row in rows if row[0]==new]
    if len(found)!=1 or found[0][2]!='/' or found[0][3]&{'rw','ro'}!={'ro'}:
        raise ValueError('Selected destination must be mounted read-only')
    device=found[0][1]
    if any(d==device and mode&{'rw','ro'}!={'ro'} for _,d,_,mode in rows):
        raise ValueError('Destination has a writable mount alias')
    node=os.stat('/dev/disk/by-uuid/'+record['new_uuid'])
    if not stat.S_ISBLK(node.st_mode) or device!=str(os.major(node.st_rdev))+':'+str(os.minor(node.st_rdev)):
        raise ValueError('Destination device does not match the fstab UUID')
    query=subprocess.run([check_program('/usr/bin/findmnt'),'--json','--list','--output','UUID,MAJ:MIN'],capture_output=True,timeout=15,check=True)
    if len(query.stdout)>4*1024*1024:raise ValueError('Mount identity inventory too large')
    mounts=json.loads(query.stdout).get('filesystems')
    if not isinstance(mounts,list):raise ValueError('Mount identity inventory unavailable')
    for mount in mounts:
        if not isinstance(mount,dict):raise ValueError('Invalid mount identity inventory')
        uuid=mount.get('uuid');mm=mount.get('maj:min')
        if not isinstance(mm,str) or not re.fullmatch(r'[0-9]+:[0-9]+',mm):raise ValueError('Incomplete mount identity inventory')
        if uuid is not None and not isinstance(uuid,str):raise ValueError('Invalid mounted filesystem UUID')
        if uuid and uuid.casefold()==record['old_uuid'].casefold():raise ValueError('Original filesystem is mounted elsewhere')
        if not uuid and os.path.exists('/sys/dev/block/'+mm):raise ValueError('A mounted block filesystem has an unknown UUID')
    for entry in Path('/sys/block').glob('loop[0-9]*'):
        if not re.fullmatch(r'loop[0-9]+',entry.name):continue
        try:backing=(entry/'loop/backing_file').read_text().rstrip('\n')
        except FileNotFoundError:continue
        backing=backing.removesuffix(' (deleted)')
        if backing==old or backing.startswith(old+'/'):raise ValueError('A loop device still references the original mount')
    if os.path.lexists(old_node):raise ValueError('Original filesystem appeared during recovery checks')
    return device


def check_program(path):
    path=os.path.realpath(path);info=os.stat(path)
    if not path.startswith('/usr/') or not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or stat.S_IMODE(info.st_mode)&0o022:
        raise ValueError('Unsafe system tool: '+path)
    for parent in Path(path).parents:
        info=parent.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or stat.S_IMODE(info.st_mode)&0o022:
            raise ValueError('Unsafe system tool directory')
    return path


def switch_loops(infos):
    """Check that neither file is attached to any currently observed loop."""
    names=set()
    for path in Path('/sys/block').glob('loop[0-9]*'):
        if not re.fullmatch(r'loop[0-9]+',path.name):continue
        try:backing=(path/'loop/backing_file').read_bytes()
        except FileNotFoundError:continue
        if backing:names.add('/dev/'+path.name)
    cmd=check_program('/usr/bin/losetup')
    result=subprocess.run([cmd,'--list','--json','--output','NAME,BACK-INO,BACK-MAJ:MIN'],capture_output=True,timeout=15,check=True)
    if len(result.stdout)>4*1024*1024:raise ValueError('Loop inventory too large')
    data=json.loads(result.stdout);rows=data.get('loopdevices') if isinstance(data,dict) else None
    if not isinstance(rows,list):raise ValueError('Loop inventory unavailable')
    listed=set()
    for row in rows:
        name=row.get('name');inode=row.get('back-ino');dev=row.get('back-maj:min')
        if (not isinstance(name,str) or not re.fullmatch(r'/dev/loop[0-9]+',name) or name in listed or
                type(inode) not in (int,str) or not str(inode).isdigit() or int(inode)<=0 or
                not isinstance(dev,str) or not re.fullmatch(r'[0-9]+:[0-9]+',dev)):
            raise ValueError('Incomplete loop inventory')
        listed.add(name)
        for info in infos:
            if int(inode)==info.st_ino and dev==str(os.major(info.st_dev))+':'+str(os.minor(info.st_dev)):
                raise ValueError('An image is still attached to '+name)
    if listed!=names:raise ValueError('Loop inventory does not match sysfs')


def open_switch_image(path,mount,device,uid):
    if (not isinstance(path,str) or not path.startswith(mount+'/') or os.path.normpath(path)!=path or
            os.path.realpath(path)!=path):raise ValueError('Unsafe image path')
    fd=os.open(path,os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        info=os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=uid or info.st_nlink!=1 or
                str(os.major(info.st_dev))+':'+str(os.minor(info.st_dev))!=device):
            raise ValueError('Image identity or ownership is unsafe')
        return fd,info
    except BaseException:os.close(fd);raise


def stable_file(fd,path,expected):
    a=os.fstat(fd);b=os.stat(path,follow_symlinks=False)
    identity=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_uid,s.st_nlink)
    if identity(a)!=identity(expected) or identity(b)!=identity(expected) or os.path.realpath(path)!=path:
        raise ValueError('An image changed during verification')


def hash_file(fd,size):
    os.lseek(fd,0,os.SEEK_SET);h=hashlib.sha256();read=0;last=time.monotonic()
    while True:
        data=os.read(fd,4*1024*1024)
        if not data:break
        read+=len(data)
        if read>size:raise ValueError('Image grew during verification')
        h.update(data)
        if time.monotonic()-last>=5:
            print('[STORAGE] Compared '+str(read//(1024**2))+' / '+str(size//(1024**2))+' MiB of this image',file=__import__('sys').stderr,flush=True);last=time.monotonic()
    if read!=size:raise ValueError('Image shortened during verification')
    return h.hexdigest()


def check_image_fs(fd,expected_uuid):
    target='/proc/self/fd/'+str(fd)
    probe=subprocess.run([check_program('/usr/bin/blkid'),'-p','-o','export','--',target],pass_fds=(fd,),capture_output=True,timeout=30,check=True)
    if len(probe.stdout)>65536:raise ValueError('Unexpected filesystem signature')
    fields={}
    for line in probe.stdout.decode('utf-8').splitlines():
        key,sep,value=line.partition('=')
        if not sep or key in fields:raise ValueError('Unexpected filesystem signature')
        fields[key]=value
    if fields.get('TYPE')!='ext4' or not expected_uuid or fields.get('UUID')!=expected_uuid:
        raise ValueError('Image filesystem UUID does not match configured storage')
    proc=subprocess.run([check_program('/usr/bin/e2fsck'),'-f','-n',target],pass_fds=(fd,),stdin=subprocess.DEVNULL,check=False)
    if proc.returncode:raise ValueError('Offline image filesystem check failed')


def boot_id():
    value=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    if not re.fullmatch(r'[0-9a-f-]{36}',value):raise ValueError('Boot identity unavailable')
    return value


def trusted_pending(path,owner=0):
    data,_=read_regular(path,owner=owner,max_size=4096)
    obj=json.loads(data)
    if (not isinstance(obj,dict) or set(obj)!={'version','id'} or obj['version']!=1 or
            not isinstance(obj['id'],str) or not re.fullmatch(r'[a-f0-9]{32}',obj['id'])):
        raise ValueError('Invalid pending switch marker')
    return obj


def trusted_record(path,uid,owner=0):
    raw,_=read_regular(path,owner=owner,max_size=16384);record=json.loads(raw)
    fields={'version','id','uid','boot_id','old_mount','new_mount','root','old_image','candidate','old_uuid','new_uuid','image_uuid','original_sha256','proposed_sha256','dependents'}
    if not isinstance(record,dict):raise ValueError('Invalid switch journal')
    version=record.get('version')
    if version==2:fields=fields|{'selection'}
    if (set(record)!=fields or version not in (1,2) or
            (version==2 and record.get('selection') not in ('explicit_copy','identical_images','disconnected_copy')) or
            type(record['uid']) is not int or record['uid']!=uid or
            any(not isinstance(record[k],str) for k in fields-{'version','uid','dependents'}) or
            not isinstance(record['dependents'],list) or not all(isinstance(x,str) and x.startswith('/') for x in record['dependents']) or
            not re.fullmatch(r'[a-f0-9]{32}',record['id']) or
            not re.fullmatch(r'[0-9a-f-]{36}',record['boot_id']) or
            any(not re.fullmatch(r'[a-f0-9]{64}',record[k]) for k in ('original_sha256','proposed_sha256'))):
        raise ValueError('Invalid switch journal')
    return record


def verify_pair(record):
    old,new=switch_mounts(record['old_mount'],record['new_mount'],record['root'],record['dependents'],record['old_uuid'],record['new_uuid'])
    files=[]
    try:
        for path,mount,device in ((record['old_image'],record['old_mount'],old),(record['candidate'],record['new_mount'],new)):
            files.append(open_switch_image(path,mount,device,record['uid']))
        a,b=files
        if (a[1].st_dev,a[1].st_ino)==(b[1].st_dev,b[1].st_ino) or a[1].st_size!=b[1].st_size:
            raise ValueError('Images are not distinct files of the same size')
        switch_loops([a[1],b[1]])
        print('[STORAGE] Checking the detached replica filesystem...',file=__import__('sys').stderr,flush=True)
        check_image_fs(b[0],record['image_uuid'])
        print('[STORAGE] Comparing both detached images; this reads each image in full...',file=__import__('sys').stderr,flush=True)
        left=hash_file(a[0],a[1].st_size);right=hash_file(b[0],b[1].st_size)
        if left!=right:raise ValueError('Images differ; synchronize changes before switching')
        for (fd,info),path in zip(files,(record['old_image'],record['candidate'])):stable_file(fd,path,info)
        switch_loops([a[1],b[1]])
        if switch_mounts(record['old_mount'],record['new_mount'],record['root'],record['dependents'],record['old_uuid'],record['new_uuid'])!=(old,new):
            raise ValueError('Backing mounts changed during verification')
        return left,[info for _,info in files]
    finally:
        for fd,_ in files:os.close(fd)


def verify_selected_copy(record):
    """Verify a deliberately selected offline copy without asserting it is current."""
    old,new=switch_mounts(record['old_mount'],record['new_mount'],record['root'],record['dependents'],record['old_uuid'],record['new_uuid'])
    files=[]
    try:
        for path,mount,device in ((record['old_image'],record['old_mount'],old),(record['candidate'],record['new_mount'],new)):
            files.append(open_switch_image(path,mount,device,record['uid']))
        a,b=files
        if (a[1].st_dev,a[1].st_ino)==(b[1].st_dev,b[1].st_ino):raise ValueError('Original and copy must be distinct files')
        switch_loops([a[1],b[1]])
        print('[STORAGE] Checking the selected detached copy...',file=__import__('sys').stderr,flush=True)
        check_image_fs(b[0],record['image_uuid'])
        digest=hash_file(b[0],b[1].st_size)
        for (fd,info),path in zip(files,(record['old_image'],record['candidate'])):stable_file(fd,path,info)
        switch_loops([a[1],b[1]])
        if switch_mounts(record['old_mount'],record['new_mount'],record['root'],record['dependents'],record['old_uuid'],record['new_uuid'])!=(old,new):
            raise ValueError('Backing mounts changed during verification')
        return digest,[info for _,info in files]
    finally:
        for fd,_ in files:os.close(fd)


def verify_disconnected_copy(record):
    """Check one detached image while its original filesystem is disconnected."""
    device=switch_disconnected_mount(record)
    fd,info=open_switch_image(record['candidate'],record['new_mount'],device,record['uid'])
    try:
        switch_loops([info])
        print('[STORAGE] Checking the detached copy; the original is unavailable...',file=__import__('sys').stderr,flush=True)
        check_image_fs(fd,record['image_uuid'])
        digest=hash_file(fd,info.st_size);stable_file(fd,record['candidate'],info)
        switch_loops([info])
        if switch_disconnected_mount(record)!=device:raise ValueError('Destination changed during verification')
        return digest,[info]
    finally:os.close(fd)


def find_mount(path):
    cmd=check_program('/usr/bin/findmnt')
    result=subprocess.run([cmd,'--json','--list','--output','TARGET,SOURCE,UUID,FSTYPE,OPTIONS,FSROOT,MAJ:MIN','--mountpoint',path],capture_output=True,timeout=15,check=True)
    if len(result.stdout)>1024*1024:raise ValueError('Mount information too large')
    data=json.loads(result.stdout);rows=data.get('filesystems') if isinstance(data,dict) else None
    if not isinstance(rows,list) or len(rows)!=1 or rows[0].get('target')!=path:raise ValueError('Cannot identify active mount')
    return rows[0]


def check_backing_types(original,old_mount,new_mount,original_disconnected=False):
    """Verify fstab's filesystem drivers match the currently mounted volumes."""
    entries={}
    for line in original.decode('utf-8').splitlines():
        fields=line.split()
        if not fields or fields[0].startswith('#'):continue
        if len(fields)<4:raise ValueError('Invalid fstab entry')
        if fields[1] in (old_mount,new_mount):
            if fields[1] in entries:raise ValueError('Duplicate backing fstab target')
            entries[fields[1]]=fields[2]
    if set(entries)!={old_mount,new_mount}:raise ValueError('Backing fstab entries missing')
    for mount,expected in entries.items():
        if original_disconnected and mount==old_mount:continue
        if find_mount(mount).get('fstype')!=expected:
            raise ValueError('Mounted filesystem type differs from fstab: '+mount)


def verify_active(record):
    drive=find_mount(record['new_mount']);image=find_mount(record['root'])
    if (drive.get('uuid')!=record['new_uuid'] or drive.get('fsroot')!='/' or
            set(drive.get('options','').split(','))&{'ro','rw'}!={'rw'}):
        raise ValueError('Selected backing filesystem is not mounted read/write with its expected UUID')
    if (image.get('fstype')!='ext4' or image.get('uuid')!=record['image_uuid'] or
            set(image.get('options','').split(','))&{'ro','rw'}!={'rw'} or
            not re.fullmatch(r'/dev/loop[0-9]+',str(image.get('source','')))):
        raise ValueError('Selected software image is not mounted read/write as expected')
    loop=Path('/sys/class/block')/Path(image['source']).name/'loop'
    if (loop/'offset').read_text().strip()!='0' or (loop/'sizelimit').read_text().strip()!='0':raise ValueError('Unsupported loop geometry')
    backing=(loop/'backing_file').read_text().rstrip('\n')
    if os.path.realpath(backing)!=record['candidate']:raise ValueError('Active loop is backed by a different image')
    image_stat=os.stat(record['candidate'],follow_symlinks=False)
    if not stat.S_ISREG(image_stat.st_mode) or image_stat.st_uid!=record['uid']:
        raise ValueError('Active image identity is unsafe')
    if str(os.major(image_stat.st_dev))+':'+str(os.minor(image_stat.st_dev))!=drive.get('maj:min'):
        raise ValueError('Active image is not on the selected backing filesystem')
    dev=drive.get('maj:min');node=os.stat('/dev/disk/by-uuid/'+record['new_uuid'])
    if not stat.S_ISBLK(node.st_mode) or dev!=str(os.major(node.st_rdev))+':'+str(os.minor(node.st_rdev)):
        raise ValueError('Selected drive UUID points to a different device')
    result=subprocess.run([check_program('/usr/bin/losetup'),'--list','--json','--output','NAME,BACK-INO,BACK-MAJ:MIN'],capture_output=True,timeout=15,check=True)
    if len(result.stdout)>4*1024*1024:raise ValueError('Loop inventory too large')
    rows=json.loads(result.stdout).get('loopdevices')
    if not isinstance(rows,list):raise ValueError('Loop inventory unavailable')
    matches=[row for row in rows if isinstance(row,dict) and row.get('name')==image['source']]
    if (len(matches)!=1 or str(matches[0].get('back-ino'))!=str(image_stat.st_ino) or
            matches[0].get('back-maj:min')!=dev):raise ValueError('Active loop does not reference the selected image inode')
    old_node='/dev/disk/by-uuid/'+record['old_uuid']
    if os.path.exists(old_node):
        old=os.stat(old_node)
        if not stat.S_ISBLK(old.st_mode):raise ValueError('Original drive UUID is invalid')
        old_dev=str(os.major(old.st_rdev))+':'+str(os.minor(old.st_rdev))
        if old_dev==dev:raise ValueError('Original and selected drives have the same device')
        raw=Path('/proc/self/mountinfo').read_bytes()
        if not raw or len(raw)>4*1024*1024:raise ValueError('Mount table unavailable')
        old_mounted=False;old_at_expected=False
        for line in raw.decode('utf-8').splitlines():
            left,sep,right=line.partition(' - ');fields=left.split()
            if not sep or len(fields)<6 or len(right.split())<3:raise ValueError('Invalid mount table')
            if fields[2]==old_dev:
                old_mounted=True
                if set(fields[5].split(','))&{'ro','rw'}!={'ro'}:
                    raise ValueError('The original drive has a writable mount; resolve before finalizing')
                if fields[4]==record['old_mount']:old_at_expected=True
        if old_mounted:
            if not old_at_expected:raise ValueError('Original drive is mounted at an unexpected location')
            if os.path.realpath(record['old_image'])!=record['old_image']:raise ValueError('Original image path is unsafe')
            original=os.stat(record['old_image'],follow_symlinks=False)
            if not stat.S_ISREG(original.st_mode) or str(os.major(original.st_dev))+':'+str(os.minor(original.st_dev))!=old_dev:
                raise ValueError('Original image cannot be identified')
            switch_loops([original])


def check_update_idle():
    if os.path.lexists('/run/rauc/active-timers'):raise ValueError('SteamOS update timer recovery is pending')
    result=subprocess.run([check_program('/usr/bin/busctl'),'--system','--no-pager','get-property',
                           'de.pengutronix.rauc','/','de.pengutronix.rauc.Installer','Operation'],
                          capture_output=True,timeout=15,check=True)
    if len(result.stdout)>128 or not re.fullmatch(rb'\s*s\s+"idle"\s*',result.stdout):
        raise ValueError('SteamOS update state is not idle')


def switch_reload():
    subprocess.run([check_program('/usr/bin/systemctl'),'daemon-reload'],stdin=subprocess.DEVNULL,check=True,timeout=60)


def run_switch(action,arguments,home=Path('/home'),fstab=Path('/etc/fstab'),etcdir=Path('/etc'),owner=0):
    import secrets
    uid_text=os.environ.get('SUDO_UID','')
    if os.geteuid()!=0 or not uid_text.isdigit() or int(uid_text)==0:raise ValueError('Run the helper through sudo from a normal user')
    uid=int(uid_text);os.umask(0o077)
    home=Path(home);fstab=Path(fstab);directory=home/'.owo-switch-state';marker=home/'.owo-switch-pending.json'
    check_owned_directory(home,owner);check_owned_directory(Path(etcdir),owner)
    create_directory(directory,owner,0o700)
    lock=os.open(directory/'lock',os.O_RDWR|os.O_CREAT|os.O_CLOEXEC|os.O_NOFOLLOW,0o600)
    try:
        info=os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=owner or stat.S_IMODE(info.st_mode)!=0o600 or info.st_nlink!=1:
            raise ValueError('Unsafe storage switch lock')
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        pending=trusted_pending(marker,owner) if os.path.lexists(marker) else None
        if action in ('stage','stage-pinned','stage-selected-copy','stage-disconnected-copy'):
            expected_count=8 if action=='stage-pinned' else 5
            if len(arguments)!=expected_count:raise ValueError('Expected source mount, destination mount, new image, software root and image UUID')
            if pending:raise ValueError('A storage switch is already pending')
            check_update_idle()
            old_mount,new_mount,candidate,root,expected_uuid=arguments[:5]
            original,_=read_regular(fstab,owner=owner)
            old_image,old_uuid,new_uuid,dependents=selected_fstab(original,root,old_mount,new_mount)
            if action=='stage-pinned' and [old_uuid,new_uuid,old_image]!=arguments[5:]:
                raise ValueError('Fstab source or backing UUIDs changed since final data verification')
            proposed=render_fstab(original,root,old_mount,new_mount,candidate,old_uuid,new_uuid)
            if not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}',expected_uuid):raise ValueError('Invalid configured image UUID')
            identifier=secrets.token_hex(16)
            record={'version':1,'id':identifier,'uid':uid,'boot_id':boot_id(),'old_mount':old_mount,'new_mount':new_mount,
                    'root':root,'old_image':old_image,'candidate':candidate,'old_uuid':old_uuid,'new_uuid':new_uuid,
                    'image_uuid':expected_uuid,'dependents':dependents,'original_sha256':hashlib.sha256(original).hexdigest(),
                    'proposed_sha256':hashlib.sha256(proposed).hexdigest()}
            disconnected=action=='stage-disconnected-copy'
            if action=='stage-selected-copy':record.update(version=2,selection='explicit_copy')
            if disconnected:record.update(version=2,selection='disconnected_copy')
            if disconnected:check_backing_types(original,old_mount,new_mount,original_disconnected=True)
            else:check_backing_types(original,old_mount,new_mount)
            digest,images=(verify_disconnected_copy(record) if disconnected else
                           verify_selected_copy(record) if action=='stage-selected-copy' else verify_pair(record))
            journal=directory/identifier;create_directory(journal,owner,0o700)
            def publish_marker_and_recheck():
                atomic_publish(marker,encode_record({'version':1,'id':identifier}),0o644,owner,os.getegid())
                if boot_id()!=record['boot_id']:raise ValueError('Boot changed during switch')
                check_update_idle()
                if disconnected:
                    check_backing_types(original,old_mount,new_mount,original_disconnected=True)
                    devices=(switch_disconnected_mount(record),);paths=(candidate,);mounts=(new_mount,)
                else:
                    check_backing_types(original,old_mount,new_mount)
                    devices=switch_mounts(old_mount,new_mount,root,dependents,old_uuid,new_uuid)
                    paths=(old_image,candidate);mounts=(old_mount,new_mount)
                fresh=[]
                try:
                    for path,mount,device,expected in zip(paths,mounts,devices,images):
                        fd,info=open_switch_image(path,mount,device,uid);fresh.append((fd,info))
                        stable_file(fd,path,expected)
                    switch_loops([info for _,info in fresh])
                finally:
                    for fd,_ in fresh:os.close(fd)
            transaction_stage(journal,fstab,original,proposed,record,owner,precommit=publish_marker_and_recheck,reload_units=switch_reload)
            return {'result':'scheduled','id':identifier,'image_sha256':digest,
                    'selection':record.get('selection','identical_images'),
                    'next_step':'Reboot, then run owo storage switch finalize. Do not write either image before reboot.'}
        if arguments:raise ValueError('Unexpected switch arguments')
        if not pending:return {'result':'no_pending_switch'}
        journal=directory/pending['id'];check_owned_directory(journal,owner,0o700)
        record=trusted_record(journal/'record.json',uid,owner)
        if record['id']!=pending['id']:raise ValueError('Switch journal identity mismatch')
        if action=='status':
            current,_=read_regular(fstab,owner=owner)
            return {'result':'pending','id':record['id'],'origin_boot':record['boot_id'],'current_boot':boot_id(),
                    'fstab_state':'switched' if hashlib.sha256(current).hexdigest()==record['proposed_sha256'] else ('original' if hashlib.sha256(current).hexdigest()==record['original_sha256'] else 'changed'),
                    'old_mount':record['old_mount'],'new_mount':record['new_mount'],'candidate':record['candidate'],
                    'selection':record.get('selection','identical_images')}
        if action=='cancel':
            if boot_id()!=record['boot_id']:raise ValueError('Cannot cancel after reboot; selected image may contain new data')
            # Recheck the mounts and attached loops before restoring the old boot selection.
            if record.get('selection')=='disconnected_copy':
                new=switch_disconnected_mount(record);selections=((record['candidate'],record['new_mount'],new),)
            else:
                old,new=switch_mounts(record['old_mount'],record['new_mount'],record['root'],record['dependents'],record['old_uuid'],record['new_uuid'])
                selections=((record['old_image'],record['old_mount'],old),(record['candidate'],record['new_mount'],new))
            files=[]
            try:
                for path,mount,dev in selections:
                    files.append(open_switch_image(path,mount,dev,uid))
                switch_loops([info for _,info in files])
                result=transaction_cancel(journal,fstab,record,boot_id(),owner,reload_units=switch_reload)
            finally:
                for fd,_ in files:os.close(fd)
            os.unlink(marker);sync_directory(home)
            return {'result':'cancelled','fstab':result,'note':'Mounts were not changed; original backup retained in root-owned journal.'}
        if action=='finalize':
            if boot_id()==record['boot_id']:raise ValueError('Reboot before finalizing this switch')
            current,_=read_regular(fstab,owner=owner)
            if hashlib.sha256(current).hexdigest()!=record['proposed_sha256']:raise ValueError('Fstab differs from the selected switch; inspect before proceeding')
            verify_active(record)
            os.unlink(marker);sync_directory(home)
            return {'result':'finalized','active_image':record['candidate'],'note':'Original fstab backup retained in root-owned journal.'}
        raise ValueError('Unknown storage switch action')
    finally:os.close(lock)


if __name__=='__main__':
    import sys
    try:
        if len(sys.argv)<2:raise ValueError('Missing storage switch action')
        result=run_switch(sys.argv[1],sys.argv[2:]);print(json.dumps(result,indent=2))
    except (ValueError,OSError,subprocess.SubprocessError,UnicodeError,KeyError,TypeError) as exc:
        print('owo storage switch: '+str(exc),file=sys.stderr)
        print('If a switch is pending, inspect it with owo storage switch status; do not reboot or write either image until the state is understood.',file=sys.stderr)
        sys.exit(1)
