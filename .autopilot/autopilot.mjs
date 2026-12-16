#!/usr/bin/env node
// Autopilot: takes one planned task at a time from branch to merged pull request.
// Needs Node 20+, git, and the GitHub CLI signed in. It has no npm dependencies.

import { execFileSync, spawnSync } from 'node:child_process';
import { cpSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  BRANCH_PREFIX, OWNER_REVIEW_MARK, addTask, branchFor, dayKey, judgeChecks, pickRepo, planProblems, readyTasks,
  requiredChecks, reviewChange, sharkProgress, taskIdOf,
} from './lib.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = dirname(HERE);
const GH = process.env.AUTOPILOT_GH ?? 'gh';
const POLL_MS = Number(process.env.AUTOPILOT_POLL_MS ?? 15_000);

class Stop extends Error {}
const stop = (message) => { throw new Stop(message); };
const say = (message) => console.error(message);
const print = (value) => console.log(JSON.stringify(value, null, 2));
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

const readJson = (path) => JSON.parse(readFileSync(path, 'utf8'));
const stateFile = (name, root = ROOT) => join(root, '.autopilot', name);
const loadConfig = () => readJson(stateFile('config.json'));
const savePlan = (plan) => writeFileSync(stateFile('plan.json'), `${JSON.stringify(plan, null, 2)}\n`);

function loadPlan(root = ROOT) {
  const plan = readJson(stateFile('plan.json', root));
  const problems = planProblems(plan);
  if (problems.length) stop(`plan.json is not valid:\n- ${problems.join('\n- ')}`);
  return plan;
}

function git(...args) {
  return execFileSync('git', args, { cwd: ROOT, encoding: 'utf8', maxBuffer: 1 << 28, stdio: ['ignore', 'pipe', 'pipe'] }).trimEnd();
}

function tryGit(...args) {
  const result = spawnSync('git', args, { cwd: ROOT, encoding: 'utf8' });
  return { ok: result.status === 0, out: `${result.stdout}${result.stderr}`.trim() };
}

function api(path, { method = 'GET', fields = {} } = {}) {
  const args = ['api', '-X', method, path];
  for (const [key, value] of Object.entries(fields)) args.push('-f', `${key}=${value}`);
  const result = spawnSync(GH, args, { cwd: ROOT, encoding: 'utf8', maxBuffer: 1 << 28 });
  if (result.status !== 0) throw new Error(`GitHub ${method} ${path} failed: ${(result.stderr || result.stdout || String(result.error)).trim().slice(0, 600)}`);
  return result.stdout.trim() ? JSON.parse(result.stdout) : null;
}

function repoSlug() {
  if (process.env.AUTOPILOT_REPO) return process.env.AUTOPILOT_REPO;
  const match = git('remote', 'get-url', 'origin').match(/github\.com[/:]([^/]+\/[^/]+?)(?:\.git)?\/?$/);
  return match ? match[1] : stop('The origin remote is not a GitHub repository.');
}

const defaultBranch = () => api(`repos/${repoSlug()}`).default_branch;
const currentBranch = () => git('branch', '--show-current');

/** Pull requests this tool raised, newest first. */
function autopilotPulls() {
  return api(`repos/${repoSlug()}/pulls?state=all&sort=created&direction=desc&per_page=100`)
    .filter((pr) => pr.head.ref.startsWith(BRANCH_PREFIX) && taskIdOf(pr.head.ref));
}

function syncDefaultBranch() {
  const dirty = git('status', '--porcelain');
  if (dirty) stop(`The working tree has uncommitted changes:\n${dirty}`);
  const main = defaultBranch();
  git('fetch', '--quiet', '--prune', 'origin');
  git('switch', '--quiet', main);
  git('merge', '--quiet', '--ff-only', `origin/${main}`);
  return main;
}

// ---------- commands ----------

/** Is everything this tool relies on available? */
function doctor() {
  const problems = [];
  const attempt = (label, check) => {
    try { say(`ok    ${label}: ${check()}`); } catch (error) { problems.push(label); say(`FAIL  ${label}: ${error.message}`); }
  };
  attempt('plan', () => `${loadPlan().tasks.length} tasks`);
  attempt('GitHub account', () => api('user').login);
  attempt('repository', () => `${repoSlug()} (${defaultBranch()})`);
  attempt('push access', () => {
    const push = tryGit('push', '--dry-run', 'origin', `HEAD:refs/heads/${BRANCH_PREFIX}access-check`);
    if (push.ok) return 'allowed';
    throw new Error(`${push.out}\n      Install the Claude GitHub App for this repository: https://github.com/apps/claude/installations/select_target`);
  });
  if (problems.length) stop(`Not ready: ${problems.join(', ')}`);
  say('Ready.');
}

