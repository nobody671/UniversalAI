import {TaskPanel, type TaskHandle} from './TaskPanel'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Roles, roles, Choices, TextRoles, type Routing } from './Roles'
import { Resources } from './Resources'
import {Memory, type Project} from './Memory'
import { Library } from './Library'
import { Permissions } from './Permissions'
import {Voice,type Control} from './Voice'

type Prefs = {
  placement:'cpu'|'gpu'
  model:string; context:number; user:string; name:string; language:string
  tone:string; address:string; detail:string; humor:boolean; instruction:string
}
type Metrics = {memoryCount?:number;task?:string; route?:{role:string; reason:string; engine:string; key:string; depth:number; ms:number}; placement?:string; reused?:boolean; first?:number; speed?:number; tokens?:number; limit?:boolean; skipped?:number; load?:number; gpuLayers?:number }
type Turn = { used?:Record<string,string>[]; reason?:string; id:string; question:string; answer:string; model:string; status:string; metrics:Metrics }
type State = { taskLab?:boolean; projects:Project[];memory:boolean; routing:Routing; chats:{id:string; title:string;project?:string}[]; preferences:Prefs }
export type Catalog = {
  engines?:Record<string,string>
  available:boolean
  models:{name:string; label?:string; path?:string; external?:boolean; blocked?:string; size:number; loaded:boolean; quant:string; digest:string|null; verified?:string; engine:string
    format:string; family:string; parameters:string; vram:number|null; modified?:string; version?:string}[]
  resources:{ram:number; total:number; gpu:number|null; gpuTotal:number; load:number}
}
type StorageInfo = {path:string; configured:boolean}
type Details = {context:number|null; capabilities:string[]; version:string}
type Progress = {suggestion?:string;model?:string;reason?:string;status:string; metrics?:Metrics; delta?:string; error?:string}
declare global {
  interface Window {
    chat: {
      permissions(action:string,key:string):Promise<unknown>
      voiceSettings(settings?:object):Promise<object>
      operation(action:string,id:string,chooseFolder?:boolean):Promise<import('./Library').Transfers|null>
      onDrop(fn:(value:import('./Library').Snapshot|null)=>void):()=>void
      pick(kind:'files'|'folder',recursive?:boolean):Promise<import('./Library').Snapshot|null>
      storage(action:'info'):Promise<StorageInfo>
      storage(action:'open'|'copy'):Promise<boolean>
      call<T>(action:string, data?:object):Promise<T>
      subscribe(fn:(id:string, data:Progress)=>void):()=>void
    }
  }
}

const { call } = window.chat
const labels:Record<string,string> = {
  loading:'Загрузка модели…', queued:'В очереди', streaming:'Генерация…',
  cancelled:'Остановлено', interrupted:'Прервано при закрытии', error:'Ошибка генерации'
}
const gib = (n:number) => (n / 2**30).toFixed(1)
const uuid = () => crypto.randomUUID().toString()

