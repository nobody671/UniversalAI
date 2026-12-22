import { app, BrowserWindow, ipcMain, protocol, session } from 'electron'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { origin, start } from './backend'

const page = origin + '/index.html'
app.setPath('userData', join(process.env.LOCALAPPDATA!, 'UniversalAI', 'profile'))
if (!app.requestSingleInstanceLock()) app.exit(0)
app.commandLine.appendSwitch('disable-background-networking')
app.commandLine.appendSwitch('disable-component-update')
protocol.registerSchemesAsPrivileged([
  { scheme: 'app', privileges: { standard: true, secure: true } }
])

export const ready = app.whenReady().then(async () => {
  const local = session.fromPartition('local')
  local.setPermissionCheckHandler(() => false)
  local.setPermissionRequestHandler((_wc, _permission, respond) => respond(false))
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
  let closing = false
  app.on('before-quit', event => {
    event.preventDefault()
    if (closing) return
    closing = true
    void service.stop().then(() => app.exit(0))
  })
  app.on('window-all-closed', () => app.quit())
  const wc = window.webContents
  const allowed = new Set(['state','models','history','save','rename','delete','send','cancel'])
  ipcMain.handle('chat', (event, action, payload) => {
    if (event.sender !== wc || event.senderFrame !== wc.mainFrame || event.senderFrame.url !== page ||
        !allowed.has(action) || !payload || typeof payload !== 'object' || Array.isArray(payload))
      throw Error('Forbidden')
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
