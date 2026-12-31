#!/usr/bin/python3 -I
"""End-to-end tracking tests with a fake terminal and fake Kamal executable."""
import copy
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent


def wait_for(check):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.05)
    raise AssertionError("timed out waiting for test runner")


with tempfile.TemporaryDirectory(prefix="kamal-deployment-") as temp:
    root = Path(temp)
    runtime = root / "runtime"
    runtime.mkdir(mode=0o700)
    repo = root / "repo"
    repo.mkdir()
    bindir = root / "bin"
    bindir.mkdir()
    marker = root / "command-ran"
    env = root / "deploy.env"
    terminal = bindir / "terminal"
    terminal.write_text('#!/bin/bash\nexec /usr/bin/bash -c "$1"\n')
    terminal.chmod(0o755)
    fake = bindir / "kamal"
    fake.write_text(f'''#!/usr/bin/python3 -I
import json, os, pathlib, sys, time
assert os.environ['TOKEN'] == 'fixture-credential-do-not-store'
pathlib.Path({str(marker)!r}).write_text(json.dumps({{"pid": os.getpid(), "pgid": os.getpgrp(), "args": sys.argv[1:]}}))
mode = os.environ.get('MODE', 'success')
if mode == 'slow': time.sleep(120)
sys.exit(23 if mode == 'fail' else 0)
''')
    fake.chmod(0o755)
    helper = bindir / "kamal-deploy"
    helper.write_text((ROOT / "bin/kamal-deploy").read_text().replace(
        'TERMINAL = "/usr/bin/omarchy-launch-floating-terminal-with-presentation"', f'TERMINAL = {str(terminal)!r}').replace(
        'SSH = "/usr/bin/ssh"', f'SSH = {str(bindir / "ssh")!r}'))
    # sshd's side of it: the last argument is one string for a login shell, and
    # HOME there has a mise shim that is not on PATH.
    far = root / "far"
    shims = far / ".local/share/mise/shims"
    shims.mkdir(parents=True)
    ssh_args = root / "ssh-args"
    fake_ssh = bindir / "ssh"
    fake_ssh.write_text(f'''#!/usr/bin/python3 -I
import json, os, pathlib, sys
pathlib.Path({str(ssh_args)!r}).write_text(json.dumps(sys.argv[1:]))
if sys.argv[-2] == 'gone': sys.exit(255)
os.execve('/bin/sh', ['sh', '-c', sys.argv[-1]], {{'HOME': {str(far)!r}, 'PATH': '/usr/bin:/bin'}})
''')
    fake_ssh.chmod(0o755)
    shutil.copy2(ROOT / "bin/kamal-fingerprint", bindir / "kamal-fingerprint")
    os.environ["XDG_RUNTIME_DIR"] = str(runtime)
    os.environ["PATH"] = str(bindir) + ":/usr/bin:/bin"
    api = runpy.run_path(str(helper))

    def git(*args):
        return subprocess.check_output(["/usr/bin/git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args], text=True).strip()

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    git("commit", "-q", "--allow-empty", "-m", "Confirmed revision")
    sha = git("rev-parse", "HEAD")
    app = dict(name="Test", repo=str(repo), env=str(env), configError="", local=dict(headSha=sha),
               secrets=dict(checked=True, missing=[], error=""), url="https://example.invalid", healthPath="/up",
               health=dict(checked=True, ok=True, code=200, error=""),
               deployed=dict(roles=[dict(name="web", hosts=[dict(host="root@one", error="", running=1, versions=[sha]),
                                                          dict(host="root@two", error="", running=1, versions=[sha])])]))

    def checked(target):
        """The app as a status check would report it right now."""
        target["local"]["fingerprint"] = subprocess.check_output(
            [str(bindir / "kamal-fingerprint"), str(repo), str(env)], text=True).strip()
        return target

    env.write_text("TOKEN=fixture-credential-do-not-store\n")
    key = api["snapshot"](checked(app))["key"]

    def state():
        with api["Store"]() as store:
            return store.get(key)

    def change(**values):
        with api["Store"]() as store:
            record = store.get(key)
            record.update(values)
            store.put(record)

    def launch(mode="success"):
        env.write_text(f"TOKEN=fixture-credential-do-not-store\nMODE={mode}\n")
        marker.unlink(missing_ok=True)
        result = api["start"](checked(app))
        assert result["phase"] == "launching"
        return result

    def observed(observed_app=app, now=None):
        return api["observe"](dict(ok=True, now=now if now is not None else state()["finishedAt"], apps=[observed_app]))[0]

    def blocked():
        try:
            api["start"](app)
        except ValueError as error:
            assert "already active" in str(error)
        else:
            raise AssertionError("duplicate deployment was allowed")

    launch()
    wait_for(lambda: state()["phase"] == "verifying")
    assert json.loads(marker.read_text())["args"] == ["deploy"]
    blocked()
    assert observed(now=state()["finishedAt"] - 1)["phase"] == "verifying"
    bad = copy.deepcopy(app)
    bad["deployed"]["roles"][0]["hosts"].pop()
    assert "coverage changed" in observed(bad)["reason"]
    bad = copy.deepcopy(app)
    bad["deployed"]["roles"][0]["hosts"][1]["versions"] = ["b" * 40]
    assert "confirmed revision" in observed(bad)["reason"]
    bad["deployed"]["roles"][0]["hosts"][1]["error"] = "unreachable"
    assert "could not be checked" in observed(bad)["reason"]
    bad = copy.deepcopy(app)
    bad["health"]["ok"] = False
    assert "health" in observed(bad)["reason"]
    bad = copy.deepcopy(app)
    bad["healthPath"] = "/different"
    assert "endpoint changed" in observed(bad)["reason"]
    bad = copy.deepcopy(app)
    bad["deployHosts"] = ["another-host"]
    assert "hosts changed" in observed(bad)["reason"]
    record = state()
    record["expected"]["url"] = ""
    assert "No health URL" in api["verification_reason"](record, dict(ok=True, now=record["finishedAt"], apps=[app]))
    record = state()
    record["expected"]["deployHosts"] = sorted(["one", "two", "three"])
    bad["deployHosts"] = ["one", "two", "three"]
    assert "Monitoring override" in api["verification_reason"](record, dict(ok=True, now=record["finishedAt"], apps=[bad]))
    assert observed()["phase"] == "succeeded"
    assert state()["exitCode"] == 0
    print("ok - command success requires a fresh matching deployment and healthy original endpoint", flush=True)

    # A new helper process sees the same result after a widget reload.
    response = subprocess.check_output(["/usr/bin/python3", "-I", str(helper), "observe"],
                                      input=json.dumps({"ok": False}) + "\n", text=True)
    assert json.loads(response)["deployments"][0]["phase"] == "succeeded"
    for path in (runtime / "omarchy-kamal").glob("*.json"):
        assert path.stat().st_mode & 0o777 == 0o600
        assert "fixture-credential" not in path.read_text()
    print("ok - results survive helper/widget reloads; records are private and contain no credentials", flush=True)

    # Another destination of the same repository is a separate deployment.
    staging = dict(copy.deepcopy(app), destination="staging")
    staging_key = api["snapshot"](staging)["key"]
    assert staging_key != key
    env.write_text("TOKEN=fixture-credential-do-not-store\n")
    marker.unlink(missing_ok=True)
    assert api["start"](checked(staging))["destination"] == "staging"

    def staging_state():
        with api["Store"]() as store:
            return store.get(staging_key)

    wait_for(lambda: staging_state()["phase"] == "verifying")
    assert json.loads(marker.read_text())["args"] == ["deploy", "-d", "staging"]
    record = staging_state()
    assert "absent" in api["verification_reason"](record, dict(ok=True, now=record["finishedAt"], apps=[app]))
    assert api["verification_reason"](record, dict(ok=True, now=record["finishedAt"], apps=[app, staging])) == ""
    assert state()["phase"] == "succeeded"
    for bad_name in ("-x", "a b", "../x", "x;id"):
        try:
            api["snapshot"](dict(app, destination=bad_name))
        except ValueError:
            pass
        else:
            raise AssertionError("unsafe destination was accepted")
    (runtime / "omarchy-kamal" / (staging_key + ".json")).unlink()
    print("ok - destinations deploy with -d and keep separate records", flush=True)

    # The same deployment on a control host, found through the shim directory.
    (shims / "kamal").symlink_to(fake)
    env.write_text("TOKEN=fixture-credential-do-not-store\n")
    text = api["banner"](dict(name="One\x1b[2J", sha=sha, remote="control", destination="staging",
                             expected=dict(deployHosts=["web"])))
    assert "Deploying One[2J only" in text and sha[:7] in text and "control" in text and "\x1b" not in text
    keys = {key}
    for host, destination, phase in (("control", "staging", "verifying"), ("gone", "", "failed")):
        remote_app = dict(copy.deepcopy(app), remote=host, destination=destination)
        remote_key = api["snapshot"](remote_app)["key"]
        assert remote_key not in keys | {staging_key}
        keys.add(remote_key)
        marker.unlink(missing_ok=True)
        assert api["start"](checked(remote_app))["remote"] == host

        def remote_state():
            with api["Store"]() as store:
                return store.get(remote_key)

        wait_for(lambda: remote_state()["phase"] == phase)
        argv = json.loads(ssh_args.read_text())
        assert argv[-3:-1] == ["--", host] and "-tt" in argv
        record = remote_state()
        if host == "control":
            assert json.loads(marker.read_text())["args"] == ["deploy", "-d", "staging"]
            assert "absent" in api["verification_reason"](record, dict(ok=True, now=record["finishedAt"], apps=[staging]))
            assert api["verification_reason"](record, dict(ok=True, now=record["finishedAt"], apps=[remote_app])) == ""
        else:
            assert not marker.exists() and "check the app before deploying again" in record["reason"]
        (runtime / "omarchy-kamal" / (remote_key + ".json")).unlink()
    for bad_name in ("-oProxyCommand=x", "a b", "x;id"):
        try:
            api["snapshot"](dict(app, remote=bad_name))
        except ValueError:
            pass
        else:
            raise AssertionError("unsafe remote was accepted")
    print("ok - a control host runs the deploy; a lost connection is a failure, not a result", flush=True)

    launch("fail")
    wait_for(lambda: state()["phase"] == "failed")
    assert state()["exitCode"] == 23
    assert observed()["phase"] == "failed"
    print("ok - a failed command cannot become successful because the old app is healthy", flush=True)

    git("commit", "-q", "--allow-empty", "-m", "Changed since confirmation")
    launch()
    wait_for(lambda: state()["phase"] == "failed")
    assert not marker.exists()
    git("checkout", "-q", "--detach", sha)
    print("ok - changed HEAD blocks the real runner before the fake Kamal command", flush=True)

    # Everything a deploy depends on outside the commit, changed between the
    # check and the launch. None may reach Kamal, here or on a control host.
    (repo / "config").mkdir()
    (repo / ".kamal").mkdir()
    (repo / ".gitignore").write_text("/config/master.key\n/log\n")
    (repo / "config/deploy.yml").write_text("service: x\n")
    (repo / "config/deploy.staging.yml").write_text("servers: [a]\n")
    (repo / "config/master.key").write_text("k" * 32)
    (repo / ".kamal/secrets").write_text("TOKEN=$TOKEN\n")
    (repo / "Dockerfile").write_text("FROM one\n")
    (repo / "log").mkdir()
    outside = root / "outside"
    outside.mkdir()
    (outside / "key").write_text("one two")
    (repo / "config/linked.key").symlink_to(outside / "key")
    (repo / "config/shared").mkdir()
    (repo / "config/shared/key").write_text("one two")
    env.write_text("TOKEN=fixture-credential-do-not-store\n")
    sourced = root / "sourced"

    def link_directory():
        shutil.rmtree(repo / "config/shared")
        (repo / "config/shared").symlink_to(outside)

    def same_size(path):
        """Same length and same modification time: only the change time tells."""
        before = path.stat()
        path.write_text(path.read_text()[::-1])
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

    def replace_env():
        new = root / "new.env"
        new.write_text(f"TOKEN=other\ntouch {sourced}\n")
        os.replace(new, env)

    changes = {
        "env file replaced": replace_env,
        "deploy.yml edited": lambda: (repo / "config/deploy.yml").write_text("service: y\n"),
        "destination config edited": lambda: (repo / "config/deploy.staging.yml").write_text("servers: [b]\n"),
        "secrets edited in place": lambda: same_size(repo / ".kamal/secrets"),
        "ignored master.key edited": lambda: same_size(repo / "config/master.key"),
        "file behind a link edited": lambda: same_size(outside / "key"),
        "directory swapped for a link": link_directory,
        "hook added": lambda: (repo / ".kamal/pre-deploy").write_text("#!/bin/sh\n"),
        "working tree edited": lambda: (repo / "Dockerfile").write_text("FROM two\n"),
    }
    for index, (label, change_it) in enumerate(changes.items()):
        target = checked(dict(copy.deepcopy(app), remote="control" if index % 2 else ""))
        target_key = api["snapshot"](target)["key"]
        marker.unlink(missing_ok=True)
        change_it()
        api["start"](target)

        def target_state():
            with api["Store"]() as store:
                return store.get(target_key)

        wait_for(lambda: target_state()["phase"] not in ("launching", "running"))
        record = target_state()
        assert record["phase"] == "failed" and record["exitCode"] == 75, (label, record)
        assert "nothing deployed" in record["reason"] and not marker.exists(), label
        assert not sourced.exists(), "a changed env file was run"
        (runtime / "omarchy-kamal" / (target_key + ".json")).unlink()
        if (repo / "config/shared").is_symlink():
            (repo / "config/shared").unlink()  # or every later check is refused
    # An env file that changes the settings while it is being loaded.
    env.write_text(f"TOKEN=fixture-credential-do-not-store\necho 'service: z' > {repo}/config/deploy.yml\n")
    marker.unlink(missing_ok=True)
    api["start"](checked(app))
    wait_for(lambda: state()["phase"] == "failed")
    assert state()["exitCode"] == 75 and not marker.exists()
    # What a deploy does not depend on may change freely.
    env.write_text("TOKEN=fixture-credential-do-not-store\n")
    target = checked(copy.deepcopy(app))
    (repo / "log/production.log").write_text("noise\n")
    api["start"](target)
    wait_for(lambda: state()["phase"] == "verifying" and marker.exists())
    assert observed()["phase"] == "succeeded"
    for missing in ("", "zz", None):
        try:
            api["snapshot"](dict(app, local=dict(headSha=sha, fingerprint=missing or "")))
        except ValueError:
            pass
        else:
            raise AssertionError("a deployment without recorded settings was accepted")
    print("ok - settings changed after the check stop the deploy before Kamal, locally and on a control host", flush=True)

    launch("slow")
    wait_for(lambda: marker.exists() and state()["phase"] == "running")
    blocked()
    os.kill(state()["pid"], signal.SIGTERM)
    wait_for(lambda: state()["phase"] == "interrupted")
    assert observed()["phase"] == "interrupted"
    print("ok - duplicate running deploy is blocked and terminal interruption is recorded", flush=True)

    launch("slow")
    wait_for(lambda: marker.exists() and state()["phase"] == "running")
    group = json.loads(marker.read_text())["pgid"]
    try:
        os.kill(state()["pid"], signal.SIGKILL)
        wait_for(lambda: not api["process_identity"](state()["pid"]))
        assert api["observe"]({"ok": False})[0]["phase"] == "running"
        blocked()
    finally:
        os.killpg(group, signal.SIGKILL)
    wait_for(lambda: api["observe"]({"ok": False})[0]["phase"] == "interrupted")
    print("ok - orphaned command retains the deployment lock until it actually stops", flush=True)

    launch()
    wait_for(lambda: state()["phase"] == "verifying")
    change(verifyUntil=time.time() - 1, reason="A server could not be checked")
    result = observed()
    assert result["phase"] == "incomplete" and result["exitCode"] == 0
    print("ok - verification timeout remains distinct from command failure", flush=True)

    # A terminal launcher can return without ever starting the requested command.
    terminal.write_text("#!/bin/bash\nexit 0\n")
    launch()
    blocked()
    change(startedAt=time.time() - api["LAUNCH_SECONDS"] - 1)
    assert api["observe"]({"ok": False})[0]["phase"] == "failed"
    print("ok - duplicate pending launch is blocked and a terminal that never starts expires", flush=True)

    # State symlinks must not turn reads or writes into access to another file.
    record_path = runtime / "omarchy-kamal" / (key + ".json")
    record_path.unlink()
    victim = root / "victim"
    victim.write_text("untouched")
    record_path.symlink_to(victim)
    try:
        state()
    except OSError:
        pass
    else:
        raise AssertionError("state symlink was followed")
    assert victim.read_text() == "untouched"
    print("ok - state symlinks are refused", flush=True)
