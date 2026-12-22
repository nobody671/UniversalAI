// Separate entry point. Production IPC exposes no test controls.
const { app, session } = require('electron')
const mode = process.argv.at(-1)
if (mode === 'offline') {
  app.commandLine.appendSwitch('host-resolver-rules', 'MAP * ~NOTFOUND')
  app.whenReady().then(() => session.fromPartition('local').enableNetworkEmulation({ offline: true }))
}
const { ready } = require('../dist/main')
const delay = require('node:timers/promises').setTimeout
const assert = require('node:assert/strict')

async function run() {
  const { window, service } = await ready
  if (mode === 'offline') {
    const client = window.webContents.debugger
    client.attach()
    await client.sendCommand('Network.enable')
    await client.sendCommand('Network.emulateNetworkConditions', {
      offline: true, latency: 0, downloadThroughput: 0, uploadThroughput: 0
    })
    await window.loadURL('app://universalai/index.html')
  }
  const js = code => window.webContents.executeJavaScript(code)
  async function waitFor(state) {
    for (let i = 0; i < 130; i++) {
      if (await js("document.querySelector('h1')?.dataset.state") === state) return
      await delay(100)
    }
    throw Error('Expected ' + state + ': ' + await js('document.body.innerText'))
  }
  await waitFor('online')
  assert.equal(await js("typeof require + typeof process + Object.keys(window.core).join()"), 'undefinedundefinedcheck')
  assert.equal(await js("document.documentElement.lang"), 'ru')
  assert.ok(window.isVisible())
  const metrics = app.getAppMetrics()
  console.log('READY ' + JSON.stringify({
    pid: service.pid, launcher: service.launcher, port: service.port, electron: metrics.map(m => m.pid)
  }))
  if (mode === 'offline') {
    assert.equal(await js('navigator.onLine'), false)
    await js("document.querySelector('button').click()")
    await delay(500)
    await waitFor('online')
  }
  if (mode === 'backend') {
    process.kill(service.pid)
    await waitFor('offline')
    assert.ok(await js("document.body.innerText.includes('остановлено')"))
  } else if (mode === 'renderer') {
    window.webContents.forcefullyCrashRenderer()
    return
  } else if (mode === 'measure' || mode === 'crash') {
    await delay(12000)
  }
  window.close()
}
run().catch(e => { console.error(e); app.exit(1) })
