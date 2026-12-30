import { afterEach, describe, expect, it, vi } from 'vitest'
import { defaultRecallDeps, makeRecallHandler, RECALL_FORM } from '../src/recall.ts'
import * as utils from '../src/utils.ts'

const fixed = new Date('2026-12-28T12:00:00Z')
const hit = '<memory-data>\n  - eligible control\n</memory-data>'

function turn() {
  vi.useFakeTimers().setSystemTime(fixed)
  const cfg = utils.resolveConfig({ vaultPath: '/example/first', recall: 'always', recallInstructions: false })
  const warn = vi.fn()
  const deps = defaultRecallDeps(cfg, 'local', warn)
  const messages = [{ role: 'user', content: [{ type: 'text', text: 'recall my preferences' }] }]
  const received = vi.fn(() => JSON.stringify(messages))
  const run = () => makeRecallHandler(cfg, deps)({ step: 1, messages }, received)
  const proposal = JSON.stringify({ issued: Date.now(), items: [['a'.repeat(64), 'b'.repeat(64)]] })
  return { cfg, deps, proposal, received, run, warn }
}

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('automatic recall at host delivery', () => {
  it('delivers only the freshly rechecked subset', async () => {
    const { run, proposal } = turn()
    const core = vi.spyOn(utils, 'runCore')
      .mockResolvedValueOnce({ ok: true, output: proposal })
      .mockResolvedValueOnce({ ok: true, output: hit })
    const delivered = await run()
    expect(core.mock.calls[0][1]).toContain('prepare')
    expect(core.mock.calls[1][1]).toEqual(['search', '--hybrid', '--recall', 'recheck', '--', proposal])
    expect(delivered).toContain(RECALL_FORM)
    expect(delivered).toContain('eligible control')
    expect(delivered).not.toContain('aaaaaaa')
  })

  it.each(['expired', 'vault', 'damaged', 'manual', 'bypass', 'late', 'switched'])('blocks %s results before next', async mode => {
    const { cfg, deps, proposal, run, warn, received } = turn()
    deps.search = async () => {
      if (mode === 'manual') return hit
      if (mode === 'vault') cfg.vaultPath = '/example/second'
      if (mode === 'expired') return JSON.stringify({ ...JSON.parse(proposal), issued: Date.now() - cfg.recallTimeoutMs })
      return proposal
    }
    if (mode === 'bypass') delete deps.recheck
    const core = vi.spyOn(utils, 'runCore').mockImplementation(async () => {
      if (mode === 'late') vi.advanceTimersByTime(cfg.recallTimeoutMs)
      if (mode === 'switched') cfg.vaultPath = '/example/second'
      return { ok: mode !== 'damaged', output: hit }
    })
    expect(await run()).not.toContain('eligible control')
    expect(received).toHaveBeenCalledOnce()
    expect(warn).toHaveBeenCalled()
    expect(core).toHaveBeenCalledTimes(['damaged', 'late', 'switched'].includes(mode) ? 1 : 0)
  })
})
