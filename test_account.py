import contextlib
import importlib.machinery
import importlib.util
import io
import json
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

loader = importlib.machinery.SourceFileLoader('owo_account_test', str(Path(__file__).with_name('owo')))
spec = importlib.util.spec_from_loader(loader.name, loader)
owo = importlib.util.module_from_spec(spec)
loader.exec_module(owo)


class AccountPreflightTests(unittest.TestCase):
    def test_invalid_names_are_rejected(self):
        for name in ('', '../root', 'space name', '-bad', 'x' * 33):
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                owo.account_preflight(name)

    def test_inventory_reports_account_and_has_no_mutation(self):
        output = io.StringIO()
        with patch.object(owo.sp, 'run', side_effect=AssertionError('unexpected subprocess')), \
             patch.object(owo, 'inspect_account_sessions', return_value={'status':'unavailable','visible_matches':None,'session_ids':[]}), \
             patch.object(owo, 'atomic_bytes', side_effect=AssertionError('unexpected write')), \
             contextlib.redirect_stdout(output):
            owo.account_preflight('Neamii')
        report = json.loads(output.getvalue())
        self.assertEqual(report['target'], 'Neamii')
        self.assertEqual(report['current']['uid'], owo.os.getuid())
        self.assertIn('no rename', report['limitations'][0])
        self.assertIn('visible_account_processes', report)
        self.assertIn('visible_login_sessions', report)
        self.assertIn('legacy_mount_inventory', report)
        self.assertEqual(report['migration_readiness']['decision'],'blocked')

    def test_mount_inventory_observes_stacked_mounts_without_triggering_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/'mountinfo'
            source.write_text('10 1 0:42 / /home/deck/.local/share/containers/storage rw - autofs systemd rw\n'
                              '11 1 7:0 /Containers /home/deck/.local/share/containers/storage rw - ext4 /dev/loop0 rw\n'
                              '12 1 7:0 /Flatpak /home/deck/.local/share/flatpak rw - ext4 /dev/loop0 rw\n')
            with patch.object(owo.sp,'run',side_effect=AssertionError('unexpected command')):
                report=owo.inspect_legacy_mount_inventory('/home/deck',source)
        self.assertEqual(report['status'],'observed')
        self.assertEqual([x['filesystem'] for x in report['targets']['container_graph']],['autofs','ext4'])
        self.assertEqual(report['targets']['user_flatpak'][0]['filesystem_root'],'/Flatpak')
        self.assertEqual(report['targets']['legacy_offload'],[])
        self.assertNotIn('/dev/loop0',str(report))

    def test_mount_inventory_decodes_escaped_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/'mountinfo'
            source.write_text(r'10 1 0:42 / /home/test\040user/.local/share/flatpak rw - ext4 /dev/x rw'+'\n')
            report=owo.inspect_legacy_mount_inventory('/home/test user',source)
        self.assertEqual(report['targets']['user_flatpak'][0]['mountpoint'],'/home/test user/.local/share/flatpak')

    def test_mount_inventory_rejects_bad_or_missing_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/'mountinfo'
            self.assertEqual(owo.inspect_legacy_mount_inventory('/home/deck',source)['status'],'unavailable')
            source.write_text('not a mount record\n')
            self.assertEqual(owo.inspect_legacy_mount_inventory('/home/deck',source)['status'],'unavailable')
            source.write_text(r'10 1 0:42 / /bad\777path rw - ext4 x rw'+'\n')
            self.assertEqual(owo.inspect_legacy_mount_inventory('/home/deck',source)['status'],'unavailable')

    def test_readiness_identifies_current_blockers(self):
        report={'target_exists':True,'current':{'name':'deck','uid':1000},
                'visible_account_processes':{'status':'incomplete','visible_matches':2},
                'visible_login_sessions':{'status':'observed','visible_matches':1},
                'subuid':None,'subgid':[]}
        result=owo.assess_account_readiness(report)
        self.assertEqual(result['decision'],'blocked')
        self.assertTrue(any('Target account already exists' in x for x in result['reasons']))
        self.assertTrue(any('Visible account processes exist' in x for x in result['reasons']))
        self.assertTrue(any('Visibility of account processes is incomplete' in x for x in result['reasons']))
        self.assertTrue(any('Visible login sessions exist' in x for x in result['reasons']))
        self.assertTrue(any('subordinate UID' in x for x in result['reasons']))
        self.assertTrue(any('subordinate GID' in x for x in result['reasons']))
        self.assertTrue(any('storage mount inventory is unavailable' in x for x in result['reasons']))

    def test_even_complete_empty_observations_do_not_authorize_migration(self):
        report={'target_exists':False,'current':{'name':'deck','uid':1000},
                'visible_account_processes':{'status':'observed','visible_matches':0},
                'visible_login_sessions':{'status':'observed','visible_matches':0},
                'subuid':[{'owner':'deck','start':100000,'count':65536}],
                'subgid':[{'owner':'1000','start':100000,'count':65536}],
                'legacy_mount_inventory':{'status':'observed'},
                'subuid_analysis':{'status':'observed','overlap_indicators':0,'target_named_entries':0},
                'subgid_analysis':{'status':'observed','overlap_indicators':0,'target_named_entries':0}}
        result=owo.assess_account_readiness(report)
        self.assertEqual(result['decision'],'blocked')
        self.assertEqual(result['reasons'],['Offline migration and update recovery are not implemented or verified.'])

    def test_invalid_evidence_remains_blocked(self):
        for value in (None,{},'invalid',{'target_exists':False,'subuid':[{'owner':[]}]}):
            with self.subTest(value=value):
                self.assertEqual(owo.assess_account_readiness(value)['decision'],'blocked')

    def test_subid_analysis_detects_overlap_and_target_entries(self):
        text='deck:100000:65536\nother:150000:1000\nNeamii:400000:500\n'
        result=owo.analyze_subid_allocations(text,'deck','Neamii',1000)
        self.assertEqual(result['status'],'observed')
        self.assertEqual(result['owned_ranges'],1)
        self.assertEqual(result['overlap_indicators'],1)
        self.assertEqual(result['target_named_entries'],1)

    def test_subid_numeric_owner_and_touching_ranges(self):
        result=owo.analyze_subid_allocations('1000:100000:65536\nother:165536:10\n','deck','Neamii',1000)
        self.assertEqual(result['owned_ranges'],1)
        self.assertEqual(result['overlap_indicators'],0)

    def test_subid_bad_or_excessive_values_are_never_clear(self):
        for text in ('deck:1:0','deck:4294967295:2','deck:1:x','deck:'+('9'*5000)+':1'):
            with self.subTest(text=text[:40]):
                self.assertEqual(owo.analyze_subid_allocations(text,'deck','Neamii',1000)['status'],'invalid')

    def test_subid_conflict_is_readiness_blocker(self):
        report={'target_exists':False,'current':{'name':'deck','uid':1000},
                'visible_account_processes':{'status':'observed','visible_matches':0},
                'visible_login_sessions':{'status':'observed','visible_matches':0},
                'subuid':[{'owner':'deck','start':100000,'count':65536}],
                'subgid':[{'owner':'deck','start':100000,'count':65536}],
                'subuid_analysis':{'status':'observed','overlap_indicators':1,'target_named_entries':0},
                'subgid_analysis':{'status':'observed','overlap_indicators':0,'target_named_entries':1}}
        result=owo.assess_account_readiness(report)
        self.assertTrue(any('overlapping allocations' in r for r in result['reasons']))
        self.assertTrue(any('target-name allocations' in r for r in result['reasons']))

    def test_session_inventory_reports_matching_uid_only(self):
        data=json.dumps([{'uid':1000,'session':'2','user':'private'}, {'uid':1001,'session':'3'}])
        with patch.object(owo.shutil,'which',return_value='/usr/bin/loginctl'), \
             patch.object(owo.sp,'run',return_value=SimpleNamespace(returncode=0,stdout=data)) as run:
            result=owo.inspect_account_sessions(1000)
        self.assertEqual(result,{'status':'observed','visible_matches':1,'session_ids':['2']})
        self.assertNotIn('private',str(result))
        self.assertEqual(run.call_args.args[0],['/usr/bin/loginctl','--no-pager','--no-legend','--json=short','list-sessions'])

    def test_session_query_failure_is_unknown_not_zero(self):
        responses=[SimpleNamespace(returncode=1,stdout=''),
                   SimpleNamespace(returncode=0,stdout='not json'),
                   SimpleNamespace(returncode=0,stdout='[{"uid":"1000","session":"2"}]'),
                   SimpleNamespace(returncode=0,stdout='[{"uid":1000}]')]
        with patch.object(owo.shutil,'which',return_value='/usr/bin/loginctl'):
            for response in responses:
                with patch.object(owo.sp,'run',return_value=response):
                    self.assertIsNone(owo.inspect_account_sessions(1000)['visible_matches'])
            with patch.object(owo.sp,'run',side_effect=owo.sp.TimeoutExpired('loginctl',5)):
                self.assertEqual(owo.inspect_account_sessions(1000)['status'],'unavailable')

    def test_session_inventory_empty_is_only_an_observation(self):
        with patch.object(owo.shutil,'which',return_value='/usr/bin/loginctl'), \
             patch.object(owo.sp,'run',return_value=SimpleNamespace(returncode=0,stdout='[]')):
            self.assertEqual(owo.inspect_account_sessions(1000)['visible_matches'],0)

    def test_process_inventory_checks_all_four_uids_and_hides_command_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for pid,uidline in [('7','0 1000 0 0'),('8','2 2 2 2'),('9','0 0 1000 0')]:
                p=root/pid; p.mkdir(); (p/'status').write_text('Name:\tsecret-name\nUid:\t'+uidline+'\n')
            result=owo.scan_account_processes(1000,root)
        self.assertEqual(result['status'],'observed')
        self.assertEqual(result['visible_matches'],2)
        self.assertEqual(result['sample_pids'],[7,9])
        self.assertNotIn('secret-name',str(result))

    def test_missing_or_unreadable_process_status_is_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'10').mkdir()
            p=root/'11'; p.mkdir(); (p/'status').write_text('Uid: invalid\n')
            result=owo.scan_account_processes(1000,root)
        self.assertEqual(result['status'],'incomplete')
        self.assertEqual(result['unreadable_or_changed'],2)
        self.assertEqual(result['visible_matches'],0)

    def test_unavailable_proc_is_never_reported_as_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            result=owo.scan_account_processes(1000,Path(tmp)/'missing')
        self.assertEqual(result['status'],'unavailable')
        self.assertIsNone(result['visible_matches'])


if __name__ == '__main__':
    unittest.main()
