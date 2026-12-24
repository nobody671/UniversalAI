import { useEffect, useState } from 'react'
import { roles } from './Roles'
import type { Catalog } from './Chat'

type FileInfo = {
  key?:string; roles?:string[]; enabled?:boolean; sha256?:string; path:string; name:string; size:number; architecture:string; kind:string
  format:string; quant?:string; parameters?:string; license?:string; context?:number
  projectors?:string[]; part:number; parts:number; present?:number
}
type Card = {gpuEstimate:number;cpuEstimate:number;id?:string; sha256?:string; publisher:string; author:string; parameters:string; repository?:string; context:number;name:string; digest:string; engine:string; version:string; license:string; size:number; family:string; quant:string; evidence:string}
export type Snapshot = {
  sources:{id:string; path:string; folder:boolean; recursive:boolean; checked:string; count:number; skipped:number; warnings:string[]}[]
  changed?:number; added?:number
  entries:FileInfo[]
  verified:Card[]; releases:Card[]
  error?:string
}
type Suggestion = {name:string; label:string; reason:string; release?:string; wait:boolean; cost:{ram:number;gpu:number}}
type Job = {id:string;folder:string;filename:string;size:number;received:number;speed:number;state:string;error:string}
export type Transfers = {rows:Job[]; importing:{state:string;message:string}; error?:string}
const states:Record<string,string>={queued:'В очереди',running:'Скачивается',paused:'Пауза',checking:'Проверяем файл',cancelled:'Отменено',error:'Ошибка',ready:'Скачана и проверена'}

const { call } = window.chat
const size = (n:number) => (n/2**30).toLocaleString('ru-RU',{maximumFractionDigits:2})+' ГиБ'
function summary(s:Snapshot) {
  if(s.added) return 'Добавлено файлов: '+s.added+'. Они сохранены в библиотеке.'
  return s.changed?'Снимок обновлён. Проверьте список моделей.':'Новых файлов нет. Уже подключённые модели не дублируются.'
}
const tabs = ['Рекомендации','Каталог','Мои модели','Загрузки']

const labels = {
  tested:'Чат подтверждён запуском', likely:'Предварительно совместима',
  unknown:'Совместимость неизвестна', blocked:'Есть препятствия для чата',
}
type Report = {
  budget?:string; engine:string; version:string|null; status:keyof typeof labels; reasons:string[]
  memory:null|{
    ram:number; gpu:number|null; load:number|null; weights:number; cache:number; buffers:number
    gpuNeed:number; hostNeed:number; cpuNeed:number; context:number; placement:string|null
    advice:string[]
  }
}
type Reports = {models:Record<string,Report>; files:Record<string,Report>}

function Compatibility({report}:{report?:Report}) {
  if (!report) return null
  const m = report.memory
  return <details className="compat" data-result={report.status}>
    <summary>
      <strong>{labels[report.status]}</strong> · {report.engine} {report.version || 'версия неизвестна'}
      {m && <small>{m.context} токенов · {m.placement?'По памяти подходит '+m.placement:'Недостаточно доступной памяти по оценке'}</small>}
    </summary>
    {report.budget && <p>{report.budget}</p>}
    {report.reasons.map(reason=><p key={reason}>{reason}</p>)}
    {m && <>
      <h4>Оценка для новой загрузки с резервом</h4>
      <p>Свободно · RAM {size(m.ram)} · VRAM {m.gpu===null?'неизвестна':size(m.gpu)}
        {m.load!=null && ' · нагрузка GPU '+m.load+'%'}</p>
      <p>Веса ≈ {size(m.weights)} · KV-кэш ≈ {size(m.cache)} · буферы ≈ {size(m.buffers)}</p>
      <p>GPU · от {size(m.gpuNeed)} VRAM и {size(m.hostNeed)} RAM<br/>
        CPU · от {size(m.cpuNeed)} RAM</p>
      {m.advice.map(line=><p key={line}>{line}</p>)}
      <small>Размещение выбирает движок. Оценка не гарантирует запуск.</small>
    </>}
  </details>
}

