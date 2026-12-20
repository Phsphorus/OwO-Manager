"""Experimental coordinator adapter over protected state; never install as a gate.

The supplied directory fd must come from a verified trusted ancestor chain.
No source of real authorization, boot identity, or update interception is wired.
"""
import json
import os
from secure_update_state import SecureState,StateError,open_trusted_directory
from update_gate_journal import JournalError,MESSAGE,PHASES,REQUIRED,TRANSITIONS


def initialize_for_test(directory_fd,expected_uid):
    """Create test fixture state only; cannot establish production trust."""
    try: state=SecureState(directory_fd,expected_uid)
    except (StateError,OSError) as exc: raise JournalError(MESSAGE+' Unsafe test directory') from exc
    try:
        state.lock()
        try: os.stat('gate.json',dir_fd=state.directory_fd,follow_symlinks=False)
        except FileNotFoundError: pass
        else: raise JournalError(MESSAGE+' Existing state must not be replaced')
        state.write(b'{"version":1,"phase":"idle","transaction":"","error":""}\n')
    except (StateError,OSError) as exc:
        raise JournalError(MESSAGE+' Cannot initialize test state') from exc
    finally: state.close()


class SecureJournal:
    def __init__(self,directory_fd,expected_uid):
        try: self.state=SecureState(directory_fd,expected_uid)
        except (OSError,StateError) as exc: raise JournalError(MESSAGE+' Unsafe state directory') from exc

    @classmethod
    def open_beneath(cls,root_fd,components,expected_uid):
        """Prototype path check; root fd and mount identity remain caller duties."""
        try: fd=open_trusted_directory(root_fd,components,expected_uid)
        except (OSError,StateError) as exc: raise JournalError(MESSAGE+' Unsafe state path') from exc
        try: return cls(fd,expected_uid)
        finally: os.close(fd)

    def __enter__(self):
        try:
            self.state.lock()
            if not self._exists(): raise JournalError(MESSAGE+' State missing; diagnosis required')
            current=self.status()
            if current['phase'] not in ('idle','blocked','complete'):
                current.update(phase='blocked',error='Interrupted transaction requires diagnosis')
                self._write(current)
            return self
        except StateError as exc:
            self.state.close()
            raise JournalError(MESSAGE+' State lock unavailable') from exc
        except BaseException:
            self.state.close()
            raise

    def __exit__(self,exc_type,exc,tb):
        self.state.close()

    def _exists(self):
        try:
            self.state._ready()
            os.stat('gate.json',dir_fd=self.state.directory_fd,follow_symlinks=False)
            return True
        except FileNotFoundError: return False
        except (OSError,StateError) as exc: raise JournalError(MESSAGE+' State unavailable') from exc

    def _write(self,record):
        try: self.state.write((json.dumps(record,sort_keys=True)+'\n').encode())
        except (OSError,StateError,ValueError) as exc: raise JournalError(MESSAGE+' Cannot persist state') from exc

    def status(self):
        def unique(pairs):
            result={}
            for key,value in pairs:
                if key in result: raise ValueError('duplicate key')
                result[key]=value
            return result
        try:
            value=json.loads(self.state.read(),object_pairs_hook=unique)
            if (not isinstance(value,dict) or set(value)!={'version','phase','transaction','error'} or
                type(value['version']) is not int or value['version']!=1 or
                not isinstance(value['phase'],str) or value['phase'] not in PHASES|{'idle'} or
                not isinstance(value['transaction'],str) or len(value['transaction'])>128 or
                (value['phase']=='idle' and value['transaction']!='') or
                (value['phase']!='idle' and not value['transaction'].strip()) or
                not isinstance(value['error'],str) or len(value['error'])>1024 or
                (value['phase']=='blocked' and not value['error']) or
                (value['phase']!='blocked' and value['error'])):
                raise ValueError('invalid schema')
            return value
        except (StateError,ValueError,TypeError,KeyError,UnicodeError) as exc:
            raise JournalError(MESSAGE+' State missing or invalid') from exc

    def begin(self,transaction):
        if not isinstance(transaction,str) or not transaction.strip() or len(transaction)>128:
            raise JournalError(MESSAGE+' Invalid transaction')
        if self.status()['phase']!='idle': raise JournalError(MESSAGE+' Existing state requires inspection')
        self._write({'version':1,'phase':'preparing','transaction':transaction,'error':''})

    def advance(self,expected,target,checks=None):
        state=self.status()
        if state['phase']!=expected or TRANSITIONS.get(expected)!=target:
            raise JournalError(MESSAGE+' Invalid state transition')
        if target in ('prepared','complete') and (not isinstance(checks,dict) or
                any(checks.get(k) is not True for k in REQUIRED)):
            state.update(phase='blocked',error='Required checks failed or are missing')
            self._write(state)
            raise JournalError(MESSAGE+' Required checks failed or are missing')
        state['phase']=target
        self._write(state)
        return state

    def block(self,reason):
        if not isinstance(reason,str) or not reason.strip() or len(reason)>1024:
            raise JournalError(MESSAGE+' Invalid error description')
        state=self.status()
        if state['phase'] in ('idle','blocked','complete'):
            raise JournalError(MESSAGE+' Terminal state cannot be changed')
        state.update(phase='blocked',error=reason)
        self._write(state)
        return state
