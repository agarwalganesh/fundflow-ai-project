import axios from 'axios'
import { decodeDeep } from '../utils/htmlEntities'

// Use empty string to leverage Vite proxy for /api requests
const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || ''

// 30 s request timeout — long enough for the OpenRouter cover-letter
// call (~25 s in the worst case) with a small safety margin, short
// enough to fail fast on a stuck connection.
const REQUEST_TIMEOUT_MS = 30_000

const api = axios.create({
  baseURL: API_BASE_URL,
  headers: {
    'Content-Type': 'application/json',
  },
  timeout: REQUEST_TIMEOUT_MS,
})

// Bearer-token storage. The frontend obtains a production JWT via
// the backend's ``POST /api/auth/session`` endpoint, which is the
// production-compatible token source for portfolio / demo
// deployments without a user login. The session endpoint mints a
// JWT whose ``sub`` is a server-generated opaque user id; the
// browser cannot choose its own identity. The token is persisted
// in localStorage so it survives a page reload; ``getAuthToken``
// / ``setAuthToken`` are the single read/write surface every other
// module should use.
//
// The legacy X-User-Id header is intentionally never sent in
// production (the backend rejects it when ``REQUIRE_USER_SCOPE=true``).
//
// === STARTUP RACE PROTECTION ===
// Protected API requests fired during application bootstrap must
// not race ahead of the in-flight session-token POST. We implement
// a single-flight promise that the request interceptor awaits, so
// every request — no matter which React component issued it —
// waits for the same token-mint and then proceeds with the Bearer
// header attached.
const TOKEN_STORAGE_KEY = 'fundflow:token'
const USER_ID_STORAGE_KEY = 'fundflow:uid'

let inMemoryToken = null
let authInitPromise = null

/**
 * Read the bearer token from storage. Returns null when no token
 * has been issued yet (the session endpoint has not been called).
 * Callers that require authentication should detect null and
 * trigger the mint flow.
 */
function getAuthToken() {
  try {
    return localStorage.getItem(TOKEN_STORAGE_KEY)
  } catch {
    return inMemoryToken
  }
}

/**
 * Persist a bearer token issued by the backend. Subsequent requests
 * will attach it as ``Authorization: Bearer <token>``.
 */
function setAuthToken(token) {
  try {
    if (token) localStorage.setItem(TOKEN_STORAGE_KEY, token)
    else localStorage.removeItem(TOKEN_STORAGE_KEY)
  } catch {
    inMemoryToken = token
  }
}

/**
 * Single-flight session-token bootstrap.
 *
 * Returns a Promise that resolves with the current bearer token.
 * - If a token is already in storage, resolves immediately with it.
 * - If a session-init POST is already in flight, returns the same
 *   Promise — every concurrent caller awaits the same network call.
 * - Otherwise mints a fresh token via ``POST /api/auth/session`` and
 *   stores it. The request interceptor awaits this Promise so every
 *   protected API call carries the Bearer header.
 *
 * If the session endpoint fails the Promise still resolves (with
 * ``null``) so a permanent stuck state is impossible; the next
 * request will simply fail with a 401 and the UI surfaces the
 * network error.
 */
function ensureSessionToken() {
  const existing = getAuthToken()
  if (existing) return Promise.resolve(existing)
  if (authInitPromise) return authInitPromise

  authInitPromise = (async () => {
    try {
      // The session endpoint itself is unauthenticated, so the
      // request interceptor must not queue THIS request behind the
      // very token it is creating. Mark it with ``_skipAuth: true``.
      const resp = await api.post(
        '/api/auth/session',
        {},
        { _skipAuth: true },
      )
      const token = resp?.data?.access_token
      const userId = resp?.data?.user_id
      if (token) {
        setAuthToken(token)
        if (userId) persistUserId(userId)
      }
      return token || null
    } catch (err) {
      setAuthToken(null)
      return null
    } finally {
      // Allow a future retry once a 401 clears the token.
      authInitPromise = null
    }
  })()

  return authInitPromise
}

// Backwards-compatible alias for code that still imports the old
// name. New code should use ``ensureSessionToken``.
const ensureDevToken = ensureSessionToken

/**
 * Return this browser's stable opaque user id, when one has been
 * minted server-side. Returns null until the session endpoint has
 * been called. Identifies the localStorage key the UI may surface
 * to the user (``USER_ID_STORAGE_KEY``); the actual identity is set
 * from the session response.
 */
function getUserId() {
  try {
    return localStorage.getItem(USER_ID_STORAGE_KEY)
  } catch {
    return null
  }
}

function persistUserId(userId) {
  try {
    if (userId) localStorage.setItem(USER_ID_STORAGE_KEY, userId)
  } catch {
    /* in-memory fallback only when localStorage is unavailable */
  }
}

