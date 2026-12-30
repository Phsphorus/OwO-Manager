import contextlib
import hashlib
import io
import json
import os
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import switch_root
import test_switch_root as old_switch_tests

NS=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='release32_tests')
M=NS['transaction_command'].__globals__


class RelocationTests(unittest.TestCase):
    def test_render_preserves_original_role_and_changes_only_destination_and_dependencies(self):
        original=old_switch_tests.FSTAB;args=old_switch_tests.ARGS
        for initial in (original,original.replace(b'ntfs3 ro,nosuid',b'ntfs3 rw,nosuid')):
            result=switch_root.render_fstab(initial,*args,relocate=True)
            self.assertEqual(result.splitlines()[1],initial.splitlines()[1])
            self.assertIn(b'UUID=BBBB /run/media/deck/FilesB ntfs3 rw,',result)
            self.assertIn(b'x-systemd.requires-mounts-for=/run/media/deck/FilesB',result)
            self.assertIn(b'x-systemd.requires=var-mnt-Linux.mount',result)
        old=switch_root.render_fstab(original,*args)
        self.assertIn(b'UUID=AAAA /run/media/deck/FilesA ntfs3 ro,',old)

    def test_relocation_retains_root_journal_and_exact_cancel_bytes(self):
        fixture=old_switch_tests.SwitchWorkflowTests();fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        result=fixture.run_action('stage-relocate',*old_switch_tests.ARGS[1:4],old_switch_tests.ARGS[0],'inner-uuid')
        self.assertEqual(result['selection'],'relocation')
        status=fixture.run_action('status')
        self.assertEqual(status['original_role'],'rw');self.assertEqual(status['destination_role'],'rw')
        journal=fixture.home/'.owo-switch-state'/result['id']/'record.json'
        record=json.loads(journal.read_text())
        self.assertEqual(record['version'],3);self.assertEqual(record['candidate_inode'],os.fstat(fixture.fd).st_ino)
        self.assertEqual(fixture.run_action('cancel')['result'],'cancelled')
        self.assertEqual(fixture.fstab.read_bytes(),old_switch_tests.FSTAB)

    def test_relocation_corrupt_check_and_interrupted_precommit(self):
        fixture=old_switch_tests.SwitchWorkflowTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        args=(*old_switch_tests.ARGS[1:4],old_switch_tests.ARGS[0],'inner-uuid')
        with mock.patch.object(switch_root,'verify_pair',side_effect=ValueError('Images differ')):
            with self.assertRaisesRegex(ValueError,'differ'):fixture.run_action('stage-relocate',*args)
        self.assertFalse(fixture.marker.exists());self.assertEqual(fixture.fstab.read_bytes(),old_switch_tests.FSTAB)
        with mock.patch.object(switch_root,'stable_file',side_effect=ValueError('interrupted')):
            with self.assertRaisesRegex(ValueError,'interrupted'):fixture.run_action('stage-relocate',*args)
        self.assertTrue(fixture.marker.exists());self.assertEqual(fixture.run_action('status')['fstab_state'],'original')
        fixture.run_action('cancel');self.assertEqual(fixture.fstab.read_bytes(),old_switch_tests.FSTAB)

    def test_relocation_finalize_requires_reboot_and_exact_verifier(self):
        fixture=old_switch_tests.SwitchWorkflowTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        fixture.run_action('stage-relocate',*old_switch_tests.ARGS[1:4],old_switch_tests.ARGS[0],'inner-uuid')
        with self.assertRaisesRegex(ValueError,'Reboot'):fixture.run_action('finalize')
        fixture.boot[0]='22222222-2222-2222-2222-222222222222'
        with mock.patch.object(switch_root,'verify_active',side_effect=ValueError('wrong inode')):
            with self.assertRaisesRegex(ValueError,'inode'):fixture.run_action('finalize')
        self.assertTrue(fixture.marker.exists())
        with mock.patch.object(switch_root,'verify_active') as verify,mock.patch.object(switch_root,'verify_relocation_dependents'):
            result=fixture.run_action('finalize')
        self.assertEqual(verify.call_args.args[0]['original_role'],'rw')
        self.assertIn('stale',result['note']);self.assertFalse(fixture.marker.exists())

    def test_copy_refuses_readonly_destination_and_existing_image(self):
        plan={'source':{'mode':'ro'},'destination':{'mode':'ro'},'active_image':{'status':'unavailable'},
              'destination_exists':False,'copy_space_available':True}
        copy=mock.Mock()
        with mock.patch.dict(M,{'relocation_plan':lambda *a:plan,'storage_switch_guard':lambda:None,
                                'metadata_restore_guard':lambda:None,'replication_job_run':copy}):
            args=['copy','/a','/b','/b/image','--apply']
            with self.assertRaisesRegex(RuntimeError,'read/write'):M['storage_relocation_command'](args)
            plan['destination_exists']=True
            with self.assertRaisesRegex(RuntimeError,'already exists'):M['storage_relocation_command'](args)
            copy.assert_not_called()

    def test_copy_uses_existing_resumable_offline_verified_path(self):
        plan={'source':{'mode':'ro'},'destination':{'mode':'rw'},'active_image':{'status':'unavailable'},
              'destination_exists':False,'copy_space_available':True}
        copy=mock.Mock()
        with mock.patch.dict(M,{'relocation_plan':lambda *a:plan,'storage_switch_guard':lambda:None,
                                'metadata_restore_guard':lambda:None,'replication_inspect':lambda *a:{},
                                'sync_offline_image_exclusion':lambda *a:('software/image',None,None),'replication_job_run':copy,'relocation_protect_directories':mock.Mock()}):
            M['storage_relocation_command'](['copy','/a','/b','/b/software/image','--apply'])
        copy.assert_called_once_with(source='/a',replica='/b',selection='software/image',destination='software/image',
                                     filesystem_check=True,offline=True,auto_manifest=True,_relocation=True)


