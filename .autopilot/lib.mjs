// Pure rules for the autopilot: no git, network or disk access, so every rule here is unit tested.

export const BRANCH_PREFIX = 'claude/ap-';
export const OWNER_REVIEW_MARK = '<!-- autopilot:owner-review -->';

// GitHub "Pull Shark" tiers, by merged pull requests.
const SHARK_TIERS = [
  { name: 'Pull Shark', merged: 2 },
  { name: 'Pull Shark x2 (bronze)', merged: 16 },
  { name: 'Pull Shark x3 (silver)', merged: 128 },
  { name: 'Pull Shark x4 (gold)', merged: 1024 },
];

export function sharkProgress(merged) {
  const reached = SHARK_TIERS.filter((t) => merged >= t.merged).at(-1) ?? null;
  const next = SHARK_TIERS.find((t) => merged < t.merged) ?? null;
  return { reached: reached?.name ?? 'none', next: next?.name ?? null, remaining: next ? next.merged - merged : 0 };
}

export function dayKey(date, timeZone) {
  return new Intl.DateTimeFormat('en-CA', { timeZone, dateStyle: 'short' }).format(new Date(date));
}

// ---------- plan ----------

const RISKS = ['low', 'medium', 'high'];
const STATUSES = ['todo', 'done', 'blocked'];

export function taskProblems(task) {
  const problems = [];
  const text = (key, min) => {
    if (typeof task[key] !== 'string' || task[key].trim().length < min) problems.push(`${key} needs at least ${min} characters`);
  };
  text('title', 10);
  text('area', 2);
  // A task nobody can justify or verify is filler, so it never enters the plan.
  text('why', 40);
  if (!Array.isArray(task.accept) || task.accept.length === 0 || task.accept.some((a) => typeof a !== 'string' || a.trim().length < 15)) {
    problems.push('accept needs at least one checkable result of 15 characters or more');
  }
  if (![1, 2, 3].includes(task.priority)) problems.push('priority must be 1, 2 or 3');
  if (!RISKS.includes(task.risk)) problems.push(`risk must be one of ${RISKS.join(', ')}`);
  if (task.dependsOn !== undefined && !Array.isArray(task.dependsOn)) problems.push('dependsOn must be a list of task ids');
  return problems;
}

export function planProblems(plan) {
  if (!Array.isArray(plan?.tasks)) return ['plan.json has no tasks list'];
  const ids = plan.tasks.map((t) => t.id);
  const problems = ids.filter((id, i) => ids.indexOf(id) !== i).map((id) => `${id}: duplicate id`);
  for (const task of plan.tasks) {
    if (!/^T\d{3,}$/.test(task.id ?? '')) problems.push(`${task.id}: id must look like T001`);
    if (!STATUSES.includes(task.status)) problems.push(`${task.id}: status must be one of ${STATUSES.join(', ')}`);
    problems.push(...taskProblems(task).map((p) => `${task.id}: ${p}`));
    for (const dep of task.dependsOn ?? []) if (!ids.includes(dep)) problems.push(`${task.id}: unknown dependency ${dep}`);
  }
  return problems;
}

export function nextId(plan) {
  const highest = Math.max(0, ...plan.tasks.map((t) => Number(t.id.slice(1))));
  return `T${String(highest + 1).padStart(3, '0')}`;
}

const normalise = (title) => title.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();

export function addTask(plan, draft) {
  const problems = taskProblems(draft);
  const twin = plan.tasks.find((t) => normalise(t.title) === normalise(draft.title ?? ''));
  if (twin) problems.push(`same title as ${twin.id}`);
  if (problems.length) throw new Error(`Task rejected: ${problems.join('; ')}`);
  const { title, area, priority, risk, why, accept, files = [], dependsOn = [] } = draft;
  const task = { id: nextId(plan), status: 'todo', title, area, priority, risk, why, accept, files, dependsOn };
  plan.tasks.push(task);
  return task;
}

