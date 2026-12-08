// Ido's node:test runner for proof runs (lives OUTSIDE the PR's tree).
//
//     node [--experimental-strip-types] ido_proof_node_run.mjs <test file>
//
// It does what `node --test <file>` does (the test file runs in a child
// process, spec output on stdout, exit 1 when a test fails) through the
// node:test run() API, so that Ido's code, not the test's, owns the runner
// process and sets up the result channel BEFORE any test process exists:
//
// - the result pipe (IDO_PROOF_RESULT_FD) is reopened through /proc/self/fd
//   (node opens close-on-exec) and the inherited descriptor is closed, so no
//   test process inherits it (libuv passes non-close-on-exec descriptors to
//   children; with `node --test` the reporter loaded only after the test
//   processes had been spawned); no test code runs in this process;
// - the per-run nonce is read from IDO_PROOF_NONCE_FD (a pipe Ido wrote and
//   closed) and that pipe is closed before run(); every record carries it;
// - docker backend: IDO_PROOF_RESULT_PATH / IDO_PROOF_NONCE_PATH instead (the
//   nonce file is deleted after reading);
// - the environment variables are removed before run() spawns the test.
//
// One JSON line per finished test (name, outcome, the error's class name and
// code, the files on its stack) lets Ido tell an assertion that reproduces
// the bug from a module-not-found error.
import fs from 'node:fs';
import path from 'node:path';
import { run } from 'node:test';
import { spec } from 'node:test/reporters';

function openChannel() {
  const env = process.env;
  const resultFd = env.IDO_PROOF_RESULT_FD ?? '';
  const nonceFd = env.IDO_PROOF_NONCE_FD ?? '';
  const resultPath = env.IDO_PROOF_RESULT_PATH ?? '';
  const noncePath = env.IDO_PROOF_NONCE_PATH ?? '';
  for (const key of ['IDO_PROOF_RESULT_FD', 'IDO_PROOF_NONCE_FD', 'IDO_PROOF_RESULT_PATH', 'IDO_PROOF_NONCE_PATH']) {
    delete env[key];
  }
  let out = -1;
  let nonce = '';
  if (/^\d+$/.test(nonceFd)) {
    nonce = fs.readFileSync(Number(nonceFd), 'utf8').trim();
    fs.closeSync(Number(nonceFd));
  } else if (noncePath) {
    nonce = fs.readFileSync(noncePath, 'utf8').trim();
    fs.unlinkSync(noncePath);
  }
  if (/^\d+$/.test(resultFd)) {
    out = fs.openSync(`/proc/self/fd/${resultFd}`, fs.constants.O_WRONLY);
    fs.closeSync(Number(resultFd));
  } else if (resultPath) {
    out = fs.openSync(resultPath, 'a');
  }
  return { out, nonce };
}

const FRAME = /(?:file:\/\/)?(?<![\w:.])(\/[^\s()'"]+?):\d+:\d+/g;

// A message (or name) with a line break followed by "at" could put a fake
// `at fn (file:line:col)` line where V8's frames start: such an error has
// no trustworthy stack at all.
const FAKE_FRAME = /\n\s*at\s/;

// The frame lines of err.stack, or [] when they cannot be trusted. V8 starts
// err.stack with the header `Name: message` (as they were when the stack was
// captured) and then one `    at ...` line per frame. The header is counted
// from the stack string itself: everything up to its first "\n    at ". The
// message can be changed after the stack was captured, so counting its
// current newlines could misplace the cut; instead the header must end with
// the current message (or the stack is not this error's): a message changed
// since, or one that is not in the header, gives no stack. Only a real Error
// instance has a V8 stack. This keeps the label honest for ordinary errors;
// a test can still rewrite err.stack as text, so JavaScript never auto-merges.
const FIRST_FRAME = '\n    at ';

export function stackLines(err) {
  if (!(err instanceof Error)) return [];
  const message = String(err.message ?? '');
  const name = String(err.name ?? '');
  if (FAKE_FRAME.test(message) || FAKE_FRAME.test(name)) return [];
  const stack = String(err.stack ?? '');
  const cut = stack.indexOf(FIRST_FRAME);
  if (cut < 0) return [];
  const header = stack.slice(0, cut);
  if (message && !header.endsWith(message)) return [];
  return stack.slice(cut + 1).split('\n');
}

function frames(err) {
  const found = [];
  for (const m of stackLines(err).join('\n').matchAll(FRAME)) found.push(m[1]);
  return found.slice(-30);
}

// V8 lists the INNERMOST frame first: `at fn (file:///path:12:5)`,
// `at /path:12:5`, `at async fn (node:internal/...:1:2)`. The stack keeps
// that order, with the 1-based line and the function name; frames that are
// not a file on disk (node:internal/..., native) keep their name as `file`
// so Ido can skip them as runtime-internal.
const STACK_LINE = /^\s*at\s+(?:(.+?)\s+\((.+)\)|(.+))$/;
const LOCATION = /^(?:file:\/\/)?(.+?):(\d+):\d+$/;

export function stackOf(err) {
  const out = [];
  for (const raw of stackLines(err)) {
    const m = STACK_LINE.exec(raw);
    if (!m) continue;
    const fn = m[1] ?? '';
    const where = (m[2] ?? m[3] ?? '').trim();
    const loc = LOCATION.exec(where);
    if (loc) out.push({ file: loc[1], line: Number(loc[2]), function: fn });
    else out.push({ file: where, line: 0, function: fn });
    if (out.length >= 30) break;
  }
  return out;
}

export function recordFor(type, data) {
  const details = data?.details ?? {};
  if (details.type === 'suite') return null;
  const skipped = Boolean(data?.skip);
  const todo = Boolean(data?.todo);
  if (type === 'test:pass') {
    // a skipped test is reported as a pass by node:test: say what it was
    return {
      test: String(data.name),
      phase: 'call',
      outcome: skipped ? 'skipped' : 'passed',
      xfail: todo,
    };
  }
  const err = details.error ?? {};
  const cause = err.cause ?? err;
  return {
    test: String(data.name),
    phase: err.failureType === 'testCodeFailure' ? 'call' : String(err.failureType ?? 'unknown'),
    outcome: 'failed',
    exc_type: String(cause?.name ?? 'Error'),
    code: String(cause?.code ?? ''),
    message: String(cause?.message ?? '').slice(0, 300),
    frames: frames(cause),
    stack: stackOf(cause),
    xfail: todo,
  };
}

async function main(argv) {
  const file = argv[0];
  if (!file) {
    process.stderr.write('usage: ido_proof_node_run.mjs <test file>\n');
    return 2;
  }
  let channel = { out: -1, nonce: '' };
  try {
    channel = openChannel();
  } catch (err) {
    // no channel: no records, Ido classifies the run as an error
    process.stderr.write(`ido-proof: result channel unavailable: ${err?.code ?? err}\n`);
  }
  const { out, nonce } = channel;
  const emit = (record) => {
    if (out >= 0) fs.writeSync(out, JSON.stringify({ ...record, nonce }) + '\n');
  };
  let failed = false;
  const stream = run({ files: [path.resolve(file)] });
  stream.on('test:fail', (data) => {
    failed = true;
    const rec = recordFor('test:fail', data);
    if (rec) emit(rec);
  });
  stream.on('test:pass', (data) => {
    const rec = recordFor('test:pass', data);
    if (rec) emit(rec);
  });
  const human = stream.compose(spec);
  human.pipe(process.stdout);
  await new Promise((resolve) => human.on('end', resolve));
  const code = failed ? 1 : 0;
  emit({ exit: code });
  return code;
}

process.exitCode = await main(process.argv.slice(2));
