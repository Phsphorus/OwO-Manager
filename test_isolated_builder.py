import contextlib
import hashlib
import io
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

M=runpy.run_path(str(Path(__file__).with_name('owo')),run_name='builder_tests')['builder_identity'].__globals__
ID='a'*64
TX='1'*16
NAME='owo-build-'+TX+'-'+'2'*16
IMAGE='b'*64


def fixture():
    builder={'name':NAME,'id':ID,'image':IMAGE,'phase':'created'}
    record={'id':TX,'builders':[builder]}
    info={'Id':ID,'Name':NAME,'Image':IMAGE,'Config':{'Labels':{M['BUILDER_LABEL']:TX}},
          'HostConfig':{'Privileged':False,'PidMode':'private','IpcMode':'private','UTSMode':'private',
                        'UsernsMode':'keep-id','SecurityOpt':['no-new-privileges'],'PidsLimit':512},
          'Mounts':[],'State':{'Running':False},'NetworkSettings':{'Networks':{}}}
    return builder,record,info


class BuilderRecoveryTests(unittest.TestCase):
    def test_isolation_validation_and_rejection(self):
        for change in ('none','bind','device','privileged','label','host-pid'):
            with self.subTest(change=change):
                b,r,info=fixture()
                if change=='bind':info['Mounts']=[{'Source':'/home'}]
                elif change=='device':info['HostConfig']['Devices']=[{'PathOnHost':'/dev/kfd'}]
                elif change=='privileged':info['HostConfig']['Privileged']=True
                elif change=='label':info['Config']['Labels']={}
                elif change=='host-pid':info['HostConfig']['PidMode']='host'
                with mock.patch.dict(M,{'call':mock.Mock(return_value=json.dumps([info]))}):
                    if change=='none':self.assertEqual(M['builder_inspect'](b,r),info)
                    else:
                        with self.assertRaises(RuntimeError):M['builder_inspect'](b,r)

    def test_podman_private_representation_requires_keep_id_mapping(self):
        b,r,info=fixture();host=info['HostConfig'];host['UsernsMode']='private'
        host['IDMappings']={'UidMap':['0:1:1000','1000:0:1'],'GidMap':['0:1:1000','1000:0:1']}
        with mock.patch.object(M['os'],'getuid',return_value=1000),mock.patch.object(M['os'],'getgid',return_value=1000):
            self.assertTrue(M['builder_user_mapping'](host))
            host['IDMappings']['UidMap']=['0:0:1001']
            self.assertFalse(M['builder_user_mapping'](host))
            del host['IDMappings']
            self.assertFalse(M['builder_user_mapping'](host))

    def test_interrupted_create_reconciles_exact_owner_before_stop(self):
        b,r,info=fixture();b['id']=None;b['phase']='creation-planned'
        journal=mock.Mock()
        call=mock.Mock(side_effect=[ID,json.dumps([info]),json.dumps([info])])
        with mock.patch.dict(M,{'call':call,'write_transaction':journal}),mock.patch.object(M['sp'],'run',return_value=SimpleNamespace(returncode=0)):
            M['quiesce_transaction_builders'](r)
        self.assertEqual(b['id'],ID);self.assertEqual(b['phase'],'failed-retained')
        self.assertEqual(journal.call_count,2)

    def test_missing_and_foreign_interrupted_builder(self):
        b,r,info=fixture();b['id']=None;b['phase']='creation-planned'
        with mock.patch.dict(M,{'write_transaction':mock.Mock()}),mock.patch.object(M['sp'],'run',return_value=SimpleNamespace(returncode=1)):
            self.assertFalse(M['reconcile_isolated_builder'](b,r))
        self.assertEqual(b['phase'],'creation-aborted')
        b,r,info=fixture();b['id']=None;info['Config']['Labels']={}
        call=mock.Mock(side_effect=[ID,json.dumps([info])])
        with mock.patch.dict(M,{'call':call}),mock.patch.object(M['sp'],'run',return_value=SimpleNamespace(returncode=0)):
            with self.assertRaisesRegex(RuntimeError,'ownership'):M['quiesce_transaction_builders'](r)
        self.assertIsNone(b['id'])

    def test_interrupted_cleanup_is_durable(self):
        b,r,_=fixture();b['phase']='cleanup-authorized'
        journal=mock.Mock()
        with mock.patch.dict(M,{'write_transaction':journal}),mock.patch.object(M['sp'],'run',return_value=SimpleNamespace(returncode=1)):
            self.assertFalse(M['reconcile_isolated_builder'](b,r))
        self.assertEqual(b['phase'],'removed');journal.assert_called_once()

    def test_builder_export_refuses_changed_digest(self):
        b,r,_=fixture();data=b'archive contents'
        item={'path':'/out/example.pkg.tar.zst','package':'example','version':'1-1',
              'size':len(data),'sha256':hashlib.sha256(data).hexdigest()}
        for corrupt in (False,True):
            with self.subTest(corrupt=corrupt),tempfile.TemporaryDirectory() as tmp:
                def copy(*args,**kwargs):Path(args[-1]).write_bytes(b'X'+data[1:] if corrupt else data)
                with mock.patch.dict(M,{'STATE':Path(tmp),'write_transaction':mock.Mock(),
                                        'stop_isolated_builder':mock.Mock(),'call':copy}):
                    if corrupt:
                        with self.assertRaisesRegex(RuntimeError,'digest'):M['copy_builder_artifacts'](b,r,[item])
                    else:
                        exported=M['copy_builder_artifacts'](b,r,[item])
                        self.assertEqual(Path(exported[0]['host_path']).read_bytes(),data)
                        self.assertEqual(b['phase'],'artifacts-saved')

    def test_artifact_continuation_rejects_unreviewed_outputs_before_staging(self):
        r={'container_id':ID,'reviewed_package_outputs':['expected']}
        stage=mock.Mock()
        with mock.patch.dict(M,{'environment_id':lambda _:ID,'stage':stage}):
            with self.assertRaisesRegex(RuntimeError,'reviewed requested outputs'):
                M['install_isolated_artifacts']({},r,[{'package':'unexpected'}])
        stage.assert_not_called()

    def test_local_metadata_declares_all_outputs_and_aur_selects_only_requested(self):
        text='pkgbase = app\nmakedepends = gcc\npkgname = app\ndepends = helper\npkgname = helper\ndepends = libc\npkgname = unrelated\ndepends = extra\n'
        self.assertEqual(M['parse_source_recipe_dependencies'](text,'app'),(['gcc','libc'],{'app','helper'},{'app','helper','unrelated'}))
        self.assertEqual(M['parse_source_recipe_dependencies'](text,None),(['extra','gcc','libc'],{'app','helper','unrelated'},{'app','helper','unrelated'}))

    def test_offline_check_stops_on_network_routes(self):
        b,r,info=fixture();info['State']['Running']=True
        with mock.patch.dict(M,{'builder_inspect':lambda *args:info,'rootbox':mock.Mock(),
                                'capture':mock.Mock(return_value='header\neth0') }):
            with self.assertRaisesRegex(RuntimeError,'IPv4'):M['builder_check_runtime'](b,r,offline=True)

    def test_source_file_and_patch_preserve_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);b,r,info=fixture();b['work']=M['INPUTS']+'/job.123/recipe'
            b['recipe_package']='example'
            r.update(state='failed',build_package='other',recipe_reviews={'example':{},'other':{}})
            def copy(*args,**kwargs):Path(args[-1]).write_text('old\n')
            with mock.patch.dict(M,{'STATE':root,'builder_identity':lambda *a:info,'call':copy,'write_transaction':mock.Mock()}), contextlib.redirect_stdout(io.StringIO()):
                M['transaction_source_file'](r,ID,'src/example/main.c')
                key=next(iter(r['source_files']));entry=r['source_files'][key]
                self.assertEqual(entry['recipe_package'],'example')
                with self.assertRaisesRegex(RuntimeError,'unambiguous'):
                    M['source_builder_recipe'](r,{})
                Path(entry['working']).write_text('new\n')
                recipe=root/'build-recovery'/TX/'example'/'working';recipe.mkdir(parents=True)
                with mock.patch('sys.stdin.isatty',return_value=True),mock.patch('builtins.input',return_value='y'):
                    M['transaction_source_diff'](r,key,save_patch=True)
                self.assertIn('+new',Path(entry['patch']).read_text())
                self.assertEqual(Path(entry['original']).read_text(),'old\n')
                with self.assertRaises(RuntimeError):M['transaction_source_file'](r,ID,'src/../secret')


