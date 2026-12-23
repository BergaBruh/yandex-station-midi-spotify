#!/usr/bin/env python3
"""Install a kit built by build/build-kit.py on Yandex Station Midi over SSH or ADB.

Python 3.8+, standard library; needs `ssh` (default port 2222) or `adb` in PATH.
  python deploy.py --kit kit --ssh root@SPEAKER_IP --port 2222 --key soloist.key
  python deploy.py --kit kit --serial SPEAKER_IP:5555 --key soloist.key
  python deploy.py --kit kit --ssh root@SPEAKER_IP --dry-run   # only look
Files that are already installed with the same SHA256 are hard-linked into the
staging dir instead of being copied. Over SSH, changed files are streamed via
tar (no scp required on dropbear). install.sh then runs detached on the station
(a dropped connection must not kill it halfway); this script follows its log.
The API key is copied directly, never printed.
"""
import argparse
import io
import os
import shlex
import subprocess
import sys
import tarfile
import time

TARGET = "/data/local/opt/soloist"
APPLETS = ["sh", "sha256sum", "cmp", "setsid", "nohup", "mkfifo", "awk", "sed", "tail",
           "ln", "df", "mount", "ip", "nslookup", "tr", "wc"]
MAX_CMD = 900          # bytes per batched shell command (adbd limit is ~4 KB)
LOG = "/tmp/soloist-install.log"
RC = "/tmp/soloist-install.rc"


class Fail(Exception):
    pass


class Transport:
    name = "transport"
    extra_applets = ()

    def sh_rc(self, script, retry=True):
        raise NotImplementedError

    def sh(self, script, check=True, retry=True):
        code, body = self.sh_rc(script, retry=retry)
        if check and code != 0:
            raise Fail(f"on the station: {script.splitlines()[0][:80]}... -> rc={code}\n{body[-500:]}")
        return body

    def sh_batch(self, commands, limit=MAX_CMD, sep=" &&\n"):
        chunk = []
        outputs = []
        for c in commands + [None]:
            if chunk and (c is None or len(sep.join(chunk + [c])) > limit):
                outputs.append(self.sh(sep.join(chunk)))
                chunk = []
            if c is not None:
                chunk.append(c)
        return "\n".join(o for o in outputs if o)

    def push_file(self, local, remote, mode=None):
        raise NotImplementedError

    def push_many(self, kit, stage, rel_paths):
        for i, p in enumerate(rel_paths, 1):
            self.push_file(os.path.join(kit, *p.split("/")), f"{stage}/{p}")
            print(f"\r  copied {i}/{len(rel_paths)}", end="", flush=True)
        if rel_paths:
            print()


class Adb(Transport):
    name = "ADB"

    def __init__(self, serial):
        self.serial = serial

    def _run(self, args, check=True, retry=True):
        cmd = ["adb"] + (["-s", self.serial] if self.serial else []) + args
        last = ""
        for attempt in range(6 if retry else 1):
            p = subprocess.run(cmd, capture_output=True)
            # adb shell on Windows ends lines with \r\r\n; drop every \r
            stdout = p.stdout.decode("utf-8", "replace").replace("\r", "")
            stderr = p.stderr.decode("utf-8", "replace").replace("\r", "")
            r = subprocess.CompletedProcess(cmd, p.returncode, stdout, stderr)
            out = r.stdout + r.stderr
            # adb's own connection errors, not errors of the command on the station
            err = r.stderr.strip().lower()
            transient = r.returncode != 0 and not r.stdout and (
                err.startswith(("error:", "adb: error")) and any(
                    s in err for s in ("offline", "not found", "closed", "no devices", "protocol fault",
                                       "connection reset", "unauthorized")))
            if r.returncode == 0 or not transient:
                if check and r.returncode != 0:
                    raise Fail(f"adb {' '.join(args[:2])} failed: {out.strip()[:300]}")
                return r.returncode, r.stdout
            last = out.strip()
            if self.serial and ":" in self.serial:
                subprocess.run(["adb", "connect", self.serial], capture_output=True)
            time.sleep(2 + attempt)
        raise Fail(f"ADB keeps failing: {last[:300]}")

    def sh_rc(self, script, retry=True):
        """Run a shell snippet -> (exit code, stdout). The code is echoed back
        because old adb versions do not pass it through; None = no marker
        (connection lost or output cut)."""
        _rc, out = self._run(["shell", f"{script}\necho __rc=$?"], check=False, retry=retry)
        lines = out.rstrip("\n").split("\n")
        if lines and lines[-1].startswith("__rc=") and lines[-1][5:].strip().isdigit():
            return int(lines[-1][5:]), "\n".join(lines[:-1])
        return None, out

    def push_file(self, local, remote, mode=None):
        self._run(["push", local, remote])
        if mode is not None:
            self.sh(f"chmod {mode:o} {shlex.quote(remote)}")