class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.state=Path(self.tmp.name);self.ident='a'*64;self.scope={'uuid':'inner','graph_root':'/graph','primary':'arch-apps'}
        self.data={'packages':['htop'],'apps':[]};self.before={'htop':'1'}
        self.patch=mock.patch.dict(M,{'STATE':self.state,'MAN':self.state/'exports.json','BOX':'arch-apps',
            'environment_scope':lambda:self.scope,'environment_id':lambda *a:self.ident,'storage_preflight':mock.Mock(),
            'guard':mock.Mock(),'sync':mock.Mock(),'package_health':mock.Mock(return_value=[]),
            'package_versions':mock.Mock(return_value=self.before.copy())})
        self.patch.start();self.addCleanup(self.patch.stop)

    def record(self):return M['read_transaction'](next((self.state/'transactions').glob('*.json')).stem)

    def test_pre_mutation_resolution_failure_releases_barrier_with_evidence(self):
        with self.assertRaisesRegex(RuntimeError,'missing package'):
            with M['primary_transaction'](self.data,'install',['missing']):
                M['transaction_stage']('dependency-resolution');raise RuntimeError('missing package')
        record=self.record()
        self.assertEqual(record['schema'],2);self.assertEqual(record['stage'],'aborted-without-mutation')
        self.assertEqual(record['integrity_before'],[]);self.assertEqual(record['after'],self.before)
        self.assertEqual(record['failure_stage'],'dependency-resolution');M['transaction_barrier'](self.scope,self.ident)

    def test_post_mutation_failure_retains_barrier_even_if_inventory_unchanged(self):
        with self.assertRaises(RuntimeError):
            with M['primary_transaction'](self.data,'install',['vim']):
                M['transaction_stage']('package-mutation',mutation=True);raise RuntimeError('mutation failed')
        self.assertEqual(self.record()['stage'],'recoverable-failure')
        self.assertTrue(self.record()['mutation_started'])
        with self.assertRaisesRegex(RuntimeError,'Unresolved'):M['transaction_barrier'](self.scope,self.ident)

    def test_preexisting_locale_directory_kept_and_new_omission_rejected(self):
        locale=[['iputils','/usr/share/locale/zh_Hant/']]
        M['package_health'].side_effect=[locale,locale]
        with M['primary_transaction'](self.data,'install',['vim']):pass
        self.assertEqual(self.record()['integrity_exceptions'],locale)
        M['package_health'].side_effect=[locale,locale+[['vim','/usr/share/doc/vim/help.txt']]]
        with self.assertRaisesRegex(RuntimeError,'New missing'):
            with M['primary_transaction'](self.data,'install',['vim']):pass
        self.assertEqual(M['documentation_missing_rows']('iputils /usr/share/locale/zh_Hant/'),[tuple(locale[0])])
        self.assertEqual(M['documentation_missing_rows']('libcap /usr/share/doc/libcap/examples/capability.conf'),[('libcap','/usr/share/doc/libcap/examples/capability.conf')])
        for path in ('/etc/capability.conf','/usr/bin/vim','/usr/lib/libc.so.6','/usr/share/doc/test/lib.so.1','/usr/share/locale/fr/LC_MESSAGES/test.so'):
            with self.assertRaisesRegex(RuntimeError,'non-documentation'):M['documentation_missing_rows']('vim '+path)

    def test_verified_retry_reuses_original_identity(self):
        with self.assertRaises(RuntimeError):
            with M['primary_transaction'](self.data,'install',['vim']):
                M['transaction_stage']('dependency-resolution');raise RuntimeError('missing')
        original=self.record()
        with M['primary_transaction'](self.data,'install',['vim'],retry_record=original):pass
        result=self.record();self.assertEqual(result['id'],original['id']);self.assertEqual(result['state'],'complete')
        self.assertEqual(result['attempts'][0]['failure_stage'],'dependency-resolution')

    def test_named_aur_uses_existing_approval_and_original_registry(self):
        source=self.state/'PKGBUILD';source.write_text('pkgname=sample\n')
        recipe=('sample',source,'b'*40,'c'*64);entry={'container':'owo-env-'+'b'*16,'container_id':self.ident,'state':'ready','packages':[]}
        data={'schema':1,'scope':self.scope,'environments':{'audio':entry}}
        def build(target,*a,**kw):target['packages']=['sample']
        versions=mock.Mock(side_effect=[self.before,{**self.before,'sample':'1'}])
        with mock.patch.dict(M,{'approved_aur_recipes':mock.Mock(return_value=contextlib.nullcontext([recipe])),
                                'box':mock.Mock(),'package_versions':versions,'build_recipe':mock.Mock(side_effect=build),
                                'sync_environment_exports':mock.Mock()}):
            tid=M['environment_mutation'](data,'audio','install',['aur:sample'])
            M['build_recipe'].assert_called_once_with(entry,source,approved=('sample','b'*40,'c'*64),registry=data)
            M['sync_environment_exports'].assert_called_once_with(data,'audio')
        record=M['read_transaction'](tid);self.assertEqual(record['action'],'external-install');self.assertEqual(record['state'],'complete')

    def test_subprocess_error_excludes_embedded_code(self):
        error=subprocess.CalledProcessError(1,['sudo','python3','-c','PRIVATE HELPER '*1000])
        output=M['concise_error'](error)
        self.assertIn('exit 1',output);self.assertNotIn('PRIVATE HELPER',output)


