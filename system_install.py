#!/usr/bin/python3
"""Root-only system installation and removal. No login session is required."""
import argparse
import grp
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile

ACCOUNT = "homefeed"
ROOT = Path(__file__).resolve().parent


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def lookup(get, name):
    try:
        return get(name)
    except KeyError:
        return None


def service_identity():
    """Create only missing identities, never change an existing user's login."""
    if lookup(grp.getgrnam, "audio") is None:
        raise ValueError("The audio group is missing; configure the Linux audio group first.")
    user = lookup(pwd.getpwnam, ACCOUNT)
    if user is not None and (user.pw_uid == 0 or user.pw_gid == 0 or
                             Path(user.pw_shell).name not in ("nologin", "false")):
        raise ValueError("Existing homefeed account is not a dedicated non-login account; refusing to reuse it.")
    group = lookup(grp.getgrnam, ACCOUNT)
    if group is None:
        run("/usr/sbin/groupadd", "--system", ACCOUNT)
        group = grp.getgrnam(ACCOUNT)
    if (group.gr_gid == 0 or any(member != ACCOUNT for member in group.gr_mem)
            or any(p.pw_name != ACCOUNT and p.pw_gid == group.gr_gid for p in pwd.getpwall())):
        raise ValueError("The homefeed group must be dedicated to Homefeed.")
    if user is None:
        run("/usr/sbin/useradd", "--system", "--gid", ACCOUNT, "--home-dir",
            "/var/lib/homefeed", "--no-create-home", "--shell", "/usr/sbin/nologin", ACCOUNT)
        user = pwd.getpwnam(ACCOUNT)
    return user.pw_uid, group.gr_gid


def ensure_directory(path, uid, gid, mode):
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError(f"Refusing non-directory or symlink: {path}")
    path.mkdir(parents=True, exist_ok=True)
    os.chown(path, uid, gid)
    path.chmod(mode)


def install_file(source, destination, uid, gid, mode, *, preserve=False):
    """Atomic replacement avoids following destination symlinks."""
    if destination.is_symlink() or (destination.exists() and not destination.is_file()):
        raise ValueError(f"Refusing non-regular file or symlink: {destination}")
    if preserve and destination.exists():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as temp:
        name = Path(temp.name)
        try:
            with source.open("rb") as data:
                shutil.copyfileobj(data, temp)
            temp.flush()
            os.fchown(temp.fileno(), uid, gid)
            os.fchmod(temp.fileno(), mode)
            os.replace(name, destination)
        finally:
            name.unlink(missing_ok=True)


class SystemInstallation:
    # root is injectable for isolated tests only, never from CLI or environment.
    def __init__(self, root=Path("/"), source=ROOT):
        self.root = root
        self.source = source
        self.config = root / "etc/homefeed"
        self.state = root / "var/lib/homefeed"
        self.executable = root / "usr/local/bin/homefeed"
        self.sender = root / "usr/local/bin/homefeed-send"
        self.helper = root / "usr/local/bin/homefeed-uninstall"
        self.unit = root / "etc/systemd/system/homefeed.service"

    def install(self):
        for name in ("homefeed.py", "system_install.py", "system/homefeed-system.service",
                     "system/config.example", "media/station-chime.wav"):
            if not (self.source / name).is_file():
                raise ValueError(f"Missing source file: {name}")
        # Refuse non-standard paths before creating accounts or copying files.
        for directory in (self.config, self.state):
            if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
                raise ValueError(f"Refusing non-directory or symlink: {directory}")
        uid, gid = service_identity()
        ensure_directory(self.config, 0, gid, 0o750)
        ensure_directory(self.state, uid, gid, 0o700)
        install_file(self.source / "system/config.example", self.config / "config",
                     0, gid, 0o640, preserve=True)
        install_file(self.source / "media/station-chime.wav", self.config / "station-chime.wav",
                     0, gid, 0o640, preserve=True)
        install_file(self.source / "homefeed.py", self.executable, 0, 0, 0o755)
        install_file(self.source / "homefeed.py", self.sender, 0, 0, 0o755)
        install_file(self.source / "system_install.py", self.helper, 0, 0, 0o755)
        install_file(self.source / "system/homefeed-system.service", self.unit, 0, 0, 0o644)
        print("Homefeed system service installed (not started).")
        print("Edit /etc/homefeed/config and install credentials readable by homefeed.")
        print("Then run: sudo systemctl daemon-reload")
        print("          sudo systemctl enable --now homefeed.service")

    def uninstall(self, purge=False):
        if purge:
            for directory in (self.config, self.state):
                if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
                    raise ValueError(f"Refusing to purge non-directory or symlink: {directory}")
        # If the system manager cannot be contacted, remove nothing. This
        # prevents purging a live message buffer and falsely reporting success.
        run("/usr/bin/systemctl", "show-environment", stdout=subprocess.DEVNULL)
        result = subprocess.run(("/usr/bin/systemctl", "show", "-p", "LoadState",
                                 "-p", "ActiveState", "homefeed.service"),
                                capture_output=True, text=True)
        properties = dict(line.split("=", 1) for line in result.stdout.splitlines()
                          if "=" in line)
        load_state = properties.get("LoadState")
        active_state = properties.get("ActiveState")
        absent = load_state == "not-found" and active_state == "inactive"
        if not load_state or not active_state or (result.returncode and not absent):
            raise ValueError("Cannot determine Homefeed service status; no files removed.")
        if not absent:
            run("/usr/bin/systemctl", "stop", "homefeed.service")
        if self.unit.exists() or self.unit.is_symlink():
            run("/usr/bin/systemctl", "disable", "homefeed.service")
        for path in (self.unit, self.executable, self.sender, self.helper):
            path.unlink(missing_ok=True)
        run("/usr/bin/systemctl", "daemon-reload")
        if purge:
            for directory in (self.config, self.state):
                if directory.exists():
                    shutil.rmtree(directory)
            print("System service and default config/state directories purged.")
        else:
            print("System service removed; /etc/homefeed and /var/lib/homefeed preserved.")
        print("The dedicated account/group and any external files were left untouched.")


def main():
    installed_helper = Path(sys.argv[0]).name == "homefeed-uninstall"
    parser = argparse.ArgumentParser(description="Homefeed system installation/removal (root only)")
    if installed_helper:
        parser.add_argument("--system", action="store_true", help=argparse.SUPPRESS)
    else:
        parser.add_argument("action", choices=("install", "uninstall"))
    parser.add_argument("--purge", action="store_true", help="remove default system config and state on uninstall")
    args = parser.parse_args()
    action = "uninstall" if installed_helper else args.action
    if action == "install" and args.purge:
        parser.error("--purge is only valid for uninstall")
    if os.geteuid() != 0:
        parser.error("System installation/removal requires root; use sudo.")
    try:
        installation = SystemInstallation()
        if action == "install":
            installation.install()
        else:
            installation.uninstall(args.purge)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"Homefeed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
