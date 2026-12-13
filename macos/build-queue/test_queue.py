"""Exercise the real macOS lock with stand-in build tools and a disposable home."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class BuildQueue(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = dict(HOME=tmp.name, PATH=f"{tmp.name}:/usr/bin:/bin:/usr/sbin")
        self.lock = self.home / ".local/state/agent-build.lock"
        for tool in ("go", "make", "npm", "xcodebuild", "gradlew"):
            path = self.home / tool
            path.write_text("""#!/bin/sh
if [ "$1" = check ]; then exec go test; fi
if [ "$2" = fail ]; then exit 23; fi
/usr/bin/lockf -ks -t 0 "$HOME/.local/state/agent-build.lock" /usr/bin/true
echo "$? $*${GOMAXPROCS:+ CPUs=$GOMAXPROCS}"
""")
            path.chmod(0o755)
        self.run_cmd(Path(__file__).resolve().with_name("install"))

    def run_cmd(self, *args):
        return subprocess.check_output(args, env=self.env, cwd=self.home,
                                       text=True, timeout=10).strip()

    def test_entry_points(self):
        for cmd, expected in [
            ("go test", "75 test"), ("go -C . build", "75 -C . build"),
            ("make check", "75 test"), ("npm run check:types", "75 run check:types"),
            ("xcodebuild build", "75 -jobs 4 build"), ("./gradlew assemble", "75 assemble"),
            ("go run example/cmd/golangci-lint@v2 run ./...",
             "75 run example/cmd/golangci-lint@v2 run ./... CPUs=4"),
            ("go run ./cmd/server", "0 run ./cmd/server"),
            ("go version", "0 version"), ("npm run dev", "0 run dev"),
            ("npm test --watch", "0 test --watch"),
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.run_cmd("/bin/zsh", "-c", cmd), expected)

    def test_manual_lock_and_bash(self):
        self.assertEqual(self.run_cmd("/usr/bin/lockf", "-k", self.lock,
                                      "/bin/bash", "-c", "source ~/.bashrc; ./gradlew assemble"),
                         "75 assemble")

    def test_failure_releases_slot(self):
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            self.run_cmd("/bin/zsh", "-c", "go build fail")
        self.assertEqual(failure.exception.returncode, 23)
        self.assertEqual(self.run_cmd("/bin/zsh", "-c", "go build"), "75 build")

    def test_saved_path(self):
        snapshot = self.home / "shell-snapshots/example"
        snapshot.parent.mkdir()
        snapshot.write_text('export PATH="$HOME:/usr/bin:/bin"\n')
        cmd = 'source "$HOME/shell-snapshots/example" && eval "go test"'
        self.assertEqual(self.run_cmd("/bin/zsh", "-c", cmd), "75 test")


if __name__ == "__main__":
    unittest.main()