function status() {
  const plan = loadPlan();
  const pulls = autopilotPulls();
  const open = pulls.filter((pr) => pr.state === 'open');
  const merged = api(`search/issues?q=${encodeURIComponent(`is:pr is:merged author:${api('user').login}`)}&per_page=1`).total_count;
  const count = (value) => plan.tasks.filter((t) => t.status === value).length;
  print({
    repository: repoSlug(),
    plan: { todo: count('todo'), done: count('done'), blocked: count('blocked') },
    autopilotPullRequests: { merged: pulls.filter((pr) => pr.merged_at).length, open: open.map((pr) => pr.html_url) },
    account: { mergedPullRequests: merged, ...sharkProgress(merged) },
  });
}

function pick(dirs) {
  if (!dirs.length) stop('Usage: pick <project folder> [<project folder> ...]');
  const candidates = dirs.map((dir) => resolve(dir)).filter((dir) => {
    if (existsSync(stateFile('plan.json', dir))) return true;
    say(`skipped ${basename(dir)}: no .autopilot folder (run "init" on it first)`);
    return false;
  }).map((dir) => ({ dir, plan: loadPlan(dir) }));
  if (!candidates.length) stop('No enrolled project to work on.');
  const ranking = pickRepo(candidates, dayKey(Date.now(), loadConfig().timezone));
  print({ chosen: ranking[0].dir, ranking });
}

/** Decides what this run should do now: finish an open pull request, start a task, plan more work, or stop. */
function next() {
  const config = loadConfig();
  syncDefaultBranch();
  const plan = loadPlan();
  const pulls = autopilotPulls();

  for (const pr of pulls.filter((p) => p.state === 'open')) {
    const conflicts = api(`repos/${repoSlug()}/pulls/${pr.number}`).mergeable === false;
    if (conflicts || !pr.body?.includes(OWNER_REVIEW_MARK)) {
      return print({
        action: conflicts ? 'resume' : 'land', id: taskIdOf(pr.head.ref), branch: pr.head.ref, pullRequest: pr.html_url,
        reason: conflicts ? 'it conflicts with the default branch' : 'it was not merged by an earlier run',
      });
    }
  }

  const today = dayKey(Date.now(), config.timezone);
  const raisedToday = pulls.filter((pr) => dayKey(pr.created_at, config.timezone) === today).length;
  if (raisedToday >= config.maxPullRequestsPerDay) {
    return print({ action: 'stop', reason: `daily limit reached (${raisedToday} pull requests today)` });
  }
  // A task whose pull request is open is waiting for the owner; one closed without merging was turned down.
  const claimed = pulls.filter((pr) => !pr.merged_at).map((pr) => taskIdOf(pr.head.ref));
  const ready = readyTasks(plan, claimed);
  const needsPlanning = ready.length < config.minReadyTasks;
  if (!ready.length) return print({ action: 'plan', reason: 'no task is ready' });
  print({ action: 'start', needsPlanning, readyTasks: ready.length, raisedToday, dailyLimit: config.maxPullRequestsPerDay, task: ready[0] });
}

function add(file) {
  const plan = loadPlan();
  const drafts = [JSON.parse(readFileSync(file ?? 0, 'utf8'))].flat();
  const added = drafts.map((draft) => addTask(plan, draft));
  const problems = planProblems(plan);
  if (problems.length) stop(problems.join('\n'));
  savePlan(plan);
  print(added.map(({ id, title }) => ({ id, title })));
}

const findTask = (plan, id) => plan.tasks.find((t) => t.id === id) ?? stop(`No task ${id ?? '(missing id)'} in plan.json.`);

function start(id) {
  const task = findTask(loadPlan(), id);
  if (task.status !== 'todo') stop(`${id} is ${task.status}.`);
  const other = git('status', '--porcelain').split('\n').filter((line) => line && !line.endsWith('.autopilot/plan.json'));
  if (other.length) stop(`Uncommitted changes besides the plan:\n${other.join('\n')}`);
  const main = defaultBranch();
  if (git('rev-parse', 'HEAD') !== git('rev-parse', `origin/${main}`)) stop(`Run "next" first: this is not the latest ${main}.`);
  const branch = branchFor(task);
  git('switch', '--quiet', '-c', branch);
  print({ branch, task });
}