class Ssh(Transport):
    name = "SSH"
    extra_applets = ("tar",)

    def __init__(self, target, port=2222, opts=()):
        self.target = target if "@" in target else f"root@{target}"
        self.port = port
        self.opts = list(opts)

    def _base_cmd(self):
        cmd = ["ssh", "-p", str(self.port),
               "-o", "ConnectTimeout=10",
               "-o", "ServerAliveInterval=5",
               "-o", "ServerAliveCountMax=3"]
        if not any(o.lower().startswith("batchmode=") for o in self.opts):
            cmd += ["-o", "BatchMode=yes"]
        for o in self.opts:
            cmd += ["-o", o]
        cmd.append(self.target)
        return cmd

    def _run(self, remote_cmd, stdin_bytes=None, check=True, retry=True):
        cmd = self._base_cmd() + [remote_cmd]
        last = ""
        for attempt in range(5 if retry else 1):
            p = subprocess.run(cmd, input=stdin_bytes, capture_output=True)
            stdout = p.stdout.decode("utf-8", "replace").replace("\r", "")
            stderr = p.stderr.decode("utf-8", "replace").replace("\r", "")
            # ssh exits 255 on transport/connection failure
            transient = p.returncode == 255
            if p.returncode == 0 or not transient:
                if check and p.returncode != 0:
                    msg = (stderr or stdout).strip()[:300]
                    raise Fail(f"ssh command failed (rc={p.returncode}): {msg}")
                return p.returncode, stdout, stderr
            last = (stderr or stdout).strip()
            time.sleep(2 + attempt)
        raise Fail(f"SSH keeps failing: {last[:300]}")

    def sh_rc(self, script, retry=True):
        payload = (f"{script}\necho __rc=$?\n").encode("utf-8")
        rc, out, _err = self._run("sh", stdin_bytes=payload, check=False, retry=retry)
        if rc == 255:
            return None, out
        lines = out.rstrip("\n").split("\n")
        if lines and lines[-1].startswith("__rc=") and lines[-1][5:].strip().isdigit():
            return int(lines[-1][5:]), "\n".join(lines[:-1])
        return None, out

    def sh_batch(self, commands, limit=32768, sep=" &&\n"):
        return super().sh_batch(commands, limit=limit, sep=sep)

    def push_file(self, local, remote, mode=None):
        with open(local, "rb") as f:
            data = f.read()
        q = shlex.quote(remote)
        if mode == 0o600:
            remote_cmd = f"umask 077 && cat > {q} && chmod 600 {q}"
        elif mode is not None:
            remote_cmd = f"cat > {q} && chmod {mode:o} {q}"
        else:
            remote_cmd = f"cat > {q}"
        self._run(remote_cmd, stdin_bytes=data, check=True, retry=True)

    def push_many(self, kit, stage, rel_paths):
        if not rel_paths:
            return
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
            for p in rel_paths:
                local = os.path.join(kit, *p.split("/"))
                with open(local, "rb") as f:
                    data = f.read()
                ti = tarfile.TarInfo(name=p)
                ti.size = len(data)
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(data))
        raw = buf.getvalue()
        print(f"  streaming {len(rel_paths)} files ({len(raw) // 1024} KB) over SSH...", flush=True)
        self._run(f"tar -xf - -C {shlex.quote(stage)}", stdin_bytes=raw, check=True, retry=True)


