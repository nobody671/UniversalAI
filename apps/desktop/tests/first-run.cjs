// No direct API calls or injected application data. Chromium file drop + visible controls.
const assert = require('node:assert/strict')
const delay = require('node:timers/promises').setTimeout
const path = require('node:path')

module.exports = async function test(mode, win, js) {
  async function wait(condition) {
    for (let n=0;n<(mode==='voiceChat'?150:450);n++) {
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
  if(mode==='voiceChat'){
    await change('header select','qwen3:4b-instruct-2507-q4_K_M')
    await wait("document.querySelector('header select')?.value==='qwen3:4b-instruct-2507-q4_K_M'")
    await click('.voice button:nth-child(2)')
    await change('.voice-grid fieldset:last-child select','both')
    await click('.voice-panel .send')
    await click('.private')
    await wait("document.querySelector('.badge')?.textContent.includes('Временный')")
    await send('Напиши большой рассказ о лесе на 1500 слов. Первое предложение: Лес прекрасен.')
    await wait("document.querySelector('.voice').innerText.includes('Говорю')")
    assert.ok(await js("!!document.querySelector('.composer .stop') && document.querySelector('.answer').innerText.length>0"))
    await click('.voice button:last-child')
    assert.ok(await js("!!document.querySelector('.composer .stop')"))
    await click('.composer .stop')
    await wait("document.querySelector('.meta')?.innerText.includes('Остановлено')")
    await delay(1200)
    assert.equal(await js("document.querySelector('.voice [role=status]')===null"),true)
    return
  }
  await wait("document.querySelector('header').innerText.includes('По ролям')")
  if(mode==='memoryUI'){
    await click('.mem-button')
    await click('.memory .tabs button:nth-child(2)')
    await js("document.querySelector('.memory form input').focus()")
    await win.webContents.insertText('Atlas')
    await click('.memory .send')
    await wait("!document.querySelector('dialog').open && document.querySelector('aside select').value!==''")
    await send('Запомни: Маяк зелёный')
    await wait("document.querySelector('.memory textarea')?.value==='Маяк зелёный'")
    await click('.memory .send')
    await wait("document.querySelector('.memory .card')?.innerText.includes('зелёный')")
    await click('dialog > button:last-child')
    await send('Какого цвета маяк?')
    await wait("!!document.querySelector('.used')")
    await js("document.querySelector('.used summary').click()")
    await wait("document.querySelector('.used').innerText.includes('Маяк зелёный')")
    await click('.private')
    await wait("document.querySelector('.badge')?.textContent.includes('Временный')")
    await send('Какого цвета маяк? TEMP_UI_4782')
    await wait("document.querySelector('.meta')?.innerText.includes('ток/с')")
    assert.equal(await js("document.querySelectorAll('.used,.remember').length"),0)
    return
  }
  if(mode==='memoryRestart'){
    await wait("!!document.querySelector('.used')")
    assert.ok(!await js("document.body.innerText.includes('TEMP_UI_4782')"))
    assert.ok(await js("document.querySelector('aside select').value!==''"))
    await click('.mem-button')
    await wait("document.querySelector('.memory .card')?.innerText.includes('зелёный')")
    await click('.memory .tabs button:last-child')
    await wait("document.querySelector('.memory label select')?.value==='confirm'")
    await change('.memory label select','manual')
    await wait("document.querySelector('.memory [role=status]').innerText==='Готово'")
    await click('.memory .tabs button:nth-child(3)')
    for(const [selector,value] of [['[name=goal]','Atlas'],['[name=constraints]','Offline'],['textarea','Plan']]){
      await js("document.querySelector('.memory form "+selector+"').focus()")
      await win.webContents.insertText(value)
    }
    await click('.memory form .send')
    await wait("document.querySelector('.memory .card')?.innerText.includes('Offline')")
    await click('.memory .tabs button:first-child')
    await wait("document.querySelector('.memory .card')?.innerText.includes('зелёный')")
    await click('.memory .tabs button:nth-child(3)')
    await click('.memory .card button')
    await wait("!!document.querySelector('.task-choice')")
    await send('What is the current goal?')
    await wait("document.querySelectorAll('.used').length===2")
    assert.ok(await js("document.querySelectorAll('.used')[1].textContent.includes('Offline')"))
    return
  }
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
