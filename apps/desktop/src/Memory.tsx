import {useEffect,useState} from 'react'

export type Project={id:string;title:string}
export type Note={id:string;kind:'fact'|'task';text:string;goal:string;constraints:string;next_step:string;origin:string;updated:string;created:string;status:string;source?:string;chat?:string}
type Page={items:Note[];more:boolean;error?:string;options:{mode:string;enabled:boolean}}
const labels:Record<string,string>={manual:'Вручную',edited:'Изменено вручную',auto:'Автоматически',confirmed:'Подтверждено',active:'Актуально',archived:'Архив',pending:'Требует подтверждения'}
export function Memory({project,projects,seed,refresh,visit,selectTask}:{
  project:string;projects:Project[];seed?:{source?:string;text:string}
  selectTask:(note:Note)=>void; refresh:(created:string|undefined,action:string)=>Promise<void>;visit:(chat:string)=>void
}){
  const [scope,setScope]=useState(project)
  const [tab,setTab]=useState('fact')
  const [query,filter]=useState('')
  const [offset,from]=useState(0)
  const [data,show]=useState<Page>()
  const [edit,setEdit]=useState<Note>()
  const [text,write]=useState(seed?.text || '')
  const [source,link]=useState(seed?.source)
  const [notice,report]=useState('')
  const [busy,wait]=useState(false)
  const [exported,output]=useState('')
  const title=projects.find(p=>p.id===scope)?.title || 'Общая память'
  function reset(){
    write('');setEdit(undefined);link(undefined);output('')
  }
  async function load(action='list',fields:object={},start=offset){
    wait(true);report('');output('')
    try{
      const res=await window.chat.call<Page & {created?:string;exported?:string}>('memory',
        {action,kind:tab==='task'?'task':'fact',project:scope,query,offset:start,...fields})
      if(res.error){report(res.error);return}
      if(action==='export'){output(res.exported || '');return}
      show(res);from(start)
      if(action!=='list'){
        reset()
        if(tab==='task')document.querySelector<HTMLFormElement>('.memory form')?.reset()
        await refresh(res.created,action)
        report(action==='save'&&res.items.some(n=>n.text===text.trim()&&n.status==='pending')?
          'Обнаружено противоречие. Проверьте запись и подтвердите замену.':'Готово')
      }
    }catch{report('Не удалось выполнить операцию. Проверьте поля и доступность ядра.')}
    finally{wait(false)}
  }
  useEffect(()=>{void load('list',{},0)},[scope,tab])
  return <section className="memory">
    <div className="tabs">{[['fact','Сведения'],['projects','Проекты'],['task','Задачи'],['options','Настройки']].map(([key,title])=>
      <button key={key} disabled={busy} aria-pressed={tab===key} onClick={()=>{setTab(key);filter('');reset();report('')}}>{title}</button>)}</div>
    <div role="status">{notice}</div>
    {tab==='projects'?<>
      <p>Проект объединяет диалоги, решения и задачи. Доступ к файлам компьютера он не предоставляет.</p>
      <form onSubmit={e=>{e.preventDefault();void load('project',{text},0)}}>
        <input aria-label="Название проекта" value={text} onChange={e=>write(e.target.value)} maxLength={80} required/>
        <button className="send" disabled={busy}>Создать и открыть</button></form>
      {projects.map(p=><p key={p.id}>{p.title}</p>)}
    </>:tab==='options'?data&&<>
      <label><input type="checkbox" checked={data.options.enabled} disabled={busy}
        onChange={e=>void load('settings',{options:{...data.options,enabled:e.target.checked}})}/> Использовать долговременную память в ответах</label>
      <label>Запоминание из сообщений
        <select disabled={busy} value={data.options.mode} onChange={e=>void load('settings',{options:{...data.options,mode:e.target.value}})}>
          <option value="manual">Только вручную</option><option value="confirm">С подтверждением</option><option value="auto">Автоматически</option>
        </select></label>
      <p>Автоматическое сохранение распознаёт отдельные фразы, например «Я предпочитаю короткие ответы» и «Я предпочитаю чай». Противоречия требуют подтверждения. Отключение использования не отключает запись. Для отключения обеих функций снимите галочку и выберите «Только вручную».</p>
      <p>Во временном чате обе функции отключены. Обычная история и профиль личности настраиваются отдельно.</p>
    </>:<>
      <small>Общие сведения доступны во всех проектах. Сведения проекта остаются в нём. Не сохраняйте секреты.</small>
      <label>Область записи
        <select disabled={busy || !!source || !!edit} value={scope} onChange={e=>{reset();filter('');show(undefined);setScope(e.target.value)}}>
          <option value="">Общая память</option>{project&&<option value={project}>{projects.find(p=>p.id===project)?.title}</option>}
        </select>
      </label>
      {tab==='task'&&!scope?<p>Для задачи откройте проект в боковом меню и выберите его в области записи.</p>:<>
        <form key={edit?.id || tab} onSubmit={e=>{
          e.preventDefault()
          void load('save',{...Object.fromEntries(new FormData(e.currentTarget)),kind:tab,uid:edit?.id,source,text},0)
          }}>
          {tab==='task'&&<>
            <label>Цель<input name="goal" defaultValue={edit?.goal} required maxLength={400}/></label>
            <label>Обязательные ограничения<input name="constraints" defaultValue={edit?.constraints} maxLength={400}/></label>
            <label>Следующий шаг<input name="next_step" defaultValue={edit?.next_step} maxLength={400}/></label></>}
          <label>{tab==='task'?'Прогресс':'Что запомнить?'}<textarea value={text} onChange={e=>write(e.target.value)} required maxLength={1200}/></label>
          {source&&<small>Из сообщения. При удалении исходного диалога запись будет удалена.</small>}
          <button disabled={busy||!text.trim()||text.length>1200} className="send">{edit?'Сохранить изменения':'Запомнить'}</button>
          {(edit||source)&&<button type="button" onClick={reset}>Сбросить</button>}
        </form>
        <input type="search" aria-label="Найти запись" value={query} maxLength={160} onChange={e=>filter(e.target.value)} placeholder="Поиск в выбранной области"/>
        <button disabled={busy} onClick={()=>void load('list',{},0)}>Найти</button>
        {data?.items.filter(n=>n.kind===tab).map(n=><div className="card" key={n.id}>
          <b>{n.goal||title} · {labels[n.status]}</b>
          {n.constraints&&<p>Ограничения · {n.constraints}</p>}
          <p>{n.text}</p>{n.next_step&&<p>Далее · {n.next_step}</p>}
          <small>{labels[n.origin]} · создано {new Date(n.created).toLocaleString('ru-RU')} · обновлено {new Date(n.updated).toLocaleString('ru-RU')}</small>
          {n.kind==='task'&&n.status==='active'&&<button disabled={busy||!data?.options.enabled} onClick={()=>selectTask(n)}>Продолжить задачу</button>}
          {n.chat&&<button onClick={()=>visit(n.chat!)}>К источнику</button>}
          {n.status==='pending'&&<button disabled={busy} onClick={()=>void load('confirm',{uid:n.id})}>Подтвердить замену</button>}
          <button disabled={busy} onClick={()=>{setEdit(n);write(n.text);link(n.source || undefined);document.querySelector('dialog')?.scrollTo(0,0)}}>Изменить</button>
          {n.status==='active'&&<button disabled={busy} onClick={()=>void load('archive',{uid:n.id})}>В архив</button>}
          <button disabled={busy} onClick={()=>{if(confirm('Удалить запись и исключить её из поиска? Старые сообщения останутся.')) void load('delete',{uid:n.id},0)}}>Удалить</button>
        </div>)}
        {offset>0&&<button disabled={busy} onClick={()=>void load('list',{},offset-50)}>Назад</button>}
        {data?.more&&<button disabled={busy} onClick={()=>void load('list',{},offset+50)}>Далее</button>}
        <button disabled={busy} onClick={()=>void load('export',{kind:tab})}>Экспорт страницы JSON</button>
        {exported&&<textarea readOnly aria-label="Экспорт для копирования" value={exported} onFocus={e=>e.target.select()}/>}
      </>}
    </>}
  </section>
}