function Diagnostics({model, context, health}:{model?:Catalog['models'][number]; context?:number; health:ReactNode}) {
  const [storage,setStorage] = useState<StorageInfo>()
  const [notice,setNotice] = useState('')
  const [details,setDetails] = useState<Details|null>()
  useEffect(()=>{
    window.chat.storage('info').then(setStorage).catch(()=>setNotice('Путь недоступен'))
  },[])
  useEffect(()=>{
    let active = true
    setDetails(undefined)
    if (model) call<Details>('details',{name:model.name}).then(data=>{
      if (active) setDetails(data)
    }).catch(()=>{ if (active) setDetails(null) })
    return ()=>{ active = false }
  },[model?.name,model?.digest])
  async function act(action:'open'|'copy') {
    const success = await window.chat.storage(action).catch(()=>false)
    setNotice(action==='copy' ? (success?'Путь скопирован':'Не удалось скопировать путь')
      : (success?'Папка открыта':'Папка недоступна. Проверьте путь и права доступа.'))
  }
  return <div className="diagnostics">
    {health}
    <h3>Хранилище Ollama</h3>
    <code>{storage?.path || '—'}</code>
    <small>{storage?.configured?'Из OLLAMA_MODELS':'Стандартный каталог профиля Windows'}</small>
    <button disabled={!storage} onClick={()=>act('copy')}>Копировать путь</button>
    <button disabled={!storage} onClick={()=>act('open')}>Открыть в проводнике</button>
    <small role="status">{notice}</small>
    <h3>Выбранная модель</h3>
    {!model ? <p>Нет доступной выбранной модели</p> : <>
      <strong>{model.label || model.name}</strong>
      <dl>
        <dt>Семейство · параметры</dt><dd>{model.family || '—'} · {model.parameters || '—'}</dd>
        <dt>Формат · квантизация</dt><dd>{model.format?.toUpperCase()} · {model.quant || '—'}</dd>
        <dt>Размер на диске</dt><dd>{model.size.toLocaleString('ru-RU')} байт</dd>
        <dt>Видеопамять модели</dt><dd>{!model.loaded?'Не загружена':model.vram==null?'Нет данных':gib(model.vram)+' ГиБ'}</dd>
        <dt>Контекст · максимум</dt><dd>{context} · {details?.context ?? '—'} токенов</dd>
        <dt>Возможности</dt><dd>{details?.capabilities.join(', ') || '—'}</dd>
        <dt>Испытания сборки</dt><dd>{model.verified?'Есть в каталоге · '+model.verified:'Нет данных для версии движка'}</dd>
        <dt>Версия {model.engine}</dt><dd>{details?.version || '—'}</dd>
        <dt>Обновлена</dt><dd>{model.modified?new Date(model.modified).toLocaleString('ru-RU'):'—'}</dd>
        <dt>{model.external?'Исходный GGUF':'SHA-256'}</dt><dd className="digest">{model.path || model.digest}</dd>
      </dl>
      {details===null && <p>Расширенные сведения недоступны</p>}
    </>}
  </div>
}

