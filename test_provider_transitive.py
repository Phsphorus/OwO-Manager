import contextlib
import io
import runpy
import unittest
from pathlib import Path
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='provider_transitive_tests')['resolve_provider_plan'].__globals__


def choice():
    return {'status':'providers','detail':'Select an explicit provider','add':{},'remove':{},
            'virtual_target':'java-environment','dependency':'java-environment>=17','transitive':True,
            'providers':[{'package':'jdk17','version':'17-1','repository':'extra','provides':'java-environment=17'},
                         {'package':'jdk21','version':'21-1','repository':'extra','provides':'java-environment=21'}]}


class ProviderResolutionTests(unittest.TestCase):
    def test_transitive_choice_is_pinned_and_requested_targets_preserved(self):
        plan={'status':'compatible','detail':'safe','add':{'ant':'1-1','jdk21':'21-1'},'remove':{},'_before':{}}
        dependency=mock.Mock(side_effect=[choice(),plan])
        with mock.patch.dict(M,{'dependency_plan':dependency}),mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='2'),contextlib.redirect_stdout(io.StringIO()):
            targets,result=M['resolve_provider_plan']({},'audio',['ant'])
        self.assertEqual(targets,['ant','jdk21']);self.assertEqual(result['provider_selection'],{'java-environment':'jdk21'})
        self.assertEqual(result['requested_targets'],['ant'])
        self.assertEqual(dependency.call_args.kwargs['provider_selection'],{'java-environment':'jdk21'})

    def test_declined_or_changed_provider_no_plan(self):
        for answer in ('','not-a-provider'):
            dependency=mock.Mock(return_value=choice())
            with mock.patch.dict(M,{'dependency_plan':dependency}),mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value=answer),contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(RuntimeError,'no package mutation'):M['resolve_provider_plan']({},'audio',['ant'])
            dependency.assert_called_once()
        dependency=mock.Mock(side_effect=[choice(),{'status':'compatible','detail':'safe','add':{'jdk21':'22-1'},'remove':{},'_before':{}}])
        with mock.patch.dict(M,{'dependency_plan':dependency}),mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='2'),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'version changed'):M['resolve_provider_plan']({},'audio',['ant'])

    def test_direct_virtual_target_replaced_by_reviewed_provider(self):
        plan={'status':'compatible','detail':'safe','add':{'jdk17':'17-1'},'remove':{},'_before':{}}
        dependency=mock.Mock(side_effect=[choice(),plan])
        with mock.patch.dict(M,{'dependency_plan':dependency}),mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='jdk17'),contextlib.redirect_stdout(io.StringIO()):
            targets,result=M['resolve_provider_plan']({},'default',['java-environment'])
        self.assertEqual(targets,['jdk17']);self.assertEqual(result['requested_targets'],['java-environment'])

    def test_explicit_provider_plan_uses_prepared_checkpoint_without_resnapshot(self):
        data={'scope':{},'environments':{}}
        entry={'container_id':'a'*64,'environment':'audio','versions':{'old':'1'}}
        checkpoint=('1'*16,entry)
        env_mutation=mock.Mock()
        with mock.patch.dict(M,{'environment_mutation':env_mutation}),contextlib.redirect_stdout(io.StringIO()):
            M['execute_provider_plan'](data,'audio',['jdk21'],{'provider_selection':{'java-environment':'jdk21'}},checkpoint=checkpoint)
        self.assertEqual(env_mutation.call_args.kwargs['prepared_checkpoint'],checkpoint)

    def test_versioned_transitive_provider_metadata_validation(self):
        import json
        self.assertEqual(M['parse_dependency_plan'](json.dumps(choice()))['dependency'],'java-environment>=17')
        invalid=choice();invalid['dependency']='other>=17'
        with self.assertRaisesRegex(RuntimeError,'provider expression'):M['parse_dependency_plan'](json.dumps(invalid))


if __name__=='__main__':unittest.main()
