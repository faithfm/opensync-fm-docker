"""Install and configure an OpenSync FM instance on the local Docker host."""

import argparse
import errno
import fcntl
import grp
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile

PORTS = Path("/etc/opensyncfm/ports")
HELPER = Path("/usr/local/bin/osfm")
UID, GID = 2001, 901


def run(*args):
    subprocess.run(args, check=True)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def name_arg(value):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", value):
        raise ValueError("Use 1–40 lowercase letters, digits or hyphens, starting with a letter or digit.")
    return value


def port_arg(value):
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
        raise ValueError("The TCP port must be between 1 and 65535.")
    return int(value)


def lookup(fn, key):
    try:
        return fn(key)
    except KeyError:
        return None


def prepare_host():
    group = lookup(grp.getgrnam, "opensyncfm")
    user = lookup(pwd.getpwnam, "opensyncfm")
    if (group and group.gr_gid != GID) or (not group and lookup(grp.getgrgid, GID)):
        raise ValueError(f"Group opensyncfm requires GID {GID}, which conflicts with an existing group.")
    if (user and (user.pw_uid, user.pw_gid) != (UID, GID)) or (not user and lookup(pwd.getpwuid, UID)):
        raise ValueError(f"User opensyncfm requires UID {UID} and primary GID {GID}.")
    if not shutil.which("docker"):
        if not shutil.which("apt-get"):
            raise ValueError("Install Docker Engine first on this distribution.")
        run("apt-get", "update")
        run("apt-get", "install", "-y", "docker.io")
        run("systemctl", "enable", "--now", "docker")
    output("docker", "info", "--format", "{{.ServerVersion}}")
    if not group:
        run("groupadd", "-g", str(GID), "opensyncfm")
    if not user:
        run("useradd", "-u", str(UID), "-g", str(GID), "-M", "-s", "/usr/sbin/nologin", "opensyncfm")
    if lookup(grp.getgrnam, "audio"):
        run("usermod", "-aG", "audio", "opensyncfm")
    operator = os.getenv("SUDO_USER")
    if operator and operator != "root":
        run("usermod", "-aG", "opensyncfm", operator)


def containers():
    ids = output("docker", "container", "ls", "-aq").split()
    if not ids:
        return {}
    return {c["Name"][1:]: c for c in json.loads(output("docker", "container", "inspect", *ids))}


def published_ports(fleet):
    # Published ports can use NAT without a host listener. Reserve stopped containers' mappings too.
    claimed = {}
    for name, container in fleet.items():
        for target, bindings in (container["HostConfig"]["PortBindings"] or {}).items():
            if target.endswith("/tcp"):
                for bind in bindings or []:
                    if bind["HostPort"].isdigit():
                        claimed.setdefault(int(bind["HostPort"]), set()).add(name)
    return claimed


def managed_port(container, storage):
    bindings = (container["HostConfig"]["PortBindings"] or {}).get("4000/tcp") or []
    if (container["Config"]["Image"] in ("faithfm/opensyncfm:latest", "faithfm/opensyncfm:dev", "faithfm/opensyncfm")
            and any(m["Type"] == "bind" and m["Source"] == str(storage) and m["Destination"] == "/app/storage"
                    for m in container["Mounts"])
            and len(bindings) == 1 and bindings[0]["HostIp"] == "" and bindings[0]["HostPort"].isdigit()):
        return port_arg(bindings[0]["HostPort"])
    return None


