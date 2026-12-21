import runpy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_adoption_test')

class AdoptionInspectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.mount=Path(self.tmp.name)/'raid';self.mount.mkdir()
        self.candidate=self.mount/'existing';self.candidate.mkdir()
        self.row={'target':str(self.mount),'source':'/dev/md0','uuid':'raid-fs',
                  'fstype':'ext4','maj:min':'9:0','options':'rw','fsroot':'/'}
        self.ns=M['storage_adoption_inspect'].__globals__
        self.patch=mock.patch.dict(self.ns,{'growth_mount':lambda path:dict(self.row),
            'settings':lambda:{'storage_uuid':'old-inner'},
            'replication_active_image_observation':lambda:{'status':'unavailable'}})
        self.patch.start();self.addCleanup(self.patch.stop)

    def test_raid_directory_is_inspected_without_adoption_or_writes(self):
        result=M['storage_adoption_inspect'](str(self.candidate))
        self.assertEqual(result['backing_mount']['source'],'/dev/md0')
        self.assertEqual(result['kind'],'directory')
        self.assertFalse(result['adopted']);self.assertFalse(result['usable_as_offload'])
        self.assertEqual(list(self.candidate.iterdir()),[])

    def test_image_file_and_read_only_mount(self):
        image=self.candidate/'Software.img';image.write_bytes(b'test')
        self.row.update(options='ro',fstype='ntfs3')
        result=M['storage_adoption_inspect'](str(image))
        self.assertEqual(result['size_bytes'],4);self.assertEqual(result['kind'],'file')
        self.assertEqual(result['backing_mount']['mode'],'ro')
        self.assertFalse(result['usable_as_offload'])

    def test_invalid_and_symlink_paths_denied(self):
        alias=self.mount/'alias';alias.symlink_to(self.candidate)
        for path in (str(alias),'relative','/',str(self.mount)+'/../raid'):
            with self.subTest(path=path), self.assertRaises(RuntimeError): M['storage_adoption_inspect'](path)

    def test_ambiguous_mount_denied_without_changing_files(self):
        for key,value in [('target','/'),('maj:min','bad'),('options','ro,rw')]:
            row=self.row.copy();row[key]=value
            with self.subTest(key=key),mock.patch.dict(self.ns,{'growth_mount':lambda path:row}):
                with self.assertRaises(RuntimeError): M['storage_adoption_inspect'](str(self.candidate))
        self.assertEqual(list(self.candidate.iterdir()),[])

    def test_unknown_uuid_and_subvolume_are_diagnostic(self):
        self.row.update(uuid=None,fsroot='/subvolume',fstype='btrfs')
        result=M['storage_adoption_inspect'](str(self.candidate))
        self.assertIsNone(result['backing_mount']['uuid'])
        self.assertEqual(result['backing_mount']['filesystem_root'],'/subvolume')
        self.assertFalse(result['adopted'])

    def test_pending_replication_requires_attention(self):
        recovery={'growth':{'status':'not_present'},'transactions':{'status':'not_present'},
                  'replication_jobs':{'status':'observed','unresolved':[{'id':'b'*16,'state':'running'}]}}
        with mock.patch.dict(self.ns,{'adoption_host_recovery_inventory':lambda:recovery}):
            result=M['storage_adoption_inspect'](str(self.candidate))
        self.assertEqual(result['recovery_assessment'],'attention_required')
        self.assertFalse(result['usable_as_offload'])

if __name__=='__main__':unittest.main()
