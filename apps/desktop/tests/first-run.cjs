// No direct API calls or injected application data. Chromium file drop + visible controls.
const assert = require('node:assert/strict')
const delay = require('node:timers/promises').setTimeout
const path = require('node:path')

module.exports = async function test(mode, win, js) {
  async function wait(condition) {
    for (let n=0;n<450;n++) {
      if (await js(condition)) return
      await delay(100)
    }
    throw Error(condition+' '+await js("document.body.innerText.slice(-1200)"))
  }
  async function click(selector) {
    const target = 'document.querySelector('+JSON.stringify(selector)+')'
    await wait(target+'?.disabled===false')
    await js(target+'.click()')
  }
  async function change(selector,value) {
    await js(`(() => {
      const field=document.querySelector(${JSON.stringify(selector)})
      field.value=${JSON.stringify(value)}
      field.dispatchEvent(new Event('change',{bubbles:true}))
    })()`)
  }
  async function send(text) {
    await js("document.querySelector('.composer textarea').focus()")
    await win.webContents.insertText(text)
    await click('.composer .send')
  }
  const file=path.join(process.env.LOCALAPPDATA,'UniversalAI/tests/models/qwen2.5-0.5b-instruct-q4_k_m.gguf')
  await wait("document.querySelector('.models')?.disabled===false && !document.querySelector('.indicators').innerText.includes('Проверка…')")
  if (mode==='fresh') {
    await wait("document.querySelector('header select')?.innerText.includes('Нет локальной модели')")
    assert.equal(await js("document.querySelectorAll('nav button,.turn').length"),0)
    await click('.models')
    await wait("document.querySelector('.add-model')?.dataset.open==='true'")
    assert.equal(await js("document.querySelectorAll('.file,.source').length"),0)
    await click('.library .tabs button:nth-child(3)')
    await wait("document.querySelectorAll('.library .card').length===2")
    await click('.library .tabs button:first-child')
    await wait("document.querySelector('.add-model')?.dataset.open==='true'")
    const point=await js("(()=>{const e=document.querySelector('.add-model');e.scrollIntoView();const b=e.getBoundingClientRect();return {x:Math.round(b.left+30),y:Math.round(b.top+30)}})()")
    for (const type of ['dragEnter','dragOver','drop'])
      await win.webContents.debugger.sendCommand('Input.dispatchDragEvent',{type,...point,data:{items:[],files:[file],dragOperationsMask:1}})
    await wait("!!document.querySelector('.direct button')")
    await click('.library .tabs button:nth-child(2)')
    await wait("document.querySelector('.library .card')?.innerText.includes('Есть испытание для задачи')")
    await click('.library .card .use')
    await wait("!document.querySelector('dialog').open && document.querySelector('header select').value.startsWith('@llamacpp:')")
    await send('What is two plus two? One digit.')
    await wait("document.querySelector('.meta')?.innerText.includes('ток/с')")
    assert.ok(await js("document.querySelector('.answer').innerText.length>0 && document.querySelector('.byline').innerText.includes('llama.cpp')"))
    const key=await js("document.querySelector('header select').value")
    await click('.role-button')
    await wait("!!document.querySelector('[name=configuration]')")
    await change('[name=configuration]','multiple')
    await wait("!!document.querySelector('[name=review]')")
    for(const role of ['chat','coding','review']) await change('[name='+role+']',key)
    await click('.roles .send')
    await wait("!document.querySelector('dialog').open")
    return
  }
  await wait("document.querySelector('header').innerText.includes('По ролям')")
  if (mode==='recoverUI') {
    await wait("document.body.innerText.includes('Прервано при закрытии')")
    for (const part of ['essay','cities','two plus two']) {
      const selector=await js(`[...document.querySelectorAll('nav button')].findIndex(x=>x.innerText.includes('${part}'))`)
      assert.ok(selector>=0,part)
      await js('document.querySelectorAll("nav button")['+selector+'].click()')
      await wait("document.querySelector('.question')?.innerText.includes('"+part+"')")
      await wait(part==='two plus two'?"!!document.querySelector('.handoff')":"document.body.innerText.includes('Прервано при закрытии')")
    }
    await send("Reply OK.")
    await wait("document.querySelectorAll('.meta')[1]?.innerText.includes('ток/с')")
    return
  }
  await wait("!!document.querySelector('.handoff')")
  await click('.role-button')
  await wait("document.querySelector('[name=review]')?.value.startsWith('@llamacpp:')")
  if (mode==='resumeUI') {
    await click('.roles .send')
    await click('.handoff')
    await click('.composer .send')
    await wait("document.querySelectorAll('.meta')[1]?.innerText.includes('ток/с')")
    assert.ok(await js("document.querySelectorAll('.role')[1].innerText.includes('Проверка')"))
    return
  }
  const old='qwen3:4b-instruct-2507-q4_K_M'
  await wait("[...document.querySelector('[name=chat]').options].some(o=>o.value==='"+old+"')")
  await change('[name=chat]',old)
  await click('.roles .send')
  await wait("!document.querySelector('dialog').open")
  await click('.new')
  await change('[aria-label="Роль запроса"]','chat')
  await send('Write an essay of 2000 words about oceans.')
  await wait("document.querySelector('.answer')?.textContent.length>15 && !!document.querySelector('.composer .stop')")
  await click('.new')
  await change('[aria-label="Роль запроса"]','review')
  await send('List 1000 cities, one per line. Continue until done.')
  await wait("document.querySelector('.answer')?.textContent.length>5 && !!document.querySelector('.composer .stop')")
  await wait("document.querySelector('nav').innerText.split('◉').length===3")
}
