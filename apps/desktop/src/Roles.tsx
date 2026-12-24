import { useState } from 'react'
import type { Catalog } from './Chat'

export const roles:Record<string,string> = {
  chat:'Общение', coding:'Программирование', review:'Проверка', vision:'Зрение'
}
export type Routing = {
  mode:'single'|'multiple'; automatic:boolean; manual:string
  assignments:Record<string,string>; allowed:string[]
}
export function Choices({catalog}:{catalog?:Catalog}) {
  return <>{catalog?.models.map(m=><option disabled={!!m.blocked} key={m.name} value={m.name}>
    {m.label || m.name} · {m.engine}{m.blocked?' · недоступна':''}
  </option>)}</>
}
export function TextRoles() {
  return <>{Object.keys(roles).filter(r=>r!=='vision').map(r=><option value={r} key={r}>{roles[r]}</option>)}</>
}

export function Roles({initial,catalog,apply,candidate}:{candidate?:string;initial:Routing;catalog?:Catalog;apply:(value:Routing)=>void}) {
  const [p,set]=useState<Routing>(candidate?{...initial,mode:'multiple'}:initial)
  const [error,warn]=useState('')
  const [busy,wait]=useState(false)
  const models=catalog?.models || []
  function assign(role:string,name:string){
    const assignments={...p.assignments}
    if(name) assignments[role]=name
    else delete assignments[role]
    set({...p,assignments})
  }
  async function save(){
    wait(true)
    try{
      const data=await window.chat.call<{routing?:Routing;error?:string}>('roles',p)
      if(data.routing) apply(data.routing)
      else warn(data.error || 'Проверьте назначения')
    } catch {warn('Не удалось сохранить назначения. Проверьте соединение и список моделей.')}
    finally {wait(false)}
  }
  return <section className="roles">
    <div className="grid">
      <label>Модели<select name="configuration" value={p.mode} onChange={e=>set({...p,mode:e.target.value as Routing['mode']})}>
        <option value="single">Одна общая</option><option value="multiple">По ролям</option>
      </select></label>
      <label>Выбор роли<select name="routing" value={p.automatic?'auto':'manual'} onChange={e=>set({...p,automatic:e.target.value==='auto'})}>
        <option value="auto">Автоматически</option><option value="manual">Вручную</option>
      </select></label>
      {!p.automatic && <label>Основная роль<select value={p.manual} onChange={e=>set({...p,manual:e.target.value})}><TextRoles/></select></label>}
    </div>
    {p.mode==='single'?<p>Для всех текстовых ролей используется модель из верхней панели чата.</p>:<>
      {candidate&&<div>Назначить {models.find(m=>m.name===candidate)?.label || candidate}
        <div>{['chat','coding','review'].map(r=><button key={r} onClick={()=>assign(r,candidate)}>{roles[r]}</button>)}</div>
        <p>Выберите роль и нажмите «Применить».</p></div>}
      <p>Явное назначение имеет приоритет. Одну модель можно назначить несколько раз.</p>
      {Object.entries(roles).map(([role,label])=>{
        const current=p.assignments[role] || ''
        return <label key={role}>{label}<select name={role} value={current} onChange={e=>assign(role,e.target.value)}>
          <option value="">{role==='vision'?'Не назначена':p.allowed.length?'Автоподбор из списка ниже':'Не назначена'}</option>
          {current&&!models.some(m=>m.name===current)&&<option value={current}>Недоступна · {current}</option>}
          <Choices catalog={catalog}/>
        </select></label>
      })}
      <small>Зрение можно закрепить при подтверждённой поддержке. Ввод изображений пока отключён.</small>
      <h3>Разрешить автоподбор</h3>
      <p>Для свободных ролей. Выбранные модели могут запускаться при отправке запроса. Поддержка текста не гарантирует качество кода.</p>
      {[...new Set([...models.map(m=>m.name),...p.allowed])].map(name=>{
        const m=models.find(item=>item.name===name)
        return <label key={name}><input type="checkbox" checked={p.allowed.includes(name)}
          disabled={(!m || !!m.blocked) && !p.allowed.includes(name)}
          onChange={e=>set({...p,allowed:e.target.checked?[...p.allowed,name]:p.allowed.filter(n=>n!==name)})}/>
          {m?.label || name} · {m?.engine || 'Недоступна'}</label>
      })}
    </>}
    {error&&<p role="alert">{error}</p>}
    <button className="send" disabled={busy} onClick={save}>Применить</button>
  </section>
}
