const assert=require('node:assert/strict')
const delay=require('node:timers/promises').setTimeout
const {dialog}=require('electron')

module.exports=async js=>{
  const panel="document.querySelector('.task-lab')"
  async function wait(state){
    for(let i=0;i<60;i++){
      if(await js(panel+"?.dataset.state")==state)return
      await delay(80)
    }
    throw Error(state+" "+await js(panel+"?.innerText"))
  }
  const click=action=>js(panel+".querySelector('[data-act="+action+"]').click()")
  await wait('empty')
  await js(panel+".querySelector('select').value='failure';"+panel+
    ".querySelector('select').dispatchEvent(new Event('change',{bubbles:true}))")
  await click('start')
  await wait('waiting_approval')
  await click('pause')
  await wait('paused')
  await click('resume')
  await wait('waiting_approval')
  const original=dialog.showMessageBox
  let prompts=0
  try{
    // Test substitute for native user input, never installed by the application.
    dialog.showMessageBox=async(_,options)=>{
      assert.equal(options.defaultId,0)
      assert.match(options.message,/счётчик/)
      prompts++
      return {response:1}
    }
    await click('confirm')
    for(let i=0;i<60&&!await js(panel+".innerText.includes('1/3')");i++)await delay(80)
    await wait('waiting_approval')
    assert.match(await js(panel+".innerText"),/1\/3/)
    await click('confirm')
    await wait('partial')
    assert.equal(prompts,2)
  }finally{dialog.showMessageBox=original}
  await click('dismiss')
  await wait('empty')
  await click('start')
  await wait('waiting_approval')
  await click('cancel')
  await wait('cancelled')
}
