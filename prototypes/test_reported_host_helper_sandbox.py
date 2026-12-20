"""Test the user-reported hostctl permission checks in a disposable namespace.

The fixture is a minimal transcription of the reported directory/manifest
checks and list operation, not the production helper. It does not invoke pacman
or the real host helper. Skip when user namespaces are unavailable.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


FIXTURE = r'''#!/usr/bin/bash
set -euo pipefail
export PATH=/usr/bin:/usr/sbin:/bin:/sbin
export LC_ALL=C
umask 077
[[ $EUID == 0 && ! -e /run/.containerenv ]] || exit 1
DIR=/home/.pkg-host
MANIFEST=$DIR/packages.txt
[[ -d "$DIR" && ! -L "$DIR" && $(stat -c '%u:%a' "$DIR") == 0:700 ]] || exit 1
[[ -f "$MANIFEST" && ! -L "$MANIFEST" && $(stat -c '%u:%a' "$MANIFEST") == 0:600 ]] || exit 1
exec 9>"$DIR/lock"
flock -w 60 9
mode=${1:-list}; if (( $# )); then shift; fi
case "$mode" in
  list) cat "$MANIFEST" ;;
  *) exit 2 ;;
esac
'''


class ReportedHostHelperSandboxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bwrap=shutil.which('bwrap')
        cls.programs=['bash','stat','flock','cat']
        if not cls.bwrap or not all(Path('/usr/bin',p).is_file() for p in cls.programs):
            raise unittest.SkipTest('bubblewrap or required programs unavailable')
        # Refuse to run the fixture unless an isolated user namespace works.
        try:
            probe=subprocess.run([cls.bwrap,'--ro-bind','/','/','--unshare-user','--uid','0',
                                  '--gid','0','/usr/bin/true'],capture_output=True,timeout=10)
        except (OSError,subprocess.TimeoutExpired):
            raise unittest.SkipTest('isolated namespace unavailable')
        if probe.returncode:
            raise unittest.SkipTest('isolated namespace unavailable')

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='owo-host-fixture-')
        self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)
        self.host=self.base/'host'; self.host.mkdir(mode=0o700)
        self.manifest=self.host/'packages.txt'; self.manifest.write_text('ethtool\nfastfetch\n')
        self.manifest.chmod(0o600)
        self.script=self.base/'fixture.sh'; self.script.write_text(FIXTURE)

    def run_fixture(self):
        cmd=[self.bwrap,'--die-with-parent','--ro-bind','/','/', '--dev','/dev','--proc','/proc',
             '--tmpfs','/run','--tmpfs','/home','--dir','/home/.pkg-host',
             '--bind',str(self.host),'/home/.pkg-host','--tmpfs','/usr/bin']
        for p in self.programs: cmd+=['--ro-bind','/usr/bin/'+p,'/usr/bin/'+p]
        cmd+=['--ro-bind',str(self.script),'/run/fixture.sh','--unshare-user','--uid','0','--gid','0',
              '--unshare-pid','/usr/bin/bash','/run/fixture.sh','list']
        return subprocess.run(cmd,text=True,capture_output=True,timeout=15)

    def test_root_only_directory_and_manifest_allow_list(self):
        result=self.run_fixture()
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(result.stdout,'ethtool\nfastfetch\n')

    def test_711_directory_is_rejected(self):
        self.host.chmod(0o711)
        result=self.run_fixture()
        self.assertEqual(result.returncode,1,result.stderr)
        self.assertEqual(result.stderr,'')
        self.assertEqual(result.stdout,'')

    def test_manifest_must_remain_root_only_and_not_symlink(self):
        self.manifest.chmod(0o644)
        result=self.run_fixture()
        self.assertEqual(result.returncode,1,result.stderr)
        self.assertEqual(result.stderr,'')
        self.manifest.unlink()
        self.manifest.symlink_to('/etc/passwd')
        result=self.run_fixture()
        self.assertEqual(result.returncode,1,result.stderr)
        self.assertEqual(result.stderr,'')
        self.assertEqual(result.stdout,'')


if __name__=='__main__': unittest.main()
