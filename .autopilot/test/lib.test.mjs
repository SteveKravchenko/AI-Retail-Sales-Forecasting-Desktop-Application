import assert from 'node:assert/strict';
import { test } from 'node:test';
import { addTask, branchFor, dayKey, judgeChecks, matches, pickRepo, planProblems, readyTasks, requiredChecks, reviewChange, sharkProgress, taskIdOf } from '../lib.mjs';

const task = (over = {}) => ({
  id: 'T001', status: 'todo', title: 'Reject sales files with missing dates', area: 'import', priority: 1, risk: 'low',
  why: 'Rows without a date are dropped silently, so the forecast is built on partial sales.',
  accept: ['Importing such a file names the rows that need a date'], files: [], dependsOn: [], ...over,
});
const file = (over = {}) => ({ path: 'src/a.ts', added: 5, deleted: 1, removed: false, addedLines: [], ...over });
const config = { maxFiles: 3, maxLines: 100, ownerReview: ['.github/**', 'src/lib/supabase.ts'], checks: [{ name: 'tests', run: 'npm test' }] };
const review = (files, over = {}) => reviewChange({ files: [files].flat(), config, task: task(), ...over });

test('reports Pull Shark progress at each tier edge', () => {
  assert.deepEqual(sharkProgress(1), { reached: 'none', next: 'Pull Shark', remaining: 1 });
  assert.deepEqual(sharkProgress(4), { reached: 'Pull Shark', next: 'Pull Shark x2 (bronze)', remaining: 12 });
  assert.equal(sharkProgress(128).reached, 'Pull Shark x3 (silver)');
  assert.deepEqual(sharkProgress(1024), { reached: 'Pull Shark x4 (gold)', next: null, remaining: 0 });
});

test('counts days in the owner time zone', () => {
  assert.equal(dayKey('2026-12-17T03:00:00Z', 'America/New_York'), '2026-12-16');
});

test('refuses tasks without a reason, a checkable result, or a new title', () => {
  const plan = { tasks: [task()] };
  const { id, status, ...draft } = task({ title: 'Explain why a forecast failed' });
  assert.throws(() => addTask(plan, { ...draft, why: 'cleanup' }), /why needs/);
  assert.throws(() => addTask(plan, { ...draft, accept: [] }), /accept needs/);
  assert.throws(() => addTask(plan, { ...draft, title: 'Reject sales files with missing dates!' }), /same title as T001/);
  assert.equal(addTask(plan, draft).id, 'T002');
  assert.deepEqual(planProblems(plan), []);
});

test('finds broken plans', () => {
  assert.match(planProblems({ tasks: [task(), task()] }).join(), /duplicate id/);
  assert.match(planProblems({ tasks: [task({ dependsOn: ['T009'] })] }).join(), /unknown dependency T009/);
  assert.deepEqual(planProblems({}), ['plan.json has no tasks list']);
});

test('offers the most urgent task whose dependencies are merged and which is not already raised', () => {
  const plan = { tasks: [task({ id: 'T001', priority: 2 }), task({ id: 'T002', dependsOn: ['T001'] }), task({ id: 'T003', priority: 3 }), task({ id: 'T004' })] };
  assert.deepEqual(readyTasks(plan).map((t) => t.id), ['T004', 'T001', 'T003']);
  assert.deepEqual(readyTasks(plan, ['T004']).map((t) => t.id), ['T001', 'T003']);
  plan.tasks[0].status = 'done';
  assert.deepEqual(readyTasks(plan).map((t) => t.id), ['T002', 'T004', 'T003']);
});

test('branch names carry the task id', () => {
  assert.equal(branchFor(task()), 'claude/ap-T001-reject-sales-files-with-missing-dates');
  assert.equal(taskIdOf(branchFor(task())), 'T001');
  assert.equal(taskIdOf('claude/ap-tool'), null);
  assert.equal(taskIdOf('feature/T001'), null);
});

test('picks the project with urgent work, then the one idle longest', () => {
  const urgent = { dir: 'urgent', plan: { tasks: [task({ priority: 1 }), task({ id: 'T002', status: 'done', doneOn: '2026-12-15' })] } };
  const minor = { dir: 'minor', plan: { tasks: [task({ priority: 3 })] } };
  assert.equal(pickRepo([minor, urgent], '2026-12-16').length, 2);
  assert.equal(pickRepo([minor, urgent], '2026-12-16')[0].dir, 'urgent');
  const idle = { dir: 'idle', plan: { tasks: [task({ priority: 1 })] } };
  assert.equal(pickRepo([urgent, idle], '2026-12-16')[0].dir, 'idle');
});