class BuildRecoveryTests(unittest.TestCase):
    def test_compiler_diagnostics_preserve_evidence_without_applying_override(self):
        lines=['gcc -c pmars.c','error: conflicting types for function f','error: too many arguments to function f']
        result=M['classify_build_output'](lines)
        self.assertEqual(result[0]['category'],'legacy-c-compiler');self.assertIn('gnu99',result[0]['guidance'])
        self.assertIn('conflicting types',result[0]['evidence'][0])
        signature=M['classify_build_output'](['FAILED (unknown public key DEADBEEF12345678)'])
        self.assertEqual(signature[0]['category'],'signature-verification');self.assertIn('fingerprint',signature[0]['guidance'])

    def test_recipe_tree_original_is_preserved_and_upstream_change_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);source=root/' checkout';source.mkdir();recipe=source/'PKGBUILD';recipe.write_text('pkgname=sample\n')
            (source/'patch').write_text('original patch')
            state=root/'state';state.mkdir();record={'id':'a'*16}
            commit='b'*40;manifest=M['recipe_tree_manifest'](source);digest=manifest['PKGBUILD']['sha256']
            approved={ (str(recipe),commit):manifest }
            with mock.patch.dict(M,{'STATE':state,'APPROVED_RECIPE_TREES':approved,'write_transaction':mock.Mock()}):
                working=M['preserve_build_recipe'](record,recipe,('sample',commit,digest))
                working.write_text('pkgname=sample\nCC="gcc -std=gnu99"\n')
                original=working.parent.parent/'original'/'PKGBUILD'
                self.assertEqual(original.read_text(),'pkgname=sample\n')
                with contextlib.redirect_stdout(io.StringIO()) as out:M['show_recipe_review'](record,show_diff=True)
                self.assertIn('gnu99',out.getvalue());self.assertIn('changed_files',out.getvalue())
                (source/'patch').write_text('changed upstream')
                with self.assertRaisesRegex(RuntimeError,'changed before staging'):
                    M['preserve_build_recipe']({'id':'c'*16},recipe,('sample',commit,digest))




class RelocationPreparationTests(unittest.TestCase):
    def fixture(self):
        fixture=old_switch_tests.SwitchWorkflowTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        self.fixture_state=fixture
        args=old_switch_tests.ARGS
        mounts={args[1]:{'uuid':'AAAA','fsroot':'/','maj:min':'1:1'},args[2]:{'uuid':'BBBB','fsroot':'/','maj:min':'2:2'}}
        self.patch=mock.patch.multiple(switch_root,find_mount=mock.Mock(side_effect=mounts.__getitem__),
            verify_relocation_source_active=mock.Mock(),shutil_disk_free=mock.Mock(return_value=100*1024**3))
        self.patch.start();self.addCleanup(self.patch.stop)
        return fixture

    def test_preparation_journal_recovers_from_mount_failure_and_commits_same_id(self):
        fixture=self.fixture();args=(*old_switch_tests.ARGS[1:4],old_switch_tests.ARGS[0],'inner-uuid')
        original=os.path.lexists
        with mock.patch.object(switch_root.os.path,'lexists',wraps=original) as exists:
            # Candidate path is synthetic for the fixture, irrespective of live host files.
            exists.side_effect=lambda path:False if str(path)==args[2] else original(path)
            result=fixture.run_action('relocate-begin',*args)
        self.assertEqual(result['result'],'planned');self.assertEqual(fixture.fstab.read_bytes(),old_switch_tests.FSTAB)
        def interruption(original,record,save_phase):
            save_phase('quiescing');save_phase('mount-preparation');raise subprocess.CalledProcessError(1,['mount'])
        with mock.patch.object(switch_root,'relocation_prepare_mounts',side_effect=interruption):
            with self.assertRaises(subprocess.CalledProcessError):fixture.run_action('relocate-prepare')
        self.assertTrue(fixture.marker.exists());self.assertEqual(fixture.run_action('status')['phase'],'mount-preparation')
        with mock.patch.object(switch_root,'relocation_prepare_mounts',side_effect=lambda o,r,save:save('copy-ready')):
            self.assertEqual(fixture.run_action('relocate-prepare')['result'],'copy-ready')
        with self.assertRaisesRegex(ValueError,'sealed'):fixture.run_action('stage-relocate',*args)
        with mock.patch.object(switch_root,'relocation_seal_mounts',side_effect=lambda o,r,save:save('verification-ready')):
            fixture.run_action('relocate-seal')
        committed=fixture.run_action('stage-relocate',*args)
        self.assertEqual(committed['id'],result['id']);self.assertEqual(fixture.run_action('status')['fstab_state'],'switched')
        fixture.run_action('cancel');self.assertEqual(fixture.fstab.read_bytes(),old_switch_tests.FSTAB)

    def test_ntfs_mount_mode_uses_unmount_then_safe_mount_and_can_retry(self):
        import stat
        mount='/fixture/replica';uuid='BBBB';node=SimpleNamespace(st_mode=stat.S_IFBLK,st_rdev=os.makedev(8,2))
        rows=[(mount,'8:2','/',{'ro'})];calls=[];fail=[True]
        def run(argv,**kwargs):
            calls.append(argv)
            if argv[0].endswith('umount'):rows.clear()
            else:
                if fail[0]:raise subprocess.CalledProcessError(32,argv)
                rows.append((mount,'8:2','/',{'rw'}))
            return SimpleNamespace(returncode=0)
        with mock.patch.object(switch_root.os,'stat',return_value=node),mock.patch.object(switch_root,'mount_rows',side_effect=lambda:rows.copy()), \
             mock.patch.object(switch_root,'find_mount',return_value={'uuid':uuid,'fstype':'ntfs3'}), \
             mock.patch.object(switch_root,'check_program',side_effect=lambda p:p),mock.patch.object(switch_root.subprocess,'run',side_effect=run):
            with self.assertRaises(subprocess.CalledProcessError):switch_root.relocation_volume({},mount,uuid,'ntfs3','rw')
            self.assertEqual(rows,[])
            fail[0]=False;self.assertEqual(switch_root.relocation_volume({},mount,uuid,'ntfs3','rw'),'8:2')
        self.assertEqual(calls,[['/usr/bin/umount','--',mount],['/usr/bin/mount','-o','rw','--',mount],['/usr/bin/mount','-o','rw','--',mount]])
        self.assertFalse(any('force' in arg for command in calls for arg in command))

    def test_unsafe_ntfs_options_refused(self):
        original=old_switch_tests.FSTAB.replace(b'ntfs3 ro,nosuid',b'ntfs3 ro,force,nosuid')
        with self.assertRaisesRegex(ValueError,'Unsafe NTFS'):
            switch_root.relocation_fstab_modes(original,{'old_mount':old_switch_tests.ARGS[1],'new_mount':old_switch_tests.ARGS[2]})


