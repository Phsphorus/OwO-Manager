import contextlib
import hashlib
import io
import runpy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='aur_dependency_tests')['transaction_build_dependency'].__globals__
TX='1'*16
ID='a'*64


class DependencyFixture(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.state=Path(temp.name);self.record={'id':TX,'recipe_reviews':{},'build_dependencies':{}}
        patch=mock.patch.dict(M,{'STATE':self.state})
        patch.start();self.addCleanup(patch.stop)

    def recipe(self,package,metadata,artifact=None):
        base=self.state/'build-recovery'/TX/package
        for which in ('original','working'):
            directory=base/which;directory.mkdir(parents=True)
            (directory/'PKGBUILD').write_text('pkgname='+package+'\n')
            (directory/'.SRCINFO').write_text(metadata)
        manifest=M['recipe_tree_manifest'](base/'working')
        self.record['recipe_reviews'][package]={'upstream_commit':'c'*40,'original_manifest':manifest,'approved_manifest':manifest,'generated_srcinfo':metadata}
        return base

    def dependency(self,package,parent,runtime,expressions=None):
        expressions=expressions or [package]
        self.record['build_dependencies'][package]={'state':'ready','edges':[{'required_by':parent,'runtime':runtime,'expressions':expressions}],
                                                    'artifacts':[{'package':package,'version':'1-1','recipe_package':package}]}


class SplitBaseBatchTests(DependencyFixture):
    def setUp(self):
        super().setUp()
        metadata=('pkgbase = combined\npkgname = app\ndepends = common\npkgname = tools\n'
                  'depends = common\npkgname = common\npkgname = unrelated\n')
        self.names=['app','tools']
        for name in self.names:
            base=self.recipe(name,metadata)
            for which in ('original','working'):(base/which/'PKGBUILD').write_text('pkgname=(app tools common unrelated)\n')
            manifest=M['recipe_tree_manifest'](base/'working')
            self.record['recipe_reviews'][name].update(original_manifest=manifest,approved_manifest=manifest)
        self.record.update(targets=self.names,before={'base':'1'},state='pending',mutation_started=False)
        self.recipes=[(name,M['build_recovery_directory'](self.record,name)/'working'/'PKGBUILD','c'*40,
                       self.record['recipe_reviews'][name]['approved_manifest']['PKGBUILD']['sha256']) for name in self.names]

    def test_group_builds_requested_outputs_and_required_sibling_once(self):
        source=self.recipes[0][1]
        dependencies,wanted,declared=M['source_recipe_dependencies'](source,self.names)
        self.assertEqual(dependencies,[])
        self.assertEqual(wanted,{'app','tools','common'})
        self.assertEqual(declared,{'app','tools','common','unrelated'})
        artifacts=[{'package':name,'version':'1-1','sha256':str(i)*64,'recipe_package':'app'} for i,name in enumerate(sorted(wanted))]
        build=mock.Mock(return_value=artifacts);install=mock.Mock()
        with mock.patch.dict(M,{'ACTIVE_PACKAGE_TRANSACTION':self.record,'isolated_build_recipe':build,
                                'package_versions':lambda:{'base':'1'},'write_transaction':mock.Mock(),
                                'install_isolated_artifacts':install}),contextlib.redirect_stdout(io.StringIO()):
            M['build_reviewed_aur_batch']({},self.recipes,resume=True)
        build.assert_called_once()
        self.assertEqual(build.call_args.kwargs['requested_outputs'],self.names)
        self.assertEqual(self.record['batch_groups'],{'app':self.names})
        self.assertEqual(self.record['reviewed_package_outputs'],sorted(wanted))
        self.assertEqual(M['aur_batch_recipe_owner'](self.record,'tools'),'app')
        self.assertEqual({row['package'] for row in install.call_args.args[2]},wanted)

    def test_conflicting_approved_same_base_inputs_refused(self):
        self.record['recipe_reviews']['tools']['upstream_commit']='d'*40
        with self.assertRaisesRegex(RuntimeError,'differing reviewed inputs'):
            M['aur_batch_recipe_groups'](self.record,self.names)

    def test_recovery_preserves_group_and_rejects_edit_to_noncanonical_copy(self):
        groups=M['aur_batch_recipe_groups'](self.record,self.names)
        self.assertEqual(groups,{'app':self.names})
        canonical=self.recipes[0][1];canonical.write_text(canonical.read_text()+'# approved change\n')
        self.assertEqual(M['aur_batch_recipe_groups'](self.record,self.names),groups)
        alias=self.recipes[1][1];alias.write_text(alias.read_text()+'# unexpected alias edit\n')
        with self.assertRaisesRegex(RuntimeError,'edit the canonical working recipe app'):
            M['aur_batch_recipe_groups'](self.record,self.names)

    def test_group_override_preserves_canonical_approval_for_selected_output(self):
        M['aur_batch_recipe_groups'](self.record,self.names)
        canonical=self.recipes[0][1];canonical.write_text(canonical.read_text()+'# approved change\n')
        review=self.record['recipe_reviews']['app']
        review['approved_manifest']=M['recipe_tree_manifest'](canonical.parent)
        review['source_revisions']={'fixture':'f'*40}
        self.record['state']='complete'
        with contextlib.redirect_stdout(io.StringIO()):M['save_recipe_override'](self.record,'tools')
        path=M['recipe_override_path']('tools','c'*40)
        self.assertIn('approved change',(path/'working'/'PKGBUILD').read_text())
        import json
        saved=json.loads((path/'record.json').read_text())
        self.assertEqual(saved['package'],'tools');self.assertEqual(saved['source_revisions'],{'fixture':'f'*40})

    def test_older_batch_preserves_artifact_owner(self):
        self.record['batch_artifacts']={'tools':{'artifacts':[]}}
        self.assertEqual(M['aur_batch_recipe_groups'](self.record,self.names),{'app':['app'],'tools':['tools']})


class DependencyGraphTests(DependencyFixture):
    def test_reviewed_runtime_and_build_only_dependencies_do_not_mix(self):
        self.recipe('app','pkgbase = app\ndepends = aur-runtime>=1\nmakedepends = aur-tool\npkgname = app\n')
        self.recipe('aur-runtime','pkgbase = aur-runtime\npkgname = aur-runtime\n')
        self.recipe('aur-tool','pkgbase = aur-tool\ndepends = aur-lib\nmakedepends = aur-compiler\npkgname = aur-tool\n')
        self.recipe('aur-lib','pkgbase = aur-lib\npkgname = aur-lib\n')
        self.recipe('aur-compiler','pkgbase = aur-compiler\npkgname = aur-compiler\n')
        self.dependency('aur-runtime','app',True,['aur-runtime>=1'])
        self.dependency('aur-tool','app',False)
        self.dependency('aur-lib','aur-tool',True)
        self.dependency('aur-compiler','aur-tool',False)
        builder=M['builder_dependency_artifacts'](self.record,'app',['aur-runtime>=1','aur-tool'])
        target=M['runtime_dependency_artifacts'](self.record,'app',['aur-runtime>=1'])
        self.assertEqual({item['package'] for item in builder},{'aur-runtime','aur-tool','aur-lib'})
        self.assertEqual({item['package'] for item in target},{'aur-runtime'})

    def test_runtime_role_is_derived_from_reviewed_metadata(self):
        self.recipe('app','pkgbase = app\ndepends = aur-runtime>=1\nmakedepends = aur-tool\npkgname = app\n')
        self.assertEqual(M['approved_dependency_edge'](self.record,'aur-runtime','app'),
                         {'required_by':'app','expressions':['aur-runtime>=1'],'runtime':True})
        self.assertFalse(M['approved_dependency_edge'](self.record,'aur-tool','app')['runtime'])
        with mock.patch.dict(M,{'aur_rpc':lambda *_:[{'Name':'provider','Provides':['aur-runtime=2']}]}):
            self.assertTrue(M['approved_dependency_edge'](self.record,'provider','app')['runtime'])
        with mock.patch.dict(M,{'aur_rpc':lambda *_:[{'Name':'unrelated','Provides':[]}]}):
            with self.assertRaisesRegex(RuntimeError,'reviewed dependency'):M['approved_dependency_edge'](self.record,'unrelated','app')

    def test_cycle_and_changed_recipe_rejected(self):
        self.recipe('app','pkgbase = app\nmakedepends = tool\npkgname = app\n')
        tool=self.recipe('tool','pkgbase = tool\npkgname = tool\n');self.dependency('tool','app',False)
        with self.assertRaisesRegex(RuntimeError,'cycle'):M['ensure_acyclic_dependency'](self.record,'app','tool')
        (tool/'working'/'PKGBUILD').write_text('changed')
        with self.assertRaisesRegex(RuntimeError,'changed'):M['builder_dependency_artifacts'](self.record,'app',['tool'])

    def test_failed_dependency_cannot_be_silently_skipped(self):
        self.record['build_dependencies']['dep']={'state':'failed','edges':[{'required_by':'app','expressions':['dep'],'runtime':False}]}
        with self.assertRaisesRegex(RuntimeError,'build-dependency'):M['builder_dependency_artifacts'](self.record,'app',['dep'])


class DependencyTransactionTests(DependencyFixture):
    def test_dependency_artifact_continues_same_identity_without_target_mutation(self):
        self.recipe('app','pkgbase = app\nmakedepends = tool\npkgname = app\n')
        self.recipe('tool','pkgbase = tool\npkgname = tool\n')
        before={'base':'1'};baseline=M['PackageIntegrityBaseline']([],[])
        scope={'uuid':'fixture','graph_root':'/graph','primary':'arch-apps'}
        self.record.update(schema=2,state='failed',stage='aborted-without-mutation',mutation_started=False,protected=False,
                           resolution='unchanged-inventory-and-integrity-verified',environment='default',container_id=ID,
                           action='external-install',targets=['app'],scope=scope,before=before,integrity_before=[],integrity_no_extract=[],
                           build_package='app',reviewed_package_outputs=['app'],failure_stage='dependency-resolution')
        build=mock.Mock(return_value=[{'package':'tool','version':'1-1','recipe_package':'tool'}])
        journal=mock.Mock();mutate=mock.Mock()
        with mock.patch.dict(M,{'MAN':self.state/'exports.json','ready_environment':lambda *_:'arch-apps','environment_id':lambda _:ID,
                                'pending_transactions':lambda *_:[],'package_versions':lambda:before,'package_health':lambda **kw:baseline,
                                'box':mock.Mock(),'write_transaction':journal,'isolated_build_recipe':build,'guarded_pacman':mutate,
                                'show_recipe_review':mock.Mock()}),mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='y'),contextlib.redirect_stdout(io.StringIO()):
            M['transaction_build_dependency'](self.record,{'scope':scope,'environments':{}},'tool')
        self.assertEqual(self.record['id'],TX);self.assertEqual(self.record['build_dependencies']['tool']['state'],'ready')
        self.assertEqual(self.record['build_package'],'app');self.assertEqual(self.record['reviewed_package_outputs'],['app'])
        self.assertFalse(self.record['mutation_started']);self.assertFalse(self.record['protected'])
        self.assertTrue(build.call_args.kwargs['dependency_only']);mutate.assert_not_called()

    def test_dependency_artifact_cannot_be_installed_as_original_request_after_failure(self):
        self.record.update(isolated_build=True,state='failed',dependency_build_active='tool',targets=['app'],
                           isolated_artifacts=[{'package':'tool'}])
        with self.assertRaisesRegex(RuntimeError,'preserved outputs'):M['transaction_install_saved_artifacts'](self.record,{})

    def test_builder_exact_artifact_preview_never_marks_target_mutated(self):
        before={'base':'1'};target_record={'id':TX,'mutation_started':False}
        package={'package':'tool','version':'1-1','recipe_package':'tool'}
        calls=[]
        def guarded(*args,**kwargs):
            self.assertIsNone(M['ACTIVE_PACKAGE_TRANSACTION'])
            calls.append((args,kwargs));before.update(kwargs['exact_inventory'])
        with mock.patch.dict(M,{'ACTIVE_PACKAGE_TRANSACTION':target_record,'builder_dependency_artifacts':lambda *args:[package],
                                'direct_package_preflight':lambda targets:{'base-devel':'1','git':'1'},
                                'package_versions':lambda:before.copy(),'guarded_pacman':guarded,
                                'stage_reviewed_artifact':lambda *args:'/builder/tool.pkg.tar.zst','artifact_install_preview':lambda args:{'tool':'1-1'},
                                'missing_build_dependencies':lambda dependencies:[],'write_transaction':mock.Mock()}):
            M['install_builder_dependencies'](target_record,{},'app',['tool'],'/builder')
        self.assertTrue(any(args[0]=='-U' for args,kwargs in calls))
        self.assertFalse(target_record['mutation_started'])

    def test_artifact_preview_refuses_ambiguous_provider(self):
        result=SimpleNamespace(returncode=0,stdout='tool\t1-1\n',stderr='There are 2 providers available for example:')
        with mock.patch.object(M['sp'],'run',return_value=result):
            with self.assertRaisesRegex(RuntimeError,'provider'):M['artifact_install_preview'](['--','/tool.pkg.tar.zst'])


