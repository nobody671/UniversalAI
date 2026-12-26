// Chromium fake devices only. Substitute a real WinRT-generated stream for the second PTT.
const assert=require('node:assert/strict')
const delay=require('node:timers/promises').setTimeout
module.exports=async(win,js,task=false)=>{
  win.focus()
  const wait=async condition=>{
    for(let i=0;i<140;i++){
      if(await js(condition))return
      await delay(80)
    }
    throw Error(condition+' '+await js("document.querySelector('.voice').innerText"))
  }
  await wait("document.querySelector('[data-ptt]')?.disabled===false")
  assert.equal(await js("navigator.mediaDevices.getUserMedia({audio:true}).then(s=>{s.getTracks().forEach(t=>t.stop());return true},()=>false)"),false)
  const key=type=>win.webContents.sendInputEvent({type,keyCode:'F8'})
  if(task){
    await wait("!!document.querySelector('[data-act=start]')")
    await js("document.querySelector('[data-act=start]').click()")
    await wait("!!document.querySelector('[data-act=confirm]')")
  }
  key('keyDown')
  await wait("document.querySelector('.voice').innerText.includes('Слушаю')")
  await js("document.querySelector('.voice button:last-child').click()")
  key('keyUp')
  await js(`(async()=>{
    const options=await window.chat.call('voices')
    const engine=Object.keys(options.tts)[0]
    const {wav,error}=await window.chat.call('speech',{id:crypto.randomUUID(),kind:'tts',
      engine,voice:options.tts[engine][0],text:${task?"'Останови задачу.'":"'Сегодня утром я прочитал интересную книгу.'"}})
    if(error)throw Error(error)
    const ctx=new AudioContext()
    const audio=await ctx.decodeAudioData(Uint8Array.from(atob(wav),c=>c.charCodeAt(0)).buffer)
    navigator.mediaDevices.getUserMedia=async()=>{
      const dest=ctx.createMediaStreamDestination(),src=ctx.createBufferSource()
      src.buffer=audio;src.connect(dest);src.start(ctx.currentTime+.2)
      window.fixture=dest.stream
      return dest.stream
    }
    return true
  })()`)
  key('keyDown')
  await wait("document.querySelector('.voice').innerText.includes('Слушаю')")
  await delay(task?2400:4900)
  key('keyUp')
  if(task){
    await wait("document.querySelector('.task-lab').dataset.state==='cancelled'")
    assert.equal(await js("document.querySelector('.composer textarea').value"),'')
    assert.equal(await js("window.fixture.active"),false)
    assert.equal(await js("document.querySelectorAll('.turn').length"),0)
    return
  }
  await wait("document.querySelector('.composer textarea').value.includes('книгу')")
  assert.equal(await js("window.fixture.active"),false)
  assert.equal(await js("document.querySelectorAll('.turn').length"),0)
  await js("document.querySelector('.composer textarea').select()")
  await win.webContents.insertText('Исправленный текст')
  key('keyDown')
  await wait("document.querySelector('.voice').innerText.includes('Слушаю')")
  await delay(1900)
  key('keyUp')
  await wait("document.querySelector('.voice').innerText.includes('Распознаю')")
  await delay(550)
  await js("document.querySelector('.voice button:last-child').click()")
  await delay(1800)
  assert.equal(await js("document.querySelector('.composer textarea').value"),'Исправленный текст')
  await js("document.querySelector('.voice button:nth-child(2)').click()")
  await js("document.querySelector('.voice-grid fieldset:last-child button').click()")
  await wait("document.querySelector('.voice').innerText.includes('Говорю')")
  const elapsed=await js(`(async()=>{
    const t=performance.now()
    document.querySelector('.voice-grid fieldset:last-child button:last-child').click()
    await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))
    return performance.now()-t
  })()`)
  assert.ok(elapsed<250)
  console.error('Synthetic PTT, draft, preview, UI stop ms',elapsed)
}
