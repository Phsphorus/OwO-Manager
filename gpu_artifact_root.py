#!/usr/bin/python3
"""Read-only inspection of an existing approved NVIDIA compute runtime."""
import hashlib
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
    program=Path('/usr/bin/modinfo').resolve(strict=True)
    for item in (program,*program.parents):
        info=item.stat()
        if info.st_uid!=0 or info.st_mode&0o022:raise ValueError('Unsafe modinfo executable')
    return {field:subprocess.run([str(program),'-F',field,str(path)],check=True,capture_output=True,text=True,timeout=30).stdout.strip()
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


if __name__=='__main__':
    try:
        if os.geteuid()!=0 or len(sys.argv)!=1:raise ValueError('Run through OwO sudo artifact inspection')
        print(json.dumps(inspect_runtime(),indent=2))
    except (ValueError,OSError,KeyError,subprocess.SubprocessError) as exc:
        print('NVIDIA artifact verification failed: '+str(exc)[:800],file=sys.stderr);sys.exit(1)