// Request interceptor — for every protected API call, ensure the
// session-token bootstrap has completed, then attach the Bearer
// header. The session-mint POST itself is exempted via the
// ``_skipAuth`` config flag.
//
// The interceptor SELF-HEALS: if no token is in storage AND no
// bootstrap is in flight, the interceptor kicks off the
// bootstrap itself. This protects against the failure mode where
// a component fires an API call BEFORE the Bootstrap component's
// useEffect runs (the original PROMPT 18 bug).
api.interceptors.request.use(async (config) => {
  if (config && config._skipAuth) {
    // The session-mint POST does not need a Bearer header (and
    // cannot wait for itself). Strip the header if present so it
    // doesn't accidentally re-send a stale token.
    if (config.headers) {
      delete config.headers['Authorization']
      delete config.headers['X-User-Id']
    }
    return config
  }

  // Self-heal: if no in-flight bootstrap AND no stored token,
  // start one now. This is the critical fix for the fresh-browser
  // race: even if Bootstrap's useEffect hasn't run yet (or the
  // axios interceptor fires before useEffect schedules), the
  // interceptor guarantees a token before sending the request.
  if (!authInitPromise && !getAuthToken()) {
    // Kick off the bootstrap. We don't await the result here
    // because ensureSessionToken returns the in-flight promise
    // synchronously; we just assign it and then await it below.
    authInitPromise = (async () => {
      try {
        const resp = await api.post(
          '/api/auth/session', {}, { _skipAuth: true },
        )
        const token = resp?.data?.access_token
        const userId = resp?.data?.user_id
        if (token) {
          setAuthToken(token)
          if (userId) persistUserId(userId)
        }
        return token || null
      } catch {
        setAuthToken(null)
        return null
      } finally {
        authInitPromise = null
      }
    })()
  }

  // Single-flight wait for any pending session bootstrap.
  if (authInitPromise) {
    try {
      await authInitPromise
    } catch {
      // Bootstrap failed; fall through to attach whatever token
      // (likely none) so the caller sees a real 401 with a real
      // error, not a silent hang.
    }
  }

  config.headers = config.headers || {}
  const token = getAuthToken()
  if (token) {
    config.headers['Authorization'] = `Bearer ${token}`
  }
  delete config.headers['X-User-Id']
  return config
})

// Response interceptor — decode HTML entities, handle 401 by
// minting a fresh token and retrying the request ONCE, and normalize
// every other error into a single user-readable message.
api.interceptors.response.use(
  (response) => {
    response.data = decodeDeep(response.data)
    return response
  },
  async (error) => {
    const original = error?.config

    // 401 from a protected endpoint (not the session-mint itself):
    // the token may have expired or been cleared by a previous
    // failure. Mint a fresh one and retry ONCE.
    if (
      error?.response?.status === 401
      && original
      && !original._skipAuth
      && !original._retried
    ) {
      original._retried = true
      setAuthToken(null)
      try {
        const fresh = await ensureSessionToken()
        if (fresh) {
          original.headers = original.headers || {}
          original.headers['Authorization'] = `Bearer ${fresh}`
          return api.request(original)
        }
      } catch {
        // Mint failed; fall through to normal error path.
      }
    }

    const userMessage = toUserMessage(error)
    error.userMessage = userMessage
    if (typeof console !== 'undefined') {
      console.error('API error:', error.message, '→', userMessage)
    }
    return Promise.reject(error)
  }
)

function toUserMessage(error) {
  // Pure message-mapping function: no side effects. Token clearing
  // and one-shot retry on 401 are handled in the response
  // interceptor above so toUserMessage can be reused outside
  // interceptor contexts without double-clearing state.

  // Prefer the backend's own message when present; the response
  // interceptor will already have handled 401 retry.
  const serverMessage = error?.response?.data?.message
  if (serverMessage && typeof serverMessage === 'string') {
    return serverMessage
  }

  if (!error?.response) {
    if (error?.code === 'ECONNABORTED' || /timeout/i.test(error?.message || '')) {
      return 'The request took too long. Please try again.'
    }
    return 'Unable to reach the AI service. Please check your connection and try again.'
  }

  if (error?.response?.status === 401) {
    return 'Your session has expired. Please refresh the page to continue.'
  }

  if (error.response.status >= 500) {
    return 'Something went wrong on our end. Please try again in a moment.'
  }

  if (error.response.status === 404) {
    return 'We couldn’t find what you were looking for.'
  }
  if (error.response.status === 403) {
    return 'You don’t have access to this resource.'
  }

  return 'We couldn’t complete that request. Please try again.'
}

export default api
export {
  toUserMessage,
  REQUEST_TIMEOUT_MS,
  getUserId,
  USER_ID_STORAGE_KEY,
  getAuthToken,
  setAuthToken,
  ensureSessionToken,
  // Backwards-compatible alias retained for any caller that still
  // imports the old name.
  ensureDevToken,
}
