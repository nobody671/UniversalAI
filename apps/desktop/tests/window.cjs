// Separate entry point. Production IPC exposes no test controls.
const { app, session } = require('electron')
process.env.UNIVERSAL_TEST = '1'
const mode = process.argv.at(-1)
if (mode === 'offline' || mode === 'live') {
  app.commandLine.appendSwitch('host-resolver-rules', 'MAP * ~NOTFOUND')
  app.whenReady().then(() => session.fromPartition('local').enableNetworkEmulation({ offline: true }))
}
const { ready } = require('../dist/main')
const delay = require('node:timers/promises').setTimeout
const assert = require('node:assert/strict')

async function run() {
  const { window, service } = await ready
  if (mode === 'offline' || mode === 'live') {
    const client = window.webContents.debugger
    client.attach()
    await client.sendCommand('Network.enable')
    await client.sendCommand('Network.emulateNetworkConditions', {
      offline: true, latency: 0, downloadThroughput: 0, uploadThroughput: 0
    })
    await window.loadURL('app://universalai/index.html')
  }
  const js = code => window.webContents.executeJavaScript(code)
  const replies = []
  require('node:diagnostics_channel').subscribe('http.client.response.finish', ({request, response}) => {
    if (request.path === '/v1/health' && request.socket.remotePort === service.port)
      replies.push(response.statusCode)
  })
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
  if (mode === 'live' || mode === 'restore') {
    const wait = async (condition, seconds = 15) => {
      for (let n=0; n<seconds*10; n++) {
        if (await js(condition)) return
        await delay(100)
      }
      throw Error(condition + ' ' + await js('document.body.innerText'))
    }
    await wait("document.querySelector('header select').value === 'qwen3:4b-instruct-2507-q4_K_M'")
    if (mode === 'live') {
      assert.equal(await js('navigator.onLine'), false)
      await js("document.querySelector('.new').click()")
      await js("document.querySelector('.settings').click()")
      await wait("!!document.querySelector('input[name=context]')")
      await js("document.querySelector('input[name=context]').value='4096'; document.querySelector('form').requestSubmit()")
      await wait("!document.querySelector('dialog').open")
      const send = async text => {
        await js(`(() => {
          const field = document.querySelector('.composer textarea')
          Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(field, ${JSON.stringify(text)})
          field.dispatchEvent(new Event('input',{bubbles:true}))
        })()`)
        await wait("!document.querySelector('.composer button').disabled")
        await js("document.querySelector('.composer button').click()")
        await wait("!!document.querySelector('.composer .stop')")
      }
      await send('Назови столицу Франции по-русски и расскажи о ней в трёх предложениях.')
      await wait("!!document.querySelector('.meta')?.innerText.includes('ток/с')", 120)
      await wait("!!document.querySelector('.composer .send')")
      await wait("document.querySelector('.answer').innerText.includes('Париж')")
      if (process.env.UNIVERSAL_CAPTURE === '1') {
        await wait("document.querySelector('footer').innerText.includes('GPU')")
        await delay(350)
        const page = await window.webContents.debugger.sendCommand('Page.captureScreenshot', {format:'png'})
        const path = require('node:path').join(process.env.LOCALAPPDATA,'UniversalAI/tests/window.png')
        require('node:fs').writeFileSync(path, Buffer.from(page.data,'base64'))
      }
      await send('Напиши рассказ о космосе на 1500 слов')
      await wait("document.querySelectorAll('.answer')[1]?.textContent.length > 10", 90)
      await js("document.querySelector('.composer .stop').click()")
      await wait("document.body.innerText.includes('Остановлено')")
    } else {
      await wait("document.body.innerText.includes('Остановлено') && document.body.innerText.includes('Париж')")
    }
  }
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
  const feedback = () => js("document.querySelector('.feedback').textContent")
  async function clickTwice() {
    await js("document.querySelector('button').click(); document.querySelector('button').click()")
    await delay(100)
    assert.equal(await js("document.querySelector('button').disabled"), true)
    assert.match(await feedback(), /Проверяем/)
  }
  if (mode === 'manual') {
    replies.length = 0
    await clickTwice()
    await delay(600)
    assert.deepEqual(replies, [200])
    assert.equal(await js("document.querySelector('button').disabled"), false)
    const success = await feedback()
    assert.match(success, /Проверка пройдена/)
    await delay(3200)
    assert.deepEqual(replies, [200, 200])
    assert.equal(await feedback(), success)
    process.kill(service.pid)
    await waitFor('offline')
    assert.equal(await feedback(), '')
    await clickTwice()
    await delay(600)
    assert.match(await feedback(), /Проверка не пройдена/)
  }
  if (mode === 'overlap') {
    // Hold a real automatic reply at the IPC boundary until the click arrives.
    const probe = service.check
    let calls = 0
    const started = Promise.withResolvers()
    const release = Promise.withResolvers()
    replies.length = 0
    service.check = async () => {
      calls++
      const state = await probe()
      started.resolve()
      await release.promise
      return state
    }
    await started.promise
    await clickTwice()
    release.resolve()
    await delay(600)
    assert.equal(calls, 1)
    assert.deepEqual(replies, [200])
    assert.match(await feedback(), /Проверка пройдена/)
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
