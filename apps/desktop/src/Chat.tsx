import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Roles, roles, Choices, TextRoles, type Routing } from './Roles'
import { Resources } from './Resources'
import { Library } from './Library'

type Prefs = {
  placement:'cpu'|'gpu'
  model:string; context:number; user:string; name:string; language:string
  tone:string; address:string; detail:string; humor:boolean; instruction:string
}
type Metrics = { route?:{role:string; reason:string; engine:string; key:string; depth:number; ms:number}; placement?:string; reused?:boolean; first?:number; speed?:number; tokens?:number; limit?:boolean; skipped?:number; load?:number; gpuLayers?:number }
type Turn = { reason?:string; id:string; question:string; answer:string; model:string; status:string; metrics:Metrics }
type State = { routing:Routing; chats:{id:string; title:string}[]; preferences:Prefs }
export type Catalog = {
  engines?:Record<string,string>
  available:boolean
  models:{name:string; label?:string; path?:string; external?:boolean; blocked?:string; size:number; loaded:boolean; quant:string; digest:string|null; verified?:string; engine:string
    format:string; family:string; parameters:string; vram:number|null; modified?:string; version?:string}[]
  resources:{ram:number; total:number; gpu:number|null; gpuTotal:number; load:number}
}
type StorageInfo = {path:string; configured:boolean}
type Details = {context:number|null; capabilities:string[]; version:string}
type Progress = {model?:string;reason?:string;status:string; metrics?:Metrics; delta?:string; error?:string}
declare global {
  interface Window {
    chat: {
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
  const [chats, setChats] = useState<State['chats']>([])
  const [prefs, setPrefs] = useState<Prefs>()
  const [catalog, setCatalog] = useState<Catalog>()
  const [selected, setSelected] = useState(uuid)
  const [rows, setHistory] = useState<Turn[]>([])
  type Job = {chat:string; turn:Turn; stopping:boolean}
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
    if (online) call<Turn[]>('history',{chat:selected}).then(rows=>{
      if (!disposed) setHistory(rows)
    }).catch(()=>setError('Не удалось открыть диалог'))
    return () => { disposed = true }
  },[selected,online])

  useEffect(()=>window.chat.subscribe((id,e)=>{
    const active=jobs.current.get(id)
    if (!active) return
    if (e.error) {
      errors.current.set(active.chat,e.error)
      if (focused.current===active.chat) setError(e.error)
    }
    const turn=active.turn
    active.turn={...turn,model:e.model || turn.model,status:e.status,reason:e.reason,answer:turn.answer+(e.delta || ''),metrics:e.metrics || turn.metrics}
    if (focused.current===active.chat) refreshJobs()
  }),[])
  useEffect(()=>{
    if (feed.current) feed.current.scrollTop = feed.current.scrollHeight
  },[history])

  async function send() {
    const question = text.trim()
    if (!question || !prefs || !canSend ||
        [...jobs.current.values()].some(j=>j.chat===selected)) return
    const id = uuid()
    const turn:Turn={id,question,answer:'',model:'Выбор исполнителя…',status:'loading',metrics:{}}
    resetRoute()
    jobs.current.set(id,{chat:selected,turn,stopping:false})
    refreshJobs()
    errors.current.delete(selected)
    drafts.current.delete(selected)
    setError('')
    setText('')
    try {
      await call('send',{chat:selected,id,text:question,preferences:prefs,role:role||null,override:override||null,parent:parent||null})
      const [saved,state]=await Promise.all([call<Turn[]>('history',{chat:selected}),call<State>('state')])
      if (!saved.some(r=>r.id===id)) {
        drafts.current.set(selected,question)
        if(focused.current===selected) setText(question)
      }
      if(focused.current===selected) setHistory(saved)
      setChats(state.chats)
    } catch {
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
  function open(chat=uuid()) {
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
      if (dialog.current?.open) return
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
      await call(action,data)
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
      <small className="caption">ДИАЛОГИ</small>
      <nav>{[...running.filter(j=>!chats.some(c=>c.id===j.chat)).map(j=>({id:j.chat,title:j.turn.question.slice(0,42)})),...chats].map(c=><button key={c.id} title={c.title}
        className={selected===c.id?'active':''} onClick={()=>open(c.id)}>{running.some(j=>j.chat===c.id)?"◉ ":""}{c.title}</button>)}</nav>
      <button className="models" disabled={busy || !online || !prefs} onClick={()=>show('Модели')}>◫ Модели</button>
      <button className="role-button" disabled={!routing || !online} onClick={()=>show('Роли')}>◇ Роли</button>
      <button className="resource-button" disabled={!online} onClick={()=>show('Ресурсы')}>◔ Ресурсы{running.length?' · '+running.length:''}</button>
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
        <span className="badge">● Локально</span>
      </header>
      {current && <div className="title"><strong>{current.title}</strong>
        <button disabled={busy} onClick={()=>show('Переименовать')}>Переименовать</button>
        <button disabled={busy} onClick={()=>show('Удалить диалог')}>Удалить</button></div>}
      <div className="feed" ref={feed}>
        {!history.length && <div className="welcome"><span>✳</span>
          <h2>С чего начнём{prefs?.user?', '+prefs.user:''}?</h2>
          <p>{!online?'Ожидание ядра…':!catalog?'Проверяем локальные модели…':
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
          <div className="answer">{r.answer}</div>
          <div className="meta">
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
      <div className="composer">
        <textarea aria-label="Сообщение" ref={input} value={text} placeholder="Напишите сообщение…" rows={2}
          onChange={e=>{setText(e.target.value);drafts.current.set(selected,e.target.value)}} maxLength={16000}
          onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();void send()}}}/>
        {busy?<button className="stop" disabled={stopping} onClick={cancel}>{stopping?'Остановка…':'■ Стоп'}</button>:
          <button className="send" disabled={!canSend || !text.trim()} onClick={send}>Отправить ↑</button>}
      </div>
      <footer>
        {online && stats && <>Свободно RAM {gib(stats.ram)} / {gib(stats.total)} ГиБ · VRAM {stats.gpu==null?'—':
          gib(stats.gpu)+' / '+gib(stats.gpuTotal)+' ГиБ · GPU '+stats.load+'%'}</>}
      </footer>
    </article>
    <dialog ref={dialog} onClose={()=>{setPanel('');nominate('')}}>
      <h2>{panel}</h2>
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
      {panel==='Удалить диалог' && <><p>Удалить «{current?.title}» и все его сообщения?</p>
        <button className="stop" onClick={()=>change('delete',{chat:selected})}>Удалить навсегда</button></>}
      <button onClick={()=>dialog.current?.close()}>{['Диагностика','Модели','Ресурсы'].includes(panel)?'Закрыть':'Отмена'}</button>
    </dialog>
  </>
}
