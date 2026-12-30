/**
 * Shared HTTP plumbing for the admin routes.
 *
 * The baseline rules live here once so no route can be written without them:
 * only the loopback interface may call, only an allow-listed method is
 * accepted, the `Host` header must name this machine (the DNS-rebinding fence,
 * applied to reads as well — they return vault paths), and nothing is ever
 * cached: a cached panel reading is a stale panel reading. The mutating routes
 * add a CSRF layer on top (`guardWrite`).
 */

export interface RouteReq {
  socket?: { remoteAddress?: string }
  method?: string
  url?: string
  headers?: Record<string, string | string[] | undefined>
  on?: (ev: string, cb: (chunk?: unknown) => void) => void
}

export interface RouteRes {
  writeHead: (code: number, headers: Record<string, string>) => void
  end: (body?: string) => void
}

/**
 * Response headers for every JSON answer this plugin produces.
 *
 * Module-private: every writer lives in this file (`guard`, `guardWrite`,
 * `sendJson`), and nothing else — tests included — imports it. Kept unexported
 * so the header policy has exactly one home; export it if a second producer
 * ever appears.
 */
const JSON_HEADERS: Record<string, string> = {
  'content-type': 'application/json; charset=utf-8',
  'cache-control': 'no-store',
}

const LOOPBACK = new Set(['127.0.0.1', '::1', '::ffff:127.0.0.1'])

/**
 * True when the caller is on this machine.
 *
 * An absent address is treated as NOT loopback: the payload carries local
 * filesystem paths, so failing closed is the only safe default when the
 * socket cannot tell us who is there.
 */
export function isLoopback(remote: string | undefined): boolean {
  return remote !== undefined && LOOPBACK.has(remote)
}

/**
 * True when a `Host` header names this machine.
 *
 * This is the DNS-rebinding fence, and it is the *only* one that works: rebinding
 * makes the attacker's page and the target look same-origin, so both `Origin` and
 * `Host` read `evil.com` and any "is Origin equal to Host" compare is satisfied.
 * What the attacker cannot do is make the browser send a Host that is *us* while
 * talking to their own name — so the Host value itself is the signal.
 *
 * Accepts `127.0.0.1`, `localhost` and `[::1]`, with or without a port, in any
 * case; anything else — including a name that merely *contains* a loopback
 * spelling (`127.0.0.1.evil.com`, `localhost.evil.com`) — is rejected. A missing
 * or empty Host is not loopback: a real local browser request always carries one,
 * so failing closed costs nothing and keeps a hand-rolled client from opting out.
 */
export function isLoopbackHost(host: string | undefined): boolean {
  if (!host) return false
  const value = host.trim().toLowerCase()
  // `[::1]:3081` -> `[::1]`; `127.0.0.1:3081` -> `127.0.0.1`. Only a trailing
  // `:port` is stripped, so `[::1]` keeps the brackets that make it unambiguous.
  const name = /^(\[[^\]]*\])(?::\d+)?$/.test(value)
    ? value.slice(0, value.indexOf(']') + 1)
    : value.replace(/:\d+$/, '')
  return name === '127.0.0.1' || name === 'localhost' || name === '[::1]'
}

/**
 * Apply the shared baseline. Returns false when the request was already
 * answered (403 or 405); the caller must then return without writing more.
 *
 * Three gates, and the `Host` one used to live in `guardWrite` only — which
 * left every READ route open to DNS rebinding. That was a real hole, not a
 * theoretical one: `/status`, `/preview`, `/doc` and `/search` hand back vault
 * paths and memory content, so a hostile page that rebinds its own name to
 * 127.0.0.1 could read the whole store from a browser tab. The old comment
 * claimed reads kept `guard` alone so a local `curl` would keep working, but
 * that reasoning is wrong: `isLoopbackHost` only rejects a *foreign* Host, and
 * curl to `http://127.0.0.1:3081/status` sends `Host: 127.0.0.1:3081`. The
 * fence costs local tooling nothing.
 *
 * The CSRF layer (Origin / Sec-Fetch-Site / Referer) stays write-only and is
 * not part of this function: a read has nothing to forge, and requiring an
 * Origin would only add a way to break local callers.
 *
 * Order: loopback, then method, then Host. Method comes before Host so a
 * caller that used the wrong verb still gets the accurate 405 instead of a
 * confusing 403 — it reveals nothing the caller did not already send.
 */
