"""Real Node permission guard for the synthetic document preview host."""
import json
import os
import pathlib
import socket
import tempfile
import unittest
from unittest.mock import patch

from jarvis.file_documents import FileObservationError
import wasm_preview_session as preview

from windows_job_probe import run_job


class NodePreviewPermissionsTests(unittest.TestCase):
    def test_reader_is_only_granted_its_own_parser_script(self):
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
                scripts = {pathlib.Path(arg.split("=", 1)[1]).name for arg in args
                           if arg.startswith("--allow-fs-read=") and arg.endswith(".cjs")}
                expect = {"pdf": "probe_pdfium_wasm.cjs", "xlsx": "probe_xlsx_wasm.cjs",
                          "docx": "probe_docx_wasm.cjs"}
                self.assertEqual(scripts, {"wasm_preview_child.cjs", expect[kind]})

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
