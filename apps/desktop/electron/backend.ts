import { spawn } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { request } from 'node:http'
import { join } from 'node:path'

export const origin = 'app://universalai'
const cwd = join(__dirname, '../../../backend')

function probe(port: number, token: string): Promise<boolean> {
  return new Promise(resolve => {
    const req = request({
      host: '127.0.0.1', port, path: '/v1/health', agent: false,
      headers: { Origin: origin, Authorization: 'Bearer ' + token }
    }, res => {
      let body = ''
      res.on('data', chunk => {
        body += chunk
        if (body.length > 512) res.destroy()
      })
      res.on('error', () => resolve(false))
      res.on('end', () => {
        try { resolve(res.statusCode === 200 && JSON.parse(body).status === 'ok') }
        catch { resolve(false) }
      })
    })
    const timer = setTimeout(() => req.destroy(), 1000)
    req.on('close', () => clearTimeout(timer))
    req.on('error', () => resolve(false))
    req.end()
  })
}

export function start(python = join(cwd, '.venv/Scripts/python.exe'), deadline = 10000) {
  const token = randomBytes(32).toString('hex')
  const child = spawn(python, ['-I', '-B', 'main.py'], {
    cwd, windowsHide: true, env: { SystemRoot: process.env.SystemRoot },
    stdio: ['pipe', 'pipe', 'ignore']
  })
  let state = 'starting'
  let port = 0
  let pid = 0
  let pending: Promise<string> | undefined
  const exited = new Promise<void>(resolve => {
    child.once('close', () => {
      clearTimeout(timer)
      if (state !== 'timeout' && state !== 'missing') state = 'offline'
      resolve()
    })
  })
  child.once('error', () => { state = 'missing' })
  child.stdin.on('error', () => child.stdin.destroy())
  child.stdin.write(token + '\n')
  const timer = setTimeout(() => {
    state = 'timeout'
    child.stdin.destroy()
  }, deadline)
  let buffer = ''
  child.stdout.on('data', data => {
    if (state !== 'starting' || port) return
    buffer += data
    const match = /^(\d+) (\d+)\r?\n$/.exec(buffer)
    if (match && Number(match[1]) <= 65535) {
      port = Number(match[1])
      pid = Number(match[2])
    }
  })
  function check(): Promise<string> {
    if (!port || !['starting', 'online', 'error'].includes(state)) return Promise.resolve(state)
    return pending ??= probe(port, token).then(ok => {
      if (['starting', 'online', 'error'].includes(state)) {
        if (ok) { clearTimeout(timer); state = 'online' }
        else if (state !== 'starting') state = 'error'
      }
      return state
    }).finally(() => { pending = undefined })
  }
  return {
    check, exited, launcher: child.pid, get pid() { return pid }, get port() { return port },
    async stop() {
      clearTimeout(timer)
      state = 'stopping'
      child.stdin.end()
      const limit = setTimeout(() => child.kill(), 4500)
      await exited
      clearTimeout(limit)
    }
  }
}
