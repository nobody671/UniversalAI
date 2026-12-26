import { app, BrowserWindow, clipboard, dialog, ipcMain, protocol, session, shell } from 'electron'
import { readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { origin, start, storageDirectory } from './backend'
import { mountApprovals } from './approvals'

const page = origin + '/index.html'
const testProfile = process.env.UNIVERSAL_TEST
app.setPath('userData', join(process.env.LOCALAPPDATA!, 'UniversalAI',
  testProfile === 'executor' ? 'tests/executor/profile' : testProfile && /^trial-[a-f0-9]{32}$/.test(testProfile)
    ? 'tests/multimodel/' + testProfile + '/profile' : testProfile ? 'tests/profile' : 'profile'))
if (!app.requestSingleInstanceLock()) app.exit(0)
app.commandLine.appendSwitch('disable-background-networking')
app.commandLine.appendSwitch('disable-component-update')
protocol.registerSchemesAsPrivileged([
  { scheme: 'app', privileges: { standard: true, secure: true } }
])

export const ready = app.whenReady().then(async () => {
  const local = session.fromPartition('local')
  let armedUntil = 0
  local.setPermissionCheckHandler((sender, permission, requesting, details) =>
    permission==='media' && sender===wc && requesting.replace(/\/$/,'')===origin &&
    details.mediaType==='audio' && wc.getURL()===page && window.isFocused() && Date.now()<armedUntil)
  local.setPermissionRequestHandler((sender, permission, respond, details) => {
    const allow = permission==='media' && sender===wc && sender.getURL()===page &&
      details.isMainFrame && details.requestingUrl===page && window.isFocused() &&
      Date.now()<armedUntil && 'mediaTypes' in details && details.mediaTypes?.join(',')==='audio'
    if(allow) armedUntil=0
    respond(!!allow)
  })
  local.webRequest.onBeforeRequest((details, done) => done({ cancel: !details.url.startsWith(origin + '/') }))
  local.protocol.handle('app', async req => {
    const path = new URL(req.url).pathname
    if (req.url !== origin + path || !/^\/(index\.html|assets\/[\w.-]+\.(js|css))$/.test(path))
      return new Response(null, { status: 403 })
    try {
      const file = await readFile(join(__dirname, 'ui', path))
      return new Response(new Uint8Array(file), { headers: {
        'Content-Type': path.endsWith('.html') ? 'text/html' : path.endsWith('.css') ? 'text/css' : 'text/javascript',
        'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; base-uri 'none'; frame-ancestors 'none'"
      } })
    } catch { return new Response(null, { status: 404 }) }
  })
  const window = new BrowserWindow({
    width: 1160, height: 760, minWidth: 820, minHeight: 580, autoHideMenuBar: true,
    backgroundColor: '#0e1726', webPreferences: {
      session: local, preload: join(__dirname, 'preload.js'), sandbox: true,
      contextIsolation: true, nodeIntegration: false, devTools: false
    }
  })
  const service = start()
  mountApprovals(window,page,service)
  let closing = false
  app.on('before-quit', event => {
    event.preventDefault()
    if (closing) return
    closing = true
    void service.stop().then(() => app.exit(0))
  })
  app.on('window-all-closed', () => app.quit())
  const wc = window.webContents
  ipcMain.on('ptt-gesture',(event,active)=>{
    if(event.sender===wc && event.senderFrame===wc.mainFrame && event.senderFrame.url===page)
      armedUntil=active===true && window.isFocused()?Date.now()+2500:0
  })
  window.on('blur',()=>{armedUntil=0})
  const allowed = new Set(['voices','speech','stopSpeech','state','models','details','history','save','rename','delete','send','cancel',
    'endTemporary','memory','checkFile','transfers','roles','resources','policy','release','library','refresh','forget','stopScan','recommend','assess'])
  if(testProfile==='executor') allowed.add('taskLab')
  ipcMain.handle('drop-models', (event, paths, ...extra) => {
    if (event.sender!==wc || event.senderFrame!==wc.mainFrame || event.senderFrame.url!==page ||
        extra.length || !Array.isArray(paths) || !paths.length || paths.length>32 ||
        paths.some(p=>typeof p!=='string' || !p.toLowerCase().endsWith('.gguf'))) throw Error('Forbidden')
    return service.call('register',{paths,folder:false},()=>{})
  })
  ipcMain.handle('pick-models', async (event, kind, recursive, ...extra) => {
    if (event.sender !== wc || event.senderFrame !== wc.mainFrame || event.senderFrame.url !== page ||
        extra.length || typeof recursive!=='boolean' || !['files','folder'].includes(kind)) throw Error('Forbidden')
    const folder = kind === 'folder'
    const result = await dialog.showOpenDialog(window, folder ? {
      title: recursive?'Добавить папку и вложенные папки для чтения GGUF':'Добавить только выбранную папку', properties: ['openDirectory']
    } : {
      title: 'Добавить локальные GGUF', properties: ['openFile','multiSelections'],
      filters: [{name:'GGUF', extensions:['gguf']}]
    })
    if (result.canceled) return null
    return service.call('register', {paths:result.filePaths,folder,recursive}, () => {})
  })
  ipcMain.handle('model-operation', async (event, action, id, chooseFolder, ...extra)=>{
    if(event.sender!==wc || event.senderFrame!==wc.mainFrame || event.senderFrame.url!==page || extra.length ||
       typeof id!=='string' || typeof chooseFolder!=='boolean' ||
       !['download','resume','pause','cancel','remove','import','stopImport'].includes(action)) throw Error('Forbidden')
    let folder:string|undefined
    if(action==='download' && chooseFolder){
      const selection=await dialog.showOpenDialog(window,{title:'Куда сохранить модель?',properties:['openDirectory']})
      if(selection.canceled)return null
      folder=selection.filePaths[0]
    }
    let ticket=''
    const payload={action,id,folder}
    if(['download','resume','remove','import'].includes(action)){
      const preview=await service.call('preview',payload,()=>{}) as {message:string;ticket:string;error?:string}
      if(preview.error)return preview
      const ok=action==='remove'?'Удалить':action==='import'?'Импортировать':action==='download'?'Скачать':'Продолжить'
      const result=await dialog.showMessageBox(window,{type:action==='remove'?'warning':'question',
        message:preview.message,buttons:['Отмена',ok],defaultId:0,cancelId:0})
      if(result.response!==1)return null
      ticket=preview.ticket
    }
    return service.call('manage',{request:payload,ticket},()=>{})
  })
  ipcMain.handle('storage', async (event, action, ...extra) => {
    if (event.sender !== wc || event.senderFrame !== wc.mainFrame || event.senderFrame.url !== page ||
        extra.length || !['info','copy','open'].includes(action)) throw Error('Forbidden')
    const storage = service.storage
    try {
      if (action === 'info') return storage
      if (action === 'copy') clipboard.writeText(storage.path)
      else if (await shell.openPath(await storageDirectory(storage.path))) return false
      return true
    } catch { return false }
  })
  let saving=Promise.resolve()
  ipcMain.handle('voice-settings',async(event,settings)=>{
    if(event.sender!==wc || event.senderFrame!==wc.mainFrame || event.senderFrame.url!==page)
      throw Error('Forbidden')
    const file=join(app.getPath('userData'),'voice.json')
    if(settings===undefined)return readFile(file,'utf8').then(JSON.parse).catch(()=>({}))
    const keys=['mic','sink','stt','tts','voice','key','language','output','auto','mute','volume','rate']
    if(!settings || Object.keys(settings).some(k=>!keys.includes(k)) ||
       JSON.stringify(settings).length>4096)throw Error('Invalid settings')
    const write=saving.then(()=>writeFile(file,JSON.stringify(settings)))
    saving=write.catch(()=>{})
    await write
  })
  ipcMain.handle('chat', (event, action, payload) => {
    if (event.sender !== wc || event.senderFrame !== wc.mainFrame || event.senderFrame.url !== page ||
        !allowed.has(action) || !payload || typeof payload !== 'object' || Array.isArray(payload))
      throw Error('Forbidden')
    if(action==='taskLab'){
      if('ticket' in payload || !['start','state','resume','pause','cancel','dismiss','confirm'].includes(payload.action))
        throw Error('Forbidden')
      if(payload.action==='confirm')return (async()=>{
        const request={...payload,action:'state'}
        const preview=await service.call('taskPreview',request,()=>{}) as {ticket:string;step:number}
        const result=await dialog.showMessageBox(window,{type:'question',title:'Изолированный тест',
          message:'Шаг '+preview.step+' из 3 · увеличить тестовый счётчик в памяти?',
          detail:'Задача '+String(payload.key).slice(0,8)+' · без изменений файлов',
          buttons:['Отказать','Разрешить один раз'],defaultId:0,cancelId:0})
        const value=await service.call('taskLab',{...request,ticket:preview.ticket,
          action:result.response===1?'approve':'deny'},()=>{})
        return {ok:true,value}
      })().catch(()=>({ok:false}))
    }
    return service.call(action, payload, data => {
      if (!wc.isDestroyed() && wc.getURL() === page) wc.send('progress', payload.id, data)
    }).then(value => ({ok:true, value}), () => ({ok:false}))
  })
  wc.setWindowOpenHandler(() => ({ action: 'deny' }))
  wc.on('will-navigate', event => event.preventDefault())
  wc.on('render-process-gone', () => app.quit())
  ipcMain.handle('health', (event, ...args) => {
    if (args.length || event.sender !== wc || event.senderFrame !== wc.mainFrame ||
        event.senderFrame.url !== page) throw Error('Forbidden')
    return service.check()
  })
  await window.loadURL(page)
  return { window, service }
})
ready.catch(() => app.quit())
