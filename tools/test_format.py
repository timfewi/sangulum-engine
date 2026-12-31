"""Check which files tools/format.sh finds, reports and rewrites."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
# A Git hook points these variables at the real repository.
ENV = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
BAD = {
    "flake.nix": "{a=1;}\n",
    "tools/example.sh": "if true; then\n      echo x\nfi\n",
    "tools/example.bash": "if true; then\n      echo x\nfi\n",
    "nested/Justfile": "foo:\n  @true\n",
    "lower/justfile": "foo:\n  @true\n",
    "hidden/.justfile": "foo:\n  @true\n",
    "nested/tasks.just": "foo:\n  @true\n",
    "nested/name with space.md": "*  item\n",
    "nested/example.yml": "a:   1\n",
    "nested/example.jsonc": "// comment\n{\"a\":   1}\n",
    "nested/example.yaml": "a:   1\n",
    "nested/example.json": '{"a":1}\n',
    ".agents/example.nix": "{a=1;}\n",
    ".agents/example.md": "*  item\n",
    "src/example.blood": "// trailing  \n",
}
LEFT_ALONE = {
    "fixtures/pre-commit": "def f():\n      return 1\n",
    "fixtures/tool": "#!/bin/sh\nif true; then\n      echo x\nfi\n",
    "nested/.git/hooks/example.sh": "if true; then\n      echo x\nfi\n",
    "fixtures/UPPER.NIX": "{a=1;}\n",
    "fixtures/UPPER.SH": "if true; then\n      echo x\nfi\n",
    "fixtures/UPPER.MD": "*  item\n",
    "local.nix": "{a=1;}\n",
    "local.sh": "if true; then\n      echo x\nfi\n",
    "local/Justfile": "foo:\n  @true\n",
    "local.md": "*  item\n",
    ".agents/skills/blood/example.nix": "{a=1;}\n",
    ".agents/skills/blood/example.md": "*  item\n",
    ".agents/skills/blood/example.blood": "// trailing  \n",
}


class Format(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sangulum-format-")
        self.addCleanup(tmp.cleanup)
        home, self.root = Path(tmp.name).resolve() / "home", Path(tmp.name).resolve() / "checkout"
        home.mkdir()
        self.env = {**ENV, "HOME": str(home), "XDG_CONFIG_HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1"}
        for name in ("tools/format.sh", "biome.json", ".editorconfig", ".gitignore", "Justfile", "flake.nix", "src/main.blood"):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, self.root / name)
        subprocess.run(["git", "init", "--quiet", "--template=", self.root], check=True, env=self.env)
        self.write({".git/info/exclude": "/local*\n"})

    def write(self, files):
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            if text.startswith("#!"):
                path.chmod(0o755)

    def files(self):
        return {path: path.read_bytes() for path in self.root.rglob("*")
                if path.is_file() and path.relative_to(self.root).parts[0] != ".git"}

    def format(self, *args):
        return subprocess.run([self.root / "tools/format.sh", *args], capture_output=True, text=True, env=self.env)

    def test_every_supported_file_is_reported_and_then_fixed(self):
        for name, text in BAD.items():
            with self.subTest(name):
                path = self.root / name
                before = path.read_bytes() if path.exists() else None
                self.write({name: text})
                files = self.files()
                self.assertNotEqual(self.format("--check").returncode, 0)
                self.assertEqual(self.files(), files)
                result = self.format()
                self.assertEqual(result.returncode, 0, result.stderr)
                fixed = self.files()
                self.assertEqual({name for name in files if fixed[name] != files[name]}, {path})
                result = self.format("--check")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.files(), fixed)
                path.unlink() if before is None else path.write_bytes(before)

    def test_ignored_and_vendored_files_are_left_alone(self):
        self.write(LEFT_ALONE)
        files = self.files()
        for args in ((), ("--check",)):
            result = self.format(*args)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(self.files(), files)

    def test_an_exported_checkout_keeps_its_ignore_rules(self):
        shutil.rmtree(self.root / ".git")
        (self.root / ".gitignore").write_text("/local*\n")
        self.test_ignored_and_vendored_files_are_left_alone()

    def test_every_formatter_follows_the_ignore_files_of_ripgrep(self):
        (self.root / ".git/info/exclude").write_text("")
        for name in (".ignore", ".rgignore"):
            with self.subTest(name):
                self.write({name: "/local*\n"})
                self.test_ignored_and_vendored_files_are_left_alone()
                (self.root / name).unlink()

    def test_personal_ripgrep_settings_do_not_change_the_selection(self):
        self.write({".git/settings": "--no-ignore\n"})
        self.env["RIPGREP_CONFIG_PATH"] = str(self.root / ".git/settings")
        self.test_ignored_and_vendored_files_are_left_alone()

    def test_kinds_without_a_file_are_fine(self):
        for name in ("Justfile", "flake.nix", "src/main.blood"):
            (self.root / name).unlink()
        self.write({"local/Justfile": LEFT_ALONE["local/Justfile"]})
        for args in ((), ("--check",)):
            result = self.format(*args)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / "local/Justfile").read_text(), LEFT_ALONE["local/Justfile"])

    def test_a_failed_search_is_an_error(self):
        search = self.root / "bin/rg"
        self.write({"bin/rg": "#!/bin/sh\nexit 2\n"})
        self.env["PATH"] = f"{search.parent}:{self.env['PATH']}"
        self.assertNotEqual(self.format("--check").returncode, 0)

    def test_wrong_indentation_in_blood_is_reported(self):
        self.write({"src/example.blood": "  // two spaces\n"})
        self.assertNotEqual(self.format("--check").returncode, 0)

    def test_an_unknown_argument_changes_nothing(self):
        self.write({"flake.nix": BAD["flake.nix"]})
        self.assertEqual(self.format("--chekc").returncode, 2)
        self.assertEqual((self.root / "flake.nix").read_text(), BAD["flake.nix"])


if __name__ == "__main__":
    unittest.main()
