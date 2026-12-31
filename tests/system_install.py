"""System installation tests: a private filesystem and mocked account/systemd APIs."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, call

import homefeed
import system_install as si

ROOT = Path(__file__).resolve().parents[1]


class SystemInstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.installation = si.SystemInstallation(self.root, ROOT)
        self.identity = self.patch("service_identity", return_value=(187, 188))
        self.chown = self.patch("os.chown")
        self.fchown = self.patch("os.fchown")

    def patch(self, name, **kwargs):
        patcher = patch("system_install." + name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def install(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.installation.install()

    def mock_systemctl(self, status="loaded", error=None):
        def fake(*args, **kwargs):
            command = args[0]
            if command[1] == error:
                raise subprocess.CalledProcessError(1, command)
            return subprocess.CompletedProcess(command, 0,
                                               stdout=f"LoadState={status}\nActiveState=inactive\n" if command[1] == "show" else None)
        return self.patch("subprocess.run", side_effect=fake)

    def uninstall(self, purge=False):
        with contextlib.redirect_stdout(io.StringIO()):
            self.installation.uninstall(purge)

    def test_system_install_layout_and_permissions(self):
        self.install()
        i = self.installation
        self.assertEqual(i.executable.read_bytes(), (ROOT / "homefeed.py").read_bytes())
        self.assertEqual(i.sender.read_bytes(), (ROOT / "homefeed.py").read_bytes())
        self.assertEqual(i.helper.read_bytes(), (ROOT / "system_install.py").read_bytes())
        self.assertEqual(i.unit.read_bytes(), (ROOT / "system/homefeed-system.service").read_bytes())
        self.assertEqual((i.config / "config").read_bytes(), (ROOT / "system/config.example").read_bytes())
        self.assertEqual((i.config / "station-chime.wav").read_bytes(), (ROOT / "media/station-chime.wav").read_bytes())
        for path, mode in [(i.config, 0o750), (i.config/"config", 0o640),
                           (i.config/"station-chime.wav", 0o640), (i.state, 0o700),
                           (i.unit, 0o644), (i.executable, 0o755), (i.sender, 0o755), (i.helper, 0o755)]:
            self.assertEqual(path.stat().st_mode & 0o777, mode)
        self.chown.assert_has_calls([call(i.config, 0, 188), call(i.state, 187, 188)])
        self.assertEqual([x.args[1:] for x in self.fchown.call_args_list],
                         [(0, 188), (0, 188), (0, 0), (0, 0), (0, 0), (0, 0)])

    def test_service_uses_unprivileged_account_and_correct_paths(self):
        self.install()
        unit = self.installation.unit.read_text()
        for line in ("User=homefeed", "Group=homefeed", "SupplementaryGroups=audio",
                     "Environment=HOME=/var/lib/homefeed", "Environment=XDG_STATE_HOME=/var/lib",
                     "StateDirectory=homefeed", "NoNewPrivileges=true", "CapabilityBoundingSet=",
                     "ExecStart=/usr/local/bin/homefeed --config /etc/homefeed/config",
                     "WantedBy=multi-user.target"):
            self.assertIn(line, unit.splitlines())
        self.assertNotIn("PrivateDevices=true", unit)
        with patch.dict(os.environ, {"XDG_STATE_HOME": "/var/lib"}):
            settings = homefeed.Settings(self.installation.config / "config")
        self.assertEqual(settings.buffer_file, "/var/lib/homefeed/buffer.sqlite3")

    def test_upgrade_preserves_config_chime_and_queue(self):
        self.install()
        i = self.installation
        for path in (i.config/"config", i.config/"station-chime.wav", i.state/"buffer.sqlite3"):
            path.write_text("custom")
        self.install()
        for path in (i.config/"config", i.config/"station-chime.wav", i.state/"buffer.sqlite3"):
            self.assertEqual(path.read_text(), "custom")

    def test_normal_uninstall_and_reinstall_preserves_data(self):
        self.install()
        i = self.installation
        (i.state/"buffer.sqlite3").write_text("pending")
        (i.config/"client.key").write_text("secret")
        manager = self.mock_systemctl()
        self.uninstall()
        for path in (i.executable, i.sender, i.helper, i.unit):
            self.assertFalse(path.exists())
        self.assertTrue((i.config/"client.key").is_file())
        self.assertEqual((i.state/"buffer.sqlite3").read_text(), "pending")
        self.assertEqual([c.args[0][1] for c in manager.call_args_list],
                         ["show-environment", "show", "stop", "disable", "daemon-reload"])
        self.install()
        self.assertEqual((i.state/"buffer.sqlite3").read_text(), "pending")

    def test_purge_does_not_follow_external_symlinks_or_touch_user_mode(self):
        self.install()
        i = self.installation
        external = self.root/"external.key"
        external.write_text("external")
        (i.config/"client.key").symlink_to(external)
        user_unit = self.root/"user-systemd.service"
        user_unit.write_text("user")
        self.mock_systemctl()
        self.uninstall(purge=True)
        self.assertFalse(i.config.exists())
        self.assertFalse(i.state.exists())
        self.assertEqual(external.read_text(), "external")
        self.assertEqual(user_unit.read_text(), "user")

    def test_repeated_uninstall(self):
        self.install()
        manager = self.mock_systemctl()
        self.uninstall()
        manager.reset_mock()
        manager.side_effect = lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, stdout="LoadState=not-found\nActiveState=inactive\n" if cmd[1] == "show" else None)
        self.uninstall()
        self.assertEqual([c.args[0][1] for c in manager.call_args_list],
                         ["show-environment", "show", "daemon-reload"])

    def test_unavailable_manager_or_stop_failure_preserves_everything(self):
        self.install()
        i = self.installation
        (i.state/"buffer.sqlite3").write_text("pending")
        manager = self.mock_systemctl(error="show-environment")
        for failure in ("show-environment", "stop", "disable"):
            def fake(cmd, **kwargs):
                if cmd[1] == failure:
                    raise subprocess.CalledProcessError(1, cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout="LoadState=loaded\nActiveState=active\n")
            manager.side_effect = fake
            with self.subTest(failure=failure), self.assertRaises(subprocess.CalledProcessError):
                self.uninstall(purge=True)
            self.assertTrue(i.executable.exists())
            self.assertTrue(i.config.exists())
            self.assertEqual((i.state/"buffer.sqlite3").read_text(), "pending")

    def test_stop_active_service_even_if_unit_file_is_missing(self):
        self.install()
        self.installation.unit.unlink()
        manager = self.mock_systemctl()
        manager.side_effect = lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, stdout="LoadState=not-found\nActiveState=active\n" if cmd[1] == "show" else None)
        self.uninstall()
        self.assertIn("stop", [c.args[0][1] for c in manager.call_args_list])

    def test_refuse_symlinked_system_directory(self):
        external = self.root/"external"
        external.mkdir()
        (external/"keep").write_text("keep")
        self.installation.config.parent.mkdir()
        self.installation.config.symlink_to(external, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.install()
        self.identity.assert_not_called()
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.uninstall(purge=True)
        self.assertEqual((external/"keep").read_text(), "keep")


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.user = SimpleNamespace(pw_name="homefeed", pw_uid=187, pw_gid=188,
                                   pw_shell="/usr/sbin/nologin")
        self.group = SimpleNamespace(gr_gid=188, gr_mem=[])
        self.audio = SimpleNamespace(gr_gid=29, gr_mem=[])

    def test_reuse_nonlogin_account_without_modification(self):
        with patch.object(si.pwd, "getpwnam", return_value=self.user), \
             patch.object(si.pwd, "getpwall", return_value=[self.user]), \
             patch.object(si.grp, "getgrnam", side_effect=lambda n: self.audio if n=="audio" else self.group), \
             patch.object(si, "run") as run:
            self.assertEqual(si.service_identity(), (187, 188))
            run.assert_not_called()

    def test_create_dedicated_nonlogin_system_account(self):
        with patch.object(si.pwd, "getpwnam", side_effect=[KeyError(), self.user]), \
             patch.object(si.pwd, "getpwall", return_value=[]), \
             patch.object(si.grp, "getgrnam", side_effect=[self.audio, KeyError(), self.group]), \
             patch.object(si, "run") as run:
            self.assertEqual(si.service_identity(), (187, 188))
            run.assert_has_calls([call("/usr/sbin/groupadd", "--system", "homefeed"),
                                  call("/usr/sbin/useradd", "--system", "--gid", "homefeed",
                                       "--home-dir", "/var/lib/homefeed", "--no-create-home",
                                       "--shell", "/usr/sbin/nologin", "homefeed")])

    def test_refuse_conflicting_login_or_root_account(self):
        for uid, shell in [(187, "/bin/bash"), (0, "/usr/sbin/nologin")]:
            self.user.pw_uid, self.user.pw_shell = uid, shell
            with patch.object(si.pwd, "getpwnam", return_value=self.user), \
                 patch.object(si.grp, "getgrnam", return_value=self.audio), \
                 patch.object(si, "run") as run, self.assertRaises(ValueError):
                si.service_identity()
            run.assert_not_called()

    def test_refuse_shared_group(self):
        self.group.gr_mem = ["someone"]
        with patch.object(si.pwd, "getpwnam", return_value=self.user), \
             patch.object(si.pwd, "getpwall", return_value=[self.user]), \
             patch.object(si.grp, "getgrnam", side_effect=lambda n: self.audio if n=="audio" else self.group), \
             patch.object(si, "run") as run, self.assertRaisesRegex(ValueError, "dedicated"):
            si.service_identity()
        run.assert_not_called()