export function Chat({ online, health, core }:{online:boolean; health:ReactNode; core:ReactNode}) {
  const [lab,setLab]=useState(false)
  const trial=useRef<TaskHandle>(null)
  const [task,attach]=useState<{id:string;goal:string}>()
  const [suggestions,offer]=useState<Record<string,string>>({})
  const [project,setProject]=useState('')
  const [projects,setProjects]=useState<Project[]>([])
  const [hasMemory,setMemory]=useState(false)
  const [seed,setSeed]=useState<{source?:string;text:string}>()
  const [temporary,setTemporary]=useState(false)
  const privateId=useRef('')
  const [chats, setChats] = useState<State['chats']>([])
  const [prefs, setPrefs] = useState<Prefs>()
  const [catalog, setCatalog] = useState<Catalog>()
  const [selected, setSelected] = useState(uuid)
  const [rows, setHistory] = useState<Turn[]>([])
  type Job = {project:string;temporary:boolean;chat:string; turn:Turn; stopping:boolean}
  const jobs = useRef(new Map<string,Job>())
  const focused = useRef(selected)
  const [,redraw] = useState(0)
  const refreshJobs = ()=>redraw(n=>n+1)
  const running = [...jobs.current.values()]
  const job = running.find(j=>j.chat===selected)
  const busy = !!job
  const stopping = job?.stopping
  const history = job ? [...rows.filter(r=>r.id!==job.turn.id),job.turn] : rows
  const drafts = useRef(new Map<string,string>())
  const errors = useRef(new Map<string,string>())
  const [text, setText] = useState('')
  const [error, setError] = useState('')
  const [routing,route]=useState<Routing>()
  const [role,setRole]=useState('')
  const [candidate,nominate]=useState('')
  const [override,pick]=useState('')
  const [parent,transfer]=useState('')
  const multi=routing?.mode==='multiple'
  const latest=[...rows].reverse().find(r=>r.status==='done')
  function resetRoute(){setRole('');pick('');transfer('')}
  const [panel,setPanel] = useState('')
  const [title,setTitle] = useState('')
  const [copied,setCopied] = useState('')
  const dialog = useRef<HTMLDialogElement>(null)
  const feed = useRef<HTMLDivElement>(null)
  const input = useRef<HTMLTextAreaElement>(null)
  const voice = useRef<Control>(null)
  const [hidden,hide]=useState<string[]>([])
  const current = chats.find(c=>c.id === selected)
  const model = online ? catalog?.models.find(m=>m.name === prefs?.model) : undefined
  const actual=job?.turn.metrics.route
  const canSend=!!prefs && !!routing && online && (!!override || multi || (!!model && !model.blocked))
  const engineName=actual?.engine || (multi?latest?.metrics.route?.engine:model?.engine) || (multi?'Движок':'Ollama')
  const engine = !online?'Нет связи с ядром':!catalog?'Проверка…':engineName==='Движок'?'По роли':catalog.engines?.[engineName] || 'Недоступен'
  const residency = !online || !catalog?.available?'Нет данных':multi && !busy?'По ролям':!model && !busy?'Не выбрана':
    stopping?'Остановка…':busy?(history.at(-1)?.status==='streaming'?'Генерация':'Подготовка…'):
    model?.loaded?'В памяти':'На диске'
  const stats = catalog?.resources

  useEffect(() => {
    if (!online) return
    let disposed = false
    let timer:number
    async function refresh() {
      try {
        const data = await call<Catalog>('models')
        if (disposed) return
        setCatalog(data)
        const first=data.models.find(m=>!m.external)
        setPrefs(p => p && !p.model && first ? {...p,model:first.name} : p)
      } catch { if (!disposed) setCatalog(undefined) }
      if (!disposed) timer = window.setTimeout(refresh, 3000)
    }
    call<State>('state').then(data => {
      if (disposed) return
      setChats(data.chats)
      setPrefs(data.preferences)
      setLab(!!data.taskLab)
      setMemory(data.memory)
      setProjects(data.projects||[])
      setProject(data.chats[0]?.project || '')
      route(data.routing)
      if (data.chats.length) setSelected(data.chats[0].id)
      void refresh()
    }).catch(()=>setError('Не удалось открыть хранилище'))
    return () => { disposed = true; clearTimeout(timer) }
  }, [online])

  useEffect(() => {
    let disposed = false
    setHistory([])
    focused.current=selected
    setError(errors.current.get(selected) || '')
    if (online) call<Turn[]>('history',{chat:selected,project,temporary}).then(rows=>{
      if (!disposed) setHistory(rows)
    }).catch(()=>setError('Не удалось открыть диалог'))
    return () => { disposed = true }
  },[selected,online,project,temporary])

  useEffect(()=>window.chat.subscribe((id,e)=>{
    const active=jobs.current.get(id)
    if (!active) return
    if(focused.current===active.chat)voice.current?.event(id,lab&&e.status==='cancelled'?'done':e.status,e.delta)
    if (e.error) {
      errors.current.set(active.chat,e.error)
      if (focused.current===active.chat) setError(e.error)
    }
    if(e.suggestion&&!active.temporary)offer(prev=>({...prev,[id]:e.suggestion!}))
    const turn=active.turn
    active.turn={...turn,model:e.model || turn.model,status:e.status,reason:e.reason,answer:turn.answer+(e.delta || ''),metrics:e.metrics || turn.metrics}
    if (focused.current===active.chat) refreshJobs()
  }),[lab])
  useEffect(()=>{
    if (feed.current) feed.current.scrollTop = feed.current.scrollHeight
  },[history])

  async function send(value=text) {
    const question = value.trim()
    if (!question || !prefs || !canSend ||
        [...jobs.current.values()].some(j=>j.chat===selected)) return
    if(hasMemory&&!temporary&&/^запомни(?:[,:]|\s)/i.test(question)){
      setSeed({text:question.replace(/^запомни[,: ]*/i,'')})
      show('Память')
      return
    }
    const id = uuid()
    voice.current?.begin(id)
    const turn:Turn={id,question,answer:'',model:'Выбор исполнителя…',status:'loading',metrics:{}}
    resetRoute()
    jobs.current.set(id,{project,temporary,chat:selected,turn,stopping:false})
    refreshJobs()
    errors.current.delete(selected)
    drafts.current.delete(selected)
    setError('')
    setText('')
    try {
      await call('send',{task:task?.id||null,project,temporary,chat:selected,id,text:question,preferences:prefs,role:role||null,override:override||null,parent:parent||null})
      const [saved,state]=await Promise.all([call<Turn[]>('history',{chat:selected,project,temporary}),call<State>('state')])
      if (!saved.some(r=>r.id===id)) {
        drafts.current.set(selected,question)
        if(focused.current===selected) setText(question)
      }
      if(focused.current===selected) setHistory(saved)
      setChats(state.chats)
    } catch {
      if(focused.current===selected)voice.current?.stop()
      const message='Не удалось завершить запрос. Проверьте соединение и историю.'
      errors.current.set(selected,message)
      drafts.current.set(selected,question)
      if(focused.current===selected){setError(message);setText(question)}
    } finally {
      jobs.current.delete(id)
      refreshJobs()
      if(focused.current===selected) requestAnimationFrame(()=>input.current?.focus())
    }
  }
  async function cancel() {
    const currentJob=[...jobs.current.values()].find(j=>j.chat===focused.current)
    if (!currentJob || currentJob.stopping) return
    if(!lab)voice.current?.stop()
    currentJob.stopping=true
    refreshJobs()
    try {
      const result = await call<{found:boolean}>('cancel',{id:currentJob.turn.id})
      if (!result.found) currentJob.stopping=false
    } catch {
      currentJob.stopping=false
      if(currentJob.chat===focused.current) setError('Не удалось подтвердить остановку')
    }
    refreshJobs()
  }
  function open(chat=uuid(),isPrivate=false,nextProject?:string) {
    if(lab&&!privateId.current&&trial.current?.capture()&&!chats.some(c=>c.id===selected)){
      if(!confirm('У задачи ещё нет сохранённого чата. Остановить её перед переходом?'))return
      trial.current.capture()?.()
    }
    if(privateId.current){
      if([...jobs.current.values()].some(j=>j.temporary))return
      const old=privateId.current
      if(!confirm('Закрыть временный чат? Его сообщения будут потеряны.'))return
      void call('endTemporary',{chat:old,temporary:true}).catch(()=>setError('Закройте приложение, чтобы освободить временный чат.'))
      drafts.current.delete(old);errors.current.delete(old)
    }
    voice.current?.reset()
    hide([])
    privateId.current=isPrivate?chat:''
    setTemporary(isPrivate)
    attach(undefined)
    if(isPrivate)setProject('')
    else if(nextProject!==undefined)setProject(nextProject)
    if(chat===focused.current) return
    resetRoute()
    focused.current=chat
    setSelected(chat)
    setHistory([])
    setText(drafts.current.get(chat) || '')
    input.current?.focus()
  }
  useEffect(()=>{
    const key = (e:KeyboardEvent)=>{
      if (document.querySelector('dialog[open]')) return
      if (e.key==='Escape') void cancel()
      if (e.ctrlKey && e.code==='KeyN') { e.preventDefault(); open() }
    }
    window.addEventListener('keydown',key)
    return ()=>window.removeEventListener('keydown',key)
  },[])
  function show(name:string) {
    setPanel(name)
    setTitle(current?.title || '')
    dialog.current?.showModal()
  }
  async function change(action:string, data:object) {
    try {
      await call(action,action==="delete"||action==="rename"?{...data,project}:data)
      const state = await call<State>('state')
      setChats(state.chats)
      if (action==='save') setPrefs(state.preferences)
      if (action==='delete') {
        drafts.current.delete(selected)
        errors.current.delete(selected)
        open()
      }
      dialog.current?.close()
    } catch { dialog.current?.close(); setError('Не удалось сохранить. Проверьте значения полей.') }
  }

  return <>
    <aside>
      <div className="brand"><span>✳</span> UniversalAI</div>
      <section className="indicators">
        <div>Python{core}</div>
        <div>{engineName}<span data-ready={engine==='Доступен'}>{engine}</span></div>
        <div>Модель<span data-ready={!!model}>{residency}</span></div>
        <button className="diagnose" onClick={()=>show('Диагностика')}>Диагностика</button>
      </section>
      <button className="new" onClick={()=>open()}>＋ Новый чат</button>
      <button className="private" disabled={temporary&&busy} onClick={()=>open(uuid(),!temporary)}>{temporary?'Закрыть временный чат':'Временный чат'}</button>
      {hasMemory&&<>
        <button className="mem-button" disabled={temporary||running.length>0} onClick={()=>show('Память')}>Память и проекты</button>
        <select aria-label="Текущий проект" disabled={temporary} value={project} onChange={e=>{open(uuid(),false,e.target.value)}}>
          <option value="">Без проекта</option>
          {projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}
        </select>
      </>}
      <small className="caption">ДИАЛОГИ</small>
      <nav>{[...running.filter(j=>!j.temporary && j.project===project && !chats.some(c=>c.id===j.chat)).map(j=>({id:j.chat,title:j.turn.question.slice(0,42)})),...chats.filter(c=>(c.project||"")===project)].map(c=><button key={c.id} title={c.title}
        className={selected===c.id?'active':''} onClick={()=>open(c.id)}>{running.some(j=>j.chat===c.id)?"◉ ":""}{c.title}</button>)}</nav>
      <button className="models" disabled={busy || !online || !prefs} onClick={()=>show('Модели')}>◫ Модели</button>
      <button className="role-button" disabled={!routing || !online} onClick={()=>show('Роли')}>◇ Роли</button>
      <button className="resource-button" disabled={!online} onClick={()=>show('Ресурсы')}>◔ Ресурсы{running.length?' · '+running.length:''}</button>
      <button className="security" disabled={!online} onClick={()=>show('Безопасность и разрешения')}>Безопасность и разрешения</button>
      <button className="settings" disabled={busy || !prefs} onClick={()=>show('Настройки')}>⚙ Настройки</button>
    </aside>
    <article>
      <header>
        {multi?<button onClick={()=>show('Роли')}>По ролям · {routing.automatic?'авто':roles[routing.manual]}</button>:<select aria-label="Локальная модель" disabled={busy || !catalog?.models.length} value={model?.name || ''}
          title={model && (model.path || (model.verified?'Испытанная сборка · '+model.verified:'Модель не проверена')+' · '+model.digest)}
          onChange={e=>void change('save',{...prefs,model:e.target.value})}>
          {!model && <option value="">{catalog?.models.length?'Выберите модель':'Нет локальной модели'}</option>}
          {catalog?.models.map(m=><option disabled={!!m.blocked} value={m.name} key={m.name}>{m.label ? m.label+' · '+m.path : m.name}</option>)}
        </select>}
        <small>{prefs?.context} токенов</small>
        <span className="badge">{temporary?'Временный · без истории и памяти':'● Локально'}</span>
      </header>
      {current && <div className="title"><strong>{current.title}</strong>
        <button disabled={busy} onClick={()=>show('Переименовать')}>Переименовать</button>
        <button disabled={busy} onClick={()=>show('Удалить диалог')}>Удалить</button></div>}
      <div className="feed" ref={feed}>
        {!history.length && <div className="welcome"><span>✳</span>
          <h2>С чего начнём{prefs?.user?', '+prefs.user:''}?</h2>
          <p>{!online?'Ожидание ядра…':!catalog?'Проверяем локальные модели…':
            temporary?'Сообщения останутся в оперативной памяти до закрытия чата. Воспоминания отключены.':
            !catalog.available?'Нет доступных движков. Проверьте установку.':
            multi?'Выберите роль или оставьте текущие назначения.':
            !model?'Выберите установленную локальную модель.':
            'Диалог останется на этом компьютере.'}</p>
          {!multi && model && <small>{model.quant} · {(model.size/1e9).toFixed(2)} ГБ · {model.verified?
            'Испытанная сборка · '+model.verified:'Модель не проверена'}</small>}
        </div>}
        {history.map(r=><div className="turn" key={r.id}>
          <div className="question">{r.question}</div>
          <small className="byline">✳ {prefs?.name || 'UniversalAI'} · {r.model}</small>
          {hidden.includes(r.id)?<details><summary>Показать текст</summary><div className="answer">{r.answer}</div></details>:
            <div className="answer">{r.answer}</div>}
          <div className="meta">
            {hasMemory&&!temporary&&!running.length&&r.status==='done'&&<button className="remember" onClick={()=>{
              setSeed({source:r.id,text:r.question.replace(/^запомни[,: ]*/i,'')});show('Память')
            }}>Запомнить вопрос</button>}
            {r.used?.length?<details className="used"><summary>Использованная память · {r.used.length}</summary>
              {r.used.map((item,i)=><div key={i}>{Object.entries(item).map(([k,v])=><p key={k}>{k} · {v}</p>)}</div>)}
            </details>:null}
            {(r.metrics.memoryCount||0)>(r.used?.length||0)&&<small>Часть использованных записей изменена или удалена.</small>}
            {suggestions[r.id]==='suggest'&&!temporary&&<span>Запомнить это предпочтение?
              <button disabled={running.length>0} onClick={()=>{setSeed({source:r.id,text:r.question});show('Память')}}>Проверить и сохранить</button>
              <button onClick={()=>offer(prev=>({...prev,[r.id]:''}))}>Нет</button></span>}
            {suggestions[r.id]==='saved'&&<small>Предпочтение записано автоматически</small>}
            {suggestions[r.id]==='failed'&&<small>Не удалось запомнить предпочтение</small>}
            {suggestions[r.id]==='pending'&&<small>Есть противоречие. Проверьте раздел «Память».</small>}
            {r.metrics.route && <span className="role">{roles[r.metrics.route.role]} · {r.metrics.route.engine} · {r.metrics.route.reason}{r.metrics.route.depth?' · шаг '+(r.metrics.route.depth+1):''}</span>}
            {r.id===latest?.id && !busy && (r.metrics.route?.depth || 0)<3 &&
              <button className="handoff" onClick={()=>{
                transfer(r.id);setRole('review')
                if(!text.trim())setText('Проверь предыдущий ответ с учётом исходной цели и ограничений.')
                input.current?.focus()
              }}>Передать на проверку</button>}
            {labels[r.status] && <span>{labels[r.status]}</span>}
            {r.reason && <span>{r.reason}</span>}
            {r.metrics.placement==='cpu' && r.metrics.load==null && <span>Запрошен CPU</span>}
            {r.metrics.reused && <span>Повторный запрос без загрузки</span>}
            {r.metrics.first != null && <span>Первый фрагмент {r.metrics.first} с</span>}
            {r.metrics.load != null && <span>Подготовка {r.metrics.load} с · {r.metrics.gpuLayers?'GPU · слоёв '+r.metrics.gpuLayers:'CPU'}</span>}
            {r.metrics.speed != null && <span>{r.metrics.speed} ток/с · {r.metrics.tokens} ток.</span>}
            {!!r.metrics.skipped && <span>Пропущено пар: {r.metrics.skipped}</span>}
            {r.metrics.limit && <span>Лимит ответа</span>}
            {r.answer && <button onClick={()=>navigator.clipboard.writeText(r.answer).then(()=>setCopied(r.id))
              .catch(()=>setError('Буфер обмена недоступен'))}>{copied===r.id?'Скопировано':'Копировать'}</button>}
          </div>
        </div>)}
      </div>
      {lab&&online&&<TaskPanel key={selected+project} ref={trial} chat={selected} project={project}
        temporary={temporary} note={task?.id}/>}
      {task&&!temporary&&<div className="task-choice">Задача · {task.goal} <button disabled={busy} onClick={()=>attach(undefined)}>Отсоединить</button></div>}
      {error && <div role="alert">{error}</div>}
      {!multi && model?.blocked && <div role="alert">{model.blocked}</div>}
      {!multi && catalog && prefs?.model && !model && <div role="alert">Выбранная модель недоступна. Проверьте источник или выберите другую модель.</div>}
      {!busy && routing && <div className="route-controls">
        <small>{parent?'Передача · до 3 шагов':'На один запрос'}</small>
        <select aria-label="Роль запроса" value={role} onChange={e=>setRole(e.target.value)}>
          {!parent&&<option value="">{routing.automatic?'Авто · роль':roles[routing.manual]+' · основная'}</option>}
          <TextRoles/>
        </select>
        <select aria-label="Разовая модель" value={override} onChange={e=>pick(e.target.value)}>
          <option value="">{multi?'По назначению':'Общая модель'}</option>
          <Choices catalog={catalog}/>
        </select>
        {parent&&<button onClick={resetRoute}>Отменить передачу</button>}
      </div>}
      <Voice captureStop={lab?()=>trial.current?.capture():undefined} ref={voice} online={online} hide={id=>hide(prev=>[...prev,id])}
        draft={(value,auto)=>{
          const next=[text.trim(),value].filter(Boolean).join(' ')
          if(next.length>16000){setError('Слишком длинный черновик. Сократите текст и повторите.');return}
          setText(next);drafts.current.set(selected,next)
          if(auto&&!text.trim()&&canSend&&!busy&&!dialog.current?.open&&document.hasFocus())void send(next)
          else input.current?.focus()
        }}/>
      <div className="composer">
        <textarea aria-label="Сообщение" ref={input} value={text} placeholder="Напишите сообщение…" rows={2}
          onChange={e=>{setText(e.target.value);drafts.current.set(selected,e.target.value)}} maxLength={16000}
          onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();void send()}}}/>
        {busy?<button className="stop" disabled={stopping} onClick={cancel}>{stopping?'Остановка…':lab?'Стоп текст':'■ Стоп'}</button>:
          <button className="send" disabled={!canSend || !text.trim()} onClick={()=>void send()}>Отправить ↑</button>}
      </div>
      <footer>
        {online && stats && <>Свободно RAM {gib(stats.ram)} / {gib(stats.total)} ГиБ · VRAM {stats.gpu==null?'—':
          gib(stats.gpu)+' / '+gib(stats.gpuTotal)+' ГиБ · GPU '+stats.load+'%'}</>}
      </footer>
    </article>
    <dialog ref={dialog} onClose={()=>{setPanel('');nominate('');setSeed(undefined)}}>
      <h2>{panel}</h2>
      {panel==='Безопасность и разрешения'&&<Permissions/>}
      {panel==='Память'&&hasMemory&&!temporary&&<Memory project={project} projects={projects} seed={seed}
        selectTask={n=>{attach(n);dialog.current?.close();input.current?.focus()}}
        visit={chat=>{dialog.current?.close();open(chat,false,chats.find(c=>c.id===chat)?.project||'')}}
        refresh={async (created,action)=>{
          if(action==='save'&&seed&&!seed.source){setText('');drafts.current.delete(selected)}
          if(seed?.source)offer(prev=>({...prev,[seed.source!]:''}))
          setSeed(undefined)
          attach(undefined)
          const state=await call<State>('state')
          setProjects(state.projects)
          if(created){setProject(created);open();dialog.current?.close()}
          else setHistory(await call<Turn[]>('history',{chat:selected,project}))
        }}/>}
      {panel==='Модели' && prefs && <Library assign={name=>{nominate(name);setPanel('Роли')}} catalog={catalog} context={prefs.context} selected={multi?override:model?.name}
        choose={name=>{
          if(multi){pick(name);dialog.current?.close()}
          else void change('save',{...prefs,model:name})
        }}/>}
      {panel==='Роли' && routing && <Roles candidate={candidate} initial={routing} catalog={catalog} apply={v=>{route(v);resetRoute();dialog.current?.close()}}/>}
      {panel==='Ресурсы' && <Resources/>}
      {panel==='Диагностика' && <Diagnostics model={catalog?.models.find(m=>m.name===(actual?.key || override || (multi?latest?.metrics.route?.key:model?.name)))} context={prefs?.context} health={health}/>}
      {panel==='Настройки' && prefs && <form onSubmit={e=>{
        e.preventDefault()
        const values = Object.fromEntries(new FormData(e.currentTarget))
        void change('save',{...prefs,...values,context:Number(values.context),humor:!!values.humor})
      }}>
        <div className="grid">
          {([['name','Имя ассистента'],['user','Ваше имя'],['language','Язык']] as const).map(([k,label])=>
            <label key={k}>{label}<input name={k} defaultValue={prefs[k]} maxLength={k==='language'?32:48}/></label>)}
          <label>Контекст в токенах<input type="number" name="context" min="1024" max="16384" step="512" required defaultValue={prefs.context}/></label>
          <label>Размещение GGUF<select name="placement" defaultValue={prefs.placement}>
            <option value="gpu">Видеокарта (GPU)</option><option value="cpu">Процессор (CPU)</option>
          </select></label>
          {([['tone','Стиль',['Дружелюбный','Нейтральный','Деловой']],['address','Обращение',['ты','вы']],
            ['detail','Подробность',['Кратко','Сбалансированно','Подробно']]] as const).map(([key,label,options])=>
              <label key={key}>{label}<select name={key} defaultValue={prefs[key]}>{options.map(o=><option key={o}>{o}</option>)}</select></label>)}
          <label><input type="checkbox" name="humor" defaultChecked={prefs.humor}/> Умеренный юмор</label>
        </div>
        <label>Дополнительная инструкция<textarea name="instruction" maxLength={600} defaultValue={prefs.instruction}/></label>
        <button className="send">Сохранить</button>
      </form>}
      {panel==='Переименовать' && <><input aria-label="Название" value={title} maxLength={80} onChange={e=>setTitle(e.target.value)}/>
        <button disabled={!title.trim()} onClick={()=>change('rename',{chat:selected,title})}>Сохранить</button></>}
      {panel==='Удалить диалог' && <><p>Удалить «{current?.title}» и все его сообщения вместе с привязанными к ним записями памяти?</p>
        <button className="stop" onClick={()=>change('delete',{chat:selected})}>Удалить навсегда</button></>}
      <button onClick={()=>dialog.current?.close()}>{['Диагностика','Модели','Ресурсы'].includes(panel)?'Закрыть':'Отмена'}</button>
    </dialog>
  </>
}
