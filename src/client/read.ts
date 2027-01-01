export const READ_TIMEOUT_MS = 10_000

export class ReadTimeout extends Error {}

export async function readJson(url: string, parent?: AbortSignal): Promise<unknown> {
  parent?.throwIfAborted()
  const request = new AbortController()
  const cancel = () => request.abort()
  parent?.addEventListener('abort', cancel, { once: true })
  const timeout = setTimeout(() => request.abort(new ReadTimeout('读取超时')), READ_TIMEOUT_MS)
  try {
    const cancelled = new Promise<never>((_resolve, reject) => {
      request.signal.addEventListener('abort', () => reject(request.signal.reason), { once: true })
    })
    const reading = fetch(url, {
      method: 'GET', cache: 'no-store', headers: { Accept: 'application/json' }, signal: request.signal,
    }).then(response => {
      request.signal.throwIfAborted()
      if (!response.ok) throw new Error(`读取失败: HTTP ${response.status}`)
      return response.json()
    })
    return await Promise.race([reading, cancelled])
  } finally {
    clearTimeout(timeout)
    parent?.removeEventListener('abort', cancel)
  }
}
