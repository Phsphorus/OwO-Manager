# SPDX-License-Identifier: Apache-2.0
import hashlib, importlib.machinery, importlib.util, io, json, tarfile, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
loader=importlib.machinery.SourceFileLoader('owo_bundle_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)

class BundleTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.payload=b'example image'
        self.manifest={'format':'owo-environment','schema':1,'os':'linux','architecture':'amd64',
            'image_id':'a'*64,'image_sha256':hashlib.sha256(self.payload).hexdigest(),'image_bytes':len(self.payload),
            'image_tag':'localhost/owo-snapshot:'+'b'*16,'versions':{'htop':'3.4-1'},'packages':['htop']}
    def tar_bytes(self,tf,name,raw):
        info=tarfile.TarInfo(name); info.size=len(raw)
        tf.addfile(info,io.BytesIO(raw))
    def make_bundle(self,extra=None,manifest=None,payload=None):
        path=self.root/'test.owo'
        with tarfile.open(path,'w') as tf:
            self.tar_bytes(tf,'manifest.json',json.dumps(self.manifest if manifest is None else manifest).encode())
            self.tar_bytes(tf,'image.tar',self.payload if payload is None else payload)
            if extra: extra(tf)
        return path
    def test_manifest_and_stream_integrity(self):
        with m.open_bundle(self.make_bundle()) as (tf,rows,data):
            self.assertEqual(data,self.manifest)
            out=self.root/'image.tar'; m.stage_bundle_image(tf,rows,data,out)
            self.assertEqual(out.read_bytes(),self.payload)
    def test_modified_image_rejected(self):
        with m.open_bundle(self.make_bundle(payload=b'x'*len(self.payload))) as (tf,rows,data):
            with self.assertRaisesRegex(RuntimeError,'integrity'): m.stage_bundle_image(tf,rows,data,self.root/'image.tar')
    def test_path_traversal_and_duplicate_rejected(self):
        for name in ('../escape','image.tar','/absolute'):
            with self.subTest(name=name):
                with self.assertRaisesRegex(RuntimeError,'unsafe'):
                    with m.open_bundle(self.make_bundle(extra=lambda tf:self.tar_bytes(tf,name,b'x'))): pass
    def test_symlink_member_rejected(self):
        def link(tf):
            info=tarfile.TarInfo('other'); info.type=tarfile.SYMTYPE; info.linkname='../secret'; tf.addfile(info)
        with self.assertRaisesRegex(RuntimeError,'unsafe'):
            with m.open_bundle(self.make_bundle(extra=link)): pass
    def test_unknown_manifest_fields_or_version_rejected(self):
        for manifest in (dict(self.manifest,schema=2),dict(self.manifest,secret='x'),dict(self.manifest,schema=True)):
            with self.assertRaises(RuntimeError): m.validate_bundle_manifest(manifest)
    def test_manifest_inventory_must_match(self):
        with self.assertRaisesRegex(RuntimeError,'tracked packages'):
            m.validate_bundle_manifest(dict(self.manifest,packages=['missing']))
    def test_duplicate_json_fields_rejected(self):
        with self.assertRaisesRegex(RuntimeError,'Duplicate'): m.bundle_json(b'{"schema":1,"schema":2}')
    def test_requires_explicit_trust(self):
        with patch.object(m,'call') as invoke:
            with self.assertRaisesRegex(RuntimeError,'trust'): m.bundle_import({'environments':{}},'test.owo','new')
            invoke.assert_not_called()
    def test_existing_environment_cannot_be_replaced(self):
        with patch.object(m,'open_bundle') as open_:
            for name in ('default','existing'):
                with self.assertRaises(RuntimeError): m.bundle_import({'environments':{'existing':{}}},'test.owo',name,True)
            open_.assert_not_called()
    def test_wrong_architecture_stops_before_load(self):
        with patch.object(m,'bundle_arch',return_value='arm64'),patch.object(m,'call') as invoke:
            with self.assertRaisesRegex(RuntimeError,'architecture'): m.bundle_import({'environments':{}},self.make_bundle(),'new',True)
            invoke.assert_not_called()
    def test_export_never_overwrites(self):
        path=self.root/'test.owo'; path.write_bytes(b'existing')
        with patch.object(m,'call') as invoke:
            with self.assertRaisesRegex(RuntimeError,'already exists'): m.bundle_export({},path)
            invoke.assert_not_called()
        self.assertEqual(path.read_bytes(),b'existing')
    def make_oci(self,wrong_ref=False,extra=False):
        path=self.root/'oci.tar'
        blobs={}
        def descriptor(raw,typ):
            digest=hashlib.sha256(raw).hexdigest(); blobs['blobs/sha256/'+digest]=raw
            return {'digest':'sha256:'+digest,'size':len(raw),'mediaType':typ}
        config=descriptor(b'{"os":"linux","architecture":"amd64"}','application/vnd.oci.image.config.v1+json')
        layer=descriptor(b'layer','application/vnd.oci.image.layer.v1.tar')
        manifest=descriptor(json.dumps({'schemaVersion':2,'config':config,'layers':[layer]}).encode(),'application/vnd.oci.image.manifest.v1+json')
        manifest['annotations']={'org.opencontainers.image.ref.name':'wrong' if wrong_ref else self.manifest['image_tag']}
        with tarfile.open(path,'w') as tf:
            self.tar_bytes(tf,'oci-layout',b'{"imageLayoutVersion":"1.0.0"}')
            self.tar_bytes(tf,'index.json',json.dumps({'schemaVersion':2,'manifests':[manifest]}).encode())
            for name,raw in blobs.items(): self.tar_bytes(tf,name,raw)
            if extra: self.tar_bytes(tf,'evil',b'x')
        return path,dict(self.manifest,image_id=config['digest'][7:])
    def test_oci_single_image_verified(self):
        path,data=self.make_oci(); m.verify_oci_archive(path,data)
    def test_oci_wrong_reference_rejected(self):
        path,data=self.make_oci(wrong_ref=True)
        with self.assertRaisesRegex(RuntimeError,'reference'): m.verify_oci_archive(path,data)
    def test_oci_unexpected_member_rejected(self):
        path,data=self.make_oci(extra=True)
        with self.assertRaisesRegex(RuntimeError,'Unexpected OCI'): m.verify_oci_archive(path,data)

if __name__=='__main__': unittest.main()
