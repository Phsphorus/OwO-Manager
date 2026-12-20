"""Test-only journal with atomically stored event history; not an update gate.

The caller must supply a verified trusted directory descriptor. The event list
is not a tamper-proof audit log and does not establish real system evidence.
"""
import json
import os
import re
from secure_update_state import SecureState,StateError
from update_gate_journal import JournalError,MESSAGE,REQUIRED,TRANSITIONS

EVENT_PHASE={'initialized':'idle','started':'preparing','prepared':'prepared',
             'applying':'applying','staged':'awaiting_boot','verifying':'verifying',
             'completed':'complete','blocked':'blocked'}
PHASE_EVENT={v:k for k,v in EVENT_PHASE.items()}
ERROR_CODES={'checks_failed','operation_failed','handler_failed','handler_exception','staging_unknown','interrupted'}


def initialize_for_test(directory_fd,expected_uid):
    """Create a test fixture only. It is not trusted production provisioning."""
    try: state=SecureState(directory_fd,expected_uid)
    except (OSError,StateError) as exc: raise JournalError(MESSAGE+' Unsafe fixture directory') from exc
    try:
        state.lock()
        try: os.stat('gate.json',dir_fd=state.directory_fd,follow_symlinks=False)
        except FileNotFoundError: pass
        else: raise JournalError(MESSAGE+' Existing state cannot be replaced')
        initial={'version':2,'phase':'idle','transaction':'','error_code':'',
                 'events':[{'seq':1,'event':'initialized'}]}
        state.write((json.dumps(initial,sort_keys=True)+'\n').encode())
    except (OSError,StateError) as exc:
        raise JournalError(MESSAGE+' Fixture initialization failed') from exc
    finally: state.close()


class AuditJournal:
    def __init__(self,directory_fd,expected_uid):
        try: self.state=SecureState(directory_fd,expected_uid)
        except (OSError,StateError) as exc: raise JournalError(MESSAGE+' Unsafe state directory') from exc

    def __enter__(self):
        try:
            self.state.lock()
            value=self.status()
            if value['phase'] not in ('idle','blocked','complete'):
                self._append(value,'blocked','interrupted')
            return self
        except StateError as exc:
            self.state.close()
            raise JournalError(MESSAGE+' State lock unavailable') from exc
        except BaseException:
            self.state.close()
            raise

    def __exit__(self,exc_type,exc,tb): self.state.close()

    def status(self):
        def unique(pairs):
            result={}
            for key,value in pairs:
                if key in result: raise ValueError('duplicate key')
                result[key]=value
            return result
        try:
            value=json.loads(self.state.read(),object_pairs_hook=unique)
            if (not isinstance(value,dict) or set(value)!={'version','phase','transaction','error_code','events'} or
                    type(value['version']) is not int or value['version']!=2 or
                    not isinstance(value['phase'],str) or value['phase'] not in PHASE_EVENT or
                    not isinstance(value['transaction'],str) or not isinstance(value['error_code'],str)):
                raise ValueError('invalid state schema')
            events=value['events']
            if not isinstance(events,list) or not 1<=len(events)<=32: raise ValueError('invalid history length')
            previous=None
            for index,entry in enumerate(events):
                if (not isinstance(entry,dict) or set(entry)!={'seq','event'} or
                        type(entry['seq']) is not int or entry['seq']!=index+1 or
                        not isinstance(entry['event'],str) or entry['event'] not in EVENT_PHASE):
                    raise ValueError('invalid history entry')
                phase=EVENT_PHASE[entry['event']]
                if index==0:
                    if phase!='idle': raise ValueError('missing initialization')
                elif phase=='preparing':
                    if previous!='idle': raise ValueError('invalid transition')
                elif phase=='blocked':
                    if previous in ('idle','blocked','complete'): raise ValueError('invalid transition')
                elif TRANSITIONS.get(previous)!=phase:
                    raise ValueError('invalid transition')
                previous=phase
            if previous!=value['phase']: raise ValueError('state and history differ')
            if value['phase']=='idle':
                if value['transaction']!='' or value['error_code']!='': raise ValueError('invalid idle state')
            else:
                if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',value['transaction']):
                    raise ValueError('invalid transaction')
                if value['phase']=='blocked':
                    if value['error_code'] not in ERROR_CODES: raise ValueError('invalid error code')
                elif value['error_code']!='': raise ValueError('unexpected error code')
            return value
        except (StateError,ValueError,TypeError,KeyError,UnicodeError) as exc:
            raise JournalError(MESSAGE+' State or event history is missing or invalid') from exc

    def _append(self,value,phase,error_code=''):
        if len(value['events'])>=32: raise JournalError(MESSAGE+' Event capacity reached')
        value['phase']=phase; value['error_code']=error_code
        value['events'].append({'seq':len(value['events'])+1,'event':PHASE_EVENT[phase]})
        try: self.state.write((json.dumps(value,sort_keys=True)+'\n').encode())
        except (OSError,StateError,ValueError) as exc: raise JournalError(MESSAGE+' Cannot persist state and event') from exc
        return value

    def begin(self,transaction):
        if not isinstance(transaction,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',transaction):
            raise JournalError(MESSAGE+' Invalid transaction')
        value=self.status()
        if value['phase']!='idle': raise JournalError(MESSAGE+' Existing state requires inspection')
        value['transaction']=transaction
        self._append(value,'preparing')

    def advance(self,expected,target,checks=None):
        value=self.status()
        if value['phase']!=expected or TRANSITIONS.get(expected)!=target:
            raise JournalError(MESSAGE+' Invalid state transition')
        if target in ('prepared','complete') and (not isinstance(checks,dict) or
                any(checks.get(k) is not True for k in REQUIRED)):
            self._append(value,'blocked','checks_failed')
            raise JournalError(MESSAGE+' Required checks failed or are missing')
        return self._append(value,target)

    def block(self,reason):
        if not isinstance(reason,str) or not reason.strip() or len(reason)>1024:
            raise JournalError(MESSAGE+' Invalid error description')
        value=self.status()
        if value['phase'] in ('idle','blocked','complete'):
            raise JournalError(MESSAGE+' Terminal state cannot be changed')
        # Classify known test paths, never persist arbitrary exception strings.
        code='operation_failed'
        if reason=='Simulated stock handler failed; cleanup verification required': code='handler_failed'
        elif reason.startswith('Simulated stock handler raised '): code='handler_exception'
        elif reason=='Simulated update failed or its result is unknown; cleanup verification required': code='staging_unknown'
        return self._append(value,'blocked',code)
