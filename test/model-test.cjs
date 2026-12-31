const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const model = {};
vm.createContext(model);
vm.runInContext(fs.readFileSync(path.join(__dirname, '../Model.js'), 'utf8'), model);

const sha = 'a'.repeat(40);
const app = {
  name: 'Test', repo: '/tmp/repo', env: '/tmp/env', branch: 'main',
  deployHosts: ['web', 'jobs'], configError: '',
  local: {headSha: sha, fingerprint: 'f'.repeat(64), headShort: sha.slice(0, 7), currentBranch: 'feature',
    headSubject: 'Actual change', toDeploy: 1, removed: 2, behind: 9, unpushed: 1},
  secrets: {checked: true, missing: [], error: ''},
  deployed: {versions: [sha], roles: []}
};
const preview = model.deployPreview(app);
assert.match(preview, /feature.*aaaaaaa/);
assert.match(preview, /1 added commit\(s\), 2 removed/);
assert.match(preview, /differs from tracked branch main/);
assert.doesNotMatch(preview, /9.*commit|Nothing new/);
assert.equal(model.deployBlockReason(app), '');
for (const secrets of [
  {checked: false, missing: [], error: ''},
  {checked: false, missing: [], error: 'unreadable'},
  {checked: true, missing: ['TOKEN'], error: ''},
  {checked: true, missing: [], error: 'parse failure'}
]) {
  assert.notEqual(model.deployBlockReason({...app, secrets}), '');
}
assert.notEqual(model.deployBlockReason({...app, local: {headSha: '$(touch /tmp/no)'}}), '');
console.log('ok - preview uses checkout changes; failed or missing secrets checks block deployment');

const role = {name: 'web', available: 1, expected: 2, running: 1,
  missing: 0, unknown: 1, hosts: [{host: 'second', error: 'SSH failed', running: 0}]};
let status = {ok: true, configured: true, apps: [{...app, deployed: {roles: [role], versions: [sha]}}]};
assert.equal(model.health(status).level, 'warn');
assert.equal(model.deadRoles(status.apps[0]).length, 0);
assert.equal(model.attentionCount(status), 1);
assert.match(model.rolesSummary(status.apps[0]), /1\/2.*1 unknown/);
role.missing = 1; role.unknown = 0; role.hosts[0].error = '';
assert.equal(model.health(status).level, 'critical');
status.apps[0].deployed = {roles: [], versions: [sha, 'b'.repeat(40)]};
assert.equal(model.health(status).level, 'warn');
assert.match(model.driftText(status.apps[0]), /mixed/);
console.log('ok - unknown hosts, confirmed missing instances and mixed revisions have distinct status');

const malicious = '<img src="https://invalid/">&\u202e';
const parsed = model.parseStatus(JSON.stringify({ok: true, configured: true, apps: [{
  ...app, name: malicious, deployHosts: [malicious],
  local: {...app.local, headSubject: malicious, currentBranch: malicious},
  deployed: {versions: [malicious, sha], roles: [{...role, name: malicious,
    hosts: [{host: malicious, error: malicious, running: 0}]}]}
}]}));
assert.doesNotMatch(model.deployPreview(parsed.apps[0]).split('\n\n')[0], /[<>&\u202e]/);
assert.doesNotMatch(JSON.stringify(model.health(parsed)), /[<>&\u202e]/);
console.log('ok - new preview and fault fields neutralize markup before shared QML components');

for (const phase of ['launching', 'running', 'verifying']) assert.equal(model.deploymentActive({phase}), true);
for (const phase of ['succeeded', 'failed', 'interrupted', 'incomplete']) assert.equal(model.deploymentActive({phase}), false);
assert.match(model.deploymentLabel({phase: 'incomplete'}), /incomplete/);
assert.doesNotMatch(model.deploymentDetail({phase: 'failed', sha, reason: malicious}), /[<>&\u202e]/);
console.log('ok - deployment phases remain distinct and result text is sanitized');

const watched = {
  name: 'Watched', repo: '', url: 'https://example.invalid', configError: 'no repo configured',
  health: {checked: true, ok: true, code: 200, latencyMs: 10, error: ''},
  local: {behind: -1, toDeploy: -1, removed: -1, unpushed: -1, dirty: false, error: ''},
  secrets: {checked: false, missing: [], error: ''},
  deployed: {error: 'no repo configured', versions: [], roles: []}
};
const watchedStatus = s => ({ok: true, configured: true, apps: [s]});
assert.equal(model.health(watchedStatus(watched)).level, 'ok');
assert.equal(model.driftText(watched), 'health check only');
assert.equal(model.health(watchedStatus({...watched,
  health: {...watched.health, ok: false, code: 502}})).level, 'critical');
