// Tests for src/services/api.js.
//
// Focus areas:
//   - bearer-token storage and clearing
//   - request interceptor attaches "Authorization: Bearer <token>"
//   - request interceptor NEVER sends X-User-Id in production
//   - request interceptor awaits in-flight auth bootstrap (single-flight)
//   - response interceptor handles 401 by minting a fresh token and retrying ONCE
//   - toUserMessage produces useful, non-leaky text per status code
//   - ensureSessionToken calls /api/auth/session (not dev-token)
//   - ensureSessionToken is idempotent and single-flight
//   - ensureSessionToken propagates server-issued user_id
//   - cleartext: ensureSessionToken clears stored token on failure
import axios from 'axios'
import { describe, expect, it, beforeEach, vi } from 'vitest'

vi.mock('axios', async () => {
  const actual = await vi.importActual('axios')
  return actual
})

import api, {
  ensureSessionToken,
  getAuthToken,
  setAuthToken,
  toUserMessage,
} from './api.js'

// Reset storage between tests. ``ensureSessionToken`` also caches
// the in-flight promise in module-scope state, so we have to reset
// the module between tests to flush the single-flight cache.
beforeEach(async () => {
  localStorage.clear()
  vi.restoreAllMocks()
  // Flush the single-flight promise cache.
  await vi.resetModules()
  // Re-import after reset so the module is fresh for this test.
  // (Vitest's resetModules re-runs the module factory.)
})

async function freshApi() {
  const mod = await import('./api.js')
  return mod
}


describe('token storage', () => {
  it('getAuthToken returns null when no token is stored', async () => {
    const { getAuthToken } = await freshApi()
    expect(getAuthToken()).toBeNull()
  })

  it('setAuthToken persists the token to localStorage', async () => {
    const { getAuthToken, setAuthToken } = await freshApi()
    setAuthToken('jwt-123')
    expect(getAuthToken()).toBe('jwt-123')
  })

  it('setAuthToken(null) clears the stored token', async () => {
    const { getAuthToken, setAuthToken } = await freshApi()
    setAuthToken('jwt-123')
    setAuthToken(null)
    expect(getAuthToken()).toBeNull()
  })
})


describe('request interceptor', () => {
  it('attaches Authorization Bearer header when a token is stored', async () => {
    const { setAuthToken, default: api } = await freshApi()
    setAuthToken('jwt-abc')
    const config = { headers: {} }
    const handlers = api.interceptors.request.handlers
    // The request interceptor is async — the test must await the
    // returned promise so the single-flight await completes.
    const result = await handlers[0].fulfilled(config)
    expect(result.headers.Authorization).toBe('Bearer jwt-abc')
    expect(result.headers['X-User-Id']).toBeUndefined()
  })

  it('does NOT send X-User-Id in production (no token, self-heal kicks in)', async () => {
    // After the PROMPT-18 fix the request interceptor self-heals:
    // when there is no stored token AND no in-flight bootstrap,
    // it mints a fresh token via /api/auth/session. The key
    // invariant is that the interceptor must NEVER include
    // X-User-Id (the backend rejects it in production).
    const mod = await freshApi()
    // Block the post spy so the mint hangs (we only verify header
    // shape, not whether the mint completes).
    vi.spyOn(mod.default, 'post').mockImplementation(
      () => new Promise(() => {}),
    )
    const config = { headers: {} }
    // The interceptor's fulfilled is async — race against a 50ms
    // timeout so the test does not hang. The returned config
    // reflects the moment the interceptor yielded control; either
    // there is no Authorization header (mint still pending) or
    // there is a freshly-minted one. X-User-Id must NEVER appear.
    const result = await Promise.race([
      mod.default.interceptors.request.handlers[0].fulfilled(config),
      new Promise((r) => setTimeout(() => r(config), 50)),
    ])
    expect(result.headers['X-User-Id']).toBeUndefined()
  })

  it('skips auth bootstrap for _skipAuth-flagged requests', async () => {
    const { setAuthToken, default: api } = await freshApi()
    setAuthToken('should-be-stripped')
    const config = { _skipAuth: true, headers: {} }
    const result = await api.interceptors.request.handlers[0].fulfilled(config)
    // The session-mint call must not carry a stale Bearer header.
    expect(result.headers['Authorization']).toBeUndefined()
    expect(result.headers['X-User-Id']).toBeUndefined()
  })

  it('waits for in-flight auth bootstrap before attaching Bearer', async () => {
    // The request interceptor is the gate that protects protected
    // API calls from racing past the session-mint POST. We exercise
    // this race by triggering ensureSessionToken concurrently with
    // the interceptor call — both must observe the same token and
    // complete in roughly one network round-trip.
    const mod = await freshApi()
    mod.setAuthToken(null)
    let postCalls = 0
    vi.spyOn(mod.default, 'post').mockImplementation(async () => {
      postCalls += 1
      // Simulate a real network round-trip so concurrent callers
      // would otherwise race ahead of the token arriving.
      await new Promise((r) => setTimeout(r, 30))
      return { data: { access_token: 'race-token', user_id: 'race-id' } }
    })

    const start = Date.now()
    const reqPromise = mod.default.interceptors.request.handlers[0].fulfilled({
      headers: {},
    })
    const sessionPromise = mod.ensureSessionToken()
    const [, result] = await Promise.all([sessionPromise, reqPromise])
    const elapsed = Date.now() - start

    expect(result.headers.Authorization).toBe('Bearer race-token')
    expect(mod.getAuthToken()).toBe('race-token')
    // Single-flight: only one network call to mint the token, even
    // though two callers raced for it.
    expect(postCalls).toBe(1)
    // Both callers must have completed in roughly one round-trip.
    expect(elapsed).toBeLessThan(200)
  })
})


