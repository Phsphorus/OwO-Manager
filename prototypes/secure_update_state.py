"""Test-only secure state primitives; not installed or wired to the updater.

The caller must obtain a trusted directory fd using a verified ancestor chain.
A fresh process must run interrupted-transaction recovery before trusting state.
"""
import fcntl
import os
import secrets
import stat


class StateError(RuntimeError):
    pass


def open_trusted_directory(root_fd,components,expected_uid):
    """Open existing directories beneath a caller-supplied trusted root fd.

    This does not verify mount identity or protect against privileged actors.
    No directory is created. The caller must close the returned fd.
    """
    if (type(expected_uid) is not int or expected_uid<0 or
            not isinstance(components,(list,tuple)) or not 1<=len(components)<=64):
        raise StateError('Invalid state path')
    for part in components:
        if (not isinstance(part,str) or not part or part in ('.','..') or
                '/' in part or '\x00' in part or len(os.fsencode(part))>255):
            raise StateError('Invalid state path component')
    def validate(fd,final=False):
        info=os.fstat(fd); mode=stat.S_IMODE(info.st_mode)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid!=expected_uid or info.st_nlink==0 or
                mode & 0o7022 or (final and mode!=0o700)):
            raise StateError('Unsafe state path ownership or permissions')
        return info
    current=None
    try:
        current=os.dup(root_fd)
        validate(current)
        for index,part in enumerate(components):
            named=os.stat(part,dir_fd=current,follow_symlinks=False)
            fd=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=current)
            try:
                opened=validate(fd,final=index==len(components)-1)
                if (named.st_dev,named.st_ino)!=(opened.st_dev,opened.st_ino):
                    raise StateError('State path changed while opening')
            except BaseException:
                os.close(fd)
                raise
            os.close(current); current=fd
        result=current; current=None
        return result
    except OSError as exc:
        raise StateError('State path is unavailable or unsafe') from exc
    finally:
        if current is not None: os.close(current)


class SecureState:
    def __init__(self, directory_fd, expected_uid):
        if type(expected_uid) is not int or expected_uid<0:
            raise StateError('Invalid expected owner')
        self.directory_fd=os.dup(directory_fd)
        self.expected_uid=expected_uid
        self.lock_fd=None
        self.owner_pid=None
        self.poisoned=False
        try:
            self._check_directory()
        except BaseException:
            os.close(self.directory_fd)
            self.directory_fd=None
            raise

    def _check_directory(self):
        if self.directory_fd is None: raise StateError('State directory is closed')
        info=os.fstat(self.directory_fd)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid!=self.expected_uid or
                stat.S_IMODE(info.st_mode)!=0o700 or info.st_nlink==0):
            raise StateError('State directory ownership or permissions are unsafe')

    def _check_file(self, fd):
        info=os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=self.expected_uid or
                stat.S_IMODE(info.st_mode)!=0o600 or info.st_nlink!=1):
            raise StateError('State file ownership or permissions are unsafe')
        return info

    def _check_lock_identity(self, fd):
        locked=self._check_file(fd)
        try:
            named=os.stat('session.lock',dir_fd=self.directory_fd,follow_symlinks=False)
        except OSError as exc:
            raise StateError('State lock path is unavailable') from exc
        if (not stat.S_ISREG(named.st_mode) or named.st_uid!=self.expected_uid or
                stat.S_IMODE(named.st_mode)!=0o600 or named.st_nlink!=1 or
                (named.st_dev,named.st_ino)!=(locked.st_dev,locked.st_ino)):
            raise StateError('State lock path has changed')

    def lock(self):
        self._check_directory()
        if self.lock_fd is not None: raise StateError('State already locked')
        flags=os.O_RDWR|os.O_CREAT|os.O_CLOEXEC|os.O_NOFOLLOW|os.O_NONBLOCK
        fd=None
        try:
            fd=os.open('session.lock',flags,0o600,dir_fd=self.directory_fd)
            self._check_file(fd)
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self._check_lock_identity(fd)
            self.lock_fd=fd
            self.owner_pid=os.getpid()
            fd=None
        except OSError as exc:
            raise StateError('State lock unavailable') from exc
        finally:
            if fd is not None: os.close(fd)

    def _ready(self):
        self._check_directory()
        if self.poisoned: raise StateError('A prior state write failed; recovery required')
        if self.lock_fd is None or self.owner_pid!=os.getpid():
            raise StateError('State lock not held by this process')
        self._check_lock_identity(self.lock_fd)

    def read(self):
        self._ready()
        try:
            fd=os.open('gate.json',os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW|os.O_NONBLOCK,
                       dir_fd=self.directory_fd)
            with os.fdopen(fd,'rb') as f:
                before=self._check_file(f.fileno())
                data=f.read(65537)
                after=self._check_file(f.fileno())
            if (len(data)>65536 or len(data)!=before.st_size or
                (before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=
                (after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns)):
                raise StateError('State changed during read or is too large')
            return data
        except OSError as exc:
            raise StateError('State is unavailable') from exc

    def write(self,data):
        self._ready()
        if not isinstance(data,bytes) or len(data)>65536:
            raise StateError('Invalid state data')
        temp=None
        fd=None
        try:
            try:
                old=os.open('gate.json',os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW|os.O_NONBLOCK,
                            dir_fd=self.directory_fd)
            except FileNotFoundError:
                pass
            else:
                try: self._check_file(old)
                finally: os.close(old)
            temp='.gate-'+secrets.token_hex(16)
            fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_CLOEXEC|os.O_NOFOLLOW,
                       0o600,dir_fd=self.directory_fd)
            os.fchmod(fd,0o600)
            self._check_file(fd)
            remaining=memoryview(data)
            while remaining:
                count=os.write(fd,remaining)
                if count<=0: raise OSError('short state write')
                remaining=remaining[count:]
            os.fsync(fd)
            os.close(fd); fd=None
            os.replace(temp,'gate.json',src_dir_fd=self.directory_fd,dst_dir_fd=self.directory_fd)
            temp=None
            os.fsync(self.directory_fd)
        except (OSError,StateError) as exc:
            self.poisoned=True
            raise StateError('State write failed; recovery required') from exc
        finally:
            if fd is not None: os.close(fd)
            if temp is not None:
                try: os.unlink(temp,dir_fd=self.directory_fd)
                except OSError: pass

    def close(self):
        if self.lock_fd is not None:
            os.close(self.lock_fd); self.lock_fd=None; self.owner_pid=None
        if self.directory_fd is not None:
            os.close(self.directory_fd); self.directory_fd=None
