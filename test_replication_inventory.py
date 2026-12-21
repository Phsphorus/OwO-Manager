import contextlib
import io
import json
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='owo_replication_test')

class ReplicationInventoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.a=Path(self.tmp.name)/'a'; self.b=Path(self.tmp.name)/'b'
        self.a.mkdir(); self.b.mkdir()
        def mounted(path,exact=False):
            if str(path)==str(self.a): return {'target':str(self.a),'uuid':'uuid-a','maj:min':'8:1','options':'rw,nosuid','fsroot':'/','fstype':'ntfs3','source':'/dev/a'}
            if str(path)==str(self.b): return {'target':str(self.b),'uuid':'uuid-b','maj:min':'8:2','options':'ro,nosuid','fsroot':'/','fstype':'ntfs3','source':'/dev/b'}
            raise subprocess.CalledProcessError(1,'findmnt')
        self.mounted=mock.Mock(side_effect=mounted)
        self.p=mock.patch.dict(M['replication_mount_observation'].__globals__,{'growth_mount':self.mounted})
        self.p.start(); self.addCleanup(self.p.stop)
        self.func=M['replication_inspect']
        self.image=mock.patch.dict(self.func.__globals__,{'replication_active_image_observation':lambda:{'status':'observed','backing_uuid':'uuid-a','backing_mountpoint':str(self.a)}})
        self.image.start(); self.addCleanup(self.image.stop)

    def test_inventory_is_read_only_and_never_claims_ready(self):
        result=self.func(str(self.a),str(self.b))
        self.assertEqual(result['source']['mode'],'rw')
        self.assertEqual(result['replica']['mode'],'ro')
        self.assertFalse(result['replication_ready'])
        self.assertFalse(result['failover_ready'])
        self.assertEqual(result['observations'],[])
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).iterdir()),['a','b'])

    def test_same_filesystem_is_denied(self):
        with self.assertRaisesRegex(RuntimeError,'distinct'): self.func(str(self.a),str(self.a))
        with mock.patch.dict(self.func.__globals__,{'replication_mount_observation':lambda p:{'uuid':p,'device':'8:1','mode':'rw'}}):
            with self.assertRaisesRegex(RuntimeError,'distinct'): self.func('a','b')

    def test_unmounted_and_symlink_roots_are_denied(self):
        alias=Path(self.tmp.name)/'alias'; alias.symlink_to(self.a)
        for path in (str(alias),str(self.tmp.name),str(self.a)+'/../a','/'):
            with self.subTest(path=path), self.assertRaises(RuntimeError): M['replication_mount_observation'](path)

    def test_unknown_or_bind_identity_denied(self):
        base={'target':str(self.a),'uuid':'uuid-a','maj:min':'8:1','options':'rw','fsroot':'/','fstype':'ntfs3'}
        for key,value in [('uuid',None),('maj:min',''),('options','rw,ro'),('fsroot','/dir'),('target','/')]:
            row=dict(base);row[key]=value
            with self.subTest(key=key),mock.patch.dict(M['replication_mount_observation'].__globals__,{'growth_mount':lambda *a,**kw:row}):
                with self.assertRaises(RuntimeError): M['replication_mount_observation'](str(self.a))

    def test_wrong_image_and_writable_replica_flagged(self):
        self.mounted.side_effect=lambda path,exact=False: {'target':str(path),'uuid':str(path),'maj:min':'8:1' if str(path)==str(self.a) else '8:2','options':'rw','fsroot':'/','fstype':'ntfs3'}
        with mock.patch.dict(self.func.__globals__,{'replication_active_image_observation':lambda:{'status':'unavailable'}}):
            result=self.func(str(self.a),str(self.b))
        self.assertEqual(len(result['observations']),2)
        self.assertFalse(result['failover_ready'])

if __name__=='__main__': unittest.main()
