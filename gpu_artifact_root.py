#!/usr/bin/python3
"""Inspect approved NVIDIA artifacts and journal explicitly delegated maintenance."""
import hashlib
import fcntl
import secrets
import tempfile
import time
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path


def secure(path,root,owner,regular=False):
    resolved=Path(path).resolve(strict=True)
    if resolved!=root and root not in resolved.parents:raise ValueError('Runtime artifact escapes its approved directory')
    for item in (resolved,*resolved.parents):
        info=item.stat()
        if item==resolved and regular:
            if not stat.S_ISREG(info.st_mode):raise ValueError('Runtime artifact is not regular')
        elif not stat.S_ISDIR(info.st_mode):raise ValueError('Unsafe runtime directory')
        if info.st_uid!=owner or info.st_mode&0o022:raise ValueError('Runtime path is not protected by its trusted owner')
        if item==root:break
    return resolved


def digest(path):
    before=path.stat()
    with path.open('rb') as stream:value=hashlib.file_digest(stream,'sha256').hexdigest()
    after=path.stat()
    if (before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns):
        raise ValueError('Runtime file changed during verification')
    return value


def module_info(path):
    entry=Path('/usr/bin/modinfo');program=entry.resolve(strict=True)
    if entry.lstat().st_uid!=0:raise ValueError('Unsafe modinfo entry point')
    for item in (program,*program.parents,*entry.parents):
        info=item.stat()
        if info.st_uid!=0 or info.st_mode&0o022:raise ValueError('Unsafe modinfo executable')
    return {field:subprocess.run([str(entry),'-F',field,str(path)],check=True,capture_output=True,text=True,timeout=30).stdout.strip()
            for field in ('vermagic','version')}


def inspect_runtime(runtime=Path('/home/.nvidia-runtime'),kernel=None,owner=0,probe=module_info):
    runtime=Path(runtime)
    if runtime.resolve(strict=True)!=runtime:raise ValueError('Runtime root is symlinked')
    secure(runtime,runtime,owner)
    if owner==0:
        for parent in runtime.parents:
            info=parent.stat()
            if info.st_uid!=0 or info.st_mode&0o022:raise ValueError('Runtime parent directory is unsafe')
    kernel=os.uname().release if kernel is None else kernel
    if not re.fullmatch(r'[A-Za-z0-9_.+-]{1,160}',kernel):raise ValueError('Invalid kernel release')
    candidate=runtime/'candidates'/kernel/'rethunk'
    if os.path.lexists(candidate/'approved'):
        if candidate.resolve(strict=True)!=candidate:raise ValueError('Approved runtime candidate is symlinked')
        secure(candidate,runtime,owner)
        secure(candidate/'approved',candidate,owner,regular=True)
        selected=candidate;manifests=('SHA256SUMS','LOADER.sha256');approval='kernel-specific-approved-candidate'
    else:
        recorded=secure(runtime/'kernel-version',runtime,owner,regular=True)
        if recorded.read_text().strip()!=kernel:raise ValueError('No approved runtime artifact for the current kernel')
        selected=runtime;manifests=('runtime.sha256',);approval='original-kernel-runtime'
    files={};manifest_digests={}
    for name in manifests:
        manifest=secure(selected/name,selected,owner,regular=True)
        if manifest.stat().st_size>1024*1024:raise ValueError('Runtime manifest exceeds inspection limit')
        manifest_digests[name]=digest(manifest)
        for line in manifest.read_text().splitlines():
            match=re.fullmatch(r'([a-f0-9]{64}) [ *](.+)',line)
            if not match:raise ValueError('Invalid runtime SHA-256 entry')
            expected,relative=match.groups();parts=Path(relative).parts
            if not parts or Path(relative).is_absolute() or '..' in parts or any(not c.isprintable() for c in relative):
                raise ValueError('Unsafe runtime manifest path')
            path=secure(selected/relative,selected,owner,regular=True)
            if digest(path)!=expected:raise ValueError('Runtime SHA-256 mismatch: '+relative)
            files[relative]={'sha256':expected,'resolved':str(path)}
        if digest(manifest)!=manifest_digests[name]:raise ValueError('Runtime integrity manifest changed during inspection')
    modules={}
    for relative,info in files.items():
        match=re.fullmatch(r'(nvidia(?:-uvm|_uvm)?)\.ko(?:\.(?:zst|xz|gz))?',Path(relative).name)
        if not match:continue
        key=match.group(1).replace('_','-')
        if key in modules:raise ValueError('Ambiguous NVIDIA kernel module')
        metadata=probe(Path(info['resolved']));magic=metadata.get('vermagic','').split()
        if not magic or magic[0]!=kernel:raise ValueError('Module vermagic differs from the running kernel')
        modules[key]={**metadata,'sha256':info['sha256'],'path':info['resolved']}
    if set(modules)!={'nvidia','nvidia-uvm'} or not modules['nvidia']['version'] or modules['nvidia']['version']!=modules['nvidia-uvm']['version']:
        raise ValueError('Missing or inconsistent approved NVIDIA kernel modules')
    return {'status':'verified','kernel':kernel,'selection':approval,'runtime':str(runtime),'candidate':str(selected),
            'manifest_sha256':manifest_digests,'verified_files':len(files),'modules':modules,
            'provenance':'Existing root-owned approval and integrity manifests; publisher authenticity is independently unverified.'}