/** Puts an unfinished pull request's branch back in the working tree, brought up to date. */
function resume(id) {
  const pr = autopilotPulls().find((p) => p.state === 'open' && taskIdOf(p.head.ref) === id) ?? stop(`No open pull request for ${id}.`);
  const main = syncDefaultBranch();
  git('switch', '--quiet', '-C', pr.head.ref, `origin/${pr.head.ref}`);
  const merge = tryGit('merge', '--no-edit', `origin/${main}`);
  print({ branch: pr.head.ref, pullRequest: pr.html_url, conflicts: merge.ok ? [] : git('diff', '--name-only', '--diff-filter=U').split('\n').filter(Boolean) });
}

function changedFiles(base) {
  const diff = (...args) => git('diff', '--cached', '--no-renames', '-w', '--ignore-blank-lines', ...args, base);
  const removed = new Set(git('diff', '--cached', '--no-renames', '--name-only', '--diff-filter=D', base).split('\n'));
  const files = new Map();
  for (const path of git('diff', '--cached', '--no-renames', '--name-only', '-z', base).split('\0').filter(Boolean)) {
    files.set(path, { path, added: 0, deleted: 0, removed: removed.has(path), addedLines: [] });
  }
  for (const row of diff('--numstat', '-z').split('\0').filter(Boolean)) {
    const [added, deleted, path] = row.split('\t');
    // "-" marks a binary file, which counts as one changed line.
    Object.assign(files.get(path), { added: added === '-' ? 1 : Number(added), deleted: deleted === '-' ? 0 : Number(deleted) });
  }
  for (const file of files.values()) {
    if (file.removed) continue;
    const patch = git('diff', '--cached', '--no-renames', '--unified=0', base, '--', `:(literal)${file.path}`);
    file.addedLines = patch.split('\n').filter((l) => l.startsWith('+') && !l.startsWith('+++')).map((l) => l.slice(1));
  }
  return [...files.values()];
}

/** Every rule a change must pass before it can become a pull request. */
function gate() {
  const config = loadConfig();
  if (!config.checks.length) stop('config.json lists no checks, so nothing can be merged safely.');
  const id = taskIdOf(currentBranch()) ?? stop('Not on an autopilot branch. Run "start <id>" first.');
  const task = findTask(loadPlan(), id);
  const main = defaultBranch();
  if (tryGit('rev-parse', '-q', '--verify', 'MERGE_HEAD').ok && git('diff', '--name-only', '--diff-filter=U')) stop('Resolve the merge conflicts first.');
  git('add', '--all');
  const base = git('merge-base', 'HEAD', `origin/${main}`);
  const packageAt = (ref) => {
    const file = tryGit('show', `${ref}:package.json`);
    return file.ok ? JSON.parse(file.out) : null;
  };
  const review = reviewChange({ files: changedFiles(base), config, task, packageBefore: packageAt(base), packageAfter: packageAt('') });
  if (review.blockers.length) stop(`Blocked:\n- ${review.blockers.join('\n- ')}`);

  for (const check of config.checks) {
    const started = Date.now();
    const result = spawnSync(check.run, { cwd: ROOT, shell: true, encoding: 'utf8', maxBuffer: 1 << 28, timeout: 15 * 60_000, env: { ...process.env, CI: '1' } });
    if (result.status !== 0) stop(`Check failed: ${check.name} (${check.run})\n${`${result.stdout}\n${result.stderr}`.trim().split('\n').slice(-60).join('\n')}`);
    say(`ok    ${check.name} (${Math.round((Date.now() - started) / 1000)}s)`);
  }
  const strays = git('status', '--porcelain').split('\n').filter((line) => line && line[1] !== ' ');
  if (strays.length) stop(`The checks changed files; review and keep or ignore them:\n${strays.join('\n')}`);
  for (const reason of review.ownerReasons) say(`owner review: ${reason}`);
  return { config, task, main, ...review };
}