assert.equal(model.health(watchedStatus({...watched, url: ''})).level, 'warn');
console.log('ok - a url without a repo is a health check, not a configuration fault');

const staging = {...app, destination: 'staging'};
assert.match(model.deployCommandFor(app), /kamal deploy$/);
assert.match(model.deployCommandFor(staging), /kamal deploy -d staging$/);
assert.match(model.logsCommandFor(staging), /kamal app logs -f -d staging$/);
assert.match(model.deployPreview(staging), /Destination: staging/);
assert.notEqual(model.deploymentKey(app), model.deploymentKey(staging));
assert.equal(model.deploymentKey(app), model.deploymentKey({repo: app.repo, destination: ''}));
for (const destination of ['-x', 'a b', '$(id)', '../x']) {
  assert.equal(model.deployCommandFor({...app, destination}), '');
  assert.equal(model.logsCommandFor({...app, destination}), '');
  assert.notEqual(model.deployBlockReason({...app, destination}), '');
}
console.log('ok - destinations reach the commands and unsafe names do not');

const remote = {...app, remote: 'control', destination: 'staging'};
for (const command of [model.deployCommandFor(remote), model.logsCommandFor(remote)]) {
  assert.match(command, /^ssh -t -- control '[^']*'$/);
  assert.match(command, /mise\/shims.*cd \/tmp\/repo && set -a && \. \/tmp\/env.* -d staging'$/);
}
assert.match(model.deployPreview(remote), /Runs on: control/);
assert.match(model.deployPreview(remote), /\ncd \/tmp\/repo .*kamal deploy -d staging$/);
assert.equal(model.deployBlockReason(remote), '');
assert.notEqual(model.deploymentKey(remote), model.deploymentKey({...remote, remote: ''}));
for (const name of ['-oProxyCommand=x', 'a b', "a'b", '$(id)']) {
  assert.equal(model.deployCommandFor({...app, remote: name}), '');
  assert.equal(model.logsCommandFor({...app, remote: name}), '');
  assert.notEqual(model.deployBlockReason({...app, remote: name}), '');
}
assert.doesNotMatch(preview, /OLD CHECKOUT|Runs on/);
assert.match(model.deployPreview({...app, local: {...app.local, checkoutBehind: 2}}), /OLD CHECKOUT: it lacks 2/);
console.log('ok - a control host wraps the commands, and a checkout behind origin is called out');

const kinds = a => Array.from(model.rowActions(a), x => x.kind);
assert.deepEqual(kinds({...app, url: 'https://example.invalid'}), ['deploy', 'logs', 'copy', 'open']);
assert.deepEqual(kinds(app), ['deploy', 'logs', 'copy']);
assert.deepEqual(kinds(watched), ['open']);
assert.match(model.rowActions(app)[0].text, /Deploy Test/);
assert.notEqual(model.rowKey(app), model.rowKey(staging));
assert.notEqual(model.rowKey(watched), model.rowKey({...watched, name: 'Other'}));
assert.match(preview, /^Deploy Test\?\nOnly this app is deployed, to web, jobs\./);
assert.equal(model.activeText({a: {phase: 'running', name: 'One', remote: 'control'}, b: {phase: 'succeeded', name: 'Two'}}),
  'Deploying: One on control');
assert.equal(model.activeText({}), '');
console.log('ok - a row offers named actions, and the running app is named');

assert.match(model.deployBlockReason({...app, local: {...app.local, fingerprint: ''}}), /could not be recorded/);
assert.equal(model.deployBlockReason({...app, local: {...app.local, fingerprint: '', fingerprintError: 'config/shared links to a directory'}}),
  'A deploy cannot confirm this checkout: config/shared links to a directory');
assert.equal(model.parseStatus(JSON.stringify({ok: true, apps: [{local: {fingerprintError: '<b>x</b>'}}]})).apps[0].local.fingerprintError, 'bx/b');
console.log('ok - a deploy needs a record of the settings it was confirmed with');