/** Tasks that can start now: not finished, dependencies merged, and no pull request already raised for them. */
export function readyTasks(plan, claimedIds = []) {
  const done = new Set(plan.tasks.filter((t) => t.status === 'done').map((t) => t.id));
  return plan.tasks
    .filter((t) => t.status === 'todo' && !claimedIds.includes(t.id) && (t.dependsOn ?? []).every((d) => done.has(d)))
    .sort((a, b) => a.priority - b.priority || a.id.localeCompare(b.id));
}

export function branchFor(task) {
  return `${BRANCH_PREFIX}${task.id}-${normalise(task.title).split(' ').slice(0, 6).join('-')}`;
}

export function taskIdOf(branch) {
  return branch.startsWith(BRANCH_PREFIX) ? (branch.slice(BRANCH_PREFIX.length).match(/^T\d+/)?.[0] ?? null) : null;
}

/** Which project gets today's run: most urgent work first, then whichever has waited longest. */
export function pickRepo(candidates, today) {
  const scored = candidates.map(({ dir, plan }) => {
    const ready = readyTasks(plan);
    const last = plan.tasks.map((t) => t.doneOn).filter(Boolean).sort().at(-1);
    const idleDays = last ? Math.min(14, Math.max(0, Math.round((Date.parse(today) - Date.parse(last)) / 86_400_000))) : 14;
    const urgency = ready.length ? (4 - ready[0].priority) * 10 : 5; // an empty plan still needs a planning pass
    return { dir, score: urgency + idleDays, ready: ready.length, idleDays };
  });
  return scored.sort((a, b) => b.score - a.score || a.dir.localeCompare(b.dir));
}

// ---------- change review ----------

export function matches(path, pattern) {
  const source = pattern
    .split('**').map((part) => part.split('*').map((s) => s.replace(/[.+?^${}()|[\]\\]/g, '\\$&')).join('[^/]*')).join('.*');
  return new RegExp(`^${source}$`).test(path);
}

const SECRET_PATTERNS = [
  ['private key', /-----BEGIN [A-Z ]*PRIVATE KEY-----/],
  ['AWS access key', /\bAKIA[0-9A-Z]{16}\b/],
  ['GitHub token', /\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})/],
  ['API secret key', /\bsk[-_](?:live|test|ant|proj)[-_][A-Za-z0-9_-]{16,}/],
  ['Supabase secret key', /\bsb_secret_[A-Za-z0-9_-]{10,}/],
  ['Google API key', /\bAIza[0-9A-Za-z_-]{35}\b/],
  ['Slack token', /\bxox[abprs]-[A-Za-z0-9-]{10,}/],
  ['JWT', /\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}/],
];

