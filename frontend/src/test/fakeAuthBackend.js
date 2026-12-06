import { vi } from 'vitest';

export const CAPABILITIES = {
  runtime_mode: 'cloud',
  env: 'test',
  email_mode: 'mock',
  google_oauth_enabled: true,
  web_max_file_bytes: 104857600,
  web_max_batch_bytes: 262144000,
  desktop_offline_grace_hours: 72,
  current_terms_version: '2026-12-01',
  current_privacy_version: '2026-12-01',
};

export function makeUser(overrides = {}) {
  return {
    id: 'user-1',
    email: 'alice@example.com',
    full_name: 'Alice Example',
    phone_number: null,
    avatar_url: null,
    bio: '',
    terms_version: '2026-12-01',
    privacy_version: '2026-12-01',
    email_verified_at: '2026-12-06T10:00:00Z',
    terms_accepted_at: '2026-12-06T10:00:00Z',
    privacy_accepted_at: '2026-12-06T10:00:00Z',
    ...overrides,
  };
}

export function webAuth(overrides = {}) {
  return {
    authenticated: true,
    user: makeUser(),
    preferences: { reduced_motion: false, default_nav: 'dashboard', converter_shortcut: 'Ctrl+Shift+Space', sync_summary_enabled: false },
    csrf_token: 'csrf-token-abc',
    session_id: 'session-1',
    ...overrides,
  };
}

/**
 * Installs a fake fetch that routes "METHOD /api/auth/path" to handlers.
 * A handler returns { status, body, headers } or throws to simulate a network error.
 */
export function installFakeBackend(routes) {
  const calls = [];
  const fetchMock = vi.fn(async (url, init = {}) => {
    const method = (init.method || 'GET').toUpperCase();
    const path = new URL(url, 'http://localhost').pathname;
    const headers = { ...(init.headers || {}) };
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ method, path, headers, body, credentials: init.credentials });

    const handler = routes[`${method} ${path}`];
    if (!handler) {
      return new Response(JSON.stringify({ detail: `No fake route for ${method} ${path}` }), { status: 404 });
    }
    const result = await handler({ body, headers, calls });
    return new Response(result.body === undefined ? null : JSON.stringify(result.body), {
      status: result.status ?? 200,
      headers: { 'Content-Type': 'application/json', ...(result.headers || {}) },
    });
  });
  vi.stubGlobal('fetch', fetchMock);
  return { calls, fetchMock, find: (method, path) => calls.filter((c) => c.method === method && c.path === path) };
}

export const unauthenticated = () => ({ status: 401, body: { detail: 'Authentication required.' } });