/** Waits for the GitHub checks a change needs. Returns { passed } or { pending } or { failed: reason }. */
async function githubChecks(sha, paths, config) {
  const required = requiredChecks(paths, config.githubChecks ?? []);
  // Without rules, a project that has workflows must show at least one finished check.
  const needsAny = !config.githubChecks && Boolean(tryGit('ls-files', '.github/workflows').out);
  const deadline = Date.now() + config.waitMinutes * 60_000;
  for (;;) {
    let runs;
    try { runs = api(`repos/${repoSlug()}/commits/${sha}/check-runs?per_page=100`).check_runs; } catch (error) {
      if (!required.length && !needsAny) return { passed: 'none needed' };
      return { failed: `GitHub checks could not be read: ${error.message}` };
    }
    const verdict = judgeChecks(runs, required, needsAny);
    if (!verdict.pending || Date.now() > deadline) return verdict;
    await sleep(POLL_MS);
  }
}

/** Runs every check, then opens or updates the pull request and tries to merge it. */
async function ship(id, summary) {
  if (!summary || summary.trim().length < 40) stop('Usage: ship <id> "<what changed, why, and how it was checked, in 40 characters or more>"');
  if (taskIdOf(currentBranch()) !== id) stop(`The current branch is not for ${id}.`);
  const { config, task, main, ownerReasons } = gate();
  const branch = currentBranch();

  const plan = loadPlan();
  Object.assign(findTask(plan, id), { status: 'done', doneOn: dayKey(Date.now(), config.timezone) });
  savePlan(plan);
  git('add', '--all');
  if (git('status', '--porcelain') || tryGit('rev-parse', '-q', '--verify', 'MERGE_HEAD').ok) git('commit', '--quiet', '-m', task.title, '-m', summary.trim());
  const push = tryGit('push', '--quiet', '-u', 'origin', branch);
  if (!push.ok) stop(`Push refused:\n${push.out}`);

  const ownerReview = ownerReasons.length > 0 || !config.autoMerge;
  const body = [
    summary.trim(), '',
    `**Why:** ${task.why}`, '',
    '**Done when**', ...task.accept.map((line) => `- ${line}`), '',
    `**Checked before opening:** ${config.checks.map((c) => c.name).join(', ')}`, '',
    ...(ownerReview ? ['**Needs your review before merging**', ...(ownerReasons.length ? ownerReasons : ['automatic merging is off']).map((r) => `- ${r}`), '', OWNER_REVIEW_MARK, ''] : []),
    `Planned and written by Claude on a schedule (task ${id} in \`.autopilot/plan.json\`).`,
  ].join('\n');
  const repo = `repos/${repoSlug()}`;
  const open = autopilotPulls().find((p) => p.state === 'open' && p.head.ref === branch);
  if (open) api(`${repo}/pulls/${open.number}`, { method: 'PATCH', fields: { body } });
  else api(`${repo}/pulls`, { method: 'POST', fields: { title: task.title, head: branch, base: main, body } });
  await land(id);
}

const ownerNote = (body) => body.match(/\*\*(?:Needs your review before merging|Stuck, needs you:)\*\*([\s\S]*?)<!--/)?.[1].trim().replace(/\n- /g, '; ').replace(/^- /, '') ?? '';

/** Merges an open pull request once GitHub's checks pass. Safe to run again while they are still running. */
async function land(id) {
  const config = loadConfig();
  const repo = `repos/${repoSlug()}`;
  const found = autopilotPulls().find((p) => p.state === 'open' && taskIdOf(p.head.ref) === id) ?? stop(`No open pull request for ${id}.`);
  const pr = api(`${repo}/pulls/${found.number}`);
  const branch = pr.head.ref;
  const result = { id, pullRequest: pr.html_url, merged: false };
  if (pr.body?.includes(OWNER_REVIEW_MARK)) {
    syncDefaultBranch();
    return print({ ...result, waitingFor: 'owner', reason: ownerNote(pr.body) });
  }
  git('fetch', '--quiet', 'origin');
  const paths = git('diff', '--name-only', `origin/${defaultBranch()}...${pr.head.sha}`).split('\n').filter(Boolean);
  const checks = await githubChecks(pr.head.sha, paths, config);
  if (checks.pending) return print({ ...result, waitingFor: 'GitHub checks', reason: checks.pending, runNext: `land ${id}` });
  if (checks.failed) return print({ ...result, reason: checks.failed, runNext: `resume ${id}` });
  try {
    // The sha makes GitHub refuse the merge if anything was pushed after the checks ran.
    api(`${repo}/pulls/${pr.number}/merge`, { method: 'PUT', fields: { merge_method: config.mergeMethod, sha: pr.head.sha } });
  } catch (error) {
    return print({ ...result, reason: error.message });
  }
  syncDefaultBranch();
  tryGit('push', '--quiet', 'origin', '--delete', branch);
  tryGit('branch', '--quiet', '-D', branch);
  print({ ...result, merged: true, githubChecks: checks.passed });
}

