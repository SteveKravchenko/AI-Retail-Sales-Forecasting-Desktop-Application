// Runs the real command-line tool through whole cycles against a local remote and a stand-in for GitHub's API.
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { afterEach, beforeEach, test } from 'node:test';
import { fileURLToPath } from 'node:url';

const TOOL = dirname(dirname(fileURLToPath(import.meta.url)));
const SUMMARY = 'Adds the missing value and proves it with the project checks.';
let box, app, statePath;

const git = (...args) => execFileSync('git', args, { cwd: app, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim();
const write = (path, text) => writeFileSync(join(app, path), text);
const github = (change) => {
  const state = JSON.parse(readFileSync(statePath, 'utf8'));
  if (change) { change(state); writeFileSync(statePath, JSON.stringify(state)); }
  return state;
};
const run = (...args) => {
  const result = spawnSync('node', ['.autopilot/autopilot.mjs', ...args], {
    cwd: app, encoding: 'utf8',
    env: { ...process.env, AUTOPILOT_GH: join(TOOL, 'test/fake-gh.mjs'), AUTOPILOT_REPO: 'owner/app', AUTOPILOT_POLL_MS: '10', FAKE_GH_STATE: statePath, FAKE_GH_REMOTE: join(box, 'remote.git') },
  });
  return { ok: result.status === 0, err: result.stderr, out: result.stdout.trim() ? JSON.parse(result.stdout) : null };
};
const plannedTask = (id, over = {}) => ({
  id, status: 'todo', title: `Add the value number ${id}`, area: 'core', priority: 1, risk: 'low',
  why: 'The program needs this value before anybody can use it in production.', accept: ['value.txt holds the number'], files: [], dependsOn: [], ...over,
});

beforeEach(() => {
  box = mkdtempSync(join(tmpdir(), 'autopilot-'));
  app = join(box, 'app');
  statePath = join(box, 'github.json');
  writeFileSync(statePath, JSON.stringify({ pulls: [] }));
  execFileSync('git', ['init', '-q', '--bare', '-b', 'main', join(box, 'remote.git')]);
  mkdirSync(app);
  git('init', '-q', '-b', 'main');
  for (const [key, value] of [['user.name', 'bot'], ['user.email', 'bot@example.com'], ['commit.gpgsign', 'false']]) git('config', key, value);
  git('remote', 'add', 'origin', join(box, 'remote.git'));
  cpSync(TOOL, join(app, '.autopilot'), { recursive: true });
  write('.autopilot/config.json', JSON.stringify({
    ...JSON.parse(readFileSync(join(TOOL, 'config.json'), 'utf8')),
    checks: [{ name: 'tests', run: 'node check.mjs' }], ownerReview: ['protected.txt'], minReadyTasks: 2, waitMinutes: 0.001,
    githubChecks: [{ paths: ['desktop/**'], names: ['windows'] }],
  }));
  write('.autopilot/plan.json', JSON.stringify({ tasks: [plannedTask('T001'), plannedTask('T002'), plannedTask('T003'), plannedTask('T004')] }));
  write('check.mjs', "import { existsSync } from 'node:fs'; if (existsSync('broken.txt')) { console.log('value is wrong'); process.exit(1); }\n");
  write('value.txt', 'one\n');
  git('add', '-A'); git('commit', '-q', '-m', 'start'); git('push', '-q', '-u', 'origin', 'main');
});
afterEach(() => rmSync(box, { recursive: true, force: true }));

test('takes a task from branch to merged pull request and records it', () => {
  assert.ok(run('doctor').ok);
  const choice = run('next').out;
  assert.equal(choice.action, 'start');
  assert.equal(choice.task.id, 'T001');
  assert.equal(run('start', 'T001').out.branch, 'claude/ap-T001-add-the-value-number-t001');
  write('value.txt', 'one\ntwo\n');
  assert.equal(run('ship', 'T001', SUMMARY).out.merged, true);

  assert.equal(git('branch', '--show-current'), 'main');
  assert.equal(readFileSync(join(app, 'value.txt'), 'utf8'), 'one\ntwo\n');
  assert.equal(git('log', '-1', '--format=%s'), 'Add the value number T001 (#1)');
  assert.equal(git('ls-remote', '--heads', 'origin', 'claude/*'), '');
  assert.match(github().pulls[0].body, /\*\*Done when\*\*\n- value\.txt holds the number/);
  assert.equal(run('next').out.task.id, 'T002');
  assert.equal(run('status').out.plan.done, 1);
});

test('raises nothing when a check fails or the change is only whitespace', () => {
  run('next'); run('start', 'T001');
  write('broken.txt', 'x\n');
  const failed = run('ship', 'T001', SUMMARY);
  assert.ok(!failed.ok);
  assert.match(failed.err, /Check failed: tests[\s\S]*value is wrong/);
  rmSync(join(app, 'broken.txt'));
  write('value.txt', 'one  \n\n');
  assert.match(run('ship', 'T001', SUMMARY).err, /no real change/);
  assert.equal(github().pulls.length, 0);
});

test('leaves protected changes open for the owner and moves on', () => {
  run('next'); run('start', 'T001');
  write('protected.txt', 'rule\n');
  const result = run('ship', 'T001', SUMMARY).out;
  assert.equal(result.merged, false);
  assert.equal(result.waitingFor, 'owner');
  assert.equal(result.reason, 'protected.txt is a protected file');
  assert.equal(github().pulls[0].state, 'open');
  assert.equal(run('next').out.task.id, 'T002');
});

test('does not retry a task whose pull request the owner closed', () => {
  github((s) => s.pulls.push({ number: 1, state: 'closed', merged_at: null, created_at: '2026-01-01T00:00:00Z', head: { ref: 'claude/ap-T001-x' } }));
  assert.equal(run('next').out.task.id, 'T002');
});

test('resumes an unmerged pull request, and hands it off when stuck', () => {
  github((s) => { s.checkRuns = [{ name: 'ci', status: 'completed', conclusion: 'failure' }]; });
  run('next'); run('start', 'T001');
  write('value.txt', 'one\ntwo\n');
  assert.match(run('ship', 'T001', SUMMARY).out.reason, /GitHub checks failed: ci \(failure\)/);
  git('switch', '-q', 'main');
  assert.equal(run('next').out.action, 'land');
  assert.equal(run('land', 'T001').out.runNext, 'resume T001');

  github((s) => { s.checkRuns = [{ name: 'ci', status: 'completed', conclusion: 'success' }]; s.refuseMerge = true; });
  assert.deepEqual(run('resume', 'T001').out.conflicts, []);
  write('value.txt', 'one\ntwo\nthree\n');
  assert.match(run('ship', 'T001', SUMMARY).out.reason, /merging is not allowed/);
  assert.equal(github().pulls.length, 1);

  assert.ok(run('handoff', 'T001', 'GitHub refuses the merge, please check the branch rules.').out.handedOff);
  git('switch', '-q', 'main');
  assert.equal(run('next').out.task.id, 'T002');
});

test('does not merge until the GitHub checks for the changed files have passed', () => {
  run('next'); run('start', 'T001');
  mkdirSync(join(app, 'desktop'));
  write('desktop/app.txt', 'new\n');
  const waiting = run('ship', 'T001', SUMMARY).out;
  assert.equal(waiting.merged, false);
  assert.equal(waiting.reason, 'waiting for: windows');
  assert.equal(waiting.runNext, 'land T001');
  github((s) => { s.checkRuns = [{ name: 'windows', status: 'in_progress', conclusion: null }]; });
  assert.equal(run('land', 'T001').out.waitingFor, 'GitHub checks');
  github((s) => { s.checkRuns = [{ name: 'windows', status: 'completed', conclusion: 'success' }]; });
  assert.deepEqual(run('land', 'T001').out, { id: 'T001', pullRequest: 'https://github.test/pull/1', merged: true, githubChecks: 'windows' });
});

test('stops at the daily limit and asks for planning when tasks run low', () => {
  const pull = (n) => ({ number: n, state: 'closed', merged_at: new Date().toISOString(), created_at: new Date().toISOString(), head: { ref: `claude/ap-T00${n}-x` } });
  github((s) => s.pulls.push(pull(1), pull(2)));
  assert.equal(run('next').out.needsPlanning, false);
  github((s) => s.pulls.push(pull(3)));
  assert.match(run('next').out.reason, /daily limit reached \(3/);

  github((s) => { s.pulls = []; });
  write('.autopilot/plan.json', JSON.stringify({ tasks: [plannedTask('T001', { status: 'done' })] }));
  git('commit', '-qam', 'done'); git('push', '-q');
  assert.equal(run('next').out.action, 'plan');
});

test('new tasks travel inside the pull request they were planned with', () => {
  run('next');
  const { id, status, ...draft } = plannedTask('T009', { title: 'Describe what the value means' });
  write('../draft.json', JSON.stringify(draft));
  assert.deepEqual(run('add', '../draft.json').out, [{ id: 'T005', title: 'Describe what the value means' }]);
  assert.ok(run('start', 'T001').ok);
  write('value.txt', 'one\ntwo\n');
  assert.equal(run('ship', 'T001', SUMMARY).out.merged, true);
  assert.equal(JSON.parse(readFileSync(join(app, '.autopilot/plan.json'), 'utf8')).tasks.length, 5);
});

test('enrols another project with its own checks', () => {
  const other = join(box, 'other');
  mkdirSync(other);
  execFileSync('git', ['init', '-q', other]);
  writeFileSync(join(other, 'package.json'), JSON.stringify({ scripts: { test: 'vitest run', build: 'vite build', dev: 'vite' } }));
  writeFileSync(join(other, 'pnpm-lock.yaml'), '');
  assert.deepEqual(run('init', other).out.checks, ['pnpm install --frozen-lockfile', 'pnpm run test', 'pnpm run build']);
  assert.ok(existsSync(join(other, '.autopilot/autopilot.mjs')));
  assert.equal(run('pick', app, other).out.chosen, app);
  assert.match(run('init', other).err, /already enrolled/);

  const python = join(box, 'python');
  execFileSync('git', ['init', '-q', python]);
  assert.match(run('init', python).err, /Not a Node project/);
  assert.deepEqual(run('init', python, '--check', 'tests=python -m pytest -q').out.checks, ['python -m pytest -q']);
});

test('merges nothing when a project has no checks', () => {
  const config = JSON.parse(readFileSync(join(app, '.autopilot/config.json'), 'utf8'));
  write('.autopilot/config.json', JSON.stringify({ ...config, checks: [] }));
  git('commit', '-qam', 'no checks'); git('push', '-q');
  run('next'); run('start', 'T001');
  write('value.txt', 'two\n');
  assert.match(run('ship', 'T001', SUMMARY).err, /lists no checks/);
  assert.equal(github().pulls.length, 0);
});