export function guard(req: RouteReq, res: RouteRes, allowed: readonly string[]): boolean {
  if (!isLoopback(req.socket?.remoteAddress)) {
    res.writeHead(403, JSON_HEADERS)
    res.end('{"ok":false,"error":"forbidden: loopback-only"}')
    return false
  }
  const method = req.method ?? 'GET'
  if (!allowed.includes(method)) {
    res.writeHead(405, JSON_HEADERS)
    res.end('{"ok":false,"error":"method not allowed"}')
    return false
  }
  if (!isLoopbackHost(headerValue(req, 'host'))) {
    res.writeHead(403, JSON_HEADERS)
    res.end('{"ok":false,"error":"forbidden: non-local host"}')
    return false
  }
  return true
}

/**
 * Same-origin extraction for one header value, or null when it is unusable.
 *
 * Used for `Origin` and `Referer` alike: both are `scheme://host[:port]/...`, so
 * the same parse answers both. A *malformed* value yields null, which the caller
 * treats as a rejection — fail-closed, because an attacker fully controls the
 * bytes of both headers and a parse failure is their best way to slip past.
 *
 * Two defences, and the order matters:
 *
 *   1. A backslash anywhere in the value is rejected outright. WHATWG `URL`
 *      folds `\` to `/` under http(s), so `http://127.0.0.1:3081\.evil.com`
 *      parses to host `127.0.0.1:3081` — an authority it does not name — and a
 *      same-origin compare against a loopback `Host` then succeeds. A browser
 *      cannot send that value (`\` is normalised before the origin is computed
 *      and `Origin` is a forbidden header), but a hand-rolled HTTP client can,
 *      so the parse is not allowed to launder it.
 *   2. Everything else goes through `new URL` and a `try`/`catch`. There is
 *      deliberately no regex prefilter in front: an earlier
 *      `^[a-z][a-z0-9+.-]*:\/\/([^/?#]+)` admitted `\` and so was the only
 *      fail-OPEN step in an otherwise fail-closed function, while providing no
 *      safety the `try`/`catch` does not already give (anything the regex
 *      rejects, `new URL` rejects too).
 */
export function originHost(value: string): string | null {
  const raw = value.trim()
  // A `\` is never valid in a serialized origin or referer authority; refuse it
  // rather than let `URL` rewrite it into a `/` path separator.
  if (raw.includes('\\')) return null
  try {
    return new URL(raw).host.toLowerCase()
  } catch {
    return null
  }
}

/** The first value when a header arrives duplicated; Node may hand over an array. */
function headerValue(req: RouteReq, name: string): string | undefined {
  const raw = req.headers?.[name]
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' && value !== '' ? value : undefined
}

/**
 * `guard` plus a cross-site check, for the mutating routes.
 *
 * Why the extra check exists: our routes are registered `kind: 'exact'` and the
 * host's `match()` consults the exact table *before* its `/api` prefix, so an
 * exact route never reaches the host's own Host-fence + cookie auth. A hostile
 * page therefore reaches this handler with `remoteAddress` still `127.0.0.1`,
 * which the loopback check waves through — that check was never a CSRF defence.
 *
 * The rebinding fence itself lives in `guard` now, because reads need it too
 * (they return vault paths and memory content). What stays here is the second,
 * *different* attack:
 *
 *   - **DNS rebinding** is stopped by `isLoopbackHost`, i.e. by `guard`. After
 *     the attacker's DNS answer flips to 127.0.0.1 the page and the target look
 *     same-origin, so the browser sends `Origin: http://evil.com` *and*
 *     `Host: evil.com` — an "is Origin equal to Host" compare is satisfied and
 *     would wave it through. (An earlier revision did exactly that and claimed
 *     rebinding solved; a probe showed `Origin=evil.com, Host=evil.com`
 *     allowed.) Rebinding cannot fake a loopback `Host`, so that is the fence.
 *   - **CSRF** needs the Origin/Sec-Fetch-Site/Referer layer below, because its
 *     `Host` is genuinely `127.0.0.1:3081` and the rebinding fence passes it.
 *
 * Decision order (fail-closed throughout):
 *
 *   1. `guard` has already required a loopback caller, an allowed method and a
 *      loopback `Host`.
 *   2. `Origin` present -> must be same-origin with the request's own Host.
 *      Cross-site or unparseable is a 403.
 *   3. No `Origin` -> `Sec-Fetch-Site`. `same-origin` / `none` pass; everything
 *      else (`cross-site`, `same-site`) is a 403.
 *   4. Neither present -> allowed. This is the deliberate carve-out: no browser
 *      has sent either header, so the caller is a local CLI (curl, another
 *      agent) and refusing would break the documented read/write tooling. It is
 *      still gated on rules 1–2, so it is "a local CLI talking to a local Host",
 *      never a blanket pass. `ponytail:` the ceiling is exactly that — a minimal
 *      hand-rolled HTTP client that sends a loopback Host and neither header is
 *      indistinguishable from curl and gets through. Closing it needs a shared
 *      secret between plugin and browser client, which the CLI path cannot
 *      supply.
 *   5. `Referer` is consulted only when `Origin` is absent: present and
 *      off-host is a 403 (a supplement, never the sole basis for admission).
 */