test('matches protected paths', () => {
  assert.ok(matches('.github/workflows/ci.yml', '.github/**'));
  assert.ok(matches('.autopilot/lib.mjs', '.autopilot/*.mjs'));
  assert.ok(!matches('.autopilot/test/lib.test.mjs', '.autopilot/*.mjs'));
  assert.ok(matches('db/migrations/1.sql', '**/migrations/**'));
  assert.ok(!matches('src/lib/supabaseXts', 'src/lib/supabase.ts'));
});

test('blocks changes with no substance', () => {
  assert.match(review(file({ added: 0, deleted: 0 })).blockers.join(), /no real change/);
  assert.match(review(file({ path: '.autopilot/plan.json' })).blockers.join(), /no real change/);
  assert.deepEqual(review(file()), { blockers: [], ownerReasons: [] });
});

test('blocks secrets, environment files, silenced checks and disabled tests', () => {
  const added = (line, path = 'src/a.ts') => review(file({ path, addedLines: [line] })).blockers.join();
  assert.match(added(`const k = "${'AKIA'}ABCDEFGHIJKLMNOP"`), /AWS access key/);
  assert.match(added(`const k = "${'sb_sec'}ret_abcdefghijklmnop"`), /Supabase secret key/);
  assert.equal(added('const k = "sb_publishable_abcdefghijklmnop"'), '');
  assert.match(added('// @ts-ignore'), /silences a check/);
  assert.match(added('it.skip("works", () => {})', 'src/a.test.ts'), /disables or isolates a test/);
  assert.match(added('import x  # noqa', 'app/a.py'), /silences a check/);
  assert.match(added('@pytest.mark.skip', 'tests/test_a.py'), /disables or isolates a test/);
  assert.match(review(file({ path: 'app/test_model.py', removed: true })).blockers.join(), /deletes a test/);
  assert.equal(added('latest_test = 1', 'app/model.py'), '');
  assert.match(review(file({ path: '.env.production' })).blockers.join(), /environment files/);
  assert.equal(review(file({ path: '.env.example' })).blockers.length, 0);
  assert.match(review(file({ path: 'src/a.test.ts', removed: true })).blockers.join(), /deletes a test/);
});

test('needs the GitHub checks that cover the changed files', () => {
  const rules = [{ paths: ['backend/**'], names: ['api'] }, { paths: ['desktop/**', 'backend/**'], names: ['core', 'windows'] }];
  assert.deepEqual(requiredChecks(['backend/app/a.py'], rules), ['api', 'core', 'windows']);
  assert.deepEqual(requiredChecks(['docs/a.md'], rules), []);
  const run = (name, conclusion) => ({ name, status: conclusion ? 'completed' : 'queued', conclusion });
  assert.match(judgeChecks([], ['api']).pending, /api/);
  assert.match(judgeChecks([run('api', 'success'), run('extra', null)], ['api']).pending, /extra/);
  assert.match(judgeChecks([run('api', 'cancelled')], ['api']).failed, /api \(cancelled\)/);
  assert.match(judgeChecks([run('api', 'skipped')], ['api']).pending, /api/);
  assert.equal(judgeChecks([run('api', 'success')], ['api']).passed, 'api');
  assert.equal(judgeChecks([], []).passed, 'none needed');
  assert.ok(judgeChecks([], [], true).pending);
});

test('leaves risky changes for the owner', () => {
  const reasons = (files, over) => review(files, over).ownerReasons.join();
  assert.match(reasons(file(), { task: task({ risk: 'high' }) }), /high risk/);
  assert.match(reasons(file({ path: 'src/lib/supabase.ts' })), /protected file/);
  assert.match(reasons(file({ added: 200 })), /lines changed/);
  assert.match(reasons([1, 2, 3, 4].map((n) => file({ path: `src/${n}.ts` }))), /4 files changed/);
  const pkg = (react, test) => ({ dependencies: { react }, scripts: { test } });
  const packages = (before, after) => reasons(file(), { packageBefore: before, packageAfter: after });
  assert.match(packages(pkg('^18.3.1', 'vitest'), pkg('^19.0.0', 'vitest')), /react moves from/);
  assert.equal(packages(pkg('^18.3.1', 'vitest'), pkg('^18.4.0', 'vitest')), '');
  assert.match(packages(pkg('^18.3.1', 'vitest'), pkg('^18.3.1', 'true')), /"test" script/);
});
