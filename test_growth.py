import importlib.machinery, importlib.util, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
loader=importlib.machinery.SourceFileLoader('owo_growth_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

class GrowthTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        for k,v in {'STATE':self.root,'STORE':self.root,'CONFIG':self.root/'config.json'}.items():
            p=patch.object(m,k,v); p.start(); self.addCleanup(p.stop)
        self.identity={'root':'/var/mnt/Linux','graph':'/home/deck/.local/share/containers/storage','image':'/media/FilesA/Software.img','uuid':'image-uuid','source_uuid':'drive-uuid','inode':42,'size':32*m.GIB,'allocated':32*m.GIB,'source_free':100*m.GIB,'isolated':False}
    def plan(self):
        with patch.object(m.shutil,'disk_usage',return_value=SimpleNamespace(total=31*m.GIB)):
            return m.growth_plan(18*m.GIB,10*m.GIB,self.identity)
    def test_root_helper_syntax(self): compile(m.ROOT_GROW,'root-grow','exec')
    def test_defaults_and_explicit_optout(self):
        self.assertTrue(m.settings()['auto_isolate']); self.assertTrue(m.settings()['auto_grow'])
        m.CONFIG.write_text('{"auto_isolate":false,"auto_grow":false}')
        self.assertFalse(m.settings()['auto_isolate']); self.assertFalse(m.settings()['auto_grow'])
    def test_growth_steps(self):
        for shortfall,step in ((1,8),(7,8),(8,16),(15,16),(16,32),(31,64),(60,64),(64,128),(128,256),(256,512)):
            self.assertEqual(m.growth_increment(shortfall*m.GIB),step*m.GIB)
    def test_growth_limit(self):
        with self.assertRaisesRegex(RuntimeError,'512 GiB'): m.growth_increment(512*m.GIB)
        with self.assertRaises(RuntimeError): m.growth_increment(0)
    def test_plan_preserves_physical_reserve(self):
        with patch.object(m.shutil,'disk_usage',return_value=SimpleNamespace(total=31*m.GIB)):
            with self.assertRaisesRegex(RuntimeError,'physical NTFS'):
                m.growth_plan(18*m.GIB,10*m.GIB,dict(self.identity,source_free=17*m.GIB))
            r=m.growth_plan(18*m.GIB,10*m.GIB,dict(self.identity,source_free=18*m.GIB))
        self.assertEqual(r['target_size'],48*m.GIB)
    def test_non_ntfs_never_grows(self):
        with self.assertRaisesRegex(RuntimeError,'NTFS'): m.growth_plan(20,10,None)
        self.assertFalse(m.ntfs_mount({'fstype':'ext4'}))
        self.assertFalse(m.ntfs_mount({'fstype':'fuseblk'}))
    def test_fuseblk_requires_ntfs_evidence(self):
        with patch.object(m,'call',return_value='exfat\n'):
            self.assertFalse(m.ntfs_mount({'fstype':'fuseblk','source':'/dev/sda1'}))
        with patch.object(m,'call',return_value='ntfs\n'):
            self.assertTrue(m.ntfs_mount({'fstype':'fuseblk','source':'/dev/sda1'}))
    def test_identity_mismatch_blocks_resume(self):
        r=self.plan()
        with self.assertRaisesRegex(RuntimeError,'does not match'):
            m.verify_growth_identity(r,dict(self.identity,inode=43))
    def test_partial_allocation_resume_same_target(self):
        r=self.plan(); self.assertEqual(r['target_size'],48*m.GIB)
        self.assertEqual(m.remaining_growth_allocation(r,dict(self.identity,size=40*m.GIB,allocated=40*m.GIB)),8*m.GIB)
        self.assertEqual(m.remaining_growth_allocation(r,dict(self.identity,size=48*m.GIB,allocated=48*m.GIB)),0)
        with self.assertRaises(RuntimeError):
            m.remaining_growth_allocation(r,dict(self.identity,size=49*m.GIB))
    def test_pending_journal_roundtrip(self):
        r=self.plan(); m.save_growth_record(r); self.assertEqual(m.load_growth_record(),r)
    def test_no_growth_when_capacity_sufficient(self):
        with patch.object(m,'guard'),patch.object(m.shutil,'disk_usage',return_value=SimpleNamespace(free=20*m.GIB)),patch.object(m,'growth_identity',return_value=self.identity) as identity,patch.object(m,'execute_growth') as execute:
            m.ensure_offload_capacity(10*m.GIB)
        identity.assert_called_once(); execute.assert_not_called()
    def test_preview_does_not_write_or_resize(self):
        with patch.object(m,'guard'),patch.object(m.shutil,'disk_usage',return_value=SimpleNamespace(free=10*m.GIB,total=31*m.GIB)),patch.object(m,'growth_identity',return_value=self.identity),patch.object(m,'execute_growth') as execute:
            m.ensure_offload_capacity(18*m.GIB,preview=True)
        execute.assert_not_called(); self.assertFalse(m.growth_record_path().exists())
    def test_disabled_growth_refuses(self):
        with patch.object(m,'guard'),patch.object(m.shutil,'disk_usage',return_value=SimpleNamespace(free=10*m.GIB)),patch.object(m,'settings',return_value={'auto_grow':False}),patch.object(m,'execute_growth') as execute:
            with self.assertRaisesRegex(RuntimeError,'disabled'): m.ensure_offload_capacity(18*m.GIB)
        execute.assert_not_called()
    def test_intent_durable_before_resize(self):
        def interrupted(record):
            self.assertEqual(m.load_growth_record(),record)
            raise KeyboardInterrupt()
        with patch.object(m,'guard'),patch.object(m.shutil,'disk_usage',return_value=SimpleNamespace(free=10*m.GIB,total=31*m.GIB)),patch.object(m,'growth_identity',return_value=self.identity),patch.object(m,'execute_growth',side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt): m.ensure_offload_capacity(18*m.GIB)
        self.assertEqual(m.load_growth_record()['target_size'],48*m.GIB)
    def test_resume_does_not_plan_second_increment(self):
        r=self.plan(); m.save_growth_record(r)
        with patch.object(m,'guard'),patch.object(m,'growth_identity',return_value=self.identity),patch.object(m,'execute_growth') as execute,patch.object(m.shutil,'disk_usage',return_value=SimpleNamespace(free=20*m.GIB)),patch.object(m,'growth_plan') as plan:
            m.ensure_offload_capacity(18*m.GIB)
        execute.assert_called_once_with(r); plan.assert_not_called()

    def test_running_replication_prevents_growth_before_journal(self):
        with m.replication_jobs_locked(create=True):
            with patch.object(m,'guard'),patch.object(m.shutil,'disk_usage',return_value=SimpleNamespace(free=10*m.GIB,total=31*m.GIB)),patch.object(m,'growth_identity',return_value=self.identity),patch.object(m,'execute_growth') as execute:
                with self.assertRaisesRegex(RuntimeError,'another copy job'):m.ensure_offload_capacity(18*m.GIB)
        execute.assert_not_called();self.assertFalse(m.growth_record_path().exists())

    def test_failed_replication_blocks_growth_without_losing_job(self):
        job='a'*16
        identity={'source':{'mountpoint':'/source'},'replica':{'mountpoint':'/replica'},'active_software_image':{}}
        record={'version':1,'id':job,'state':'failed','attempt':1,'identity':identity,'statistics':{},'error':'stopped','updated':''}
        with m.replication_jobs_locked(create=True) as jobs:
            with m.replication_job_record(jobs,job,create=True) as state:m.replication_job_write(state,record)
        with patch.object(m,'guard'),patch.object(m.shutil,'disk_usage',return_value=SimpleNamespace(free=10*m.GIB,total=31*m.GIB)),patch.object(m,'growth_identity',return_value=self.identity),patch.object(m,'execute_growth') as execute:
            with self.assertRaisesRegex(RuntimeError,'unresolved replication'):m.ensure_offload_capacity(18*m.GIB)
        execute.assert_not_called();self.assertFalse(m.growth_record_path().exists())
        with m.replication_jobs_locked() as jobs:self.assertEqual(m.replication_job_entries(jobs)[0]['state'],'failed')

    def test_growth_holds_replication_lock_until_completion(self):
        def during_growth(record):
            with self.assertRaisesRegex(RuntimeError,'another copy job'):
                with m.replication_jobs_locked(create=True):pass
            raise KeyboardInterrupt()
        with patch.object(m,'guard'),patch.object(m.shutil,'disk_usage',return_value=SimpleNamespace(free=10*m.GIB,total=31*m.GIB)),patch.object(m,'growth_identity',return_value=self.identity),patch.object(m,'execute_growth',side_effect=during_growth):
            with self.assertRaises(KeyboardInterrupt):m.ensure_offload_capacity(18*m.GIB)
        self.assertEqual(m.load_growth_record()['state'],'pending')

if __name__=='__main__': unittest.main()
