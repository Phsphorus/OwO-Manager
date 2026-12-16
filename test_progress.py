# SPDX-License-Identifier: Apache-2.0
import importlib.machinery, importlib.util, io, time, unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
loader=importlib.machinery.SourceFileLoader('owo_progress_test',str(Path(__file__).with_name('owo')))
spec=importlib.util.spec_from_loader(loader.name,loader)
m=importlib.util.module_from_spec(spec); loader.exec_module(m)
class ProgressTests(unittest.TestCase):
    def test_heartbeat_stderr_only(self):
        out=io.StringIO(); err=io.StringIO()
        with redirect_stdout(out),redirect_stderr(err):
            with m.progress('Test stage',interval=.01): time.sleep(.06)
            print('/verified/path')
        self.assertEqual(out.getvalue(),'/verified/path\n')
        self.assertIn('still waiting',err.getvalue())
        self.assertIn('done',err.getvalue())
    def test_failed_stage_never_reports_done(self):
        err=io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(RuntimeError):
                with m.progress('Test stage'): raise RuntimeError('failed')
        self.assertNotIn('done',err.getvalue())
    def test_interrupt_stops_heartbeat(self):
        err=io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(KeyboardInterrupt):
                with m.progress('Test stage',interval=.01): raise KeyboardInterrupt()
            end=err.getvalue(); time.sleep(.03)
        self.assertEqual(err.getvalue(),end)
        self.assertNotIn('done',end)
if __name__=='__main__': unittest.main()
