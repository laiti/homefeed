"""Install/uninstall tests in isolated directories with a fake systemd manager."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class UninstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.home = base / "home"
        self.cfg = base / "config"  # Exercise non-default XDG paths.
        self.state = base / "state"
        self.home.mkdir()
        stub_bin = base / "bin"
        stub_bin.mkdir()
        self.log = base / "systemctl.log"
        systemctl = stub_bin / "systemctl"
        systemctl.write_text("""#!/bin/sh
printf '%s\\n' "$*" >> "$SYSTEMCTL_LOG"
case "$2" in
    show-environment) [ "$MANAGER_AVAILABLE" = yes ] ;;
    show)
        if [ -e "$XDG_CONFIG_HOME/systemd/user/homefeed.service" ]; then
            echo loaded
        else
            echo not-found
        fi ;;
    stop) [ "$STOP_FAIL" != yes ] ;;
    disable|daemon-reload) exit 0 ;;
    *) exit 99 ;;
esac
""")
        systemctl.chmod(0o755)
        self.env = dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.cfg),
                        XDG_STATE_HOME=str(self.state),
                        PATH=str(stub_bin) + ":" + os.environ.get("PATH", "/usr/bin:/bin"),
                        SYSTEMCTL_LOG=str(self.log), MANAGER_AVAILABLE="yes",
                        STOP_FAIL="no")
        self.install()
        self.config = self.cfg / "homefeed"
        self.app_state = self.state / "homefeed"
        self.app_state.mkdir(parents=True)
        for name in ("client.crt", "client.key"):
            (self.config / name).write_text("certificate test file")
        (self.app_state / "buffer.sqlite3").write_text("pending messages")
        self.executable = self.home / ".local/bin/homefeed"
        self.sender = self.home / ".local/bin/homefeed-send"
        self.helper = self.home / ".local/bin/homefeed-uninstall"
        self.unit = self.cfg / "systemd/user/homefeed.service"
        self.want = self.unit.parent / "default.target.wants/homefeed.service"
        self.want.parent.mkdir()
        self.want.symlink_to(self.unit)
        self.other_unit = self.unit.parent / "another.service"
        self.other_unit.write_text("unrelated")

    def install(self):
        subprocess.run(["sh", str(ROOT / "install.sh")], env=self.env, check=True,
                       capture_output=True, text=True)

    def uninstall(self, *args, installed=False, check=True):
        script = self.helper if installed else ROOT / "uninstall.sh"
        return subprocess.run(["sh", str(script), *args], env=self.env,
                              check=check, capture_output=True, text=True)

    def assert_removed(self):
        self.assertFalse(self.executable.exists())
        self.assertFalse(self.sender.exists())
        self.assertFalse(self.helper.exists())
        self.assertFalse(self.unit.exists())
        self.assertFalse(self.want.is_symlink())
        self.assertTrue(self.other_unit.exists())

    def assert_preserved(self):
        for name in ("config", "client.crt", "client.key", "station-chime.wav"):
            self.assertTrue((self.config / name).is_file())
        self.assertTrue((self.app_state / "buffer.sqlite3").is_file())

    def test_installed_uninstall_helper_preserves_data(self):
        self.assertTrue(self.helper.is_file())
        self.assertTrue(self.sender.is_file())
        self.uninstall(installed=True)
        self.assert_removed()
        self.assert_preserved()
        self.assertEqual(self.log.read_text().splitlines(), [
            "--user show-environment",
            "--user show -p LoadState --value homefeed.service",
            "--user stop homefeed.service",
            "--user disable homefeed.service",
            "--user daemon-reload",
        ])

    def test_purge_only_homefeed_directories(self):
        external = Path(self.temp.name) / "external.key"
        external.write_text("external")
        (self.config / "config").write_text(f"[mqtt]\\nkey_file = {external}\\n")
        self.uninstall("--purge")
        self.assert_removed()
        self.assertFalse(self.config.exists())
        self.assertFalse(self.app_state.exists())
        self.assertTrue(external.exists())

    def test_repeated_uninstall(self):
        self.uninstall()
        self.uninstall()
        self.assert_removed()
        self.assert_preserved()

    def test_reinstall_preserves_data(self):
        (self.config / "config").write_text("custom configuration")
        self.uninstall()
        self.install()
        self.assertEqual((self.config / "config").read_text(), "custom configuration")
        self.assertTrue(self.executable.exists())
        self.assertTrue(self.helper.exists())
        self.assert_preserved()

    def test_offline_uninstall_warns(self):
        self.env["MANAGER_AVAILABLE"] = "no"
        result = self.uninstall()
        self.assertIn("cannot stop", result.stderr)
        self.assert_removed()
        self.assert_preserved()

    def test_offline_purge_refused(self):
        self.env["MANAGER_AVAILABLE"] = "no"
        result = self.uninstall("--purge", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.executable.exists())
        self.assert_preserved()

    def test_stop_failure_does_not_remove_files(self):
        self.env["STOP_FAIL"] = "yes"
        result = self.uninstall(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.executable.exists())
        self.assertTrue(self.unit.exists())
        self.assert_preserved()

    def test_help_and_unknown_option_do_not_remove_files(self):
        self.assertEqual(self.uninstall("--help").returncode, 0)
        self.assertEqual(self.uninstall("--unknown", check=False).returncode, 2)
        self.assertTrue(self.executable.exists())
        self.assert_preserved()


if __name__ == "__main__":
    unittest.main()
