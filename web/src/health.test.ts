import { afterEach, describe, expect, it, vi } from 'vitest';
import { HEALTH_URL, bootOutcome, reportHealth, type HealthOutcome } from './health';

// The client half of the browser health stream. Each block names the promise
// the collector's contract makes, so a regression names itself:
// disabled -> no request, one sample per outcome per document, a closed
// payload, and never a thrown error into the page.

const fresh = (): Document => document.implementation.createHTMLDocument('health');

const enabled = (route = 'dashboard'): Document => {
  const doc = fresh();
  doc.body.dataset.healthSample = '1';
  doc.body.dataset.healthRoute = route;
  return doc;
};

const spy = () => vi.fn(() => Promise.resolve(new Response(null, { status: 204 })));

const win = (onLine: boolean): Window => ({ navigator: { onLine } } as unknown as Window);

afterEach(() => {
  vi.restoreAllMocks();
});

describe('disabled by default', () => {
  it('sends nothing when the server did not stamp data-health-sample', () => {
    const doc = fresh();
    doc.body.dataset.healthRoute = 'dashboard';
    const doFetch = spy();

    reportHealth('ok', doc, doFetch as unknown as typeof fetch, new Set());

    expect(doFetch).not.toHaveBeenCalled();
  });

  it('sends nothing when fetch is unavailable (ancient engine)', () => {
    expect(() => reportHealth('ok', enabled(), undefined, new Set())).not.toThrow();
  });
});

describe('sampling', () => {
  it('posts one closed payload to the collector', () => {
    const doFetch = spy();
    reportHealth('boot-failed', enabled('marks'), doFetch as unknown as typeof fetch, new Set());

    expect(doFetch).toHaveBeenCalledTimes(1);
    const [url, init] = doFetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(HEALTH_URL);
    expect(init.method).toBe('POST');
    expect(init.keepalive).toBe(true);
    expect(init.credentials).toBe('same-origin');

    const body = JSON.parse(init.body as string) as Record<string, unknown>;
    // Exactly two closed-vocabulary fields — nothing that could identify a
    // student, and no raw URL, stack or timing value.
    expect(Object.keys(body).sort()).toEqual(['outcome', 'route']);
    expect(body.route).toBe('marks');
    expect(body.outcome).toBe('boot-failed');
  });

  it('echoes the server-stamped route, never one of its own', () => {
    const doFetch = spy();
    reportHealth('ok', enabled('faculty'), doFetch as unknown as typeof fetch, new Set());
    const body = JSON.parse((doFetch.mock.calls[0] as unknown as [string, RequestInit])[1]
      .body as string) as Record<string, unknown>;
    expect(body.route).toBe('faculty');
  });
});

describe('duplicate suppression', () => {
  it('sends the same outcome once per document', () => {
    const doc = enabled();
    const doFetch = spy();
    const seen = new Set<HealthOutcome>();

    reportHealth('ok', doc, doFetch as unknown as typeof fetch, seen);
    reportHealth('ok', doc, doFetch as unknown as typeof fetch, seen);
    reportHealth('ok', doc, doFetch as unknown as typeof fetch, seen);

    expect(doFetch).toHaveBeenCalledTimes(1);
  });

  it('lets a failing service-worker update through after a boot sample', () => {
    const doc = enabled();
    const doFetch = spy();
    const seen = new Set<HealthOutcome>();

    reportHealth('ok', doc, doFetch as unknown as typeof fetch, seen);
    reportHealth('sw-update-failed', doc, doFetch as unknown as typeof fetch, seen);
    // A repeated update failure on one document is the same fact twice.
    reportHealth('sw-update-failed', doc, doFetch as unknown as typeof fetch, seen);

    expect(doFetch).toHaveBeenCalledTimes(2);
  });
});

describe('offline behaviour', () => {
  it('reports offline instead of a failure when the browser is offline', () => {
    expect(bootOutcome(false, win(false))).toBe('offline');
    expect(bootOutcome(true, win(false))).toBe('offline');
  });

  it('reports the real outcome when online', () => {
    expect(bootOutcome(false, win(true))).toBe('ok');
    expect(bootOutcome(true, win(true))).toBe('boot-failed');
  });

  it('treats a missing navigator.onLine as online', () => {
    expect(bootOutcome(false, {} as Window)).toBe('ok');
  });
});

describe('never a page failure', () => {
  it('swallows a rejecting fetch', () => {
    const doFetch = vi.fn(() => Promise.reject(new Error('offline')));
    expect(() => reportHealth('ok', enabled(), doFetch as unknown as typeof fetch, new Set()))
      .not.toThrow();
  });

  it('swallows a fetch that throws synchronously', () => {
    const doFetch = vi.fn(() => { throw new Error('blocked'); });
    expect(() => reportHealth('ok', enabled(), doFetch as unknown as typeof fetch, new Set()))
      .not.toThrow();
  });

  it('never sends a route the server did not stamp', () => {
    const doc = fresh();
    doc.body.dataset.healthSample = '1';       // flagged on, route absent
    const doFetch = spy();
    reportHealth('ok', doc, doFetch as unknown as typeof fetch, new Set());

    const body = JSON.parse((doFetch.mock.calls[0] as unknown as [string, RequestInit])[1]
      .body as string) as Record<string, unknown>;
    // Undefined, not invented: the collector drops it as a route drop.
    expect(body.route).toBeUndefined();
  });
});
