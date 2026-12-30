import contextlib
import io
import json
import runpy
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='dependency_discovery_tests')['aur_dependency_candidates'].__globals__


def meta(name,**extra):
    return {'Name':name,'PackageBase':name,'Version':'2-1','Maintainer':'maintainer','OutOfDate':None,**extra}


class DependencyDiscoveryTests(unittest.TestCase):
    def test_native_evidence_distinguishes_missing_from_other_failures(self):
        results=[SimpleNamespace(returncode=1,stdout='',stderr='error: target not found: absent>=2'),
                 SimpleNamespace(returncode=1,stdout='There are 2 providers available for choice:',stderr=''),
                 SimpleNamespace(returncode=1,stdout='',stderr='error: failed to initialize database'),
                 SimpleNamespace(returncode=0,stdout='present\t2-1\n',stderr='')]
        with mock.patch.object(M['sp'],'run',side_effect=results) as call:
            report=M['builder_dependency_resolution']({'id':'a'*64},['absent>=2','choice','error','present'])
        self.assertEqual([row['status'] for row in report['rows']],['no-repository-target','provider-review','unresolved','repository-candidate'])
        self.assertEqual(report['builder_id'],'a'*64)
        self.assertTrue(all('-Sp' in item.args[0] and '-Sy' not in item.args[0] for item in call.call_args_list))

    def test_exact_and_virtual_candidates_require_exact_metadata(self):
        def rpc(endpoint,query,by='name'):
            if endpoint=='search':
                self.assertEqual(by,'provides');return [{'Name':'provider'},{'Name':'false-positive'},{'Name':'bad/name'}]
            if query=='virtual':return [meta('virtual')]
            if query=='provider':return [meta('provider',PackageBase='split-base',Provides=['virtual=3','other'])]
            return [meta('false-positive',Provides=['unrelated'])]
        with mock.patch.dict(M,{'aur_rpc':rpc}):
            result=M['aur_dependency_candidates']('virtual>=2')
        self.assertEqual([row['package'] for row in result['candidates']],['virtual','provider'])
        self.assertEqual(result['candidates'][1]['provides'],['virtual=3'])
        self.assertEqual(result['candidates'][1]['base'],'split-base')

    def test_provider_lookup_failure_preserves_exact_candidate(self):
        def rpc(endpoint,query,by='name'):
            if endpoint=='search':raise OSError('offline')
            return [meta(query)]
        with mock.patch.dict(M,{'aur_rpc':rpc}):
            result=M['aur_dependency_candidates']('exact')
        self.assertEqual([row['package'] for row in result['candidates']],['exact'])
        self.assertIn('offline',result['provider_lookup_error'])

    def test_discovery_only_fetches_proven_missing_reviewed_expressions_and_selects_explicitly(self):
        record={'id':'a'*16,'state':'failed','mutation_started':False,'isolated_build':True,'build_package':'app',
                'dependency_resolution_evidence':{'app':{'builder_id':'b'*64,'rows':[
                    {'expression':'virtual>=2','status':'no-repository-target'},
                    {'expression':'native','status':'provider-review'},
                    {'expression':'unreviewed','status':'no-repository-target'}]}}}
        lookup=mock.Mock(return_value={'candidates':[{'package':'provider'}]});build=mock.Mock()
        with mock.patch.dict(M,{'reviewed_recipe_dependencies':lambda *_:(['virtual>=2','native'],['virtual>=2']),
                                'aur_dependency_candidates':lookup,'transaction_build_dependency':build}),contextlib.redirect_stdout(io.StringIO()) as out:
            M['transaction_dependency_discovery'](record,{})
            result=json.loads(out.getvalue())
        lookup.assert_called_once_with('virtual>=2');build.assert_not_called()
        self.assertTrue(result['dependencies'][0]['runtime']);self.assertEqual(result['dependencies'][0]['candidates'][0]['choice'],1)
        with mock.patch.dict(M,{'reviewed_recipe_dependencies':lambda *_:(['virtual>=2'],[]),
                                'aur_dependency_candidates':lookup,'transaction_build_dependency':build}),contextlib.redirect_stdout(io.StringIO()),mock.patch.object(M['sys'].stdin,'isatty',return_value=True),mock.patch('builtins.input',return_value='1'):
            M['transaction_dependency_discovery'](record,{},apply=True)
        build.assert_called_once_with(record,{},'provider',required_by='app')
        record['mutation_started']=True
        with self.assertRaisesRegex(RuntimeError,'before target mutation'):
            M['transaction_dependency_discovery'](record,{})


if __name__=='__main__':
    unittest.main()