class GPUAndCapacityTests(unittest.TestCase):
    def test_functional_gpu_verification_does_not_infer_compute_from_smi(self):
        ident='a'*64;host={'kernel':'new','nvidia':{'kernel_module_compatible':False,'host_utility':{'status':'passed'}},
                            'devices':[{'vendor':'0x1002','driver':'amdgpu'}]}
        runner=mock.Mock(return_value={'status':'passed'})
        with mock.patch.dict(M,{'environment_id':lambda *a:ident,'ready_environment':lambda *a:'arch-apps','gpu_run_probe':runner}):
            report=M['gpu_environment_report']({},'default',['cuda','rocm','nvenc'],host=host)
        self.assertFalse(report['ready']);self.assertEqual(report['capabilities']['cuda']['status'],'blocked')
        self.assertEqual(report['capabilities']['nvenc']['status'],'blocked')
        self.assertEqual(report['capabilities']['rocm']['status'],'passed')
        self.assertIn('torch.version.hip',runner.call_args_list[1].args[0][-1])

    def test_cuda_vulkan_nvenc_and_nvdec_probe_real_capability_commands(self):
        host={'kernel':'new','nvidia':{'kernel_module_compatible':True},'devices':[]};ident='a'*64
        runner=mock.Mock(return_value={'status':'passed'})
        caps=['cuda','vulkan','nvenc','nvdec']
        with mock.patch.dict(M,{'environment_id':lambda *a:ident,'ready_environment':lambda *a:'arch-apps','gpu_run_probe':runner}):
            report=M['gpu_environment_report']({},'default',caps,host=host)
        self.assertTrue(report['ready']);self.assertIn('cuLaunchKernel',runner.call_args_list[1].args[0][-1])
        self.assertIn('vkCmdDispatch',runner.call_args_list[2].args[0][-1])
        self.assertIn('h264_nvenc',runner.call_args_list[3].args[0])
        self.assertIn('h264_cuvid',runner.call_args_list[4].args[0][-1])

    def test_kernel_change_preserves_prior_driver_artifact(self):
        with tempfile.TemporaryDirectory() as d,mock.patch.dict(M,{'STATE':Path(d)}):
            old={'host':{'kernel':'kernel-a','nvidia':{'kernel_artifact':{'sha256':'a'*64}}},'ready':True}
            M['gpu_save_report']('default',old)
            new={'host':{'kernel':'kernel-b','nvidia':{}},'ready':False}
            M['gpu_save_report']('default',new)
            saved=M['gpu_saved_report']('default')
        self.assertEqual(saved['previous_kernel'],'kernel-a');self.assertEqual(saved['previous_nvidia_artifact']['sha256'],'a'*64)
        self.assertFalse(saved['ready'])

    def test_existing_driver_recovery_delegation_requires_trusted_service(self):
        calls=mock.Mock();host={'nvidia':{'loaded_module_version':None,'existing_service':{'verified_existing_service':False}}}
        with mock.patch.dict(M,{'gpu_host_inventory':lambda:host,'call':calls}):
            with self.assertRaisesRegex(RuntimeError,'root-owned'):M['gpu_restore_existing_runtime']()
            calls.assert_not_called()
        trusted={'nvidia':{'loaded_module_version':None,'existing_service':{'verified_existing_service':True,'active_state':'inactive'}}}
        ready={'nvidia':{'loaded_module_version':'610','kernel_module_compatible':True}}
        with mock.patch.dict(M,{'gpu_host_inventory':mock.Mock(side_effect=[trusted,ready]),'call':calls,'replication_update_guard':mock.Mock(),'gpu_inspect_artifacts':mock.Mock()}):
            M['gpu_restore_existing_runtime']()
        calls.assert_called_once_with('sudo','/usr/bin/systemctl','start','nvidia-compute.service')

    def test_capacity_separates_image_and_physical_backing(self):
        gib=M['GIB'];usage=SimpleNamespace(free=2*gib)
        identity={'size':72*gib,'allocated':72*gib,'source_free':10*gib,'image':'/image/Software.img'}
        with mock.patch.dict(M,{'growth_identity':lambda:identity,'settings':lambda:{'auto_grow':True}}),mock.patch.object(M['shutil'],'disk_usage',return_value=usage):
            report=M['storage_capacity_report'](38*gib)
            self.assertFalse(report['fits_image']);self.assertFalse(report['fits_physical_backing']);self.assertFalse(report['can_install_with_policy'])
            identity['source_free']=100*gib
            report=M['storage_capacity_report'](38*gib)
            self.assertTrue(report['fits_physical_backing']);self.assertTrue(report['can_install_with_policy'])
            self.assertEqual(report['image_logical_bytes'],72*gib)

    def test_split_recipe_selects_required_sibling_and_excludes_unrelated_output(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);source=root/'PKGBUILD';source.touch()
            (root/'.SRCINFO').write_text('pkgbase = sample\n\tmakedepends = gcc\n\tpkgname = sample\n\tdepends = sample-lib>=1\n\tpkgname = sample-lib\n\tdepends = zlib\n\tpkgname = unrelated\n\tdepends = other\n')
            deps,selected,declared=M['source_recipe_dependencies'](source,'sample')
        self.assertEqual(deps,['gcc','zlib']);self.assertEqual(selected,{'sample','sample-lib'});self.assertIn('unrelated',declared)