def read_manifest(kit):
    files = {}
    with open(os.path.join(kit, "MANIFEST.sha256"), encoding="utf-8") as f:
        for line in f:
            h, p = line.rstrip("\n").split("  ", 1)
            files[p[2:] if p.startswith("./") else p] = h
    return files


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--kit", required=True)
    ap.add_argument("--ssh", help="SSH target, e.g. root@SPEAKER_IP")
    ap.add_argument("-p", "--port", type=int, default=2222, help="SSH port (default: 2222)")
    ap.add_argument("--ssh-opt", action="append", default=[], help="extra ssh -o option (repeatable)")
    ap.add_argument("--serial", help="ADB serial, e.g. SPEAKER_IP:5555")
    ap.add_argument("--key", help="file with the Soloist API key (needed on a first install)")
    ap.add_argument("--target", default=TARGET)
    ap.add_argument("--no-start", action="store_true")
    ap.add_argument("--keep-old", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="check and plan only, change nothing")
    a = ap.parse_args(argv)
    try:
        return deploy(a)
    except Fail as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


def deploy(a):
    if a.ssh and a.serial:
        raise Fail("use either --ssh or --serial, not both")
    kit, target = a.kit, a.target.rstrip("/")
    stage = target + ".new"
    files = read_manifest(kit)
    for p in files:
        if not os.path.isfile(os.path.join(kit, *p.split("/"))):
            raise Fail(f"kit is incomplete: {p} missing (rebuild it)")

    if a.ssh:
        link_tr = Ssh(a.ssh, port=a.port, opts=a.ssh_opt)
    else:
        if a.serial and ":" in a.serial:
            subprocess.run(["adb", "connect", a.serial], capture_output=True)
        link_tr = Adb(a.serial)

    # --- checks --------------------------------------------------------------------
    parent = target.rsplit("/", 1)[0] or "/"
    info = link_tr.sh(
        f"id -u; uname -m; (df -kP {shlex.quote(parent)} 2>/dev/null || df -k {shlex.quote(parent)}) | tail -n 1"
    )
    lines = info.splitlines()
    if lines[0].strip() != "0":
        raise Fail(f"{link_tr.name} shell is not root")
    arch = lines[1].strip()
    if "lib/ld-linux-aarch64.so.1" in files and arch != "aarch64":
        raise Fail(f"kit is arm64 (aarch64), but station reports '{arch}'")
    df_cols = lines[2].split()
    free_kb = int(df_cols[-3])
    print(f"station: {arch}, {parent}: {free_kb} KB free (via {link_tr.name})")
    applets = APPLETS + list(link_tr.extra_applets)
    missing = link_tr.sh("for c in " + " ".join(applets) + "; do command -v $c >/dev/null || echo $c; done").split()
    if missing:
        raise Fail(f"busybox on the station lacks: {', '.join(missing)}")
    has_key = link_tr.sh(f"[ -s {shlex.quote(target)}/etc/api.key ] && echo yes || echo no").strip() == "yes"
    if not a.key and not has_key:
        raise Fail("no API key on the station yet: pass --key FILE")
    if a.key and not os.path.isfile(a.key):
        raise Fail(f"--key {a.key}: no such file")

    # --- what is already there -------------------------------------------------------
    q = shlex.quote(target)
    has_target = link_tr.sh(f"[ -d {q} ] && echo yes || echo no").strip() == "yes"
    have = {}
    if has_target:
        cmds = [f"[ -f {q}/{shlex.quote(p)} ] && sha256sum {q}/{shlex.quote(p)}; true" for p in sorted(files)]
        listing = link_tr.sh_batch(cmds, sep="\n")
        prefix = target + "/"
        for line in listing.splitlines():
            parts = line.split(None, 1)
            if len(parts) == 2:
                rel = parts[1][len(prefix):] if parts[1].startswith(prefix) else parts[1]
                have[rel[2:] if rel.startswith("./") else rel] = parts[0]
    link = sorted(p for p, h in files.items() if have.get(p) == h)
    push = sorted(p for p in files if p not in link)
    # allocated size (4 KB blocks) + copy of data/ (login) + margin
    push_kb = sum((os.path.getsize(os.path.join(kit, *p.split("/"))) + 4095) // 4096 * 4 for p in push) + 8
    data_kb = link_tr.sh(f"du -sk {q}/data 2>/dev/null | cut -f1; true").strip()
    need_kb = push_kb + (int(data_kb) if data_kb.isdigit() else 0) + 4096
    print(f"plan: {len(link)} files unchanged (hard links), {len(push)} to copy ({push_kb} KB)")
    if need_kb > free_kb:
        raise Fail(f"not enough space in {parent}: need ~{need_kb} KB, free {free_kb} KB")
    if a.dry_run:
        for p in push:
            print("  copy", p)
        print("dry run: nothing changed")
        return 0

    # --- stage ----------------------------------------------------------------------------
    s = shlex.quote(stage)
    dirs = sorted({posixpath_dir(p) for p in files if "/" in p})
    link_tr.sh(f"rm -rf {s} && mkdir -p " + " ".join(f"{s}/{d}" for d in dirs) + f" && chmod 700 {s}/etc")
    if link:
        link_tr.sh_batch([f"ln -f {q}/{shlex.quote(p)} {s}/{shlex.quote(p)}" for p in link])
    if push:
        link_tr.push_many(kit, stage, push)
    link_tr.push_file(os.path.join(kit, "MANIFEST.sha256"), f"{stage}/MANIFEST.sha256")
    if a.key:
        link_tr.push_file(a.key, f"{stage}/etc/api.key", mode=0o600)
        print("  API key copied (not shown)")

    # --- install, detached ----------------------------------------------------------------
    opts = (" --no-start" if a.no_start else "") + (" --keep-old" if a.keep_old else "")
    # launched once, never retried: a retry after a dropped connection could
    # start a second installer (install.sh also refuses that with a lock)
    link_tr.sh(
        f"rm -f {LOG} {RC}; TARGET={q} setsid nohup sh -c "
        + shlex.quote(f"sh {shlex.quote(stage + '/install.sh')}{opts} > {LOG} 2>&1; echo $? > {RC}")
        # adbd/sshd hangs up the session as soon as the command ends; without the
        # pause the child dies before setsid detaches it (seen on the station)
        + " > /dev/null 2>&1 < /dev/null &\nsleep 2",
        retry=False,
    )
    shown, deadline = 0, time.time() + 420
    while time.time() < deadline:
        time.sleep(3)
        try:
            code, out = link_tr.sh_rc(f"cat {LOG} 2>/dev/null; echo __end; cat {RC} 2>/dev/null")
        except Fail as e:
            print(f"  ({link_tr.name}: {e}; still waiting)")
            continue
        if code is None or "__end" not in out:
            print(f"  ({link_tr.name} output cut; still waiting)")
            continue
        log, _, rc = out.partition("__end")
        new = log.splitlines()[shown:]
        for line in new:
            print(line)
        shown += len(new)
        if rc.strip():
            return 0 if rc.strip() == "0" else 1
    raise Fail(f"install.sh did not finish in 7 min; see {LOG} on the station")


def posixpath_dir(p):
    return p.rsplit("/", 1)[0]


if __name__ == "__main__":
    sys.exit(main())