class GPUServiceTests(unittest.TestCase):
    def test_service_plan_pins_environment_and_protects_unmanaged_dropin(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp)
            call=mock.Mock(return_value='Id=ollama.service\nLoadState=loaded\nActiveState=active\nFragmentPath=/unit\n')
            with mock.patch.dict(M,{'H':home,'EXE':home/'owo','environment_scope':lambda:{},'environment_registry':lambda _: {},
                                    'ready_environment':lambda *_:'box','environment_id':lambda _:ID,'call':call}):
                plan=M['gpu_service_plan']('ollama.service','default',['cuda'])
                self.assertIn(ID,plan['proposed']);self.assertIn('ExecStartPre=',plan['proposed'])
                self.assertIn('--container-id',plan['proposed'])
                self.assertFalse(Path(plan['path']).exists())
                path=Path(plan['path']);path.parent.mkdir(parents=True);path.write_text('user content')
                with self.assertRaisesRegex(RuntimeError,'not OwO-managed'):M['gpu_service_plan']('ollama.service','default',['cuda'])
                self.assertEqual(path.read_text(),'user content')
                with self.assertRaises(RuntimeError):M['gpu_service_plan']('../evil.service','default',['cuda'])

    def test_application_health_rejects_external_and_redirects(self):
        for url in ('http://example.org:80/','https://127.0.0.1:80/','http://127.0.0.1/','http://user@127.0.0.1:80/'):
            with self.assertRaises(RuntimeError):M['gpu_application_health'](url)
        with mock.patch('http.client.HTTPConnection') as connection:
            connection.return_value.getresponse.return_value.status=302
            self.assertEqual(M['gpu_application_health']('http://127.0.0.1:9000/ready')['status'],'failed')
            connection.return_value.getresponse.return_value.status=204
            self.assertEqual(M['gpu_application_health']('http://127.0.0.1:9000/ready')['status'],'passed')


if __name__=='__main__':unittest.main()
