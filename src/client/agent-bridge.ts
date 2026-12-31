/**
 * Shared host-service lookup for slot occupants.
 *
 * Slot components are rendered without props, so the plugin context is kept
 * here once by apply() and read lazily at click or render time. Services stay
 * optional: a host without one returns undefined instead of failing the panel.
 *
 * @module src/client/agent-bridge
 */

/** Set once by apply(); the panel renders before any hook could read props. */
let bridgeCtx: unknown = null

/** Remember the plugin context for optional host services. */
export function setBridgeContext(ctx: unknown): void {
  bridgeCtx = ctx
}

/** Drop the reference on dispose, so a reload cannot read a dead context. */
export function clearBridgeContext(): void {
  bridgeCtx = null
}

/** Read one optional service from the host context, or undefined. */
export function clientService<T>(name: string, ctx: unknown = bridgeCtx): T | undefined {
  if (!ctx) return undefined
  const client = ctx as { get?: (name: string) => unknown } & Record<string, unknown>
  try {
    return (client.get?.(name) ?? client[name]) as T | undefined
  } catch {
    return undefined
  }
}