class AtomicAURBatchTests(DependencyFixture):
    def setUp(self):
        super().setUp()
        self.app=self.recipe('app','pkgbase = app\ndepends = tool\npkgname = app\n')
        self.tool=self.recipe('tool','pkgbase = tool\npkgname = tool\n')
        self.record.update(targets=['app','tool'],before={'base':'1'},state='pending',mutation_started=False)
        self.recipes=[(name,base/'working'/'PKGBUILD','c'*40,self.record['recipe_reviews'][name]['approved_manifest']['PKGBUILD']['sha256'])
                      for name,base in (('app',self.app),('tool',self.tool))]
        self.outputs={name:{'package':name,'version':'1-1','sha256':letter*64,'recipe_package':name} for name,letter in (('app','a'),('tool','b'))}

    def test_topological_batch_builds_artifacts_before_one_target_install(self):
        built=[]
        def build(data,source,approved,**kwargs):
            name=approved[0];built.append(name)
            self.assertTrue(kwargs['dependency_only'])
            self.assertFalse(self.record['mutation_started'])
            return [self.outputs[name]]
        install=mock.Mock()
        with mock.patch.dict(M,{'ACTIVE_PACKAGE_TRANSACTION':self.record,'isolated_build_recipe':build,
                                'package_versions':lambda:{'base':'1'},'write_transaction':mock.Mock(),
                                'install_isolated_artifacts':install}),contextlib.redirect_stdout(io.StringIO()):
            M['build_reviewed_aur_batch']({},self.recipes,resume=True)
        self.assertEqual(built,['tool','app'])
        self.assertTrue(self.record['batch_artifacts_complete'])
        self.assertEqual(self.record['reviewed_package_outputs'],['app','tool'])
        install.assert_called_once()
        self.assertEqual({item['package'] for item in install.call_args.args[2]},{'app','tool'})

    def test_failed_batch_keeps_completed_artifact_without_target_install(self):
        def build(data,source,approved,**kwargs):
            if approved[0]=='app':raise RuntimeError('later build failed')
            return [self.outputs['tool']]
        install=mock.Mock()
        with mock.patch.dict(M,{'ACTIVE_PACKAGE_TRANSACTION':self.record,'isolated_build_recipe':build,
                                'package_versions':lambda:{'base':'1'},'write_transaction':mock.Mock(),'install_isolated_artifacts':install}):
            with self.assertRaisesRegex(RuntimeError,'later build failed'):M['build_reviewed_aur_batch']({},self.recipes,resume=True)
        self.assertIn('tool',self.record['batch_artifacts']);self.assertFalse(self.record['batch_artifacts_complete'])
        install.assert_not_called()

    def test_retry_reuses_unchanged_completed_batch_artifact(self):
        def first(data,source,approved,**kwargs):
            if approved[0]=='app':raise RuntimeError('later build failed')
            return [self.outputs['tool']]
        install=mock.Mock()
        with mock.patch.dict(M,{'ACTIVE_PACKAGE_TRANSACTION':self.record,'isolated_build_recipe':first,
                                'package_versions':lambda:{'base':'1'},'write_transaction':mock.Mock(),'install_isolated_artifacts':install}):
            with self.assertRaises(RuntimeError):M['build_reviewed_aur_batch']({},self.recipes,resume=True)
        second=mock.Mock(return_value=[self.outputs['app']])
        with mock.patch.dict(M,{'ACTIVE_PACKAGE_TRANSACTION':self.record,'isolated_build_recipe':second,
                                'package_versions':lambda:{'base':'1'},'write_transaction':mock.Mock(),
                                'verify_saved_artifact_file':mock.Mock(),'install_isolated_artifacts':install}),contextlib.redirect_stdout(io.StringIO()):
            M['build_reviewed_aur_batch']({},self.recipes,resume=True)
        second.assert_called_once();self.assertEqual(second.call_args.args[2][0],'app')
        install.assert_called_once()

    def test_conflicting_output_identity_is_never_silently_accepted(self):
        with self.assertRaisesRegex(RuntimeError,'conflict'):
            M['combine_reviewed_artifacts']([[self.outputs['app']],[{**self.outputs['app'],'sha256':'d'*64}]])
        self.assertEqual(M['combine_reviewed_artifacts']([[self.outputs['app']],[self.outputs['app']]]),[self.outputs['app']])