/** Leaves a pull request this tool cannot finish for the owner, so later runs move on to other work. */
function handoff(id, reason) {
  if (!reason || reason.trim().length < 20) stop('Usage: handoff <id> "<what is stuck and what the owner has to decide>"');
  const pr = autopilotPulls().find((p) => p.state === 'open' && taskIdOf(p.head.ref) === id) ?? stop(`No open pull request for ${id}.`);
  const body = `${(pr.body ?? '').replaceAll(OWNER_REVIEW_MARK, '').trim()}\n\n**Stuck, needs you:** ${reason.trim()}\n\n${OWNER_REVIEW_MARK}`;
  api(`repos/${repoSlug()}/pulls/${pr.number}`, { method: 'PATCH', fields: { body } });
  print({ id, pullRequest: pr.html_url, handedOff: true });
}

/** Enrols a project by giving it its own copy of the tool, its checks and an empty plan. */
function init([dir, ...options]) {
  const target = resolve(dir ?? stop('Usage: init <project folder> [--check "<name>=<command>" ...]'));
  if (!existsSync(join(target, '.git'))) stop(`${target} is not a git repository.`);
  if (existsSync(join(target, '.autopilot'))) stop(`${target} is already enrolled.`);
  const given = options.filter((o) => o !== '--check').map((o) => ({ name: o.slice(0, o.indexOf('=')), run: o.slice(o.indexOf('=') + 1) }));
  if (given.some((c) => !c.name || !c.run)) stop('Write each check as --check "<name>=<command>".');
  const checks = given.length ? given : nodeChecks(target);
  if (!checks.length) stop('Not a Node project, so say how it is checked: --check "tests=python -m pytest" and so on.');
  mkdirSync(join(target, '.autopilot'));
  for (const name of ['autopilot.mjs', 'lib.mjs', 'RUNBOOK.md', 'README.md', '.gitattributes', 'test']) {
    cpSync(join(HERE, name), join(target, '.autopilot', name), { recursive: true });
  }
  writeFileSync(stateFile('config.json', target), `${JSON.stringify({ ...loadConfig(), checks }, null, 2)}\n`);
  writeFileSync(stateFile('plan.json', target), `${JSON.stringify({ goal: 'Bring this project to production quality.', tasks: [] }, null, 2)}\n`);
  if (existsSync(join(target, '.github', 'workflows'))) say('note: this project has GitHub workflows, so list the ones each path needs under "githubChecks" in config.json');
  print({ enrolled: target, checks: checks.map((c) => c.run) });
}

function nodeChecks(target) {
  if (!existsSync(join(target, 'package.json'))) return [];
  const { scripts = {} } = readJson(join(target, 'package.json'));
  const tool = existsSync(join(target, 'pnpm-lock.yaml')) ? 'pnpm' : existsSync(join(target, 'yarn.lock')) ? 'yarn' : 'npm';
  const install = { npm: 'npm ci', pnpm: 'pnpm install --frozen-lockfile', yarn: 'yarn install --immutable' }[tool];
  const found = ['typecheck', 'lint', 'test', 'build'].filter((name) => scripts[name]);
  if (!found.includes('test')) say('warning: this project has no "test" script, so make adding one its first task');
  return [{ name: 'clean install', run: install }, ...found.map((name) => ({ name, run: `${tool} run ${name}` }))];
}

const [command, ...args] = process.argv.slice(2);
const commands = {
  doctor, status, next,
  pick: () => pick(args), add: () => add(args[0]), start: () => start(args[0]), resume: () => resume(args[0]),
  gate: () => { gate(); say('Gate passed.'); }, ship: () => ship(args[0], args[1]),
  land: () => land(args[0]),
  handoff: () => handoff(args[0], args[1]), init: () => init(args),
};
try {
  if (!commands[command]) stop(`Usage: node .autopilot/autopilot.mjs <${Object.keys(commands).join(' | ')}>`);
  await commands[command]();
} catch (error) {
  console.error(error instanceof Stop ? error.message : `Error: ${error.stderr?.toString().trim() || error.message}`);
  process.exitCode = 1;
}