class ProviderAndBuildContinuationTests(unittest.TestCase):
    def test_provider_choice_validation_and_named_plan_pins_choice(self):
        choice={'status':'providers','detail':'Choose provider','add':{},'remove':{},'virtual_target':'java-runtime',
                'providers':[{'package':'jre17-openjdk','version':'17-1','repository':'extra','provides':'java-runtime=17'}]}
        self.assertEqual(M['parse_dependency_plan'](json.dumps(choice)),choice)
        invalid=dict(choice,providers=[dict(choice['providers'][0],provides='other')])
        with self.assertRaisesRegex(RuntimeError,'provider inventory'):M['parse_dependency_plan'](json.dumps(invalid))
        selected={'status':'compatible','detail':'safe','add':{'jre17-openjdk':'17-1'},'remove':{},'_before':{}}
        data={'scope':{},'environments':{}};mutation=mock.Mock()
        with tempfile.TemporaryDirectory() as d,mock.patch.dict(M,{'STATE':Path(d),'configured_checkpoint':lambda:False,
                'environment_scope':lambda:{},'environment_registry':lambda scope:data,'dependency_plan':mock.Mock(side_effect=[choice,selected]),
                'environment_mutation':mutation}):
            M['provider_command'](['install','audio','java-runtime','jre17-openjdk','--apply'])
        self.assertEqual(mutation.call_args.kwargs['plan']['provider_selection'],{'java-runtime':'jre17-openjdk'})
        self.assertFalse(mutation.call_args.kwargs['refresh'])

    def test_acquired_source_revision_change_requires_review(self):
        with tempfile.TemporaryDirectory() as d:
            source=Path(d)/'PKGBUILD';source.touch();(source.parent/'.SRCINFO').write_text('source = git+https://example.invalid/repo.git\n')
            prior={'repo':{'head':'a'*40,'refs_sha256':'a'*64}};current={'repo':{'head':'b'*40,'refs_sha256':'b'*64}}
            record={'recipe_reviews':{'sample':{'prior_source_revisions':prior}}}
            with mock.patch.dict(M,{'build_source_revisions':lambda work:current,'write_transaction':mock.Mock()}), \
                 mock.patch.object(M['sys'].stdin,'isatty',return_value=True),mock.patch('builtins.input',return_value='n'):
                with self.assertRaisesRegex(RuntimeError,'declined'):M['review_build_sources'](record,'sample',source,'/work')
            with mock.patch.dict(M,{'build_source_revisions':lambda work:current,'write_transaction':mock.Mock()}), \
                 mock.patch.object(M['sys'].stdin,'isatty',return_value=True),mock.patch('builtins.input',return_value='y'):
                self.assertEqual(M['review_build_sources'](record,'sample',source,'/work'),current)
            self.assertEqual(record['recipe_reviews']['sample']['source_revisions'],current)

    def test_source_acquisition_and_build_commands_keep_signature_checks(self):
        for kwargs,flag in (({'syncdeps':False,'source_only':True},'--verifysource'),({'syncdeps':False,'holdver':True},'--holdver')):
            process=SimpleNamespace(stdout=io.StringIO('verified\n'),wait=lambda:0)
            with mock.patch.object(M['sp'],'Popen',return_value=process):
                _,_,cmd=M['aur_makepkg_once']('/work','/out',**kwargs)
            text=' '.join(cmd);self.assertIn(flag,text);self.assertNotIn('--syncdeps',text)
            self.assertNotIn('--skippgpcheck',text);self.assertNotIn('--skipchecksums',text)

    def test_completed_override_reuse_is_revision_bound_and_reapproved(self):
        with tempfile.TemporaryDirectory() as d:
            state=Path(d)/'state';state.mkdir();tid='a'*16;commit='b'*40
            path=state/'build-recovery'/tid/'sample';original=path/'original';original.mkdir(parents=True);working=path/'working';working.mkdir()
            (original/'PKGBUILD').write_text('pkgname=sample\n');(working/'PKGBUILD').write_text('pkgname=sample\nCC="gcc -std=gnu99"\n')
            saved=M['recipe_tree_manifest'](original);modified=M['recipe_tree_manifest'](working)
            record={'id':tid,'state':'complete','recipe_reviews':{'sample':{'upstream_commit':commit,'original_manifest':saved,'approved_manifest':modified}}}
            checkout=Path(d)/'checkout';checkout.mkdir();(checkout/'PKGBUILD').write_text('pkgname=sample\n')
            new=Path(d)/'new';new.mkdir();(new/'PKGBUILD').write_text('pkgname=sample\n')
            with mock.patch.dict(M,{'STATE':state,'APPROVED_RECIPE_ORIGINALS':{},'APPROVED_RECIPE_OVERRIDE_REVISIONS':{}}):
                M['save_recipe_override'](record,'sample')
                with mock.patch('builtins.input',return_value='y') as approve:
                    recipe,manifest=M['review_saved_override']('sample',commit,checkout,saved)
                    self.assertIn('gnu99',recipe.read_text());self.assertEqual(manifest,modified);approve.assert_called_once()
                with mock.patch('builtins.input') as approve:
                    recipe,manifest=M['review_saved_override']('sample','c'*40,new,saved)
                    self.assertEqual(recipe,new/'PKGBUILD');approve.assert_not_called()
                (checkout/'PKGBUILD').write_text('pkgname=sample\n# changed upstream\n')
                with self.assertRaisesRegex(RuntimeError,'does not match'):
                    M['review_saved_override']('sample',commit,checkout,M['recipe_tree_manifest'](checkout))

    def test_exact_cached_repair_checks_signature_and_identity(self):
        path='/var/cache/pacman/pkg/sample-1-1-x86_64.pkg.tar.zst';signature=path+'.sig';verify=mock.Mock()
        def capture(*args):
            if args[0]=='find':return path+'\n'+signature+'\n'
            if args[0]=='pacman':return 'sample 1-1\n'
            if args[0]=='stat':return '0 644 1\n'
            if args[0]=='sha256sum':return 'a'*64+'  '+path
            if args[0]=='/bin/sh':return ''
            raise AssertionError(args)
        with mock.patch.dict(M,{'capture':capture,'rootbox':verify}):
            self.assertEqual(M['exact_cached_package']('sample','1-1'),(path,'a'*64))
            verify.assert_called_once_with('pacman-key','--verify',signature,path)
            with self.assertRaisesRegex(RuntimeError,'Exactly one'):M['exact_cached_package']('sample','2-1')