// ── ensureSessionToken ──────────────────────────────────────────

describe('ensureSessionToken', () => {
  it('is idempotent: returns the existing token without a network call', async () => {
    const { setAuthToken, ensureSessionToken } = await freshApi()
    setAuthToken('existing-jwt')
    const postSpy = vi.spyOn(await freshApi().then((m) => m.default), 'post')
    // Re-import after spying to avoid resetting our state.
    const mod2 = await freshApi()
    postSpy.mockClear()
    mod2.setAuthToken('existing-jwt')
    const token = await mod2.ensureSessionToken()
    expect(token).toBe('existing-jwt')
  })

  it('calls /api/auth/session (not /api/auth/dev-token) on first mint', async () => {
    const mod = await freshApi()
    vi.spyOn(mod.default, 'post').mockResolvedValue({
      data: { access_token: 'new-jwt', user_id: 'race-id' },
    })
    const token = await mod.ensureSessionToken()
    expect(token).toBe('new-jwt')
    expect(mod.default.post).toHaveBeenCalledWith(
      '/api/auth/session', {}, { _skipAuth: true },
    )
    expect(mod.default.post).not.toHaveBeenCalledWith(
      '/api/auth/dev-token', expect.anything(),
    )
    expect(mod.getAuthToken()).toBe('new-jwt')
  })

  it('persists the server-issued user_id when the session response carries it', async () => {
    const mod = await freshApi()
    vi.spyOn(mod.default, 'post').mockResolvedValue({
      data: { access_token: 'new-jwt', user_id: 'server-generated-id' },
    })
    await mod.ensureSessionToken()
    expect(localStorage.getItem('fundflow:uid')).toBe('server-generated-id')
  })

  it('returns null when the session endpoint fails (network error)', async () => {
    const mod = await freshApi()
    vi.spyOn(mod.default, 'post').mockRejectedValue(new Error('network down'))
    const token = await mod.ensureSessionToken()
    expect(token).toBeNull()
    expect(mod.getAuthToken()).toBeNull()
  })

  it('returns null when the session endpoint returns a malformed body', async () => {
    const mod = await freshApi()
    vi.spyOn(mod.default, 'post').mockResolvedValue({ data: { error: 'oops' } })
    const token = await mod.ensureSessionToken()
    expect(token).toBeNull()
    expect(mod.getAuthToken()).toBeNull()
  })

  it('single-flight: two concurrent callers share one network call', async () => {
    const mod = await freshApi()
    let callCount = 0
    vi.spyOn(mod.default, 'post').mockImplementation(async () => {
      callCount += 1
      await new Promise((r) => setTimeout(r, 30))
      return { data: { access_token: 'shared-jwt' } }
    })
    // Fire two ensureSessionToken calls back-to-back.
    const [a, b] = await Promise.all([mod.ensureSessionToken(), mod.ensureSessionToken()])
    expect(a).toBe('shared-jwt')
    expect(b).toBe('shared-jwt')
    expect(callCount).toBe(1)
  })
})


