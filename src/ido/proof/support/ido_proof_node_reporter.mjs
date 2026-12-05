// node:test reporter Ido loads inside the proof sandbox. One JSON line per
// finished test: name, outcome, the error's class name and code, so Ido can
// tell an assertion that reproduces the bug from a module-not-found error.
export default async function* idoProofReporter(source) {
  for await (const event of source) {
    if (event.type !== 'test:pass' && event.type !== 'test:fail') continue;
    const data = event.data ?? {};
    const details = data.details ?? {};
    if (details.type === 'suite') continue;
    if (event.type === 'test:pass') {
      yield JSON.stringify({ test: String(data.name), phase: 'call', outcome: 'passed' }) + '\n';
      continue;
    }
    const err = details.error ?? {};
    const cause = err.cause ?? err;
    yield JSON.stringify({
      test: String(data.name),
      phase: err.failureType === 'testCodeFailure' ? 'call' : String(err.failureType ?? 'unknown'),
      outcome: 'failed',
      exc_type: String(cause?.name ?? 'Error'),
      code: String(cause?.code ?? ''),
      message: String(cause?.message ?? '').slice(0, 300),
    }) + '\n';
  }
}
