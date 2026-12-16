#!/usr/bin/env node
// Stands in for `gh api` in tests. Pull requests live in a JSON file and merges really happen in a local bare repository.
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const { FAKE_GH_STATE: statePath, FAKE_GH_REMOTE: remote } = process.env;
const state = JSON.parse(readFileSync(statePath, 'utf8'));
const args = process.argv.slice(2);
const method = args[args.indexOf('-X') + 1];
const path = args[args.indexOf('-X') + 2];
const fields = Object.fromEntries(args.flatMap((a, i) => (args[i - 1] === '-f' ? [[a.slice(0, a.indexOf('=')), a.slice(a.indexOf('=') + 1)]] : [])));
const git = (cwd, ...a) => execFileSync('git', a, { cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim();

const reply = (value) => { writeFileSync(statePath, JSON.stringify(state)); console.log(JSON.stringify(value)); process.exit(0); };
const refuse = (message) => { console.error(message); process.exit(1); };

if (path === 'user') reply({ login: 'owner' });
if (path.startsWith('search/issues')) reply({ total_count: state.pulls.filter((p) => p.merged_at).length });
if (path === 'repos/owner/app') reply({ default_branch: 'main' });
if (path.includes('/check-runs')) reply({ check_runs: state.checkRuns ?? [] });
if (path.startsWith('repos/owner/app/pulls?')) reply([...state.pulls].reverse());

if (path === 'repos/owner/app/pulls' && method === 'POST') {
  const pr = {
    number: state.pulls.length + 1, title: fields.title, body: fields.body, state: 'open', merged_at: null,
    created_at: new Date().toISOString(), head: { ref: fields.head }, html_url: `https://github.test/pull/${state.pulls.length + 1}`,
  };
  state.pulls.push(pr);
  reply(pr);
}

const number = Number(path.match(/\/pulls\/(\d+)/)?.[1]);
const pr = state.pulls.find((p) => p.number === number) ?? refuse(`HTTP 404: ${method} ${path}`);
if (path.endsWith('/merge')) {
  if (state.refuseMerge) refuse('HTTP 405: merging is not allowed');
  const work = mkdtempSync(join(tmpdir(), 'fake-merge-'));
  git(work, 'clone', '-q', remote, '.');
  if (git(work, 'rev-parse', `origin/${pr.head.ref}`) !== fields.sha) refuse('HTTP 409: head changed');
  git(work, 'merge', '--squash', `origin/${pr.head.ref}`);
  git(work, '-c', 'user.name=owner', '-c', 'user.email=o@example.com', '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', `${pr.title} (#${number})`);
  git(work, 'push', '-q', 'origin', 'main');
  Object.assign(pr, { state: 'closed', merged_at: new Date().toISOString() });
  reply({ merged: true });
}
if (method === 'PATCH') Object.assign(pr, fields);
const head = { ...pr.head, sha: pr.state === 'open' ? git(remote, 'rev-parse', `refs/heads/${pr.head.ref}`) : null };
reply({ ...pr, head, mergeable: !(state.conflicts ?? []).includes(number) });