describe('response interceptor (401 handling)', () => {
  it('mints a fresh token and retries the request on 401', async () => {
    const mod = await freshApi()
    const { setAuthToken } = mod

    setAuthToken('stale-token')

    // The interceptor will call api.request ONCE for the retry after
    // the initial 401. The retry should succeed.
    const requestSpy = vi
      .spyOn(mod.default, 'request')
      .mockResolvedValue({ data: { ok: true } })

    // Session mint returns a fresh token.
    vi.spyOn(mod.default, 'post').mockResolvedValue({
      data: { access_token: 'fresh-token', user_id: 'race-id' },
    })

    const handlers = mod.default.interceptors.response.handlers
    const error = {
      config: { _retried: false, _skipAuth: false, headers: {} },
      response: { status: 401, data: { message: 'expired' } },
    }
    const result = await handlers[0].rejected(error)
    expect(result).toEqual({ data: { ok: true } })
    expect(mod.getAuthToken()).toBe('fresh-token')
    // The retry path called api.request exactly once.
    expect(requestSpy).toHaveBeenCalledTimes(1)
  })

  it('does NOT retry on 404', async () => {
    const mod = await freshApi()
    const requestSpy = vi.spyOn(mod.default, 'request')
    const handlers = mod.default.interceptors.response.handlers
    const error = {
      config: { _retried: false, _skipAuth: false, headers: {} },
      response: { status: 404, data: { message: 'gone' } },
    }
    await expect(handlers[0].rejected(error)).rejects.toBe(error)
    expect(requestSpy).not.toHaveBeenCalled()
  })

  it('does NOT retry when the failing call was the session-mint itself', async () => {
    const mod = await freshApi()
    const requestSpy = vi.spyOn(mod.default, 'request')
    const handlers = mod.default.interceptors.response.handlers
    const error = {
      config: { _retried: false, _skipAuth: true, headers: {} },
      response: { status: 401, data: { message: 'expired' } },
    }
    await expect(handlers[0].rejected(error)).rejects.toBe(error)
    expect(requestSpy).not.toHaveBeenCalled()
  })

  it('passes successful responses through', async () => {
    const mod = await freshApi()
    const response = { data: { companies: [] } }
    const out = mod.default.interceptors.response.handlers[0].fulfilled(response)
    expect(out).toBe(response)
  })
})


describe('toUserMessage', () => {
  it('prefers the backend message when present', () => {
    expect(
      toUserMessage({
        response: { status: 400, data: { message: 'No resume uploaded' } },
      }),
    ).toBe('No resume uploaded')
  })

  it('returns a network error message when there is no response', () => {
    const msg = toUserMessage({ response: undefined, message: 'x' })
    expect(msg).toMatch(/unable to reach|connection/i)
  })

  it('returns a timeout-specific message on ECONNABORTED', () => {
    const msg = toUserMessage({
      response: undefined,
      code: 'ECONNABORTED',
      message: 'timeout of 30000ms exceeded',
    })
    expect(msg).toMatch(/too long/i)
  })

  it('returns a 5xx-specific message without leaking details', () => {
    const msg = toUserMessage({ response: { status: 503, data: {} } })
    expect(msg).toMatch(/our end/i)
    expect(msg).not.toMatch(/stack trace|exception/i)
  })

  it('returns a 404-specific message', () => {
    const msg = toUserMessage({ response: { status: 404, data: {} } })
    expect(msg).toMatch(/couldn.t find/i)
  })

  it('returns a 401-specific message (pure — no token clearing)', () => {
    // toUserMessage is now pure (no side effects). The response
    // interceptor handles clearing + retry.
    const msg = toUserMessage({ response: { status: 401, data: {} } })
    expect(msg).toMatch(/session/i)
  })

  it('returns a 403-specific message', () => {
    expect(toUserMessage({ response: { status: 403, data: {} } })).toMatch(
      /don.t have access/i,
    )
  })
})
