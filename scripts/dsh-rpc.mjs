// Tiny local test client for an isolated DSH web instance. It exchanges the
// launch token from the instance's startup log for an API cookie, then calls
// the same /api Remote endpoints the Web UI uses. Secrets stay in memory.
import fs from 'node:fs'
import { randomUUID } from 'node:crypto'

export function parseLaunch (logFile) {
  const text = fs.readFileSync(logFile, 'utf8')
  const match = /(http:\/\/127\.0\.0\.1:\d+)\/\?token=([^\s]+)/.exec(text)
  if (!match) throw new Error('DSH web launch URL not found in log')
  return { origin: match[1], token: match[2] }
}

export async function apiSession (logFile) {
  const { origin, token } = parseLaunch(logFile)
  const connect = await fetch(`${origin}/connect?token=${encodeURIComponent(token)}&interactions=none`, { redirect: 'manual' })
  const setCookies = typeof connect.headers.getSetCookie === 'function'
    ? connect.headers.getSetCookie()
    : [connect.headers.get('set-cookie')].filter(Boolean)
  if (connect.status !== 302 && connect.status !== 303) throw new Error(`/connect returned ${connect.status}`)
  if (setCookies.length === 0) throw new Error('/connect returned no Set-Cookie')
  const cookie = setCookies.map(c => c.split(';', 1)[0]).join('; ')

  async function rpc (endpoint, args = {}) {
    const rpcId = randomUUID()
    const res = await fetch(`${origin}/api/${endpoint}`, {
      method: 'POST',
      headers: { 'content-type': 'application/json', cookie, origin },
      body: JSON.stringify({ type: 'client-request', rpcId, method: endpoint, payload: { args } }),
    })
    const text = await res.text()
    if (!res.ok) throw new Error(`RPC ${endpoint} HTTP ${res.status}: ${text.slice(0, 500)}`)
    let full
    try { full = JSON.parse(text) } catch { throw new Error(`RPC ${endpoint} non-JSON: ${text.slice(0, 300)}`) }
    if (full?.type !== 'server-response' || full?.rpcId !== rpcId) throw new Error(`RPC ${endpoint} envelope mismatch`)
    if (!full.result?.ok) {
      const e = new Error(`RPC ${endpoint} failed: ${JSON.stringify(full.result?.error ?? full.result).slice(0, 1500)}`)
      e.remote = full.result?.error
      throw e
    }
    return full.result.value
  }

  return { origin, rpc, cookie }
}