export function Library({catalog,context,selected,choose,assign}:{
  catalog?:Catalog; context:number; selected?:string; choose:(name:string)=>void; assign:(name:string)=>void
}) {
  const [tab,setTab] = useState(2)
  const [data,setData] = useState<Snapshot>()
  const [recursive,recurse]=useState(false)
  const [checked,mark]=useState<Record<string,string>>({})
  const [drag,highlight]=useState(false)
  useEffect(()=>window.chat.onDrop(result=>{
    highlight(false)
    setBusy(!result)
    if(!result) setNotice('Проверяем файлы…')
    else if(result.error) setNotice(result.error)
    else {setQuery('');void call<Snapshot>('library').then(setData);setNotice(summary(result))}
  }),[])
  const [query,setQuery] = useState('')
  const [task,setTask] = useState('chat')
  const [suggestion,setSuggestion] = useState<Suggestion[]>()
  const [custom,destination]=useState(false)
  const [jobs,showJobs]=useState<Transfers>()
  const fingerprint=jobs?.rows.map(r=>r.id+r.state).join()
  useEffect(()=>{
    let active=true,timer=0
    async function poll(){
      try {
        const res=await call<Transfers>('transfers')
        if(active)showJobs(res)
      } catch {if(active)setNotice('Не удалось проверить загрузки')}
      if(active) timer=window.setTimeout(poll,1200)
    }
    void poll()
    return ()=>{active=false;clearTimeout(timer)}
  },[])
  async function operate(action:string,id=''){
    try {
      const result=await window.chat.operation(action,id,custom)
      if(!result)return
      if(result.error){setNotice(result.error);return}
      showJobs(result);setTab(3);setNotice('')
    } catch {setNotice('Операция недоступна. Проверьте соединение с ядром.')}
  }
  const [notice,setNotice] = useState('')
  const [busy,setBusy] = useState(false)
  const all = catalog?.models || []
  const models = all.filter(m=>!m.external)
  const [reports,setReports] = useState<Reports>()
  const [failed,setFailed] = useState(false)
  const [revision,recheck] = useState(0)
  const [focus,setFocus] = useState(selected)
  const identity = JSON.stringify(all.map(m=>[m.name,m.digest,m.version,m.blocked]))

  useEffect(()=>{
    if (!data || tab!==2) return
    let active=true
    setReports(undefined)
    setFailed(false)
    call<Reports>('assess',{context,name:focus || ''}).then(r=>{
      if (active) setReports(r)
    }).catch(()=>{if(active) setFailed(true)})
    return ()=>{active=false}
  },[data,context,focus,tab,identity,revision])
  const matches = (s:string) => s.toLowerCase().includes(query.trim().toLowerCase())

  useEffect(()=>{
    call<Snapshot>('library').then(setData).catch(()=>setNotice('Библиотека недоступна'))
  },[fingerprint,tab])
  useEffect(()=>{
    if (tab!==0) return
    let current=true
    setSuggestion(undefined)
    call<Suggestion[]>('recommend',{task,context}).then(result=>{
      if (current) setSuggestion(result)
    }).catch(()=>{ if(current) setSuggestion([]) })
    return ()=>{current=false}
  },[tab,task,context,catalog?.available,identity])

  async function update(operation:()=>Promise<Snapshot|null>) {
    mark({})
    setBusy(true)
    setNotice('Обновление библиотеки…')
    try {
      const result = await operation()
      if (!result) setNotice('')
      else if (result.error) setNotice(result.error)
      else { setQuery(''); setData(await call<Snapshot>('library')); setNotice(summary(result)) }
    } catch { setNotice('Не удалось обновить библиотеку. Выберите до 32 файлов за раз.') }
    finally { setBusy(false) }
  }
  function select(name:string) {
    return <><button className="use" disabled={busy || selected===name} onClick={()=>choose(name)}>
      {selected===name?'Выбрана':'Выбрать для чата'}</button><button onClick={()=>assign(name)}>Назначить роль</button></>
  }
  return <section className="library">
    <div className="tabs">{[2,0,1,3].map(i=><button key={i} disabled={busy}
      aria-pressed={tab===i} onClick={()=>{setTab(i);setNotice('')}}>{tabs[i]}</button>)}</div>
    <div role="status">{notice}</div>
    {busy && <button onClick={()=>void call('stopScan').catch(()=>setNotice('Нет связи с ядром'))}>Прервать чтение</button>}
    {tab===0 && <>
      <label>Для какой задачи нужна модель?
        <select value={task} onChange={e=>setTask(e.target.value)}>
          <option value="chat">Общение</option><option value="coding">Программирование</option>
          <option value="review">Проверка</option><option value="vision">Анализ изображений</option>
        </select>
      </label>
      <p>До трёх вариантов с учётом доступной памяти и контекста {context}. Для запуска отправьте сообщение в чат.</p>
      {!suggestion?<p>Проверяем память…</p>:!suggestion.length?<p>Нет доступных вариантов. Проверьте движки и требования задачи.</p>:
        suggestion.map(row=><div key={row.name} className="card">
          <b>{row.label}</b><p>{row.reason}</p>
          <small>Оценка на модель · RAM {size(row.cost.ram)} · VRAM {size(row.cost.gpu)}</small>
          {row.release?<button onClick={()=>setTab(1)}>В каталог</button>:select(row.name)}
        </div>)}
    </>}
    {tab===1 && <CompatibleCatalog data={data} models={models} custom={custom} destination={destination}
      jobs={jobs} select={select} download={id=>operate('download',id)} open={()=>setTab(3)}/>}
    {tab===3 && <>
      <p>Скачанные модели автоматически добавляются в «Мои модели». Для запуска выберите модель и отправьте сообщение.</p>
      {jobs?.importing.message && <div className="card">{jobs.importing.message}
        {['hash','copy'].includes(jobs.importing.state)&&<button onClick={()=>operate('stopImport')}>Отменить импорт</button>}</div>}
      {!jobs?.rows.length && <p>Нет загрузок. <button onClick={()=>setTab(1)}>Открыть каталог</button></p>}
      {jobs?.rows.map(r=><div className="card" key={r.id}>
        <b>{r.filename}</b><small>{r.folder}</small>
        <progress value={r.received} max={r.size}/>
        <p>{states[r.state]} · {(100*r.received/r.size).toFixed(1)}% · {size(r.received)} из {size(r.size)}</p>
        {r.speed>0&&<small>{(r.speed/2**20).toFixed(1)} МиБ/с · осталось ≈ {Math.ceil((r.size-r.received)/r.speed)} с</small>}
        {r.error&&<p role="alert">{r.error}</p>}
        {['queued','running'].includes(r.state)?<>
          <button onClick={()=>operate('pause',r.id)}>Пауза</button>
          <button onClick={()=>operate('cancel',r.id)}>Отменить</button>
        </>:r.state!=='checking'&&<>
          {r.state==='ready'&&<button onClick={()=>setTab(2)}>Мои модели</button>}
          <button onClick={()=>operate('resume',r.id)}>{r.state==='ready'?'Проверить и подключить':'Продолжить'}</button>
          <button onClick={()=>operate('remove',r.id)}>Удалить загрузку…</button>
          {r.state!=='ready'&&<small>Частичный файл сохранён. Чтобы начать заново, удалите загрузку.</small>}
        </>}
      </div>)}
    </>}
    {tab===2 && <>
      <div className={'add-model'+(drag?' drag':'')} data-open={!busy && !!data}
        onDragOver={e=>{e.preventDefault();highlight(true)}} onDragLeave={()=>highlight(false)} onDrop={()=>highlight(false)}>
        <strong>Добавить модель с компьютера</strong>
        <p>Перетащите сюда файлы GGUF или выберите их кнопкой. Оригиналы останутся на месте.</p>
        <button className="send pick-files" disabled={busy || !data} onClick={()=>update(()=>window.chat.pick('files'))}>＋ Выбрать GGUF</button>
        <button className="pick-folder" disabled={busy || !data} onClick={()=>update(()=>window.chat.pick('folder',recursive))}>Добавить папку</button>
        <label><input type="checkbox" checked={recursive} onChange={e=>recurse(e.target.checked)}/> Включить подпапки</label>
        <small>Нужна новая модель? Откройте «Рекомендации» или «Каталог».</small>
      </div>
      <label className="model-search">Поиск среди подключённых моделей
        <input type="search" placeholder="Название или часть пути" aria-label="Поиск среди подключённых моделей"
          value={query} onChange={e=>setQuery(e.target.value)}/>
      </label>
      {query.trim() && !models.some(m=>matches(m.name)) && !data?.entries.some(m=>matches(m.name+' '+m.path)) &&
        <p role="status">Ничего не найдено. Для подключения файла нажмите «Выбрать GGUF» выше. Ввод пути не добавляет модель.</p>}
      <div className="analysisBar">
        <span aria-live="polite">{failed?'Оценка недоступна':reports?'Совместимость и память · '+context+' токенов':'Оцениваем совместимость…'}</span>
        <button disabled={busy || (!reports && !failed)} onClick={()=>recheck(n=>n+1)}>Пересчитать</button>
      </div>
      <h3>Установлены в движке</h3>
      {Object.entries(catalog?.engines || {}).map(([engine,state])=><small key={engine}>{engine} · {state}</small>)}
      {!models.length && <p>Нет моделей в хранилище движка</p>}
      {models.filter(m=>matches(m.name)).map(m=><div key={m.name} className="card">
        <b>{m.name}</b>
        <p>{m.engine} · {m.family || 'архитектура неизвестна'} · {m.parameters || 'параметры неизвестны'} · {m.quant || 'квантизация неизвестна'} · {size(m.size)}</p>
        <small>{m.loaded?'В памяти':'Доступна в движке · на диске'}</small>
        <Compatibility report={reports?.models[m.name]}/>
        {focus!==m.name && <button onClick={()=>setFocus(m.name)}>Уточнить по метаданным</button>}
        {select(m.name)}
      </div>)}
      <h3>Файлы GGUF</h3>
      {data?.sources.map(s=><div className="source" key={s.id}>
        <code>{s.path}</code>
        <small>{s.folder?(s.recursive?"С подпапками · ":"Только эта папка · "):""}Снимок от {new Date(s.checked).toLocaleString('ru-RU')} · файлов {s.count} · пропущено {s.skipped}</small>
        {s.warnings.map((w,i)=><small key={i}>{w}</small>)}
        <button disabled={busy} onClick={()=>update(()=>call('refresh',{id:s.id}))}>Обновить</button>
        <button disabled={busy} onClick={()=>{
          const affected=data.entries.some(f=>(f.roles?.length || f.enabled) && (f.path===s.path || (s.folder && f.path.startsWith(s.path+'\\'))))
          if (window.confirm((affected?'Источник используется маршрутизатором. Проверьте назначения в «Ролях». ':'')+'Убрать источник из библиотеки? Файлы останутся на диске.'))
            void update(()=>call('forget',{id:s.id}))
        }}>Убрать из списка</button>
      </div>)}
      {data?.entries.filter(m=>matches(m.name+' '+m.path)).map(m=><div className="card file" key={m.path}>
        <b>{m.name}</b>
        <p>{m.kind==='mmproj'?'Визуальный проектор':m.kind==='model'?'Модель':m.kind} · {m.format} · {m.architecture || 'архитектура неизвестна'} · {m.quant || 'точность неизвестна'} · {size(m.size)}</p>
        <small>{m.parameters || '—'} · контекст {m.context || '—'} · {m.license || 'лицензия не указана'}</small>
        <code>{m.path}</code>
        {m.key && <><button onClick={async()=>{
          const key=m.key!
          const res=await call<{message:string}>('checkFile',{name:key}).catch(()=>({message:'Нет связи с ядром'}))
          mark(prev=>({...prev,[key]:res.message}))
        }}>Проверить доступность</button><small>{checked[m.key]}</small></>}
        <small>{jobs?.rows.some(j=>j.state==='ready' && j.folder+'\\'+j.filename===m.path)?'Скачана UniversalAI':'Внешний файл · зарегистрирован'} · {all.find(row=>row.path===m.path)?.loaded?'В памяти':checked[m.key || '']?'Снимок источника':'Доступность на диске не проверялась сейчас'}</small>
        {m.roles?.length?<small>Назначения · {m.roles.map(r=>roles[r]).join(', ')}</small>:null}
        {m.key && m.kind==='model' && m.parts===1 && <button onClick={()=>operate('import',m.key)}>Импортировать в Ollama…</button>}
        <small>Для llama.cpp импорт не нужен. При импорте возможна дополнительная копия.</small>
        <Compatibility report={reports?.files[m.path]}/>
        {all.filter(row=>row.external && row.path===m.path).map(row=>row.blocked?
          <p key={row.name}>{row.blocked}</p>:<div className="direct" key={row.name}>{select(row.name)}</div>)}
        {m.parts>1 && <p>Часть {m.part} из {m.parts}. В группе найдено частей: {m.present ?? '—'}</p>}
        {m.projectors?.map(p=><small key={p}>Возможный проектор по названию: {p}</small>)}
      </div>)}
    </>}
  </section>
}

