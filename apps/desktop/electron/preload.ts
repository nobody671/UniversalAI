import { contextBridge, ipcRenderer } from 'electron'

contextBridge.exposeInMainWorld('core', {
  check: (): Promise<string> => ipcRenderer.invoke('health')
})
