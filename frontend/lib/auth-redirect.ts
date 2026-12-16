// Where the auth screen sends a visitor after signing in, and what a `next`
// value is allowed to be. Two callers share these rules so the rule is written
// once and cannot drift apart between them:
//   - app/dashboard/layout.tsx : the guard, which bounces a signed-out visitor
//                                to the auth screen carrying where they were
//                                headed, and
//   - app/auth/page.tsx        : the auth screen, which honours `next` on the
//                                way back out after a successful sign-in.
//
// Client-side only: every helper here reads `window` and is called from a
// useEffect (never during render), so prerendering the dashboard shell is safe.

/** The auth screen's route. */
export const AUTH_PATH = '/auth';

/** Where a visitor lands after signing in when there is nowhere to return to.
 *  Deliberately the same destination the auth screen uses today, so a visitor
 *  with no `next` sees no change in behaviour. */
export const DEFAULT_POST_LOGIN_PATH = '/dashboard';

// The client session lives in localStorage under these two keys: the bearer
// token every dashboard fetch reads (see authHeaders() in lib/mcp.ts) and the
// profile the dashboard shell draws from (see context/AuthContext.tsx).
const TOKEN_KEY = 'eepy_token';
const USER_KEY = 'eepy_user';

// Everything a URL parser either ignores or uses to hide a host: control
// characters and whitespace ("\t", "\n", "\r" are stripped out of URLs, so
// "/\t/evil.test"-shaped values can be read as a different URL than they look),
// DEL, and the backslash (browsers fold "\" into "/" inside a path, turning
// "/\evil.test" into the protocol-relative "//evil.test").
const UNSAFE_CHARS_RE = /[\s\u0000-\u001f\u007f\\]/;

/**
 * The open-redirect guard. `next` arrives in the URL, so a visitor (or anyone
 * who hands them a link) controls it completely, and it is about to be given to
 * router.push(). Only a same-origin RELATIVE path is accepted:
 *
 *   - must start with "/" — a bare word, "https://evil.test" or
 *     "javascript:..." is not a path and fails here;
 *   - must not start with "//" — protocol-relative, i.e. this scheme + evil.test,
 *     which leaves the site;
 *   - must not start with "/\" — folds to "//" in a browser;
 *   - must contain no backslash, whitespace or control character anywhere;
 *   - must not point back at the auth screen itself, which would be a round trip
 *     with no exit.
 *
 * Returns null for anything else; the caller then uses
 * DEFAULT_POST_LOGIN_PATH. Never hand a raw `next` to the router.
 */
export function safeRedirectPath(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  if (!value.startsWith('/')) return null;
  if (value.startsWith('//') || value.startsWith('/\\')) return null;
  if (UNSAFE_CHARS_RE.test(value)) return null;
  if (value === AUTH_PATH || value.startsWith(`${AUTH_PATH}?`) || value.startsWith(`${AUTH_PATH}/`)) {
    return null;
  }
  return value;
}

/** The validated `next` of the current URL, or null (absent, or not safe). */
export function nextParamFromLocation(): string | null {
  if (typeof window === 'undefined') return null;
  return safeRedirectPath(new URLSearchParams(window.location.search).get('next'));
}

/** The path + query the visitor is currently on — the value that goes into
 *  `next`, so signing in can put them back exactly where they were. */
export function currentPathWithQuery(): string | null {
  if (typeof window === 'undefined') return null;
  const { pathname, search } = window.location;
  return pathname ? `${pathname}${search}` : null;
}

/** The auth screen's URL, carrying `next` when there is somewhere to return to.
 *  Encoded on the way out; `nextParamFromLocation()` decodes it on the way in. */
export function authUrlFor(next: string | null): string {
  const safe = safeRedirectPath(next);
  return safe ? `${AUTH_PATH}?next=${encodeURIComponent(safe)}` : AUTH_PATH;
}

/**
 * Is there a session in storage for the dashboard to draw?
 *
 * Both halves matter. A missing token is the ordinary signed-out case. A token
 * with no readable profile is not something the shell can render either — it
 * draws superuser tabs off `user.role` — and leaving it be is what produced an
 * endless "loading" panel instead of a way forward. Storage that throws (a
 * browser blocking it) counts as signed out: the auth screen is the only place
 * that can do anything about it, so send them there rather than spin.
 */
export function hasStoredSession(): boolean {
  if (typeof window === 'undefined') return false;
  try {
    if (!window.localStorage.getItem(TOKEN_KEY)) return false;
    const storedUser = window.localStorage.getItem(USER_KEY);
    if (!storedUser) return false;
    const parsed: unknown = JSON.parse(storedUser);
    return !!parsed && typeof parsed === 'object';
  } catch {
    return false;
  }
}