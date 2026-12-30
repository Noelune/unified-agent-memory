import { afterEach, describe, expect, it, vi } from 'vitest'
import { defaultRecallDeps, makeRecallHandler, type PreStepPayload, type RecallTrace } from '../src/recall.ts'
import * as utils from '../src/utils.ts'

const response = '<memory-data>\n  - eligible control\n</memory-data>'
const prompt = 'synthetic topic for the local test'

function fixture() {
  const cfg = utils.resolveConfig({ vaultPath: process.cwd(), agentName: 'alpha', recall: 'always',
    catchupMode: 'write', recallInstructions: false })
  const search = vi.fn(async () => 'proposal')
  const recheck = vi.fn(async () => response)
  const receipt = vi.fn(async (_trace: RecallTrace, _stage: string) => true)
  const handler = makeRecallHandler(cfg, { producer: 'local', search, recheck, receipt, warn: vi.fn() })
  const turn = (overrides: Partial<PreStepPayload> = {}) => ({ step: 1, sessionId: 'session', requestId: 'same',
    messages: [{ role: 'user', content: [{ type: 'text', text: prompt }] }], ...overrides })
  return { cfg, search, recheck, receipt, handler, turn }
}

afterEach(() => vi.restoreAllMocks())

describe('automatic request observations', () => {
  it('correlates repeated callbacks without retaining the query or raw identities', async () => {
    const { handler, turn, receipt } = fixture()
    for (const agentId of ['alpha', 'alpha', 'beta']) await handler(turn({ agentId }))
    const traces = receipt.mock.calls.map(([trace]) => trace)
    expect(traces[0].requestId).toBe(traces[1].requestId)
    expect(traces[0].requestId).not.toBe(traces[2].requestId)
    expect(traces[0].agentId).not.toBe(traces[2].agentId)
    expect(traces[0].startedAt).toMatch(/Z$/)
    expect(JSON.stringify(traces)).not.toMatch(/synthetic|eligible control|alpha|session|same/)
  })

  it('ignores configuration skips, later steps, cancellation and check-only recording', async () => {
    const { cfg, handler, turn, receipt, search } = fixture()
    await handler(turn({ step: 2 }))
    await handler(turn({ signal: AbortSignal.abort() }))
    cfg.recall = 'off'
    await handler(turn())
    expect(search).not.toHaveBeenCalled()
    cfg.recall = 'always'
    cfg.catchupMode = 'check'
    await handler(turn())
    expect(receipt).not.toHaveBeenCalled()
  })

  it.each(['confirmed', 'rejected', 'unrelated', 'unsupported', 'ordinary-return', 'empty', 'frozen', 'failed'])(
    'accepts only a host receipt for the exact admitted message: %s', async mode => {
      const { handler, turn, receipt, recheck } = fixture()
      const payload = turn()
      if (mode === 'empty') recheck.mockResolvedValue('')
      if (mode === 'frozen') Object.freeze(payload.messages)
      const next = vi.fn(async () => {
        if (mode === 'failed') throw new Error('host unavailable')
        if (mode === 'unsupported') return undefined
        if (mode === 'ordinary-return') return { ok: true }
        const messageId = (payload.messages as { id: string }[])[0]?.id
        return { recallReceipt: { messageId: mode === 'unrelated' ? 'another' : messageId, injected: mode !== 'rejected' } }
      })
      const result = handler(payload, next)
      if (mode === 'failed') await expect(result).rejects.toThrow('host unavailable')
      else await result
      expect(next).toHaveBeenCalledOnce()
      expect(receipt).toHaveBeenCalledOnce()
      expect(receipt.mock.calls[0][1]).toBe(['empty', 'frozen'].includes(mode) ? 'blocked'
        : mode === 'failed' ? 'host_failed' : ['confirmed', 'rejected'].includes(mode) ? mode : 'offered')
    })

  it.each(['scopeId', 'agentId', 'requestId', 'sessionId', 'turnId'])(
    'ignores feedback for a mismatched %s even when the message matches', async field => {
      const { handler, turn, receipt } = fixture()
      const payload = turn()
      await handler(payload, async () => ({ recallReceipt: { messageId: (payload.messages as { id: string }[])[0].id,
        [field]: 'other', injected: true, adopted: true, injectedSources: ['knowledge'] } }))
      expect(receipt).toHaveBeenCalledWith(expect.anything(), 'offered', undefined)
    })

  it.each([true, false, 'yes', undefined])('only transfers explicit use and bounded injection categories: %s', async adopted => {
    const { handler, turn, receipt } = fixture()
    const payload = turn()
    await handler(payload, async () => ({ recallReceipt: { messageId: (payload.messages as { id: string }[])[0].id,
      injected: true, adopted, injectedSources: ['canonical', 'knowledge', 'canonical', 'unlisted/path'], clicks: 3 } }))
    expect(receipt).toHaveBeenCalledWith(expect.anything(), 'confirmed', {
      ...(typeof adopted === 'boolean' ? { adopted } : {}), injectedSources: ['canonical', 'knowledge'],
    })
  })

  it('keeps the original correlation through prepare, recheck and delayed delivery', async () => {
    const { cfg, turn } = fixture()
    const core = vi.spyOn(utils, 'runCore').mockImplementation(async (_cfg, args) => ({ ok: true,
      output: args.includes('prepare') ? JSON.stringify({ issued: Date.now(), observed: true,
        items: [['a'.repeat(64), 'b'.repeat(64)]] }) : args.includes('recheck') ? response : '' }))
    const handler = makeRecallHandler(cfg, defaultRecallDeps(cfg, 'local', vi.fn()))
    const payload = turn()
    await handler(payload, async () => ({ recallReceipt: { messageId: (payload.messages as { id: string }[])[0].id,
      injected: true, adopted: false, injectedSources: ['knowledge'] } }))
    expect(core).toHaveBeenCalledTimes(3)
    const metadata = core.mock.calls.map(call => call[2]?.env?.UNIFIED_MEMORY_RECALL_TRACE)
    expect(new Set(metadata).size).toBe(1)
    expect(metadata[0]).not.toContain(prompt)
    expect(core.mock.calls[2][1]).toEqual(['search', '--hybrid', '--recall', 'receipt', '--', 'confirmed'])
    expect(JSON.parse(core.mock.calls[2][2]?.env?.UNIFIED_MEMORY_RECALL_FEEDBACK ?? '')).toEqual({
      adopted: false, injectedSources: ['knowledge'],
    })
  })
})
