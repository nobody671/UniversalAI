const { spawn, execFileSync } = require('node:child_process')
const delay = require('node:timers/promises').setTimeout
const { once } = require('node:events')
const assert = require('node:assert/strict')
const net = require('node:net')
const path = require('node:path')
const electron = require('electron')

function alive(pid) {
  try { process.kill(pid, 0); return true } catch { return false }
}

const profile = 'trial-' + require('node:crypto').randomBytes(16).toString('hex')
async function cycle(mode) {
  const t = Date.now()
  const child = spawn(electron, [path.join(__dirname, 'window.cjs'), mode], {
    stdio: ['ignore', 'pipe', 'inherit'], env: {...process.env, TRIAL_PROFILE:profile}
  })
  const watchdog = setTimeout(() => child.kill(), ['live','direct','dual','fresh','memoryUI','memoryRestart','resumeUI','breakUI','recoverUI'].includes(mode) ? 250000 : 30000)
  const ended = once(child, 'exit')
  let info
  for await (const line of require('node:readline').createInterface({input: child.stdout})) {
    if (mode==='endurance' && line.startsWith('BEAT ')) watchdog.refresh()
    if (line.startsWith('ENDURANCE ')) console.log(line)
    if (line.startsWith('ESTIMATE ')) console.log(line)
    if (!line.startsWith('READY ')) continue
    info = JSON.parse(line.slice(6))
    console.log(mode, Date.now()-t, 'ms', info)
    if (['crash','breakUI'].includes(mode)) child.kill()
    if (mode === 'measure') {
      const ids = [...new Set([...info.electron, info.launcher, info.pid])].join(',')
      execFileSync('powershell.exe', ['-NoProfile', '-Command', `
        $ids = ${ids}
        $before = Get-Process -Id $ids
        $cpu = ($before | Measure-Object CPU -Sum).Sum
        $clock = [Diagnostics.Stopwatch]::StartNew()
        Start-Sleep -Seconds 5
        $after = Get-Process -Id $ids
        $after | Select-Object Name,Id,WorkingSet64,PrivateMemorySize64 | Format-Table
        "CPU % " + ((($after | Measure-Object CPU -Sum).Sum - $cpu)*100/$clock.Elapsed.TotalSeconds/[Environment]::ProcessorCount)
        "WS MiB " + (($after | Measure-Object WorkingSet64 -Sum).Sum/1MB)
        "Private MiB " + (($after | Measure-Object PrivateMemorySize64 -Sum).Sum/1MB)
        # GPU statistics come from the core's bounded resource probe.
      `], {stdio:'inherit'})
    }
  }
  const [code] = await ended
  clearTimeout(watchdog)
  assert.ok(info)
  if (!['crash','breakUI'].includes(mode)) assert.equal(code, 0)
  const ids = [info.pid, info.launcher, ...info.electron]
  for (let n=0; n<60 && ids.some(alive); n++) await delay(100)
  assert.deepEqual(ids.filter(alive), [])
  const s = net.connect(info.port, '127.0.0.1')
  await assert.rejects(once(s, 'connect'), { code:'ECONNREFUSED' })
  console.log('PASS', mode)
}

async function main() {
  const modes = process.argv.slice(2)
  for (const mode of modes.length ? modes : [...Array(10).fill('normal'), 'measure', 'backend', 'renderer', 'crash', 'offline', 'manual', 'overlap','library','resources']) await cycle(mode)
}
main().catch(e => { console.error(e); process.exitCode = 1 })
