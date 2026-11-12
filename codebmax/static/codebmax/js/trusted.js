// Trusted Types policies. The page's CSP makes the browser refuse plain strings at
// script-loading and HTML-writing points. These policies allow script addresses only
// from CodeBmax's own static files, or blob: addresses this page created. Nothing here
// allows HTML or script text, so injected markup stays blocked everywhere.
const appRoot = document.getElementById('cbApp');
const STATIC_BASE = new URL(appRoot.dataset.monacoLoader, window.location.href)
  .pathname.replace(/\/codebmax\/.*$/, '/codebmax/');

function checkScriptUrl(value) {
  const url = new URL(String(value), window.location.href);
  const sameOrigin = url.origin === window.location.origin;
  const ownStatic = (url.protocol === 'http:' || url.protocol === 'https:') && url.pathname.startsWith(STATIC_BASE);
  if (sameOrigin && (ownStatic || url.protocol === 'blob:')) return url.href;
  throw new TypeError(`CodeBmax refused to load a script from ${url.origin}${url.pathname}`);
}

const policies = (() => {
  if (!window.trustedTypes?.createPolicy) return null;
  const rules = { createScriptURL: checkScriptUrl };
  return {
    codebmax: window.trustedTypes.createPolicy('codebmax', rules),
    // Used automatically when a library passes a plain string to a script-loading point.
    fallback: window.trustedTypes.createPolicy('default', rules),
  };
})();

// Returns a value the browser accepts for script.src, new Worker() and similar.
export function scriptUrl(value) {
  return policies ? policies.codebmax.createScriptURL(value) : checkScriptUrl(value);
}