class ProtectedPathTests(unittest.TestCase):
    def test_copy_tree_skips_protected_directory_and_case_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/'source';replica=Path(tmp)/'replica';source.mkdir();replica.mkdir()
            (source/'DB'/'Software').mkdir(parents=True);(source/'DB'/'Software'/'image').write_text('source')
            (source/'other').write_text('copy me');(replica/'db'/'software').mkdir(parents=True)
            (replica/'db'/'software'/'image').write_text('recovery')
            flags=os.O_RDONLY|os.O_DIRECTORY;left=os.open(source,flags);right=os.open(replica,flags)
            report={'copied_files':0,'copied_bytes':0,'existing_skipped_unverified':0,'existing_matching':0,'existing_differing':0,'active_image_skipped':0,'unsupported_skipped':0}
            try:M['replication_copy_tree'](left,right,None,report,minimum_free=0,protected_paths=(('db','software'),))
            finally:os.close(left);os.close(right)
            self.assertEqual((replica/'db'/'software'/'image').read_text(),'recovery')
            self.assertFalse((replica/'DB'/'Software'/'image').exists());self.assertEqual((replica/'other').read_text(),'copy me')

    def test_rsync_protection_includes_both_actual_spellings(self):
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/'source';replica=Path(tmp)/'replica';(source/'DB'/'Software').mkdir(parents=True);(replica/'db'/'software').mkdir(parents=True)
            with mock.patch.dict(M,{'settings':lambda:{'replication_protected_paths':['db/Software']}}):
                paths=M['sync_configured_exclusions'](str(source),str(replica))
            self.assertEqual(paths,{'db/Software','DB/Software','db/software'})
            args=M['sync_rsync_arguments']('rsync',1,2,3,'image',True,paths)
            for path in paths:self.assertIn('--exclude=/'+path,args)
            self.assertIn('--delete-delay',args)