def port_available(port):
    for family, address in [(socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")]:
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.bind((address, port))
        except OSError as exc:
            if family == socket.AF_INET6 and exc.errno in (errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL):
                continue
            return False
    return True


def choose_instance(args):
    interactive = sys.stdin.isatty()
    name = args.instance
    selected_port = args.port
    fleet = containers()
    claimed = published_ports(fleet)
    while True:
        container = "opensyncfm" if name == "default" else f"opensyncfm-{name}"
        storage = Path("/") / container
        profile = PORTS / name
        existing = fleet.get(container)
        actual = managed_port(existing, storage) if existing else None
        port = port_arg(profile.read_text().strip()) if profile.exists() else (actual or 4000)
        compatible = not existing or actual == port
        # Reusing another container's writable data could corrupt both instances.
        if any(m["Type"] == "bind" and m["Source"] == str(storage)
               for peer, c in fleet.items() if peer != container for m in c["Mounts"]):
            compatible = False
        if storage.is_symlink() or (storage.exists() and not storage.is_dir()):
            compatible = False
        found = existing or storage.exists() or profile.exists() or not compatible
        if found:
            print(f"Found {container}: storage {storage}, TCP {port}, "
                  f"container {existing['State']['Status'] if existing else 'absent'}.")
            if not compatible:
                print("The storage or container does not match the managed layout.")
            if interactive and not args.reuse:
                choice = input("Reuse / New instance / Quit? " if compatible else "New instance / Quit? ").strip().lower()
                if choice in ("n", "new"):
                    name = name_arg(input("New instance name: ").strip())
                    continue
                if choice not in ("r", "reuse") or not compatible:
                    raise SystemExit("Setup cancelled.")
            elif not compatible or (not args.reuse and not existing and not profile.exists()):
                raise ValueError("Choose --instance NAME for separate storage, or --reuse for a compatible storage directory.")
        if existing and selected_port is not None and selected_port != port:
            raise ValueError("This container already has a published port. Choose a new instance to use another port.")
        port = selected_port or port
        profiles = {port_arg(p.read_text().strip()): p.name for p in PORTS.iterdir()
                    if not p.name.startswith(".") and p.name != name}
        next_name, port = choose_port(name, container, existing, port, profiles, fleet, claimed, interactive)
        if next_name is None:
            return name, storage, port, existing
        name, selected_port = next_name, None


def choose_port(name, container, existing, port, profiles, fleet, claimed, interactive):
    while True:
        owners = claimed.get(port, set()) - {container}
        own_listener = existing and existing["State"]["Running"]
        if port not in profiles and not owners and (own_listener or port_available(port)):
            return None, port
        print(f"TCP {port} is already in use or reserved.")
        if not interactive:
            raise ValueError("Choose --port PORT for a free port, and --instance NAME for a separate instance.")
        other = profiles.get(port)
        if other is None:
            for peer in sorted(owners):
                if (peer == "opensyncfm" or peer.startswith("opensyncfm-")) and managed_port(fleet[peer], Path("/") / peer) == port:
                    other = "default" if peer == "opensyncfm" else peer[len("opensyncfm-"):]
                    break
        if other and other != name:
            if input(f"Select existing instance {other} on TCP {port}? [y/N]: ").strip().lower() in ("y", "yes"):
                return name_arg(other), None
        if existing:
            return name_arg(input("New instance name (Ctrl-C to cancel): ").strip()), None
        port = port_arg(input("Choose another host TCP port (Ctrl-C to cancel): ").strip())


def prepare_storage(storage):
    for path in (storage, storage / "logs", storage / "debug"):
        path.mkdir(exist_ok=True)
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fchown(fd, UID, GID)
            os.fchmod(fd, 0o2775)
        finally:
            os.close(fd)


def write_tag(storage, tag):
    # Do file operations inside the group-writable data directory as the service user.
    groups = os.getgroups()
    os.setgroups([])
    os.setegid(GID)
    os.seteuid(UID)
    try:
        meta = storage / "meta.json"
        data = {}
        mode = 0o664
        try:
            fd = os.open(meta, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            pass
        else:
            with os.fdopen(fd) as src:
                info = os.fstat(src.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError(f"{meta} must be a regular JSON file.")
                data = json.load(src)
                mode = stat.S_IMODE(info.st_mode) & 0o777
                if not isinstance(data, dict):
                    raise ValueError(f"{meta} must contain a JSON object.")
        data["system-tag"] = tag
        with tempfile.NamedTemporaryFile(mode="w", dir=storage, delete=False) as dest:
            try:
                json.dump(data, dest, ensure_ascii=False, indent=2)
                dest.write("\n")
                dest.flush()
                os.fchmod(dest.fileno(), mode)
                os.replace(dest.name, meta)
            finally:
                Path(dest.name).unlink(missing_ok=True)
    finally:
        os.seteuid(0)
        os.setegid(0)
        os.setgroups(groups)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance", type=name_arg, default="default", help="instance name (default: default)")
    parser.add_argument("--port", type=port_arg, help="host TCP port (initial default: 4000)")
    parser.add_argument("--site-tag", help="optional site name for the dashboard")
    parser.add_argument("--reuse", action="store_true", help="use existing compatible storage or container without prompting")
    args = parser.parse_args()
    if sys.platform != "linux" or os.geteuid() != 0:
        parser.error("Run sudo ./install.sh on Linux.")
    with open("/run/lock/opensyncfm-install.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prepare_host()
        PORTS.mkdir(parents=True, exist_ok=True)
        name, storage, port, existing = choose_instance(args)
        tag = args.site_tag
        if tag is None and sys.stdin.isatty():
            tag = input("Optional site tag (Enter keeps current setting): ")
        prepare_storage(storage)
        if tag:
            write_tag(storage, tag)
        # Store only the port. The helper derives container and storage names from the instance name.
        with tempfile.NamedTemporaryFile(mode="w", dir=PORTS, prefix=".", delete=False) as config:
            config.write(f"{port}\n")
            config.flush()
            os.fchmod(config.fileno(), 0o644)
            os.replace(config.name, PORTS / name)
        run("install", "-D", "-m", "0755", Path(__file__).with_name("osfm"), HELPER)
        if not existing:
            run(HELPER, "pull", name)
            run(HELPER, "start", name)
        else:
            print("Keeping the existing container in its current state.")
        if shutil.which("ufw"):
            run("ufw", "allow", f"{port}/tcp")
        print(f"Instance {name}: http://{socket.gethostname()}:{port}, storage {storage}.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError, EOFError, KeyboardInterrupt) as exc:
        sys.exit(f"Setup incomplete: {exc}")
