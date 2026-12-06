// node:test reporter Ido loads inside the proof sandbox. One JSON line per
// finished test (name, outcome, the error's class name and code, the files
// on its stack) goes to an Ido-owned result descriptor (IDO_PROOF_RESULT_FD,
// or the file IDO_PROOF_RESULT_PATH in the docker backend), never to a file
// in the scratch dir, so Ido can tell an assertion that reproduces the bug
// from a module-not-found error. The reporter's own output is empty.
import fs from 'node:fs';

const fdText = process.env.IDO_PROOF_RESULT_FD ?? '';
const pathText = process.env.IDO_PROOF_RESULT_PATH ?? '';
delete process.env.IDO_PROOF_RESULT_FD;
delete process.env.IDO_PROOF_RESULT_PATH;
let out = -1;
if (/^\d+$/.test(fdText)) out = Number(fdText);
else if (pathText) out = fs.openSync(pathText, 'a');

function emit(record) {
  if (out >= 0) fs.writeSync(out, JSON.stringify(record) + '\n');
}

const FRAME = /(?:file:\/\/)?(?<![\w:.])(\/[^\s()'"]+?):\d+:\d+/g;

function frames(err) {
  const stack = String(err?.stack ?? '');
  const found = [];
  for (const m of stack.matchAll(FRAME)) found.push(m[1]);
  return found.slice(-30);
}

export default async function* idoProofReporter(source) {
  for await (const event of source) {
    if (event.type !== 'test:pass' && event.type !== 'test:fail') continue;
    const data = event.data ?? {};
    const details = data.details ?? {};
    if (details.type === 'suite') continue;
    if (event.type === 'test:pass') {
      emit({ test: String(data.name), phase: 'call', outcome: 'passed' });
      continue;
    }
    const err = details.error ?? {};
    const cause = err.cause ?? err;
    emit({
      test: String(data.name),
      phase: err.failureType === 'testCodeFailure' ? 'call' : String(err.failureType ?? 'unknown'),
      outcome: 'failed',
      exc_type: String(cause?.name ?? 'Error'),
      code: String(cause?.code ?? ''),
      message: String(cause?.message ?? '').slice(0, 300),
      frames: frames(cause),
    });
  }
  yield '';
}