MAINTENANCE_INPUTS=('maintain.sh','SHA256SUMS','source.tar.gz','rethunk.patch','boot-select.sh','loader.template','cuda-test.py')
MAINTENANCE_STATE=Path('/home/.owo-gpu-state')
MAINTENANCE_UNIT=Path('/etc/systemd/system/nvidia-auto.service')


def trusted_program(path):
    path=Path(path)
    resolved=secure(path,Path('/usr/bin'),0,regular=True)
    for parent in resolved.parents:
        info=parent.stat()
        if info.st_uid!=0 or info.st_mode&0o022:raise ValueError('Unsafe system program parent')
    return str(resolved)


def service_properties(unit):
    result=subprocess.run([trusted_program('/usr/bin/systemctl'),'show',unit,
                           '-p','Id,LoadState,ActiveState,SubState,Result,FragmentPath,DropInPaths,ExecStart,User,Group,Type,NeedDaemonReload,ExecCondition,ExecStartPre,ExecStartPost,ExecStop,ExecStopPost,EnvironmentFiles'],
                          check=True,capture_output=True,text=True,timeout=30)
    return dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)


def inspect_maintenance(runtime=Path('/home/.nvidia-runtime'),unit=MAINTENANCE_UNIT,owner=0,service_probe=service_properties):
    runtime=Path(runtime);unit=Path(unit);auto=runtime/'auto'
    if runtime.resolve(strict=True)!=runtime or auto.resolve(strict=True)!=auto or unit.resolve(strict=True)!=unit:
        raise ValueError('Symlinked NVIDIA maintenance path')
    secure(auto,runtime,owner);secure(unit,unit.parent,owner,regular=True)
    if owner==0:
        for directory in (*runtime.parents,*unit.parents):
            info=directory.stat()
            if info.st_uid!=owner or info.st_mode&0o022:raise ValueError('Unsafe maintenance parent directory')
    files={}
    for name in MAINTENANCE_INPUTS:
        path=secure(auto/name,auto,owner,regular=True)
        if path!=auto/name or path.stat().st_size>(1024**3 if name=='source.tar.gz' else 1024**2):
            raise ValueError('Unsafe NVIDIA maintenance input: '+name)
        files[name]=digest(path)
    manifest=auto/'SHA256SUMS';declared={}
    for line in manifest.read_text().splitlines():
        match=re.fullmatch(r'([a-f0-9]{64}) [ *](source\.tar\.gz|rethunk\.patch)',line)
        if not match or match[2] in declared:raise ValueError('Invalid maintenance source integrity manifest')
        declared[match[2]]=match[1]
    if set(declared)!={'source.tar.gz','rethunk.patch'} or any(files[name]!=expected for name,expected in declared.items()):
        raise ValueError('NVIDIA maintenance source integrity mismatch')
    if digest(manifest)!=files['SHA256SUMS']:raise ValueError('Maintenance source manifest changed')
    service=service_probe('nvidia-auto.service')
    executable=str(auto/'maintain.sh')
    command=service.get('ExecStart','')
    if (service.get('Id')!='nvidia-auto.service' or service.get('LoadState')!='loaded' or service.get('Type')!='oneshot' or
            service.get('FragmentPath')!=str(unit) or service.get('NeedDaemonReload')=='yes' or
            any(service.get(field) for field in ('DropInPaths','ExecCondition','ExecStartPre','ExecStartPost','ExecStop','ExecStopPost','EnvironmentFiles')) or service.get('User') not in ('','root',None) or
            service.get('Group') not in ('','root',None) or 'path='+executable+' ;' not in command or
            'argv[]='+executable+' ;' not in command or command.count('path=')!=1):
        raise ValueError('Existing maintenance service differs from the supported root-owned definition')
    identity={'runtime':str(runtime),'unit':str(unit),'unit_sha256':digest(unit),'inputs_sha256':files,
              'provenance':'Existing administrator-owned source manifest and service. Publisher authenticity is independently unverified.'}
    fingerprint=hashlib.sha256(json.dumps(identity,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return {'identity':identity,'fingerprint':fingerprint,'service':service,'kernel':os.uname().release}


def state_directory(path,owner=0,create=False):
    path=Path(path)
    if create:path.mkdir(mode=0o700,exist_ok=True)
    if not os.path.lexists(path):return None
    if path.resolve(strict=True)!=path or not path.is_dir():raise ValueError('Unsafe GPU maintenance state directory')
    info=path.stat()
    if info.st_uid!=owner or stat.S_IMODE(info.st_mode)!=0o700:raise ValueError('GPU maintenance state is not owner-protected')
    parent=path.parent.stat()
    if parent.st_uid!=owner or parent.st_mode&0o022:raise ValueError('Unsafe GPU maintenance state parent')
    return path


def read_state(path,owner=0):
    if not os.path.lexists(path):return None
    path=Path(path);info=path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=owner or stat.S_IMODE(info.st_mode)!=0o600 or info.st_nlink!=1 or info.st_size>1024**2:
        raise ValueError('Unsafe GPU maintenance journal')
    data=json.loads(path.read_text())
    if not isinstance(data,dict) or data.get('schema')!=1:raise ValueError('Invalid GPU maintenance journal')
    return data


def publish_state(path,record,owner=0,replace=False):
    path=Path(path);state_directory(path.parent,owner)
    if replace:read_state(path,owner)
    fd,temp=tempfile.mkstemp(prefix='.gpu-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as stream:
            os.fchmod(stream.fileno(),0o600);json.dump(record,stream,sort_keys=True);stream.write('\n');stream.flush();os.fsync(stream.fileno())
        if replace:os.replace(temp,path)
        else:os.link(temp,path,follow_symlinks=False)
        directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(directory)
        finally:os.close(directory)
    finally:
        if os.path.lexists(temp):os.unlink(temp)


def maintenance_approval(plan,state=MAINTENANCE_STATE,owner=0,create=False):
    fingerprint=plan['fingerprint']
    if not re.fullmatch(r'[a-f0-9]{64}',fingerprint):raise ValueError('Invalid maintenance fingerprint')
    directory=state_directory(state,owner,create)
    if directory is None:return None
    path=directory/('approval-'+fingerprint+'.json')
    record=read_state(path,owner)
    if record:
        if record.get('fingerprint')!=fingerprint or record.get('identity')!=plan['identity']:
            raise ValueError('Maintenance approval differs from current inspected inputs')
        return record
    if not create:return None
    record={'schema':1,'fingerprint':fingerprint,'identity':plan['identity'],'approved_at':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())}
    publish_state(path,record,owner)
    return record


def maintenance_candidate(plan):
    runtime=Path(plan['identity']['runtime']);kernel=plan['kernel']
    if not re.fullmatch(r'[A-Za-z0-9_.+-]{1,160}',kernel):raise ValueError('Invalid current kernel')
    directory=runtime/'candidates'/kernel;candidate=directory/'rethunk'
    if os.path.lexists(directory/'trial-attempted'):return {'status':'quarantined','path':str(candidate)}
    if os.path.lexists(candidate/'approved'):
        try:return {'status':'verified','artifact':inspect_runtime(runtime,kernel)}
        except (OSError,ValueError,KeyError,subprocess.SubprocessError) as exc:return {'status':'invalid-approved','detail':str(exc)[:600],'path':str(candidate)}
    if os.path.lexists(candidate):
        if candidate.resolve(strict=True)!=candidate:raise ValueError('Unsafe unapproved candidate path')
        secure(candidate,runtime,0)
        return {'status':'unapproved-retained','path':str(candidate)}
    recorded=runtime/'kernel-version'
    if os.path.lexists(recorded) and secure(recorded,runtime,0,regular=True).read_text().strip()==kernel:
        try:return {'status':'verified','artifact':inspect_runtime(runtime,kernel)}
        except (OSError,ValueError,KeyError,subprocess.SubprocessError) as exc:return {'status':'invalid-approved','detail':str(exc)[:600],'path':str(runtime)}
    return {'status':'missing','path':str(candidate)}


def maintenance_status(plan,state=MAINTENANCE_STATE,owner=0,candidate_probe=maintenance_candidate):
    directory=state_directory(state,owner)
    last=read_state(directory/'current.json',owner) if directory else None
    return {**plan,'approval':maintenance_approval(plan,state,owner),'last_request':last,'candidate':candidate_probe(plan),
            'logs':'journalctl -u nvidia-auto.service -u nvidia-compute.service'}


def require_update_idle():
    if os.path.lexists('/run/rauc/active-timers'):raise ValueError('SteamOS update timer recovery is pending')
    result=subprocess.run([trusted_program('/usr/bin/busctl'),'--system','--no-pager','get-property',
                           'de.pengutronix.rauc','/','de.pengutronix.rauc.Installer','Operation'],
                          capture_output=True,timeout=15,check=True)
    if not re.fullmatch(rb'\s*s\s+"idle"\s*',result.stdout):raise ValueError('SteamOS update operation is not idle')


def start_service():
    require_update_idle()
    if Path('/sys/module/nvidia').exists() or Path('/sys/module/nouveau').exists():
        raise ValueError('A GPU kernel driver is already loaded; refusing replacement while workloads may be active')
    subprocess.run([trusted_program('/usr/bin/systemctl'),'start','--no-block','nvidia-auto.service'],
                   stdin=subprocess.DEVNULL,check=True,timeout=30)


def request_maintenance(plan,state=MAINTENANCE_STATE,owner=0,candidate_probe=maintenance_candidate,start=start_service):
    directory=state_directory(state,owner)
    if directory is None or not maintenance_approval(plan,state,owner):raise ValueError('Current maintenance inputs require explicit approval')
    lock=os.open(directory/'lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
    try:
        info=os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=owner or info.st_nlink!=1 or stat.S_IMODE(info.st_mode)!=0o600:
            raise ValueError('Unsafe GPU maintenance lock')
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        status=maintenance_status(plan,state,owner,candidate_probe)
        candidate=status['candidate']['status']
        if candidate=='verified':raise ValueError('Current kernel already has an approved candidate; use GPU runtime recovery')
        if candidate in ('quarantined','invalid-approved'):raise ValueError('Candidate requires administrator review; automatic rebuild refused')
        if status['service'].get('ActiveState') in ('active','activating','reloading'):return {**status,'request':'already-running'}
        last=status['last_request']
        if last and last.get('kernel')==plan['kernel'] and last.get('fingerprint')==plan['fingerprint'] and last.get('phase') in ('requested','submitted'):
            record=dict(last);record['attempts']=record.get('attempts',1)+1;record['phase']='requested'
        else:
            record={'schema':1,'id':secrets.token_hex(16),'kernel':plan['kernel'],'fingerprint':plan['fingerprint'],
                    'phase':'requested','attempts':1,'created':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())}
        if not re.fullmatch(r'[a-f0-9]{32}',record['id']):raise ValueError('Invalid maintenance transaction ID')
        journal=directory/('run-'+record['id']+'.json')
        publish_state(journal,record,owner,replace=journal.exists())
        publish_state(directory/'current.json',record,owner,replace=(directory/'current.json').exists())
        start()
        record['phase']='submitted';publish_state(journal,record,owner,replace=True)
        publish_state(directory/'current.json',record,owner,replace=True)
        return {**status,'last_request':record,'request':'submitted'}
    finally:os.close(lock)


if __name__=='__main__':
    try:
        if os.geteuid()!=0:raise ValueError('Run through OwO sudo artifact inspection')
        args=sys.argv[1:]
        if not args:result=inspect_runtime()
        elif args in (['maintenance-plan'],['maintenance-status']):
            result=maintenance_status(inspect_maintenance())
        elif len(args)==2 and args[0] in ('maintenance-approve','maintenance-run'):
            plan=inspect_maintenance()
            if plan['fingerprint']!=args[1]:raise ValueError('NVIDIA maintenance inputs changed after review')
            if args[0]=='maintenance-approve':result={'approval':maintenance_approval(plan,create=True),'fingerprint':plan['fingerprint']}
            else:result=request_maintenance(plan)
        else:raise ValueError('Unknown NVIDIA artifact operation')
        print(json.dumps(result,indent=2))
    except (ValueError,OSError,KeyError,subprocess.SubprocessError) as exc:
        print('NVIDIA artifact operation failed: '+str(exc)[:800],file=sys.stderr);sys.exit(1)