function CompatibleCatalog({data,models,jobs,custom,destination,select,download,open}:{
  data?:Snapshot; models:Catalog['models']; jobs?:Transfers; custom:boolean; destination:(value:boolean)=>void
  select:(name:string)=>React.ReactNode; download:(id:string)=>void;open:()=>void
}) {
  return <>
    <p>Карточки доступны без интернета. Соединение с издателем требуется только для загрузки.</p>
    <label><input type="checkbox" checked={custom} onChange={e=>destination(e.target.checked)}/> Выбрать папку перед скачиванием</label>
    {[...data?.verified || [],...data?.releases || []].map(card=>{
      const found = models.find(m=>m.digest===card.digest && m.engine===card.engine)
      const local = card.id && data?.entries.find(m=>m.sha256===card.sha256)
      return <div key={card.id || card.digest} className="card"><b>{card.name}</b>
        <p>{card.engine} {card.version} · {card.family} · {card.parameters} · {card.quant} · {size(card.size)} · {card.license}</p>
        <small>Автор · {card.author} · источник {card.repository || card.publisher}</small>
        <small>Общение · оценка без системного запаса · GPU {size(card.gpuEstimate)} VRAM или CPU {size(card.cpuEstimate)} RAM</small>
        <small>Испытание · {card.context} токенов · {card.evidence}</small>
        <code>{card.id?'SHA-256 файла':'Идентификатор сборки'} · {card.sha256 || card.digest}</code>
        {found?select(found.name):local?<p>Уже зарегистрирована · {local.path}</p>:card.id?
          jobs?.rows.some(r=>r.id===card.id)?<button onClick={open}>К загрузкам</button>:
          <button className="send" onClick={()=>download(card.id!)}>Скачать GGUF · {size(card.size)}</button>:
          <p>Карточка испытаний · требуется уже установленная модель.</p>}
      </div>
    })}
  </>
}
