#!/usr/bin/python3 -I
"""The fingerprint covers every file it stands for, or refuses.

An entry that stands for files it does not list (a link to a directory, a
nested repository, a changed submodule) would let them change unseen.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent

with tempfile.TemporaryDirectory(prefix="kamal-fingerprint-") as work:
    work = Path(work)
    repo, outside, env = work / "repo", work / "outside", work / "env"
    outside.mkdir()
    (outside / "key").write_text("one")
    (outside / "deeper").mkdir()
    env.write_text("A=1\n")

    def git(where, *args):
        subprocess.run(["/usr/bin/git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Test",
                        "-c", "user.email=test@example.invalid", "-c", "protocol.file.allow=always",
                        "-C", str(where), *args], check=True, capture_output=True)

    def fingerprint(env=env):
        done = subprocess.run(["/usr/bin/python3", "-I", str(ROOT / "bin/kamal-fingerprint"), str(repo), str(env)],
                              capture_output=True, text=True, timeout=20)
        return done.returncode, done.stdout.strip()

    def fresh():
        if repo.exists():
            shutil.rmtree(repo)
        (repo / "config/nested").mkdir(parents=True)
        (repo / ".kamal").mkdir()
        (repo / "config/nested/key").write_text("one")
        git(work, "init", "-q", str(repo))
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "x")

    def refused(label, text):
        rc, answer = fingerprint()
        assert rc == 1 and answer == "refused: " + text, (label, rc, answer)

    def accepted(label):
        rc, answer = fingerprint()
        assert rc == 0 and re.fullmatch("[0-9a-f]{64}", answer), (label, rc, answer)
        return answer

    for path in ("config/shared", "config/nested/deep", ".kamal/hooks", "elsewhere"):
        fresh()
        (repo / path).symlink_to(outside)
        refused(path, path + " links to a directory")
    # Committed, so Git reports nothing: the walk has to find it.
    fresh()
    (repo / "config/shared").symlink_to("../../outside")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "link")
    refused("committed", "config/shared links to a directory")
    # By way of another link, and to a directory inside the checkout.
    fresh()
    (work / "hop").symlink_to(outside)
    (repo / "config/hop").symlink_to(work / "hop")
    refused("two links", "config/hop links to a directory")
    fresh()
    (repo / "config/inside").symlink_to("nested")
    refused("inside", "config/inside links to a directory")
    for top in ("config", ".kamal"):
        fresh()
        shutil.rmtree(repo / top)
        (repo / top).symlink_to(outside)
        refused(top, top + " links to a directory")
    print("ok - a link to a directory is refused wherever a deploy reads from")

    fresh()
    (repo / "config/key").symlink_to(outside / "key")
    before = accepted("file link")
    (outside / "key").write_text("two")
    assert accepted("file link edited") != before
    (outside / "key2").write_text("two")
    (work / "file-hop").symlink_to(outside / "key")
    (repo / "config/key").unlink()
    (repo / "config/key").symlink_to(work / "file-hop")
    before = accepted("file through two links")
    (work / "file-hop").unlink()
    (work / "file-hop").symlink_to(outside / "key2")
    assert accepted("middle link moved") != before
    before = accepted("nested")
    (repo / "config/nested/key").write_text("two")
    assert accepted("nested edited") != before
    print("ok - a link to a file, and a file in a real subdirectory, are covered")

    fresh()
    (repo / "vendor").mkdir()
    git(repo / "vendor", "init", "-q")
    (repo / "vendor/file").write_text("one")
    refused("nested repository", "vendor is a nested repository or changed submodule")
    module = work / "module"
    module.mkdir()
    git(module, "init", "-q")
    (module / "file").write_text("one")
    git(module, "add", "-A")
    git(module, "commit", "-qm", "x")
    fresh()
    git(repo, "submodule", "add", "-q", str(module), "sub")
    git(repo, "commit", "-qm", "sub")
    accepted("clean submodule")
    git(repo, "config", "submodule.sub.ignore", "all")
    (repo / "sub/file").write_text("two")
    refused("changed submodule", "sub is a nested repository or changed submodule")
    print("ok - a nested repository or changed submodule is refused, even one Git is told to ignore")

    fresh()
    os.mkfifo(repo / "config/pipe")
    refused("pipe", "config/pipe is not a regular file")
    fresh()
    (repo / "config/a\nb").symlink_to(outside)
    refused("newline", "config/a?b links to a directory")
    print("ok - special files are refused and a refusal is always one printable line")
