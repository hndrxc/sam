"""Sign only supervisor-approved commits, using the operator's SSH agent."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def git(work, *args):
    return subprocess.run(["git", *args], cwd=work, check=True, text=True,
                          stdout=subprocess.PIPE, timeout=30).stdout.strip()


def settings(work):
    public = Path(os.environ.get("SAM_SIGNING_KEY", Path.home() / ".ssh/id_ed25519.pub"))
    if not public.is_absolute() or public.suffix != ".pub":
        raise ValueError("Use an absolute SSH public key path")
    kind, data, *_ = public.read_text().split()
    if kind != "ssh-ed25519":
        raise ValueError("Expected an Ed25519 public key")
    name = git(work, "config", "--get", "user.name")
    email = git(work, "config", "--get", "user.email")
    if not name or not email or any(c.isspace() or c in "*,?!" for c in email):
        raise ValueError("Configure a specific Git identity")
    program = shutil.which("ssh-keygen")
    if not program:
        raise RuntimeError("OpenSSH is required")
    flags = ["-c", "gpg.format=ssh", "-c", f"gpg.ssh.program={Path(program).as_posix()}",
             "-c", f"user.signingkey={public.as_posix()}"]
    return flags, name, email, f"{email} {kind} {data}\n"


def verify(work, revision):
    flags, name, email, signer = settings(work)
    with tempfile.TemporaryDirectory() as tmp:
        allowed = Path(tmp) / "allowed_signers"
        allowed.write_text(signer)
        git(work, *flags, "-c", f"gpg.ssh.allowedSignersFile={allowed.as_posix()}",
            "verify-commit", revision)
    identity = git(work, "show", "-s", "--format=%an%n%ae%n%cn%n%ce", revision)
    if identity.splitlines() != [name, email, name, email]:
        raise RuntimeError("Unexpected commit identity")


def commit(work, message):
    flags, *_ = settings(work)
    git(work, *flags, "commit", "-S", "-m", message)
    verify(work, "HEAD")