class BridgeAndResumeTests(unittest.TestCase):
    def test_nvidia_bridge_checks_version_and_exact_visible_library_identity(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d);version='610.57.04';versioned=path/('libcuda.so.'+version);versioned.write_bytes(b'cuda runtime')
            os.link(versioned,path/'libcuda.so.1')
            host={'nvidia':{'loaded_module_version':version,'kernel_module_compatible':True,'runtime_library_candidates':[{'path':d,'owner':0}]}}
            expected='\n'.join(f'{p.stat().st_dev}:{p.stat().st_ino}:{p.stat().st_size}' for p in sorted(path.iterdir()))+'\n'
            runner=mock.Mock(return_value={'status':'passed','stdout':expected})
            with mock.patch.dict(M,{'gpu_trusted_runtime_path':lambda p:True,'gpu_run_probe':runner}):
                bridge=M['gpu_nvidia_runtime_bridge'](host,'a'*64)
                self.assertEqual(bridge['status'],'verified-visible');self.assertEqual(bridge['container_path'],'/run/host'+d)
                runner.return_value={'status':'passed','stdout':'1:2:3\n'}
                self.assertEqual(M['gpu_nvidia_runtime_bridge'](host,'a'*64)['status'],'unavailable')
                (path/'libc.so.6').write_bytes(b'general host library')
                runner.reset_mock();self.assertEqual(M['gpu_nvidia_runtime_bridge'](host,'a'*64)['status'],'unavailable');runner.assert_not_called()

    def test_gpu_launch_bridge_is_a_positional_environment_argument(self):
        with mock.patch.dict(M,{'gpu_launch_bridge':lambda container:'/run/host/gpu-libs'}):
            argv=M['environment_launch_argv']('arch-apps',['/usr/bin/app','a;echo bad'])
        self.assertIn('/run/host/gpu-libs',argv);self.assertIn('a;echo bad',argv)
        self.assertIn('LD_LIBRARY_PATH',argv[6]);self.assertNotIn('a;echo bad',argv[6])

    def test_recovered_build_continues_original_transaction(self):
        with tempfile.TemporaryDirectory() as d:
            state=Path(d);ident='a'*64;scope={'uuid':'inner','graph_root':'/graph','primary':'arch-apps'};before={'htop':'1'};after={**before,'sample':'1-1'}
            with mock.patch.dict(M,{'STATE':state,'MAN':state/'exports.json','BOX':'arch-apps','environment_id':lambda *a:ident,
                                    'environment_scope':lambda:scope,'box':mock.Mock(),'guard':mock.Mock(),'sync':mock.Mock(),
                                    'package_health':mock.Mock(return_value=[]),'package_versions':mock.Mock(side_effect=[before,after])}):
                record=M['start_record'](scope,'default',ident,'external-install',['sample'],before,['htop'],None,[])
                root=M['build_recovery_directory'](record,'sample');original=root/'original';working=root/'working';original.mkdir(parents=True);working.mkdir()
                (original/'PKGBUILD').write_text('pkgname=sample\n');(working/'PKGBUILD').write_text('pkgname=sample\nCC="gcc -std=gnu99"\n')
                manifest=M['recipe_tree_manifest'](original)
                record.update(state='failed',stage='recoverable-failure',mutation_started=True,failure_stage='build-execution',build_prepared_inventory=before,
                              recipe_reviews={'sample':{'upstream_commit':'b'*40,'original_manifest':manifest,'approved_manifest':manifest}})
                M['write_transaction'](record)
                def build(data,source,**kwargs):
                    self.assertEqual(M['ACTIVE_PACKAGE_TRANSACTION']['id'],record['id']);self.assertTrue(kwargs['resume'])
                    self.assertIn('gnu99',source.read_text());data['packages']=['htop','sample']
                    M['transaction_stage']('package-mutation',mutation=True)
                with mock.patch.dict(M,{'build_recipe':mock.Mock(side_effect=build)}),mock.patch.object(M['sys'].stdin,'isatty',return_value=True),mock.patch('builtins.input',return_value='y'):
                    M['resume_build_transaction'](record,{'scope':scope,'environments':{}})
                saved=M['read_transaction'](record['id']);self.assertEqual(saved['state'],'complete');self.assertEqual(saved['after'],after)
                self.assertEqual(len(list((state/'transactions').glob('*.json'))),1)

    def test_dependency_mount_verification_checks_actual_image_device(self):
        target='/home/deck/.local/share/containers/storage';record={'old_mount':old_switch_tests.ARGS[1],'new_mount':old_switch_tests.ARGS[2],
            'root':'/var/mnt/Linux','image_uuid':'inner','dependents':[target]}
        row={'target':target,'fstype':'ext4','uuid':'inner','fsroot':'/Containers/storage','maj:min':'7:0'}
        response=SimpleNamespace(returncode=0,stdout=json.dumps({'filesystems':[row]}).encode())
        with mock.patch.object(switch_root,'find_mount',return_value={'maj:min':'7:0'}),mock.patch.object(switch_root,'check_program',side_effect=lambda x:x),mock.patch.object(switch_root.subprocess,'run',return_value=response):
            switch_root.verify_relocation_dependents(record,old_switch_tests.FSTAB)
            row['maj:min']='7:9';response.stdout=json.dumps({'filesystems':[row]}).encode()
            with self.assertRaisesRegex(ValueError,'not backed'):switch_root.verify_relocation_dependents(record,old_switch_tests.FSTAB)

    def test_sparse_image_with_logical_free_space_still_requires_physical_space(self):
        gib=M['GIB'];identity={'size':72*gib,'allocated':32*gib,'source_free':2*gib,'image':'/fixture/Software.img'}
        with mock.patch.dict(M,{'growth_identity':lambda:identity,'settings':lambda:{'auto_grow':True},'guard':mock.Mock(),'load_growth_record':lambda:None}),mock.patch.object(M['shutil'],'disk_usage',return_value=SimpleNamespace(free=20*gib)):
            with self.assertRaisesRegex(RuntimeError,'physical NTFS'):M['ensure_offload_capacity'](10*gib)
            result=M['storage_capacity_report'](10*gib)
        self.assertTrue(result['fits_image']);self.assertFalse(result['fits_physical_backing']);self.assertFalse(result['can_install_with_policy'])




class GPUArtifactTests(unittest.TestCase):
    def test_root_helper_verifies_kernel_bound_approved_modules_and_digests(self):
        import gpu_artifact_root as gpu_root
        self.assertEqual(M['ROOT_GPU_ARTIFACT_INSPECT'],Path(gpu_root.__file__).read_text())
        with tempfile.TemporaryDirectory() as d:
            runtime=Path(d);kernel='7.2.15-fixture';candidate=runtime/'candidates'/kernel/'rethunk';candidate.mkdir(parents=True)
            (candidate/'approved').write_text('approved\n')
            files={'nvidia.ko':b'module','nvidia-uvm.ko':b'uvm','load.sh':b'loader'}
            for name,raw in files.items():(candidate/name).write_bytes(raw)
            def row(name):return hashlib.sha256(files[name]).hexdigest()+'  '+name+'\n'
            (candidate/'SHA256SUMS').write_text(row('nvidia.ko')+row('nvidia-uvm.ko'))
            (candidate/'LOADER.sha256').write_text(row('load.sh'))
            probe=lambda path:{'vermagic':kernel+' SMP','version':'610.57.04'}
            report=gpu_root.inspect_runtime(runtime,kernel,os.getuid(),probe)
            self.assertEqual(report['selection'],'kernel-specific-approved-candidate');self.assertEqual(report['verified_files'],3)
            with self.assertRaisesRegex(ValueError,'vermagic'):
                gpu_root.inspect_runtime(runtime,kernel,os.getuid(),lambda p:{'vermagic':'old SMP','version':'610.57.04'})
            (candidate/'nvidia.ko').write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError,'SHA-256'):
                gpu_root.inspect_runtime(runtime,kernel,os.getuid(),probe)





