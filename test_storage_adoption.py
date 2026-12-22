import runpy
import os
import contextlib
import io
import sys
import shutil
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

class AdoptionDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.mount=Path(self.tmp.name)/'disk';self.mount.mkdir()
        st=self.mount.stat();self.row={'target':str(self.mount),'fsroot':'/', 'maj:min':f'{os.major(st.st_dev)}:{os.minor(st.st_dev)}'}
        self.ns=M['storage_adoption_discover'].__globals__
        self.patches=mock.patch.dict(self.ns,{'growth_mount':lambda *a,**k:dict(self.row),
            'settings':lambda:{'storage_uuid':'expected'},
            'replication_active_image_observation':lambda:{'status':'unavailable'},
            'adoption_probe_image':lambda path:{'status':'observed','filesystem':'ext4','uuid':'expected'}})
        self.patches.start();self.addCleanup(self.patches.stop)
    def test_discovers_and_flags_multiple_matches_without_following_symlinks(self):
        d=self.mount/'db'/'Software';d.mkdir(parents=True)
        (d/'Software.img').write_bytes(b'one');(self.mount/'other.IMG').write_bytes(b'two')
        (self.mount/'link.img').symlink_to(d/'Software.img');(self.mount/'external').symlink_to(d,target_is_directory=True)
        report=M['storage_adoption_discover'](str(self.mount))
        self.assertTrue(report['scan_complete']);self.assertEqual(report['selection'],'ambiguous')
        self.assertEqual(report['matching_images'],2)
        self.assertEqual({Path(x['path']).name for x in report['images']},{'Software.img','other.IMG'})
    def test_inaccessible_probe_makes_scan_incomplete(self):
        (self.mount/'broken.img').write_bytes(b'x')
        with mock.patch.dict(self.ns,{'adoption_probe_image':lambda path:{'status':'unavailable'}}):
            report=M['storage_adoption_discover'](str(self.mount))
        self.assertFalse(report['scan_complete']);self.assertEqual(report['selection'],'incomplete')
    def test_missing_mount_and_changed_mount_are_refused(self):
        self.row['target']='/other'
        with self.assertRaisesRegex(RuntimeError,'filesystem root'):M['storage_adoption_discover'](str(self.mount))
        self.row['target']=str(self.mount);rows=[dict(self.row),dict(self.row,**{'maj:min':'9:9'})]
        with mock.patch.dict(self.ns,{'growth_mount':mock.Mock(side_effect=rows)}):
            with self.assertRaisesRegex(RuntimeError,'changed during'):M['storage_adoption_discover'](str(self.mount))
    def test_directory_symlink_and_relative_path_are_refused(self):
        link=self.mount.parent/'link';link.symlink_to(self.mount,target_is_directory=True)
        for value in (str(link),'relative','/'):
            with self.subTest(value=value),self.assertRaises(RuntimeError):M['storage_adoption_discover'](value)
    def test_nested_mount_is_skipped_and_marks_scan_incomplete(self):
        nested=self.mount/'nested';nested.mkdir();(nested/'image.img').write_bytes(b'x')
        real=M['replication_fd_mount_id']
        def ids(fd):
            return 999999 if os.readlink('/proc/self/fd/'+str(fd))==str(nested) else real(fd)
        with mock.patch.dict(self.ns,{'replication_fd_mount_id':ids}):report=M['storage_adoption_discover'](str(self.mount))
        self.assertFalse(report['scan_complete']);self.assertEqual(report['images'],[])
    def test_probe_limit_is_reported_as_incomplete(self):
        for i in range(257):(self.mount/(str(i)+'.img')).write_bytes(b'x')
        report=M['storage_adoption_discover'](str(self.mount))
        self.assertFalse(report['scan_complete']);self.assertEqual(len(report['images']),256)
        self.assertEqual(report['limits_hit'],{'image_limit':1})
    def test_directory_queue_limit_is_reported_with_skipped_count(self):
        for name in ('a','b','c','d'):(self.mount/name).mkdir()
        with mock.patch.dict(self.ns,{'DISCOVERY_QUEUE_LIMIT':2}):report=M['storage_adoption_discover'](str(self.mount))
        self.assertFalse(report['scan_complete']);self.assertEqual(report['limits_hit'],{'directory_queue_limit':2})
    def test_breadth_first_finds_shallow_image_before_deep_tree_exhausts_limit(self):
        deep=self.mount/'large';deep.mkdir()
        for i in range(30):(deep/str(i)).write_bytes(b'x')
        image=self.mount/'Software.img';image.write_bytes(b'copy')
        report=M['storage_adoption_discover'](str(self.mount),max_entries=5)
        self.assertFalse(report['scan_complete']);self.assertEqual(report['entry_limit'],5)
        self.assertEqual(report['limits_hit'],{'entry_limit':1})
        self.assertEqual([x['path'] for x in report['images']],[str(image)])
        with self.assertRaisesRegex(RuntimeError,'entry limit'):M['storage_adoption_discover'](str(self.mount),max_entries=0)
    def test_active_image_relative_path_is_checked_before_budget_and_not_duplicated(self):
        for i in range(257):(self.mount/(str(i)+'.img')).write_bytes(b'x')
        folder=self.mount/'db'/'Software';folder.mkdir(parents=True)
        (folder/'Software.img').write_bytes(b'copy')
        active={'status':'observed','backing_mountpoint':'/original','backing_file':'/original/db/Software/Software.img'}
        with mock.patch.dict(self.ns,{'replication_active_image_observation':lambda:active}):
            report=M['storage_adoption_discover'](str(self.mount))
        self.assertEqual(report['priority_path'],'checked');self.assertFalse(report['scan_complete'])
        self.assertEqual(report['images'][0]['path'],str(folder/'Software.img'))
        self.assertEqual(sum(x['path']==str(folder/'Software.img') for x in report['images']),1)
    def test_search_scope_excludes_unrelated_directories(self):
        folder=self.mount/'db'/'Software';folder.mkdir(parents=True)
        (folder/'Software.img').write_bytes(b'copy');(self.mount/'unrelated.img').write_bytes(b'x')
        result=M['storage_adoption_discover'](str(self.mount),'db/Software')
        self.assertTrue(result['scan_complete']);self.assertEqual(result['scan_root'],str(folder))
        self.assertEqual([x['path'] for x in result['images']],[str(folder/'Software.img')])
        for bad in ('/absolute','../escape','db/../other','db//other'):
            with self.subTest(path=bad),self.assertRaisesRegex(RuntimeError,'normalized relative'):M['storage_adoption_discover'](str(self.mount),bad)
        (self.mount/'link').symlink_to(folder,target_is_directory=True)
        with self.assertRaises(RuntimeError):M['storage_adoption_discover'](str(self.mount),'link')
    def test_discovery_probes_a_real_partitioned_file_via_open_directory(self):
        if not shutil.which('blkid'):self.skipTest('blkid not installed')
        image=self.mount/'disk.img';data=bytearray(1048576)
        data[510:512]=b'\x55\xaa';data[450]=0x83
        data[454:458]=(1).to_bytes(4,'little');data[458:462]=(1000).to_bytes(4,'little');image.write_bytes(data)
        with mock.patch.dict(self.ns,{'adoption_probe_image':M['adoption_probe_image']}):
            report=M['storage_adoption_discover'](str(self.mount))
        self.assertTrue(report['scan_complete']);self.assertEqual(report['images'][0]['signature']['status'],'partitioned_image')
    def test_discovery_reads_ext4_signature_at_priority_path_with_real_blkid(self):
        if not shutil.which('blkid'):self.skipTest('blkid not installed')
        import uuid
        image_uuid='c58f708d-1f70-4436-9d4b-9f8eac4c1d84';folder=self.mount/'db'/'Software';folder.mkdir(parents=True)
        data=bytearray(1048576);data[1080:1082]=b'\x53\xef';data[1120:1124]=(64).to_bytes(4,'little')
        data[1128:1144]=uuid.UUID(image_uuid).bytes;(folder/'Software.img').write_bytes(data)
        active={'status':'observed','backing_mountpoint':'/old','backing_file':'/old/db/Software/Software.img'}
        with mock.patch.dict(self.ns,{'adoption_probe_image':M['adoption_probe_image'],
             'settings':lambda:{'storage_uuid':image_uuid},'replication_active_image_observation':lambda:active}):
            report=M['storage_adoption_discover'](str(self.mount),'db/Software')
        self.assertEqual(report['priority_path'],'checked');self.assertEqual(report['matching_images'],1)
        self.assertEqual(report['images'][0]['signature']['filesystem'],'ext4')
    def test_cli_calls_discovery(self):
        fn=mock.Mock(return_value={'selection':'no_match'})
        with mock.patch.dict(self.ns,{'storage_switch_guard':lambda:None,'storage_adoption_discover':fn}),mock.patch.object(sys,'argv',['owo','storage','adopt','discover',str(self.mount)]),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            M['main']()
        fn.assert_called_once_with(str(self.mount))
        fn.reset_mock()
        with mock.patch.dict(self.ns,{'storage_switch_guard':lambda:None,'storage_adoption_discover':fn}),mock.patch.object(sys,'argv',['owo','storage','adopt','discover',str(self.mount),'--under','db/Software']),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            M['main']()
        fn.assert_called_once_with(str(self.mount),'db/Software')
        fn.reset_mock()
        with mock.patch.dict(self.ns,{'storage_switch_guard':lambda:None,'storage_adoption_discover':fn}),mock.patch.object(sys,'argv',['owo','storage','adopt','discover',str(self.mount),'--max-entries','1000000','--under','db/Software']),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            M['main']()
        fn.assert_called_once_with(str(self.mount),'db/Software',1000000)

class AdoptionProbeTests(unittest.TestCase):
    def test_real_partition_table_is_not_reported_as_probe_failure(self):
        if not shutil.which('blkid'):self.skipTest('blkid not installed')
        with tempfile.TemporaryDirectory() as d:
            image=Path(d)/'disk.img';data=bytearray(1048576)
            data[510:512]=b'\x55\xaa';data[450]=0x83
            data[454:458]=(1).to_bytes(4,'little');data[458:462]=(1000).to_bytes(4,'little')
            image.write_bytes(data);result=M['adoption_probe_image'](str(image))
            self.assertEqual(result['status'],'partitioned_image');self.assertEqual(result['partition_table'],'dos')

if __name__=='__main__':unittest.main()
