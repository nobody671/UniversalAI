import { contextBridge, ipcRenderer, webUtils } from 'electron'

contextBridge.exposeInMainWorld('core', {
  check: (): Promise<string> => ipcRenderer.invoke('health')
})

contextBridge.exposeInMainWorld('chat', {
  pick: (kind: 'files'|'folder', recursive=false) => ipcRenderer.invoke('pick-models', kind, recursive),
  onDrop: (receive:(value:unknown)=>void) => {
    const drop = async (e:DragEvent) => {
      e.preventDefault()
      if(!e.isTrusted || !(e.target instanceof Element) || !e.target.closest('.add-model[data-open=true]')) return
      const paths=Array.from(e.dataTransfer?.files || [],file=>webUtils.getPathForFile(file))
      if(!paths.length || paths.length>32 || paths.some(p=>!p.toLowerCase().endsWith('.gguf'))){
        receive({error:'Перетащите от 1 до 32 файлов GGUF. Для папки используйте кнопку.'})
        return
      }
      receive(null)
      try {receive(await ipcRenderer.invoke('drop-models',paths))}
      catch {receive({error:'Не удалось добавить файлы. Проверьте формат и доступность.'})}
    }
    window.addEventListener('drop',drop)
    return ()=>window.removeEventListener('drop',drop)
  },
  operation:(action:string,id:string,chooseFolder=false)=>ipcRenderer.invoke('model-operation',action,id,chooseFolder),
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