class SourceContentTests(unittest.TestCase):
    def test_reviewed_source_specs_cover_arch_aliases_and_git_identity(self):
        metadata='source = renamed.tar.zst::https://example.invalid/release.tar.zst\nsource = git+https://example.invalid/project.git#tag=v1\nsource_x86_64 = patch.diff\nsource_aarch64 = other.diff\n'
        specs=M['reviewed_source_specs'](metadata,arch='x86_64')
        self.assertEqual(set(specs),{'renamed.tar.zst','project','patch.diff'})
        self.assertEqual(specs['project']['kind'],'git')
        with self.assertRaises(RuntimeError):M['reviewed_source_specs']('source = ../outside\n',arch='x86_64')
        with self.assertRaises(RuntimeError):M['reviewed_source_specs']('source = same::https://a.invalid/x\nsource = same::https://b.invalid/x\n',arch='x86_64')

    def test_download_digest_is_recorded_and_detects_changed_source(self):
        source='source = data.tar.zst::https://example.invalid/file.tar.zst\n'
        def capture(*args):
            if args[0]=='readlink':return '/work/data.tar.zst\n'
            if args[0]=='/bin/sh':return 'file\n'
            if args[0]=='sha256sum':return 'b'*64+'  /work/data.tar.zst\n'
            if args[0]=='stat':return '123\n'
            raise AssertionError(args)
        with mock.patch.dict(M,{'capture':capture}):
            result=M['build_source_artifact_digests']('/work',source)
        self.assertEqual(result['data.tar.zst']['sha256'],'b'*64)
        self.assertEqual(result['data.tar.zst']['size'],123)
        record={'recipe_reviews':{'app':{'generated_srcinfo':source,'source_artifacts':{'data.tar.zst':{'sha256':'a'*64}}}}}
        with mock.patch.dict(M,{'build_source_revisions':lambda _: {},'build_source_artifact_digests':lambda *a:result}):
            with self.assertRaisesRegex(RuntimeError,'digest changed'):
                M['verify_reviewed_build_sources'](record,'app',Path('/work/PKGBUILD'),'/work',{})

    def test_changed_source_contents_require_approval(self):
        record={'recipe_reviews':{'app':{'generated_srcinfo':'source = data\n','prior_source_artifacts':{'data':{'sha256':'a'*64}}}}}
        changed={'data':{'sha256':'b'*64,'kind':'file','size':1}}
        journal=mock.Mock()
        with mock.patch.dict(M,{'build_source_revisions':lambda _: {},'build_source_artifact_digests':lambda *a:changed,'write_transaction':journal}),mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='n'),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'declined'):M['review_build_sources'](record,'app',Path('/work/PKGBUILD'),'/work')
        journal.assert_not_called()
        with mock.patch.dict(M,{'build_source_revisions':lambda _: {},'build_source_artifact_digests':lambda *a:changed,'write_transaction':journal}),mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='y'),contextlib.redirect_stdout(io.StringIO()):
            M['review_build_sources'](record,'app',Path('/work/PKGBUILD'),'/work')
        self.assertEqual(record['recipe_reviews']['app']['source_artifacts'],changed)

    def test_every_git_source_requires_revision_evidence(self):
        record={'recipe_reviews':{'app':{'generated_srcinfo':'source = git+https://example.invalid/one.git\nsource = git+https://example.invalid/two.git\n'}}}
        with mock.patch.dict(M,{'build_source_revisions':lambda _:{'one':{'head':'a'*40}}}):
            with self.assertRaisesRegex(RuntimeError,'every reviewed Git'):M['review_build_sources'](record,'app',Path('/work/PKGBUILD'),'/work')


if __name__=='__main__':unittest.main()