const SUPPRESSIONS = /eslint-disable|@ts-ignore|@ts-nocheck|@ts-expect-error|#\s*noqa|#\s*type:\s*ignore|#\s*pylint:\s*disable|#\s*pragma:\s*no cover/;
const DISABLED_TEST = /\b(?:it|test|describe)\.(?:skip|only|todo)\b|\bx(?:it|describe)\(|\bpytest\.(?:mark\.)?(?:skip|xfail)|\bunittest\.skip|\bself\.skipTest\(/;
const isTest = (path) => /(^|\/)(test|tests|__tests__)\/|\.(test|spec)\.[cm]?[jt]sx?$|(^|\/)(test_[^/]*|[^/]*_test)\.py$/.test(path);
const isEnvFile = (path) => /(^|\/)\.env(\.|$)/.test(path) && !path.endsWith('.example');

/**
 * Reviews a finished change.
 * files: [{ path, added, deleted, removed, addedLines }], where counts ignore whitespace.
 * Returns { blockers, ownerReasons }: blockers stop the change, ownerReasons leave its pull request open for the owner.
 */
export function reviewChange({ files, config, task, packageBefore, packageAfter }) {
  const blockers = [];
  const ownerReasons = [];
  const isState = (path) => path.startsWith('.autopilot/');
  const isLock = (path) => /(^|\/)(package-lock\.json|pnpm-lock\.yaml|yarn\.lock|poetry\.lock|uv\.lock|Pipfile\.lock)$/.test(path);
  const product = files.filter((f) => !isState(f.path) && !isLock(f.path));
  const lines = product.reduce((sum, f) => sum + f.added + f.deleted, 0);

  if (!files.some((f) => !isState(f.path) && f.added + f.deleted > 0)) {
    blockers.push('no real change: only whitespace or autopilot files differ');
  }
  for (const file of files) {
    if (isEnvFile(file.path) && !file.removed) blockers.push(`${file.path}: environment files must not be committed`);
    if (file.removed && isTest(file.path)) blockers.push(`${file.path}: deletes a test file`);
    for (const line of file.addedLines) {
      for (const [name, pattern] of SECRET_PATTERNS) if (pattern.test(line)) blockers.push(`${file.path}: looks like a ${name}`);
      if (isState(file.path)) continue;
      if (SUPPRESSIONS.test(line)) blockers.push(`${file.path}: silences a check instead of fixing it`);
      if (isTest(file.path) && DISABLED_TEST.test(line)) blockers.push(`${file.path}: disables or isolates a test`);
    }
  }

  if (task?.risk === 'high') ownerReasons.push('the task is marked high risk');
  for (const file of files) {
    const rule = config.ownerReview.find((pattern) => matches(file.path, pattern));
    if (rule) ownerReasons.push(`${file.path} is a protected file`);
  }
  if (product.length > config.maxFiles) ownerReasons.push(`${product.length} files changed (limit ${config.maxFiles})`);
  if (lines > config.maxLines) ownerReasons.push(`${lines} lines changed (limit ${config.maxLines})`);
  ownerReasons.push(...packageReasons(packageBefore, packageAfter, config));
  return { blockers: [...new Set(blockers)], ownerReasons: [...new Set(ownerReasons)] };
}

function packageReasons(before, after, config) {
  if (!before || !after) return [];
  const reasons = [];
  const major = (range) => range?.match(/\d+/)?.[0];
  for (const key of ['dependencies', 'devDependencies']) {
    for (const [name, range] of Object.entries(after[key] ?? {})) {
      const old = before[key]?.[name];
      if (old && major(old) !== major(range)) reasons.push(`${name} moves from ${old} to ${range}`);
    }
  }
  // Rewriting the script behind a check would let any change pass it.
  for (const check of config.checks) {
    const script = check.run.match(/^(?:npm|pnpm|yarn)(?: run)? ([\w:-]+)$/)?.[1];
    if (script && before.scripts?.[script] && before.scripts[script] !== after.scripts?.[script]) {
      reasons.push(`the "${script}" script behind a check was edited`);
    }
  }
  return reasons;
}

// ---------- GitHub checks ----------

/** Names of the GitHub checks that must pass for these changed paths. rules: [{ paths: [glob], names: [check] }] */
export function requiredChecks(paths, rules) {
  return [...new Set(rules.filter((r) => paths.some((p) => r.paths.some((glob) => matches(p, glob)))).flatMap((r) => r.names))];
}

/** Decides from GitHub's check runs whether a commit may be merged. A required check that never started is still pending. */
export function judgeChecks(runs, required, needsAny = false) {
  const finished = runs.filter((r) => r.status === 'completed');
  const failed = finished.filter((r) => !['success', 'neutral', 'skipped'].includes(r.conclusion));
  if (failed.length) return { failed: `GitHub checks failed: ${failed.map((r) => `${r.name} (${r.conclusion})`).join(', ')}` };
  const succeeded = new Set(finished.filter((r) => r.conclusion === 'success').map((r) => r.name));
  const waiting = [...new Set([...required.filter((name) => !succeeded.has(name)), ...runs.filter((r) => r.status !== 'completed').map((r) => r.name)])];
  if (waiting.length) return { pending: `waiting for: ${waiting.join(', ')}` };
  if (needsAny && !runs.length) return { pending: 'waiting for a GitHub check to start' };
  return { passed: [...succeeded].join(', ') || 'none needed' };
}
