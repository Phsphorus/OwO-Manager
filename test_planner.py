# SPDX-License-Identifier: Apache-2.0
import importlib.machinery, importlib.util, json, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch, call
loader=importlib.machinery.SourceFileLoader('owo_planner_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

def plan(status,add=None,remove=None):
    return {'status':status,'detail':'test','add':add or {},'remove':remove or {}}

class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.primary={'packages':[]}
        self.envs={'environments':{'audio':{'state':'ready','packages':[]},'pending':{'state':'pending','packages':[]}}}
    def test_embedded_helper_compiles(self):
        compile(m.ALPM_PLANNER,'alpm-planner','exec')
        self.assertNotIn("fn('trans_commit'",m.ALPM_PLANNER)
        self.assertIn("fn('trans_get_remove'",m.ALPM_PLANNER)
    def test_public_list_node_iteration(self):
        import ast, ctypes as c
        tree=ast.parse(m.ALPM_PLANNER)
        definitions=[x for x in tree.body if isinstance(x,(ast.ClassDef,ast.FunctionDef)) and x.name in ('AlpmListNode','alpm_list_items')]
        ns={'c':c}; exec(compile(ast.Module(body=definitions,type_ignores=[]),'list-test','exec'),ns)
        node=ns['AlpmListNode']; items=ns['alpm_list_items']
        first=node(123,None,None); second=node(456,c.addressof(first),None)
        first.next=c.addressof(second)
        self.assertEqual(list(items(c.addressof(first))),[123,456])
        self.assertEqual(list(items(None)),[])
        second.next=c.addressof(first)
        with self.assertRaisesRegex(RuntimeError,'Invalid or oversized'): list(items(c.addressof(first)))
        self.assertNotIn("fn('list_getdata'",m.ALPM_PLANNER)
    def test_missing_python_is_blocked_not_conflict(self):
        missing=SimpleNamespace(returncode=127,stdout='',stderr='')
        absent=SimpleNamespace(returncode=1,stdout='',stderr='')
        with patch.object(m,'ready_environment',return_value='arch-apps'),patch.object(m,'environment_id',return_value='a'*64),patch.object(m,'box'),patch.object(m,'package_versions',return_value={}),patch.object(m.sp,'run',side_effect=[missing,absent]):
            result=m.dependency_plan(self.envs,'audio',['vlc'])
        self.assertEqual(result['status'],'blocked')
        self.assertIn('owo env install audio python',result['detail'])
    def test_compatible_primary_wins(self):
        p=Mock(return_value=plan('compatible'))
        self.assertEqual(m.choose_placement(self.envs,self.primary,['vlc'],p),'default')
        p.assert_called_once_with('default',['vlc'])
    def test_conflict_can_reuse_named_environment(self):
        p=Mock(side_effect=[plan('conflict'),plan('compatible')])
        self.assertEqual(m.choose_placement(self.envs,self.primary,['vlc'],p),'audio')
        self.assertEqual(p.call_args_list,[call('default',['vlc']),call('audio',['vlc'])])
    def test_removal_can_trigger_new_environment(self):
        p=Mock(side_effect=[plan('removal',remove={'foo':'1'}),plan('conflict')])
        self.assertIsNone(m.choose_placement(self.envs,self.primary,['vlc'],p))
        self.assertEqual(p.call_count,2)
    def test_unknown_or_missing_never_triggers_new_environment(self):
        for status in ('missing','blocked'):
            p=Mock(return_value=plan(status))
            expected='not found in repositories' if status=='missing' else 'not a confirmed conflict'
            with self.assertRaisesRegex(RuntimeError,expected):
                m.choose_placement(self.envs,self.primary,['vlc'],p)
            p.assert_called_once_with('default',['vlc'])
    def test_existing_owner_not_duplicated(self):
        self.envs['environments']['audio']['packages']=['vlc']
        p=Mock(return_value=plan('conflict'))
        with self.assertRaisesRegex(RuntimeError,'no duplicate'):
            m.choose_placement(self.envs,self.primary,['vlc'],p)
        p.assert_called_once_with('audio',['vlc'])
    def test_multiple_owners_rejected(self):
        self.primary['packages']=['foo']; self.envs['environments']['audio']['packages']=['bar']
        with self.assertRaisesRegex(RuntimeError,'multiple environments'):
            m.placement_candidates(self.envs,self.primary,['foo','bar'])
    def test_parse_plan_rejects_bad_output(self):
        for raw in ('','[]',json.dumps(plan('compatible',remove={'foo':'1'})),json.dumps(plan('conflict',add={'foo':'1'})),json.dumps(plan('compatible',add={'../foo':'1'}))):
            with self.subTest(raw=raw),self.assertRaises(RuntimeError): m.parse_dependency_plan(raw)
        self.assertEqual(m.parse_dependency_plan(json.dumps(plan('compatible',add={'vlc':'1-1'})))['add'],{'vlc':'1-1'})
    def test_read_only_planning_no_refresh(self):
        with patch.object(m,'ready_environment',return_value='arch-apps'),patch.object(m,'environment_id',return_value='a'*64),patch.object(m,'box') as box,patch.object(m,'package_versions',return_value={}),patch.object(m.sp,'run',return_value=SimpleNamespace(returncode=0,stdout=json.dumps(plan('compatible')))) as invoke:
            self.assertEqual(m.dependency_plan(self.envs,'default',['vlc'])['status'],'compatible')
        box.assert_called_once_with('true')
        self.assertIn('LC_ALL=C',invoke.call_args.args[0])
    def test_planner_process_failure_is_not_conflict(self):
        with patch.object(m,'ready_environment',return_value='arch-apps'),patch.object(m,'environment_id',return_value='a'*64),patch.object(m,'box'),patch.object(m,'package_versions',return_value={}),patch.object(m.sp,'run',return_value=SimpleNamespace(returncode=127,stdout='',stderr='')):
            with self.assertRaisesRegex(RuntimeError,'planner unavailable'):
                m.dependency_plan(self.envs,'default',['vlc'])
    def test_inventory_race_rejected(self):
        with patch.object(m,'ready_environment',return_value='arch-apps'),patch.object(m,'environment_id',return_value='a'*64),patch.object(m,'box'),patch.object(m,'package_versions',side_effect=[{}, {'foo':'1'}]),patch.object(m.sp,'run',return_value=SimpleNamespace(returncode=0,stdout=json.dumps(plan('compatible')))):
            with self.assertRaisesRegex(RuntimeError,'inventory changed'):
                m.dependency_plan(self.envs,'default',['vlc'])
    def test_experimental_requires_terminal(self):
        with patch.object(m.sys.stdin,'isatty',return_value=False),patch.object(m,'create_environment') as create:
            with self.assertRaisesRegex(RuntimeError,'interactive terminal'):
                m.experimental_install(self.primary,['vlc'])
            create.assert_not_called()

if __name__=='__main__': unittest.main()
