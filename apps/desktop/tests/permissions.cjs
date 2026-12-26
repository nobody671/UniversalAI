// Real renderer/IPC/core. Replace only native user interaction and a pending fixture.
const assert=require('node:assert/strict')
const {mock}=require('node:test')
const {dialog}=require('electron')
const delay=require('node:timers/promises').setTimeout

module.exports=async(js,service)=>{
  const wait=async code=>{
    for(let i=0;i<80;i++){
      if(await js(code))return
      await delay(50)
    }
    throw Error(code)
  }
  await js("document.querySelector('.security').click()")
  await wait("!!document.querySelector('.permissions select')")
  assert.equal(await js("document.querySelector('.permissions select').value"),'0')
  assert.equal(await js("window.chat.permissions('state','').then(s=>s.tools)"),0)
  for(const action of ['permissionChange','permissionPreview','permissions','execute','grant']){
    assert.equal(await js("window.chat.call('"+action+"',{}).then(()=>true,()=>false)"),false)
  }
  let response=0
  const prompt=mock.method(dialog,'showMessageBox',async (win,opts)=>{
    assert.equal(opts.defaultId,0)
    assert.equal(opts.cancelId,0)
    return {response}
  })
  try{
    assert.equal(await js("window.chat.permissions('level','3')"),false)
    response=1
    assert.equal(await js("window.chat.permissions('level','3')"),true)
    await js("document.querySelector('.permissions button:nth-of-type(2)').click()")
    await wait("document.querySelector('.permissions select').value==='3'")
    await js("document.querySelector('.permissions .stop').click()")
    await wait("document.querySelector('.permissions select').value==='0'")
    assert.equal(await js("window.chat.permissions('review','invented')"),false)
    const real=service.call
    const changes=[]
    mock.method(service,'call',(name,value,notify)=>{
      if(name==='permissionPreview')return Promise.resolve({token:'internal-only',choices:['once'],details:'fixture.delete'})
      if(name==='permissionChange'){changes.push(value);return Promise.resolve(true)}
      return real(name,value,notify)
    })
    for(response of [0,1])assert.equal(await js("window.chat.permissions('review','demo')"),true)
    assert.deepEqual(changes.map(r=>r.choice),['reject','once'])
    assert.ok(changes.every(r=>r.token==='internal-only'))
    assert.equal(prompt.mock.calls.length,4)
  }finally{mock.restoreAll()}
}
