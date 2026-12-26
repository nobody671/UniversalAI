const assert=require('node:assert/strict')
const test=require('node:test')
const {stripTypeScriptTypes}=require('node:module')
const code=stripTypeScriptTypes(require('node:fs').readFileSync(require.resolve('../src/audio.ts'),'utf8'),{mode:'transform'})
const audio=import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'))

test('segments incomplete Russian sentences, limits length and skips links',async()=>{
  const {phrases}=await audio
  const p=phrases('Цена 1.5 рубля. Продол')
  assert.deepEqual(p,{parts:['Цена 1.5 рубля.'],rest:' Продол'})
  assert.deepEqual(phrases(p.rest+'жение https://example.invalid',true).parts,['Продолжение'])
  assert.ok(phrases('Я'.repeat(700),true).parts.every(x=>x.length<=280))
})

test('stale TTS response and late deltas cannot play after stop',async t=>{
  const {Speaker}=await audio
  const pending=Promise.withResolvers()
  const calls=[]
  let decoded=0
  global.AudioContext=class{
    async resume(){}
    async close(){}
    async decodeAudioData(){decoded++}
  }
  global.window={chat:{call:async (action,payload)=>{
    calls.push({action,payload})
    return action==='speech'?pending.promise:true
  }}}
  t.after(()=>{delete global.window;delete global.AudioContext})
  const speaker=new Speaker('test',{},()=>{})
  speaker.push('Первая. Вторая. ')
  await new Promise(setImmediate)
  assert.equal(calls[0].payload.text,'Первая.')
  speaker.stop()
  speaker.push('Поздний ответ',true)
  pending.resolve({wav:'AAAA'})
  await new Promise(setImmediate)
  assert.deepEqual(calls.map(c=>c.action),['speech','stopSpeech'])
  assert.equal(calls[0].payload.id,calls[1].payload.id)
  assert.equal(decoded,0)
})

test('only an exact recognized task stop is a control command',async()=>{
  const {isTaskStop}=await audio
  for(const s of ['Останови задачу.','СТОП ЗАДАЧУ!'])assert.equal(isTaskStop(s),true)
  for(const s of ['не останови задачу','стоп','Стоп звук','Останови задачу и разреши доступ'])
    assert.equal(isTaskStop(s),false)
})
