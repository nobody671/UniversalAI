import { BrowserWindow, dialog, ipcMain } from 'electron'
import type { start } from './backend'

const levels=['Только общение','Чтение','Подготовка','С подтверждением','Ограниченная автономность']
const labels:Record<string,string>={once:'Один раз',task:'На задачу',session:'До закрытия',
  temporary:'На 15 минут',permanent:'До отзыва',block:'Запретить до закрытия'}
type Preview={token:string;details:string;choices:string[]}

export function mountApprovals(win:BrowserWindow,page:string,service:ReturnType<typeof start>){
  let asking=false
  ipcMain.handle('permissions',async(e,action,key,...extra)=>{
    const trusted=()=>!win.isDestroyed() && e.sender===win.webContents &&
      e.senderFrame===win.webContents.mainFrame && e.senderFrame.url===page
    if(!trusted() || extra.length || typeof key!=='string' || key.length>64 ||
       !['state','reset','revoke','level','review'].includes(action))throw Error('Forbidden')
    const call=(name:string,data:object)=>service.call(name,data,()=>{})
    if(action==='state')return call('permissions',{})
    const request={action,key}
    const apply=(token='',choice='once')=>call('permissionChange',{...request,token,choice})
    if(action==='reset')return apply()
    if(asking)return false
    asking=true
    try{
      if(action==='review'){
        const preview=await call('permissionPreview',request) as Preview|null
        if(!preview || !trusted())return false
        const {response}=await dialog.showMessageBox(win,{type:'warning',title:'UniversalAI · Разрешение',
          message:'Разрешить указанную операцию с этим объектом?',detail:preview.details,
          buttons:['Отклонить',...preview.choices.map(c=>labels[c])],defaultId:0,cancelId:0})
        return trusted() && await apply(preview.token,preview.choices[response-1]||'reject')
      }
      let message:string
      if(action==='level' && /^[0-4]$/.test(key)){
        if(key==='0')return apply()
        message='Включить режим «'+levels[Number(key)]+'» до закрытия? Действующие разрешения этого режима станут доступны.'
      }else if(action==='revoke' && /^[a-f0-9]{32}$/.test(key)){
        const state=await call('permissions',{}) as {rules:{id:string;resource:string;deny:boolean;operation:string}[]}
        const rule=state.rules.find(r=>r.id===key)
        if(!rule)return false
        if(!rule.deny)return apply()
        message='Снять запрет '+rule.operation+' для '+rule.resource+'? Могут начать действовать другие разрешения.'
      }else return false
      const {response}=await dialog.showMessageBox(win,{type:'warning',title:'UniversalAI · Безопасность',
        message,buttons:['Отмена','Подтвердить'],defaultId:0,cancelId:0})
      return response===1 && trusted() && await apply()
    }finally{asking=false}
  })
}
