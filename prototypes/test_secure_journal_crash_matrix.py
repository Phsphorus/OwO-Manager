"""Real-process crash tests on temporary fixture directories only.

No RAUC, usermod, system services, or actual update commands are invoked.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from secure_gate_journal import SecureJournal,initialize_for_test


CHILD=r'''import os,sys
from pathlib import Path
import secure_update_state as storage
from secure_gate_journal import SecureJournal
from update_gate_journal import REQUIRED
from update_coordinator_model import Coordinator
root=Path(sys.argv[1]); kind=sys.argv[2]; at=int(sys.argv[3]); when=sys.argv[4]
original=getattr(storage.os,kind); count=0
def crash(*args,**kwargs):
 global count
 count+=1
 if count==at and when=='before': os._exit(89)
 result=original(*args,**kwargs)
 if count==at and when=='after': os._exit(89)
 return result
setattr(storage.os,kind,crash)
fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
with SecureJournal(fd,os.getuid()) as journal:
 def fake_handler():
  (root/'HANDLER_CALLED').write_text('unexpected')
  return 0
 Coordinator(journal).prepare_and_start('crash-test',{k:True for k in REQUIRED},fake_handler)
os._exit(0)
'''


class CrashMatrixTests(unittest.TestCase):
    def run_crash(self,kind,ordinal,when):
        with tempfile.TemporaryDirectory(prefix='owo-journal-crash-') as directory:
            root=Path(directory); fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            try:
                initialize_for_test(fd,os.getuid())
                child=subprocess.run([sys.executable,'-c',CHILD,directory,kind,str(ordinal),when],
                                     cwd=Path(__file__).parent,capture_output=True,text=True,timeout=10)
                self.assertEqual(child.returncode,89,child.stderr)
                self.assertFalse((root/'HANDLER_CALLED').exists())
                raw=json.loads((root/'gate.json').read_text())
                self.assertIn(raw['phase'],('idle','preparing','prepared','applying'))
                with SecureJournal(fd,os.getuid()) as reopened:
                    actual=reopened.status()['phase']
                    # Before the first durable state change, no side effect ran.
                    # All started transactions must be blocked on restart.
                    self.assertEqual(actual,'idle' if raw['phase']=='idle' else 'blocked')
            finally: os.close(fd)

    def test_crash_before_and_after_each_journal_fsync(self):
        for ordinal in range(1,7):
            for when in ('before','after'):
                with self.subTest(call=ordinal,when=when): self.run_crash('fsync',ordinal,when)

    def test_crash_before_and_after_each_atomic_replace(self):
        for ordinal in range(1,4):
            for when in ('before','after'):
                with self.subTest(call=ordinal,when=when): self.run_crash('replace',ordinal,when)


if __name__=='__main__': unittest.main()