class AdditionalCrashAndRecoveryTests(unittest.TestCase):
    def test_preparation_interruption_at_quiesce_and_sealing_retains_original_fstab(self):
        fixture=old_switch_tests.SwitchWorkflowTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        args=(*old_switch_tests.ARGS[1:4],old_switch_tests.ARGS[0],'inner-uuid')
        mounts={args[0]:{'uuid':'AAAA','fsroot':'/','maj:min':'1:1'},args[1]:{'uuid':'BBBB','fsroot':'/','maj:min':'2:2'}}
        with mock.patch.multiple(switch_root,find_mount=mock.Mock(side_effect=mounts.__getitem__),verify_relocation_source_active=mock.Mock(),shutil_disk_free=mock.Mock(return_value=100*1024**3)):
            fixture.run_action('relocate-begin',*args)
        def interrupted(original,record,save):save('quiescing');raise KeyboardInterrupt()
        with mock.patch.object(switch_root,'relocation_prepare_mounts',side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):fixture.run_action('relocate-prepare')
        self.assertEqual(fixture.run_action('status')['phase'],'quiescing');self.assertEqual(fixture.fstab.read_bytes(),old_switch_tests.FSTAB)
        with mock.patch.object(switch_root,'relocation_prepare_mounts',side_effect=lambda o,r,save:save('copy-ready')):
            fixture.run_action('relocate-prepare')
        def seal_interrupt(original,record,save):save('sealing');raise KeyboardInterrupt()
        with mock.patch.object(switch_root,'relocation_seal_mounts',side_effect=seal_interrupt):
            with self.assertRaises(KeyboardInterrupt):fixture.run_action('relocate-seal')
        self.assertEqual(fixture.run_action('status')['phase'],'sealing');self.assertEqual(fixture.fstab.read_bytes(),old_switch_tests.FSTAB)
        with mock.patch.object(switch_root,'relocation_seal_mounts',side_effect=lambda o,r,save:save('verification-ready')):
            fixture.run_action('relocate-seal')
        with mock.patch.object(switch_root,'switch_reload',side_effect=RuntimeError('interrupted reload')):
            with self.assertRaisesRegex(RuntimeError,'interrupted reload'):fixture.run_action('stage-relocate',*args)
        self.assertEqual(fixture.run_action('status')['fstab_state'],'switched')
        fixture.run_action('cancel');self.assertEqual(fixture.fstab.read_bytes(),old_switch_tests.FSTAB)

    def test_relocation_resume_does_not_accept_unrelated_offline_copy(self):
        pending={'old_mount':'/src','new_mount':'/dest','old_image':'/src/image','candidate':'/dest/image'}
        identity={'source':{'mountpoint':'/src'},'replica':{'mountpoint':'/dest'}}
        record={'identity':identity,'version':8,'scope':{'kind':'snapshot','path':['image'],'destination':['other']}}
        copy=mock.Mock()
        with mock.patch.dict(M,{'require_relocation_preparation':lambda *a:pending,'replication_job_observe':lambda *a:record,'replication_job_run':copy}):
            with self.assertRaisesRegex(RuntimeError,'does not match'):M['storage_relocation_command'](['resume-copy','a'*16,'--apply'])
            copy.assert_not_called()
            record['scope']['destination']=['image']
            M['storage_relocation_command'](['resume-copy','a'*16,'--apply'])
            copy.assert_called_once_with(job_id='a'*16,_relocation=True)

    def test_interrupted_pre_mutation_journal_releases_barrier_after_verified_observation(self):
        fixture=TransactionTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        record=M['start_record'](fixture.scope,'default',fixture.ident,'install',['vim'],fixture.before,['htop'],None,[])
        record['stage']='dependency-resolution';M['write_transaction'](record)
        with mock.patch.dict(M,{'environment_registry':lambda scope:{'scope':scope,'environments':{}},'call':lambda *a,**k:'running', 'box':mock.Mock()}):
            M['transaction_barrier'](fixture.scope,fixture.ident)
        self.assertEqual(M['read_transaction'](record['id'])['stage'],'aborted-without-mutation')

    def test_new_schema_never_accepts_unplanned_inventory(self):
        fixture=TransactionTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        record=M['start_record'](fixture.scope,'default',fixture.ident,'install',['vim'],fixture.before,['htop'],None,[])
        record.update(state='failed',stage='recoverable-failure',mutation_started=True,expected_inventory={**fixture.before,'vim':'1'})
        M['write_transaction'](record)
        with mock.patch.dict(M,{'box':mock.Mock(),'package_versions':lambda:{**fixture.before,'unrelated':'1'}}):
            with self.assertRaisesRegex(RuntimeError,'acceptance refused'):
                M['transaction_verify'](record,{'scope':fixture.scope,'environments':{}},accept=True)
        self.assertFalse(M['read_transaction'](record['id']).get('resolution'))


if __name__=='__main__':unittest.main()
