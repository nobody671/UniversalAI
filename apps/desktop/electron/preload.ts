import { contextBridge, ipcRenderer } from 'electron'

contextBridge.exposeInMainWorld('core', {
  check: (): Promise<string> => ipcRenderer.invoke('health')
})

contextBridge.exposeInMainWorld('chat', {
  pick: (kind: 'files'|'folder') => ipcRenderer.invoke('pick-models', kind),
  storage: (action: 'info' | 'copy' | 'open') => ipcRenderer.invoke('storage', action),
  call: async (action: string, data = {}) => {
    const result = await ipcRenderer.invoke('chat', action, data)
    if (!result.ok) throw Error('Запрос отклонён или соединение прервано')
    return result.value
  },
  subscribe: (receive: (id: string, data: unknown) => void) => {
    const handler = (_: unknown, id: string, data: unknown) => receive(id, data)
    ipcRenderer.on('progress', handler)
    return () => ipcRenderer.removeListener('progress', handler)
  }
})
