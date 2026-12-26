// Separate entry point. Production IPC exposes no test controls.
const { app, session } = require('electron')
process.env.UNIVERSAL_TEST = '1'
const mode = process.argv.at(-1)
if(process.env.TEST_SOFTWARE_DISPLAY==='1')app.disableHardwareAcceleration()
// Explicit no-engine profile. Do not start a GPU runtime for CPU-only scenarios.
if(['taskVoice','executor','permissions','library','voice','resources'].includes(mode) ||
   (process.env.TEST_SOFTWARE_DISPLAY==='1' && ['normal','measure','backend','renderer','crash','offline','manual','overlap'].includes(mode))){
  require('node:assert/strict').match(process.env.TRIAL_PROFILE,/^trial-[a-f0-9]{32}$/)
  process.env.LOCALAPPDATA=require('node:path').join(process.env.LOCALAPPDATA,
    'UniversalAI/tests/multimodel',process.env.TRIAL_PROFILE,'empty-runtime')
}
if(mode==='executor'||mode==='taskVoice')process.env.UNIVERSAL_TEST='executor'
if(mode==='voice'||mode==='taskVoice'){
  app.commandLine.appendSwitch('use-fake-device-for-media-stream')
  app.commandLine.appendSwitch('mute-audio')
}
if(mode==='voiceChat')app.commandLine.appendSwitch('mute-audio')
const trial = ['voiceChat','endurance','fresh','memoryUI','memoryRestart','resumeUI','breakUI','recoverUI'].includes(mode)
if (trial) {
  require('node:assert/strict').match(process.env.TRIAL_PROFILE, /^trial-[a-f0-9]{32}$/)
  process.env.UNIVERSAL_TEST = process.env.TRIAL_PROFILE
}
if (['dual','direct'].includes(mode)) process.env.UNIVERSAL_TEST = 'direct'
if (!['voiceChat','live','restore','diagnostics','dual','breakUI','recoverUI'].includes(mode)) {
  process.env.OLLAMA_MODELS = require('node:path').join(process.env.LOCALAPPDATA,'UniversalAI/tests/empty-models')
}
if (trial || mode === 'offline' || mode === 'live') {
  app.commandLine.appendSwitch('host-resolver-rules', 'MAP * ~NOTFOUND')
  app.whenReady().then(() => session.fromPartition('local').enableNetworkEmulation({ offline: true }))
}
const { ready } = require('../dist/main')
const delay = require('node:timers/promises').setTimeout
const assert = require('node:assert/strict')

