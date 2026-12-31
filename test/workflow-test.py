#!/usr/bin/python3 -I
"""Exercise real Git comparisons and the complete poll with a fake SSH peer.

No deployed application is contacted or changed. Only the copied probe's SSH
path is replaced, just as the watchdog suite replaces it with a hung peer.
"""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent


def run(*args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs).strip()


with tempfile.TemporaryDirectory(prefix="kamal-workflow-") as work:
    work = Path(work)
    repo = work / "repo"
    repo.mkdir()

    def git(*args):
        return run("/usr/bin/git", "-C", str(repo), *args)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Test")
    git("commit", "-q", "--allow-empty", "-m", "Running release")
    base = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "Pushed change one")
    git("commit", "-q", "--allow-empty", "-m", "Pushed change two")
    pushed = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/main", pushed)
    git("switch", "-q", "-c", "feature", base)
    git("commit", "-q", "--allow-empty", "-m", "Actual checkout change")
    head = git("rev-parse", "HEAD")
    (repo / "config").mkdir()
    (repo / ".kamal").mkdir()
    (repo / ".kamal/secrets").write_text("TOKEN=$TOKEN\n")
    env = work / "deploy.env"
    env.write_text("TOKEN=fixture\n")
    env.chmod(0o600)
    (repo / "config/deploy.yml").write_text("""service: fixture
servers:
  web:
    hosts: [web-a, {web-b: [experiment]}]
  jobs:
    hosts: [jobs-a]
    proxy: false
""")
    config = work / "kamal.json"
    config.write_text(json.dumps({"apps": [{"name": "Fixture", "repo": str(repo), "env": str(env)}]}))
    bindir = work / "bin"
    bindir.mkdir()
    for name in ("kamal-read", "kamal-fingerprint", "kamal-containers.jq"):
        shutil.copy2(ROOT / "bin" / name, bindir / name)
    ssh = bindir / "ssh-fixture"
    # Fixtures supply the exact remote docker format. Record each target to
    # verify coverage and avoid accidentally probing one role's host twice.
    ssh.write_text("#!/usr/bin/python3 -I\n" + f"""
import json, pathlib, sys
root = pathlib.Path({str(work)!r})
host = sys.argv[-2]
if host == 'control':
    # Stands in for sshd: hand the one command string to a shell, stdin attached.
    import os
    os.environ['TMPDIR'] = str(root / 'far')
    os.execv('/bin/sh', ['sh', '-c', sys.argv[-1]])
if host == 'unreachable':
    print('ssh: no route to host', file=sys.stderr); sys.exit(255)
with (root / 'calls').open('a') as f: f.write(host + '\\n')
(root / 'remote').write_text(sys.argv[-1])
result = json.loads((root / 'responses').read_text())[host]
print(result['output'], end='')
sys.exit(result.get('rc', 0))
""")
    ssh.chmod(0o755)
    script = (ROOT / "bin/omarchy-kamal-status").read_text().replace("SSH=/usr/bin/ssh", f"SSH={ssh}")
    (bindir / "omarchy-kamal-status").write_text(script)

    def container(role, sha=base, state="running"):
        return f"{role}|fixture-{role}-{sha}|registry/app:{sha}|{state}\n"

    def poll(responses):
        (work / "responses").write_text(json.dumps(responses))
        (work / "calls").write_text("")
        result = json.loads(run("/usr/bin/bash", str(bindir / "omarchy-kamal-status"), str(config), "0", timeout=25, stderr=subprocess.PIPE))
        assert result["ok"], result
        assert sorted((work / "calls").read_text().splitlines()) == sorted(responses)
        return result["apps"][0]

    healthy = {"root@web-a": {"output": container("web")},
               "root@web-b": {"output": container("web")},
               "root@jobs-a": {"output": container("jobs")}}
    app = poll(healthy)
    web, jobs = app["deployed"]["roles"]
    assert (web["available"], web["expected"], jobs["available"]) == (2, 2, 1), app
    assert app["deployed"]["sha"] == base
    assert app["local"]["behind"] == 2
    assert app["local"]["toDeploy"] == 1
    assert app["local"]["removed"] == 0
    assert app["local"]["currentBranch"] == "feature"
    assert app["local"]["headSha"] == head
    assert app["local"]["headSubject"] == "Actual checkout change"
    assert app["secrets"]["checked"] and not app["secrets"]["missing"]
    print("ok - all hosts and separate workers; checkout preview differs correctly from origin")

    partial = dict(healthy, **{"root@web-b": {"output": ""}})
    app = poll(partial)
    web = app["deployed"]["roles"][0]
    assert (web["available"], web["missing"], web["unknown"]) == (1, 1, 0)
    assert app["deployed"]["sha"] == "" and app["local"]["toDeploy"] == -1
    print("ok - a missing replica is detected even while another replica runs")

    app = poll(dict(healthy, **{"root@web-b": {"output": "docker unavailable", "rc": 1}}))
    web = app["deployed"]["roles"][0]
    assert (web["missing"], web["unknown"]) == (0, 1)
    assert app["deployed"]["sha"] == ""
    print("ok - failed Docker/SSH probes are unknown, not missing")

    app = poll(dict(healthy, **{"root@jobs-a": {"output": container("jobs", head)}}))
    assert sorted(app["deployed"]["versions"]) == sorted([base, head])
    assert app["deployed"]["sha"] == ""
    print("ok - mixed versions across roles do not produce a misleading single revision")

    app = poll(dict(healthy, **{"root@web-a": {"output": container("web") + container("web", head)}}))
    assert len(app["deployed"]["versions"]) == 2
    assert app["deployed"]["roles"][0]["available"] == 2
    print("ok - overlapping containers count as one available host and expose both versions")

    app = poll(dict(healthy, **{"root@web-a": {"output": "malformed response"}}))
    assert app["deployed"]["roles"][0]["unknown"] == 1
    print("ok - malformed container output cannot masquerade as an outage")

    env.unlink()
    app = poll(healthy)
    assert not app["secrets"]["checked"] and app["secrets"]["error"]
    print("ok - unreadable credentials remain an explicit failed check")

    git("checkout", "-q", "--detach", base)
    app = poll(dict(healthy, **{h: {"output": container("jobs" if "jobs" in h else "web", head)} for h in healthy}))
    assert app["local"]["currentBranch"] == ""
    assert app["local"]["toDeploy"] == 0 and app["local"]["removed"] == 1
    print("ok - detached checkout and backward deployment show removed commits")

    # --- a control host: the same check, run from the far side
    (work / "far").mkdir()
    env.write_text("TOKEN=fixture\n")
    env.chmod(0o600)
    apps = [{"name": "Fixture", "repo": str(repo), "env": str(env)}]

    def poll_raw(remote):
        config.write_text(json.dumps({"remote": remote, "apps": apps}))
        (work / "calls").write_text("")
        return json.loads(run("/usr/bin/bash", str(bindir / "omarchy-kamal-status"), str(config), "0", timeout=25))

    expected = poll(healthy)
    result = poll_raw("control")
    assert result["ok"] and result["remote"] == "control" and result["configPath"] == str(config), result
    remote_app = result["apps"][0]
    assert remote_app.pop("remote") == "control"
    for each in (expected, remote_app):
        each["health"].pop("latencyMs")
    assert remote_app == expected and len(expected["local"]["fingerprint"]) == 64
    assert expected["local"]["checkoutBehind"] == 2
    assert sorted((work / "calls").read_text().splitlines()) == sorted(healthy)
    assert not list((work / "far").iterdir()), "the remote scratch directory was left behind"
    print("ok - a control host returns the same report and keeps no files")

    result = poll_raw("unreachable")
    assert not result["ok"] and "no route to host" in result["error"], result
    for bad in ("-oProxyCommand=x", "a b", "a;b", "$(id)"):
        result = poll_raw(bad)
        assert not result["ok"] and "refusing a remote" in result["error"], result
        assert (work / "calls").read_text() == ""
    config.write_text(json.dumps({"apps": apps}))
    print("ok - an unreachable control host is an error and unsafe names are never contacted")

    # --- destinations: merged config, filtered containers, both secrets files
    assert "label=destination" not in (work / "remote").read_text()
    env.write_text("TOKEN=fixture\n")
    env.chmod(0o600)
    (repo / ".kamal/secrets-common").write_text("SHARED=$SHARED\n")
    (repo / ".kamal/secrets.staging").write_text("ONLY_STAGING=$ONLY_STAGING\n")
    (repo / "config/deploy.yml").write_text("""service: fixture
servers:
  web: [base-host]
proxy:
  healthcheck: {path: /base, interval: 5}
""")
    (repo / "config/deploy.staging.yml").write_text("""servers:
  web: [stage-a]
  web2: {hosts: [stage-a], proxy: false}
proxy:
  healthcheck: {path: /merged}
""")

    def configure(destination):
        config.write_text(json.dumps({"apps": [{"name": "Fixture", "repo": str(repo), "env": str(env),
                                                "destination": destination}]}))

    configure("staging")
    app = poll({"root@stage-a": {"output": container("web") + container("web2")}})
    assert app["destination"] == "staging" and app["deployHosts"] == ["stage-a"], app
    assert [r["name"] for r in app["deployed"]["roles"]] == ["web", "web2"]
    assert app["healthPath"] == "/merged" and app["service"] == "fixture"
    assert app["deployed"]["sha"] == base
    assert "label=destination='staging'" in (work / "remote").read_text()
    assert app["secrets"]["missing"] == ["ONLY_STAGING", "SHARED"], app["secrets"]
    print("ok - a destination merges its config, filters containers and checks both secrets files")

    # --- inputs a deploy cannot confirm block it; monitoring carries on
    base_yml = (repo / "config/deploy.yml").read_text()
    host = {"root@stage-a": {"output": container("web") + container("web2")}}
    def blocked_by(text):
        checked = poll(host)
        assert text in checked["secrets"]["error"] and not checked["secrets"]["checked"], checked["secrets"]
        assert checked["deployed"]["sha"] == base
    env.write_text("TOKEN=x\n. /elsewhere.env\n")
    blocked_by("env file line 2")
    env.write_text("TOKEN=x\nSHARED=x\nONLY_STAGING=x\n")
    (repo / "config/deploy.yml").write_text(base_yml + "x: <%= File.read('y') %>\n")
    blocked_by("deploy.yml runs Ruby")
    (repo / "config/deploy.yml").write_text(base_yml + "x: <%= ENV.fetch('FROM_SESSION') %>\n")
    assert poll(host)["secrets"]["missing"] == ["FROM_SESSION"]
    (repo / "config/deploy.yml").write_text(base_yml)
    assert poll(host)["secrets"] == dict(checked=True, missing=[], mode="600", literals=0, error="")
    assert poll(host)["local"]["fingerprintError"] == ""
    (repo / "config/shared").symlink_to(work / "far")
    linked = poll(host)
    assert linked["local"]["fingerprint"] == "" and linked["deployed"]["sha"] == base
    assert linked["local"]["fingerprintError"] == "config/shared links to a directory", linked["local"]
    (repo / "config/shared").unlink()
    print("ok - inputs a deploy cannot confirm block it while monitoring carries on")

    configure("absent")
    app = poll({})
    assert "deploy.absent.yml" in app["configError"], app
    for bad in ("../x", "-x", "a b", "a;b", "$(id)"):
        configure(bad)
        assert poll({})["configError"] == "invalid destination name"
    print("ok - missing and unsafe destinations are refused before any server is contacted")

    # --- aliases: ordinary anchors work, expanding and recursive ones do not
    def read_yml(*texts):
        paths = []
        for index, text in enumerate(texts):
            path = work / f"alias-{index}.yml"
            path.write_text(text)
            paths.append(str(path))
        return json.loads(run("/usr/bin/python3", "-I", str(ROOT / "bin/kamal-read"), "deploy-yml", *paths, timeout=10))

    bomb = "l0: &l0 {k: v}\n" + "".join(
        f"l{i}: &l{i} {{a: *l{i - 1}, b: *l{i - 1}}}\n" for i in range(1, 26))
    merges = "m0: &m0 {k: v}\n" + "".join(
        f"m{i}: &m{i} {{<<: [*m{i - 1}, *m{i - 1}]}}\n" for i in range(1, 26))
    long_scalar = "s: &s " + "x" * 100000 + "\nservice: [" + ", ".join(["*s"] * 1000) + "]\n"
    head = "servers: [h]\n"
    for texts in ((head + bomb, head + bomb), (head + bomb + "service: *l25\n",), (head + merges,),
                  (head + "r: &r {x: *r}\n",) * 2, (head + long_scalar,)):
        result = read_yml(*texts)
        assert not result["ok"] and "expands beyond" in result["error"], result
    ordinary = read_yml("service: x\nhosts: &hosts [a, b]\nbase: &base {proxy: false}\n"
                        "servers:\n  web: *hosts\n  jobs: {<<: *base, hosts: *hosts}\n")
    assert ordinary["ok"] and [r["hosts"] for r in ordinary["roles"]] == [["a", "b"]] * 2, ordinary
    assert ordinary["roles"][1]["proxied"] is False
    print("ok - ordinary YAML anchors work; expanding and recursive aliases are refused")
