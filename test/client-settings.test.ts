import { afterEach, describe, expect, it, vi } from 'vitest'
import { loadSettings, saveSettings, SETTINGS_URL } from '../src/client/settings.ts'

afterEach(() => {
  vi.unstubAllGlobals()
})

function response(body: unknown, ok = true): Response {
  return { ok, json: async () => body } as Response
}

describe('client settings transport', () => {
  it('reads the shared settings route without caching', async () => {
    const fetch = vi.fn().mockResolvedValue(response({ ok: true, fields: [] }))
    vi.stubGlobal('fetch', fetch)

    await expect(loadSettings()).resolves.toEqual({ ok: true, fields: [] })
    expect(fetch).toHaveBeenCalledWith(SETTINGS_URL, {
      signal: undefined,
      cache: 'no-store',
      headers: { accept: 'application/json' },
    })
  })

  it('writes only the changed values and reset keys to the shared route', async () => {
    const fetch = vi.fn().mockResolvedValue(response({ ok: true, fields: [] }))
    vi.stubGlobal('fetch', fetch)

    await expect(saveSettings({ recallLimit: 9 }, ['recallInstructions'], false))
      .resolves.toEqual({ ok: true, fields: [] })
    expect(fetch).toHaveBeenCalledWith(SETTINGS_URL, {
      method: 'PUT',
      cache: 'no-store',
      headers: { accept: 'application/json', 'content-type': 'application/json' },
      body: JSON.stringify({
        values: { recallLimit: 9 },
        reset: ['recallInstructions'],
        confirmWrite: false,
      }),
    })
  })
})