async function run() {
  const { window, service } = await ready
  let externalRequests = 0
  if (trial || mode === 'offline' || mode === 'live') {
    const client = window.webContents.debugger
    client.attach()
    if (trial) client.on('message',(_,method,params)=>{
      if (method==='Network.requestWillBeSent' && /^(https?|wss?):/i.test(params.request.url)) externalRequests++
    })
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
  if(mode==='taskVoice')await require('./voice.cjs')(window,js,true)
  if(mode==='executor')await require('./executor.cjs')(js)
  if(mode==='permissions'){
    assert.equal(await js("!!document.querySelector('.task-lab')"),false)
    await assert.rejects(service.call('taskLab',{action:'state',chat:require('node:crypto').randomUUID()},()=>{}))
  }
  if(mode==='permissions') await require('./permissions.cjs')(js,service)
  if(mode==='voice') await require('./voice.cjs')(window,js)
  if (mode === 'endurance') {
    // Chromium defers dialog close events in a minimized renderer. Exercise visible-time behavior.
    window.webContents.setBackgroundThrottling(false)
    window.minimize()
    const started = performance.now()
    const worst = []
    let cycles = 0
    while (performance.now()-started < 45*60000) {
      const t = performance.now()
      await waitFor('online')
      for(let n=0;n<100 && !await js("document.querySelector('.models')?.disabled===false");n++) await delay(100)
      await js("document.querySelector('.models').click()")
      for(let n=0;n<100 && !await js("document.querySelector('.add-model')?.dataset.open==='true'");n++) await delay(100)
      assert.ok(await js("document.querySelector('.add-model')?.dataset.open==='true'"),
                await js("document.querySelector('dialog').innerText.slice(0,200)"))
      await js("document.querySelectorAll('.library .tabs button')[2].click()")
      await delay(200)
      assert.equal(await js("document.querySelectorAll('.library .card').length"),2)
      await js("document.querySelector('dialog > button:last-child').click()")
      assert.ok(!await js("document.querySelector('dialog').open"))
      worst.push(performance.now()-t)
      console.log('BEAT',++cycles)
      await delay(15000)
    }
    console.log('ENDURANCE',cycles,Math.round(Math.max(...worst)),Math.round(performance.now()-started))
  } else if (trial) await require('./first-run.cjs')(mode,window,js)
  if (['dual','resources','direct'].includes(mode) || mode === 'library' || mode === 'live' || mode === 'restore') {
    const wait = async (condition, seconds = 15) => {
      for (let n=0; n<seconds*10; n++) {
        if (await js(condition)) return
        await delay(100)
      }
      throw Error(condition + ' ' + await js('document.body.innerText'))
    }
    if (mode === 'resources') {
      await wait("document.querySelector('.role-button')?.disabled===false")
      await js("document.querySelector('.role-button').click()")
      await wait("!!document.querySelector('.roles select')")
      await js("const config=document.querySelector('[name=configuration]');config.value='multiple';config.dispatchEvent(new Event('change',{bubbles:true}))")
      await wait("!!document.querySelector('.roles [name=review]')")
      await js("config.value='single';config.dispatchEvent(new Event('change',{bubbles:true}))")
      await js("document.querySelector('.roles .send').click()")
      await wait("!document.querySelector('dialog').open")
      assert.equal(await js("window.chat.call('roles',{manual:'admin'}).then(()=>true,()=>false)"),false)
      await js("document.querySelector('.resource-button').click()")
      await wait("!!document.querySelector('.resources select')")
      for (const mode of ['manual','auto']) {
        await js(`(() => {const el=document.querySelector('[name=mode]');el.value='${mode}';el.dispatchEvent(new Event('change',{bubbles:true}))})()`)
        await wait("!!document.querySelector('[name=residents]') === "+(mode==='manual'))
        await js("document.querySelector('.resources .send').click()")
        await wait("document.querySelector('.resources [role=status]').innerText.includes('Сохранено')")
        await wait("window.chat.call('resources').then(r=>r.policy.mode === '"+mode+"')")
      }
      assert.equal(await js("window.chat.call('policy',{mode:'manual',parallel:-1}).then(()=>true,()=>false)"),false)
    } else if (['dual','direct'].includes(mode)) {
      const { mock } = require('node:test')
      const path = require('node:path')
      const file = path.join(process.env.LOCALAPPDATA,'UniversalAI/tests/models/qwen2.5-0.5b-instruct-q4_k_m.gguf')
      mock.method(require('electron').dialog,'showOpenDialog',async()=>({canceled:false,filePaths:[file]}))
      await wait("document.querySelector('.models')?.disabled === false && !document.querySelector('.indicators').innerText.includes('Проверка…')",30)
      await js("document.querySelector('.models').click()")
      await wait("document.querySelector('.pick-files')?.disabled === false")
      await js("document.querySelector('.pick-files').click()")
      await wait("document.querySelector('.direct button') && !document.querySelector('.pick-files').disabled")
      mock.restoreAll()
      if (mode === 'direct') {
        await js("document.querySelectorAll('.library .tabs button')[1].click()")
        await wait("!!document.querySelector('.library .card .use')")
        assert.ok(await js("document.querySelector('.library .card').innerText.includes('Есть испытание для задачи')"))
        if (await js("document.querySelector('.library .card .use').disabled")) {
          assert.equal(await js("document.querySelector('.library .card .use').innerText"), 'Выбрана')
          await js("document.querySelector('dialog').close()")
        } else await js("document.querySelector('.library .card .use').click()")
      } else if (await js("document.querySelector('.direct button').disabled")) await js("document.querySelector('dialog').close()")
      else await js("document.querySelector('.direct button').click()")
      await wait("!document.querySelector('dialog').open && document.querySelector('header select').value.startsWith('@llamacpp:')")
      await js("document.querySelector('.new').click()")
      await wait("!document.querySelector('.answer')")
      await js(`(() => {
        const field = document.querySelector('.composer textarea')
        Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(field, 'What is two plus two?')
        field.dispatchEvent(new Event('input',{bubbles:true}))
      })()`)
      await wait("document.querySelector('.composer .send')?.disabled === false")
      await js("document.querySelector('.composer .send').click()")
      await wait("document.querySelector('.meta')?.innerText.includes('GPU')", 60)
      assert.ok(await js("document.querySelector('.answer').innerText.length > 0"))
      assert.ok(await js("document.querySelector('.byline').innerText.includes('llama.cpp')"))
      if (mode === 'direct') {
        await wait("!!document.querySelector('.handoff')")
        await js("document.querySelector('.handoff').click()")
        await wait("document.querySelector('.composer .send')?.disabled===false")
        await js("document.querySelector('.composer .send').click()")
        await wait("document.querySelectorAll('.meta .role')[1]?.textContent.includes('Проверка')",30)
        await wait("document.querySelectorAll('.meta')[1]?.textContent.includes('ток/с')",60)
      }
      if (mode === 'dual') {
        const send = async text => {
          await js(`(() => {
            const field=document.querySelector('.composer textarea')
            Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(field,${JSON.stringify(text)})
            field.dispatchEvent(new Event('input',{bubbles:true}))
          })()`)
          await wait("document.querySelector('.composer .send')?.disabled===false")
          await js("document.querySelector('.composer .send').click()")
          await wait("!!document.querySelector('.composer .stop')")
        }
        await js("document.querySelector('.new').click()")
        await js("const pick=document.querySelector('header select');pick.value='qwen3:4b-instruct-2507-q4_K_M';pick.dispatchEvent(new Event('change',{bubbles:true}))")
        await wait("document.querySelector('header select').value.startsWith('qwen3')")
        await send("Write a 1500 word essay on the oceans of Earth.")
        await wait("document.querySelector('.answer')?.textContent.length>10",60)
        await js("document.querySelector('.new').click()")
        await wait("!document.querySelector('.answer')")
        await js("pick.value=[...pick.options].find(o=>o.value.startsWith('@llamacpp:')).value;pick.dispatchEvent(new Event('change',{bubbles:true}))")
        await wait("document.querySelector('header select').value.startsWith('@llamacpp:')")
        await send("Reply with only BLUE83742.")
        await wait("document.querySelector('.answer')?.textContent.toUpperCase().includes('BLUE83742')",40)
        await wait("!!document.querySelector('.composer .send')")
        await js("[...document.querySelectorAll('nav button')].find(b=>b.innerText.includes('◉')).click()")
        await wait("document.querySelector('.question')?.innerText.includes('oceans')")
        await js("document.querySelector('.composer .stop').click()")
        await wait("document.querySelector('.meta')?.innerText.includes('Остановлено')")
        assert.equal(await js("document.querySelector('.answer').innerText.toUpperCase().includes('BLUE83742')"),false)
        await js("document.querySelector('.resource-button').click()")
        await wait("document.querySelector('.allocation button')?.innerText === 'Выгрузить'")
        await js("document.querySelector('.allocation button').click()")
        await wait("document.querySelector('.resources h3')?.innerText.includes('В памяти 0')")
      }
    } else {
    if (mode !== 'library') await wait("document.querySelector('header select').value === 'qwen3:4b-instruct-2507-q4_K_M'")
    if (mode !== 'restore') {
      await wait("document.querySelector('.models')?.disabled===false")
      await js("document.querySelector('.models').click()")
      await wait("!!document.querySelector('.library input')")
      if (mode === 'library') {
        const {mock} = require('node:test')
        const fs = require('node:fs')
        const path = require('node:path')
        const root = fs.mkdtempSync(path.join(require('node:os').tmpdir(),'library-fixture-'))
        const file = path.join(root,'example.gguf')
        // Synthetic header only, never passed to an inference runtime.
        const bytes = Buffer.alloc(132)
        bytes.write('GGUF')
        bytes.writeUInt32LE(3,4)
        bytes.writeUInt32LE(1,8)
        bytes.writeUInt32LE(1,16)
        bytes.writeUInt32LE(20,24)
        bytes.write('general.architecture',32)
        bytes.writeUInt32LE(8,52)
        bytes.writeUInt32LE(7,56)
        bytes.write('fixture',64)
        bytes.writeUInt32LE(1,71)
        bytes.write('x',79)
        bytes.writeUInt32LE(1,80)
        bytes.writeUInt32LE(1,84)
        fs.writeFileSync(file,bytes)
        mock.method(require('electron').dialog,'showOpenDialog',async()=>({canceled:false,filePaths:[root]}))
        try {
          assert.equal(await js("window.chat.call('register',{paths:[]}).then(()=>true,()=>false)"),false)
          await wait("document.querySelector('.pick-folder')?.disabled === false")
          await js("document.querySelector('.pick-folder').click()")
          await wait("document.querySelector('.file')?.innerText.includes('fixture')")
          await wait("document.querySelector('.file .compat')?.dataset.result === 'unknown'")
          await js("document.querySelector('.file summary').click()")
          await wait("document.querySelector('.file .compat').innerText.includes('KV-кэш')")
          await js("window.confirm=()=>true; document.querySelector('.source button:last-child').click()")
          await wait("!document.querySelector('.file')")
          assert.deepEqual(fs.readFileSync(file),bytes)
          const client=window.webContents.debugger
          client.attach()
          try {
            const point=await js("(()=>{const e=document.querySelector('.add-model');e.scrollIntoView();const b=e.getBoundingClientRect();return {x:Math.round(b.left+30),y:Math.round(b.top+30)}})()")
            for(const type of ['dragEnter','dragOver','drop'])
              await client.sendCommand('Input.dispatchDragEvent',{type,...point,data:{items:[],files:[file],dragOperationsMask:1}})
            await wait("document.querySelector('.file')?.innerText.includes('fixture')")
            await js("document.querySelector('.file button').click()")
            await wait("document.querySelector('.file').innerText.includes('Файл доступен')")
            await js("document.querySelector('.source button:last-child').click()")
            await wait("!document.querySelector('.file')")
          } finally {client.detach()}
          assert.deepEqual(fs.readFileSync(file),bytes)
          assert.equal(await js("window.chat.call('manage',{action:'download'}).then(()=>true,()=>false)"),false)
          const decline=mock.method(require('electron').dialog,'showMessageBox',async()=>({response:0}))
          await js("document.querySelectorAll('.tabs button')[2].click()")
          await wait("!!document.querySelector('.library .card .send')")
          await js("document.querySelector('.library .card .send').click()")
          await delay(350)
          assert.equal(decline.mock.calls.length,1)
          assert.equal(await js("window.chat.call('transfers').then(x=>x.rows.length)"),0)
        } finally {
          mock.restoreAll()
          fs.unlinkSync(file)
          fs.rmdirSync(root)
        }
      } else {
        await wait("document.querySelector('.compat')?.dataset.result === 'tested'")
        await js("document.querySelector('.compat summary').click()")
        const estimate = await js("document.querySelector('.compat').innerText")
        assert.ok(estimate.includes('KV-кэш') && estimate.includes('4096'))
        console.log('ESTIMATE', estimate.replaceAll('\n',' | '))
        await js("document.querySelectorAll('.tabs button')[2].click()")
        await wait("document.querySelector('.library .card')?.innerText.includes('Apache')")
        await js("document.querySelectorAll('.tabs button')[1].click()")
        await wait("document.querySelector('.library .card')?.innerText.includes('qwen3:4b')")
      }
      await js("document.querySelector('dialog').close()")
      await wait("!document.querySelector('.library')")
    }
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
    } else if (mode === 'restore') {
      await wait("document.body.innerText.includes('Остановлено') && document.body.innerText.includes('Париж')")
    }
  }
  }
  if (trial) assert.equal(externalRequests,0)
  if(mode==='measure'){
    const {stats}=await service.call('resources',{},()=>{})
    console.error('GPU free bytes, utilization %',stats.gpu,stats.load)
  }
  const metrics = app.getAppMetrics()
  console.log('READY ' + JSON.stringify({
    pid: service.pid, launcher: service.launcher, port: service.port, electron: metrics.map(m => m.pid)
  }))
  if (['offline','manual','overlap','diagnostics'].includes(mode)) {
    assert.equal(await js("!!document.querySelector('.health button')"),false)
    await js("document.querySelector('.diagnose').click()")
    await delay(80)
    assert.ok(await js("document.querySelector('dialog').open"))
  }
  if (mode === 'diagnostics') {
    for (let i=0; i<100 && !await js("!!document.querySelector('.digest')"); i++) await delay(100)
    assert.equal(await js("document.querySelectorAll('.indicators div').length"),3)
    assert.equal(await js("document.querySelector('.diagnostics code').textContent"),service.storage.path)
    assert.match(await js("document.querySelector('.digest').textContent"),/^[a-f0-9]{64}$/)
    for (let i=0; i<50 && !await js("document.querySelector('dl').textContent.includes('completion')"); i++) await delay(100)
    assert.match(await js("document.querySelector('dl').textContent"),/completion/)
    const {clipboard, shell} = require('electron')
    const {mock} = require('node:test')
    const copy = mock.method(clipboard,'writeText',()=>{})
    const open = mock.method(shell,'openPath',async ()=>'')
    await js("document.querySelectorAll('.diagnostics > button').forEach(b=>b.click())")
    await delay(250)
    assert.deepEqual(copy.mock.calls[0].arguments,[service.storage.path])
    assert.deepEqual(open.mock.calls[0].arguments,[require('node:fs').realpathSync.native(service.storage.path)])
    mock.restoreAll()
  }
  if (mode === 'offline') {
    assert.equal(await js('navigator.onLine'), false)
    await js("document.querySelector('.health button').click()")
    await delay(500)
    await waitFor('online')
  }
  const feedback = () => js("document.querySelector('.feedback').textContent")
  async function clickTwice() {
    await js("document.querySelector('.health button').click(); document.querySelector('.health button').click()")
    await delay(100)
    assert.equal(await js("document.querySelector('.health button').disabled"), true)
    assert.match(await feedback(), /Проверяем/)
  }
  if (mode === 'manual') {
    replies.length = 0
    await clickTwice()
    await delay(600)
    assert.deepEqual(replies, [200])
    assert.equal(await js("document.querySelector('.health button').disabled"), false)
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
  } else if (mode === 'measure' || mode === 'crash' || mode === 'breakUI') {
    await delay(12000)
  }
  window.close()
}
run().catch(e => { console.error(e); app.exit(1) })
