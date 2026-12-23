"""Real Node permission guard for the synthetic document preview host."""
import json
import os
import pathlib
import socket
import tempfile
import unittest
from unittest.mock import patch

from jarvis.file_documents import FileObservationError
from jarvis.document_runtime import wasm_preview_session as preview

from jarvis.document_runtime.windows_job_probe import run_job


class NodePreviewPermissionsTests(unittest.TestCase):
    def test_reader_is_only_granted_bundle_and_its_selected_inputs(self):
        cases = (
            ("pdf", ("2",), {}),
            ("pdf", (), {"query": b"clause"}),
            ("xlsx", ("Sales", "1", "1", "1", "1"), {}),
            ("docx", (), {}),
        )
        for kind, selectors, options in cases:
            with self.subTest(kind=kind, options=options), tempfile.TemporaryDirectory() as t:
                root = pathlib.Path(t).resolve()
                with patch.object(preview, "_verified_module", return_value=b"fixture module"), \
                     patch.object(preview, "run_job", return_value=1) as launch:
                    with self.assertRaisesRegex(FileObservationError, "preview_child_failed"):
                        preview._preview_rows(root / "node.exe", root, kind, b"fixture", selectors, **options)
                args = launch.call_args.args[1]
                readable = {pathlib.Path(arg.split("=", 1)[1]).name for arg in args
                            if arg.startswith("--allow-fs-read=")}
                expected = {"reader.bundle.cjs", "input.bin", kind + ".wasm"}
                if options:
                    expected.add("query.txt")
                self.assertEqual(readable, expected)
                self.assertIn("-e", args)
                self.assertNotIn("--allow-net", args)
                self.assertEqual(args[args.index("-e") + 2], preview.READER_BUNDLE_SHA256)

    @unittest.skipUnless(os.name == "nt" and os.environ.get("JARVIS_FIXTURE_NODE"),
                         "explicit developer Windows Node 26.7+ required")
    def test_bundle_changed_after_staging_is_rejected_before_execution(self):
        node = pathlib.Path(os.environ["JARVIS_FIXTURE_NODE"])
        with tempfile.TemporaryDirectory() as t:
            root = pathlib.Path(t).resolve()
            bundle = root / "reader.bundle.cjs"
            bundle.write_bytes(preview._verified_reader_bundle() + b"\nthrow Error('must not execute');")
            result = run_job(node, ("--permission", f"--allow-fs-read={bundle}", "-e",
                                    preview.READER_BOOTSTRAP, preview.READER_BUNDLE_SHA256, "pdf", "2"),
                             cwd=root, memory_bytes=192 * 1024 * 1024, timeout_ms=3000,
                             fresh_environment=True)
            self.assertEqual(result, 22)
            self.assertFalse((root / "preview.json").exists())

    @unittest.skipUnless(os.name == "nt", "Windows staging contract")
    def test_appcontainer_preview_has_no_fallback_on_launch_failure(self):
        with tempfile.TemporaryDirectory() as t:
            root = pathlib.Path(t).resolve()
            with (patch.object(preview, "_verified_module", return_value=b"fixture module"),
                  patch.object(preview, "run_job", side_effect=preview.JobFailure("launch failed")) as launch):
                with self.assertRaisesRegex(FileObservationError, "preview_child_failed"):
                    preview._preview_rows(root / "node.exe", root, "pdf", b"synthetic", ("1",),
                                          appcontainer_profile="Jarvis.Fixture", approved_root=root)
            launch.assert_called_once()
            self.assertEqual(launch.call_args.kwargs["appcontainer_profile"], "Jarvis.Fixture")
            self.assertEqual(launch.call_args.kwargs["cwd"].parent, root)
            self.assertEqual(list(root.iterdir()), [])

    def test_incomplete_isolation_config_is_rejected_before_module_or_launch(self):
        node = pathlib.Path("node.exe")
        with (patch.object(preview, "_verified_module") as module,
              patch.object(preview, "run_job") as launch):
            with self.assertRaisesRegex(ValueError, "profile_and_approved_root_required_together"):
                preview._preview_rows(node, node.parent, "pdf", b"synthetic", ("1",),
                                      appcontainer_profile="Jarvis.Fixture")
        module.assert_not_called()
        launch.assert_not_called()

    @unittest.skipUnless(os.name == "nt" and os.environ.get("JARVIS_FIXTURE_NODE"),
                         "explicit developer Windows Node 26.7+ required")
    def test_unrelated_files_and_live_loopback_are_denied(self):
        node = pathlib.Path(os.environ["JARVIS_FIXTURE_NODE"])
        with tempfile.TemporaryDirectory(prefix='Jarvis15-Permission-Probe-') as t, socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            root=pathlib.Path(t).resolve()
            listener.bind(('127.0.0.1',0)); listener.listen(1);listener.settimeout(.3)
            port=listener.getsockname()[1]
            allowed=root/'fake-input.txt';allowed.write_text('fixture')
            private=root/'fake-outside-policy.txt';private.write_text('test marker')
            output=root/'receipt.json'
            entry=root/'guard.cjs'
            entry.write_text("""
        const fs=require('node:fs');
        const net=require('node:net');
        const assert=require('node:assert/strict');
        const [mode, port]=process.argv.slice(2);
        if(mode==='positive'){
          const socket=net.connect({host:'127.0.0.1',port:Number(port)});
          socket.on('connect',()=>socket.destroy());
          socket.on('error',()=>process.exitCode=2);
        }else{
          assert.equal(fs.readFileSync('fake-input.txt','utf8'),'fixture');
          const denied=error=>error.code==='ERR_ACCESS_DENIED';
          assert.throws(()=>fs.readFileSync('fake-outside-policy.txt'),denied);
          assert.throws(()=>fs.writeFileSync('other.txt','unwanted',{flag:'wx'}),denied);
          const record=(error)=>{
            assert.ok(denied(error));
            fs.writeFileSync('receipt.json',JSON.stringify({denied:true}),{flag:'wx'});
          };
          try {
            const check=net.connect({host:'127.0.0.1',port:Number(port)});
            check.on('connect',()=>{check.destroy();process.exitCode=3;});
            check.on('error',record);
          } catch(error){record(error);}
        }
        """,'utf-8')
            opts=dict(cwd=root,memory_bytes=192*1024*1024,timeout_ms=3000,fresh_environment=True)
            assert run_job(node,[str(entry),'positive',str(port)],**opts)==0
            conn,_=listener.accept();conn.close()
            args=['--permission',f'--allow-fs-read={entry}',f'--allow-fs-read={allowed}',
                  f'--allow-fs-write={output}',str(entry),'restricted',str(port)]
            assert run_job(node,args,**opts)==0
            assert json.loads(output.read_bytes())=={'denied':True}
            assert private.read_text()=='test marker' and not (root/'other.txt').exists()
            try:
                unexpected,_=listener.accept()
            except TimeoutError: pass
            else: unexpected.close();raise AssertionError('unwanted loopback connection')
