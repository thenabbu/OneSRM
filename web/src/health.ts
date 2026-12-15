/**
 * Browser health samples — the client half of `POST /api/health/sample`
 * (collector: `track_health()` in app/app.py; read its comment for the
 * question, the measurement point and the "silence is not health" caveat).
 *
 * ONE sample per page load, at the outcome boundary: after the boot either
 * resolved or threw. A service worker update that fails adds at most one
 * `sw-update-failed` for the same document. Route-render TIMING is
 * deliberately absent — the decision this stream serves is "did the bundle
 * run at all", not "how fast was it".
 *
 * The payload is two closed-vocabulary slugs and nothing else. `route` is not
 * derived here: the server stamps its own `active_tab` into
 * `<body data-health-route>`, so the browser echoes a value the server
 * rendered rather than inventing one.
 *
 * DISABLED BY DEFAULT. `<body data-health-sample>` exists only while
 * BROWSER_HEALTH_SAMPLES is on, so an ordinary page load issues no request at
 * all. The default `seen` set is the duplicate guard: main.ts re-runs its
 * chrome block on a soft navigation, and a second sample for the same outcome
 * on one document is the same fact twice.
 *
 * A sample is never a page failure: the fetch is fire-and-forget, `.catch`ed,
 * and the whole body sits in try/catch.
 */
export const HEALTH_URL = '/api/health/sample';

/** The collector's closed outcome vocabulary. Never widen this alone. */
export type HealthOutcome = 'ok' | 'boot-failed' | 'sw-update-failed' | 'offline';

/** The outcomes already sent for this document. */
const reported = new Set<HealthOutcome>();

/**
 * The outcome for a boot that has just finished, narrowed by connectivity.
 *
 * Offline folds every outcome into `offline` on purpose: an offline page is
 * served from the service-worker cache and its sync cannot run, so counting it
 * as a boot failure would make the failure rate meaningless.
 */
export function bootOutcome(failed: boolean, win: Window = window): HealthOutcome {
  if (win.navigator?.onLine === false) return 'offline';
  return failed ? 'boot-failed' : 'ok';
}

/**
 * Send one sample, if collection is on and this outcome has not been sent yet.
 *
 * `seen` is injectable for tests only; production calls leave it at the module
 * default, which is what makes a repeated `sw-update-failed` one sample and not
 * one per visibility change.
 */
export function reportHealth(
  outcome: HealthOutcome,
  doc: Document = document,
  doFetch: typeof fetch | undefined = typeof fetch === 'function' ? fetch : undefined,
  seen: Set<HealthOutcome> = reported,
): void {
  try {
    const body = doc?.body;
    if (!body || !body.dataset.healthSample || !doFetch) return;
    if (seen.has(outcome)) return;
    seen.add(outcome);
    doFetch(HEALTH_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ route: body.dataset.healthRoute, outcome }),
      keepalive: true,
      credentials: 'same-origin',
    }).catch(() => {});
  } catch {
    // a sample failure is never a page failure
  }
}