export function guardWrite(req: RouteReq, res: RouteRes, allowed: readonly string[] = ['POST']): boolean {
  if (!guard(req, res, allowed)) return false

  const deny = () => {
    res.writeHead(403, JSON_HEADERS)
    res.end('{"ok":false,"error":"forbidden: cross-site write"}')
    return false
  }

  // Safe to assert: `guard` already answered anything without a loopback Host.
  const local = headerValue(req, 'host')!.toLowerCase()

  const origin = headerValue(req, 'origin')
  if (origin !== undefined) {
    const from = originHost(origin)
    return from !== null && from === local ? true : deny()
  }

  const site = headerValue(req, 'sec-fetch-site')?.toLowerCase()
  if (site !== undefined) return site === 'same-origin' || site === 'none' ? true : deny()

  const referer = headerValue(req, 'referer')
  if (referer !== undefined) {
    const from = originHost(referer)
    if (from === null || from !== local) return deny()
  }

  // No Origin, no Sec-Fetch-Site (and no usable Referer): local non-browser
  // client, already proven to be addressing a loopback Host. Fail-open here, by
  // explicit product decision — see the ceiling note.
  return true
}

/**
 * Serialise and send. A payload that cannot serialise (circular reference,
 * BigInt, a throwing `toJSON`) degrades to a 500, never a hang.
 *
 * Serialisation MUST happen before the first `writeHead`: once a status line is
 * on the wire the headers are committed, so a late `writeHead(500)` in the
 * catch block would throw `ERR_HTTP_HEADERS_SENT` and leave the client with no
 * response at all — and a status already sent as 2xx cannot be taken back.
 */
export function sendJson(res: RouteRes, code: number, body: unknown, headers?: Record<string, string>): void {
  let text: string
  try {
    text = JSON.stringify(body)
  } catch {
    res.writeHead(500, JSON_HEADERS)
    res.end('{"ok":false,"error":"internal error"}')
    return
  }
  res.writeHead(code, headers ? { ...headers, ...JSON_HEADERS } : JSON_HEADERS)
  res.end(text)
}

/** One decoded query parameter, or null when absent, empty or undecodable. */
export function queryParam(url: string | undefined, key: string): string | null {
  if (!url) return null
  const q = url.indexOf('?')
  if (q < 0) return null
  for (const pair of url.slice(q + 1).split('&')) {
    const eq = pair.indexOf('=')
    if (eq < 0) continue
    try {
      if (decodeURIComponent(pair.slice(0, eq)) !== key) continue
      const value = decodeURIComponent(pair.slice(eq + 1))
      return value === '' ? null : value
    } catch {
      // A malformed escape (`?a=%`, `?a=%zz`) is caller-supplied garbage, not a
      // server fault: treat it as absent instead of throwing into the handler.
      continue
    }
  }
  return null
}

/** Cap on an accepted request body: these are one short filename. */
const MAX_BODY = 2048

/**
 * Read a request body, refusing anything oversized.
 *
 * The cap is counted in **bytes**, not UTF-16 code units: a CJK body is up to
 * three bytes per character, so a `.length` check would let 2–3× the intended
 * payload through. Chunks arrive as Buffer under Node's HTTP server, but the
 * `RouteReq.on` contract also admits a pre-decoded string, so each chunk is
 * normalised before measuring.
 */
export function readBody(req: RouteReq, limit: number = MAX_BODY): Promise<string> {
  return new Promise((resolve, reject) => {
    if (typeof req.on !== 'function') {
      resolve('')
      return
    }
    let data = ''
    let bytes = 0
    let settled = false
    req.on('data', (chunk) => {
      if (settled) return
      const text = String(chunk ?? '')
      data += text
      bytes += Buffer.byteLength(text)
      if (bytes > limit) {
        settled = true
        reject(new Error('body too large'))
      }
    })
    req.on('end', () => {
      if (settled) return
      settled = true
      resolve(data)
    })
    req.on('error', (err) => {
      if (settled) return
      settled = true
      reject(err)
    })
  })
}
