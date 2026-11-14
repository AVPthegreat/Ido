// Library-level patterns (quality v2 rules); one hit per marked line.
const NAME = /^([a-z]+)+$/; // nested quantifier: ReDoS
const SAFE = /^[a-z]+$/;

function redirectBody(loc) {
  return 'Redirecting to <a href="' + escapeHtml(loc) + '">' + escapeHtml(loc) + '</a>';
}

function copy(src) {
  const out = {};
  for (const key in src) {
    out[key] = src[key];
  }
  return out;
}

function safeCopy(src) {
  const out = {};
  for (const key in src) {
    if (Object.prototype.hasOwnProperty.call(src, key)) {
      out[key] = src[key];
    }
  }
  return out;
}

module.exports = { NAME, SAFE, redirectBody, copy, safeCopy };
