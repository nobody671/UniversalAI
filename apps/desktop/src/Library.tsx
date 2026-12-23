import { useEffect, useState } from 'react'
import type { Catalog } from './Chat'

type FileInfo = {
  path:string; name:string; size:number; architecture:string; kind:string
  format:string; quant?:string; parameters?:string; license?:string; context?:number
  projectors?:string[]; part:number; parts:number; present?:number
}
type Card = {name:string; digest:string; engine:string; version:string; license:string; size:number; family:string; quant:string; evidence:string}
export type Snapshot = {
  sources:{id:string; path:string; folder:boolean; checked:string; count:number; skipped:number; warnings:string[]}[]
  changed?:number
  entries:FileInfo[]
  verified:Card[]
  error?:string
}
type Suggestion = {name?:string; reason:string}
const { call } = window.chat
const size = (n:number) => (n/2**30).toLocaleString('ru-RU',{maximumFractionDigits:2})+' ГиБ'
const tabs = ['Подбор','Проверенные','Мои модели']

const labels = {
  tested:'Чат подтверждён запуском', likely:'Предварительно совместима',
  unknown:'Совместимость неизвестна', blocked:'Есть препятствия для чата',
}
type Report = {
  engine:string; version:string|null; status:keyof typeof labels; reasons:string[]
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

export function Library({catalog,context,selected,choose}:{
  catalog?:Catalog; context:number; selected?:string; choose:(name:string)=>void
}) {
  const [tab,setTab] = useState(2)
  const [data,setData] = useState<Snapshot>()
  const [query,setQuery] = useState('')
  const [task,setTask] = useState('chat')
  const [suggestion,setSuggestion] = useState<Suggestion>()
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
  },[])
  useEffect(()=>{
    if (tab!==0) return
    let current=true
    setSuggestion(undefined)
    call<Suggestion>('recommend',{task,context}).then(result=>{
      if (current) setSuggestion(result)
    }).catch(()=>{ if(current) setSuggestion({reason:'Нет связи с движком'}) })
    return ()=>{current=false}
  },[tab,task,context,catalog?.available,identity])

  async function update(operation:()=>Promise<Snapshot|null>) {
    setBusy(true)
    setNotice('Обновление библиотеки…')
    try {
      const result = await operation()
      if (!result) setNotice('')
      else if (result.error) setNotice(result.error)
      else { setData(result); setNotice(result.changed?'Изменено, добавлено или исключено файлов: '+result.changed:'Библиотека обновлена') }
    } catch { setNotice('Не удалось обновить библиотеку. Выберите до 32 файлов за раз.') }
    finally { setBusy(false) }
  }
  function select(name:string) {
    return <button className="use" disabled={busy || selected===name} onClick={()=>choose(name)}>
      {selected===name?'Выбрана':'Выбрать для чата'}</button>
  }
  return <section className="library">
    <div className="tabs">{tabs.map((label,i)=><button key={label} disabled={busy}
      aria-pressed={tab===i} onClick={()=>{setTab(i);setNotice('')}}>{label}</button>)}</div>
    <div role="status">{notice}</div>
    {busy && <button onClick={()=>void call('stopScan').catch(()=>setNotice('Нет связи с ядром'))}>Прервать чтение</button>}
    {tab===0 && <>
      <label>Для какой задачи нужна модель?
        <select value={task} onChange={e=>setTask(e.target.value)}>
          <option value="chat">Общение</option><option value="code">Программирование</option>
          <option value="vision">Анализ изображений</option>
        </select>
      </label>
      <p>Подбор среди установленных и проверенных сборок при контексте {context} токенов.</p>
      <div className="card">
        <b>{suggestion?.name}</b>
        <p>{suggestion?.reason || 'Проверяем свободную память…'}</p>
        {suggestion?.name && models.some(m=>m.name===suggestion.name) && select(suggestion.name)}
      </div>
      <p>Выбор меняет настройку чата. Генерация начинается только после отправки сообщения.</p>
    </>}
    {tab===1 && <>
      <p>Локальный каталог испытаний. Загрузки из сети в этой версии нет.</p>
      {data?.verified.map(card=>{
        const found = models.find(m=>m.digest===card.digest && m.engine===card.engine)
        return <div key={card.digest} className="card"><b>{card.name}</b>
          <p>{card.engine} {card.version} · {card.family} · {card.quant} · {size(card.size)} · {card.license}</p>
          <small>{card.evidence}</small>
          {found ? select(found.name) : <p>Нет среди доступных моделей</p>}
        </div>
      })}
    </>}
    {tab===2 && <>
      <div className="analysisBar">
        <span aria-live="polite">{failed?'Оценка недоступна':reports?'Совместимость и память · '+context+' токенов':'Оцениваем совместимость…'}</span>
        <button disabled={busy || (!reports && !failed)} onClick={()=>recheck(n=>n+1)}>Пересчитать</button>
      </div>
      <input type="search" placeholder="Поиск по названию или пути" aria-label="Поиск моделей"
        value={query} onChange={e=>setQuery(e.target.value)}/>
      <h3>Установлены в движке</h3>
      {Object.entries(catalog?.engines || {}).map(([engine,state])=><small key={engine}>{engine} · {state}</small>)}
      {!models.length && <p>Нет моделей в хранилище движка</p>}
      {models.filter(m=>matches(m.name)).map(m=><div key={m.name} className="card">
        <b>{m.name}</b>
        <p>{m.engine} · {m.family || 'архитектура неизвестна'} · {m.parameters || 'параметры неизвестны'} · {m.quant || 'квантизация неизвестна'} · {size(m.size)}</p>
        <small>{m.loaded?'В памяти':'На диске'}</small>
        <Compatibility report={reports?.models[m.name]}/>
        {focus!==m.name && <button onClick={()=>setFocus(m.name)}>Уточнить по метаданным</button>}
        {select(m.name)}
      </div>)}
      <h3>Внешние GGUF</h3>
      <p>Папка включает подпапки. Веса остаются на месте. Выбирайте только доверенные файлы. llama.cpp откроет GGUF при отправке сообщения и выгрузит его после ответа.</p>
      <button disabled={busy || !data} onClick={()=>update(()=>window.chat.pick('files'))}>＋ Файлы GGUF</button>
      <button disabled={busy || !data} onClick={()=>update(()=>window.chat.pick('folder'))}>＋ Папка</button>
      {data?.sources.map(s=><div className="source" key={s.id}>
        <code>{s.path}</code>
        <small>Снимок от {new Date(s.checked).toLocaleString('ru-RU')} · файлов {s.count} · пропущено {s.skipped}</small>
        {s.warnings.map((w,i)=><small key={i}>{w}</small>)}
        <button disabled={busy} onClick={()=>update(()=>call('refresh',{id:s.id}))}>Обновить</button>
        <button disabled={busy} onClick={()=>{
          if (window.confirm('Убрать источник из библиотеки? Файлы останутся на диске.'))
            void update(()=>call('forget',{id:s.id}))
        }}>Убрать из списка</button>
      </div>)}
      {data?.entries.filter(m=>matches(m.name+' '+m.path)).map(m=><div className="card file" key={m.path}>
        <b>{m.name}</b>
        <p>{m.kind==='mmproj'?'Визуальный проектор':m.kind==='model'?'Модель':m.kind} · {m.format} · {m.architecture || 'архитектура неизвестна'} · {m.quant || 'точность неизвестна'} · {size(m.size)}</p>
        <small>{m.parameters || '—'} · контекст {m.context || '—'} · {m.license || 'лицензия не указана'}</small>
        <code>{m.path}</code>
        <Compatibility report={reports?.files[m.path]}/>
        {all.filter(row=>row.external && row.path===m.path).map(row=>row.blocked?
          <p key={row.name}>{row.blocked}</p>:<div className="direct" key={row.name}>{select(row.name)}</div>)}
        {m.parts>1 && <p>Часть {m.part} из {m.parts}. В группе найдено частей: {m.present ?? '—'}</p>}
        {m.projectors?.map(p=><small key={p}>Возможный проектор по названию: {p}</small>)}
      </div>)}
    </>}
  </section>
}
