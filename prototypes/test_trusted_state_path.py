import os
import tempfile
import unittest
from pathlib import Path
from secure_update_state import open_trusted_directory,StateError
from secure_gate_journal import SecureJournal,initialize_for_test
from update_gate_journal import JournalError,REQUIRED
from update_coordinator_model import Coordinator


class TrustedPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='owo-trusted-path-')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.parts=['var','lib','owo-update']
        leaf=self.root.joinpath(*self.parts)
        leaf.mkdir(parents=True,mode=0o700)
        (self.root/'var').chmod(0o755); (self.root/'var/lib').chmod(0o755); leaf.chmod(0o700)
        self.root_fd=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY)
        self.addCleanup(os.close,self.root_fd)

    def open(self,parts=None,uid=None):
        return open_trusted_directory(self.root_fd,self.parts if parts is None else parts,
                                      os.getuid() if uid is None else uid)

    def test_verified_path_works_with_coordinator_fixture(self):
        leaf_fd=self.open()
        try: initialize_for_test(leaf_fd,os.getuid())
        finally: os.close(leaf_fd)
        with SecureJournal.open_beneath(self.root_fd,self.parts,os.getuid()) as journal:
            result=Coordinator(journal).prepare_and_start('test',{k:True for k in REQUIRED},lambda:0)
            self.assertEqual(result['phase'],'applying')
        with SecureJournal.open_beneath(self.root_fd,self.parts,os.getuid()) as journal:
            self.assertEqual(journal.status()['phase'],'blocked')

    def test_parent_and_final_permissions_are_checked(self):
        (self.root/'var/lib').chmod(0o775)
        with self.assertRaises(StateError): self.open()
        (self.root/'var/lib').chmod(0o755)
        self.root.joinpath(*self.parts).chmod(0o750)
        with self.assertRaises(StateError): self.open()
        with self.assertRaises(JournalError): SecureJournal.open_beneath(self.root_fd,self.parts,os.getuid())

    def test_symlink_component_is_refused(self):
        (self.root/'var/lib/alias').symlink_to('owo-update',target_is_directory=True)
        with self.assertRaises(StateError): self.open(['var','lib','alias'])

    def test_bad_components_and_missing_path_never_create_directories(self):
        for parts in ([],['..'],['var/lib'],[''],['/etc'],['var','..','lib'],['var','missing']):
            with self.subTest(parts=parts),self.assertRaises(StateError): self.open(parts)
        self.assertFalse((self.root/'var/missing').exists())

    def test_wrong_owner_is_refused(self):
        with self.assertRaises(StateError): self.open(uid=os.getuid()+1)


if __name__=='__main__': unittest.main()
