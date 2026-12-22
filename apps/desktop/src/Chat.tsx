import { useEffect, useRef, useState, type ReactNode } from 'react'

type Prefs = {
  model:string; context:number; user:string; name:string; language:string
  tone:string; address:string; detail:string; humor:boolean; instruction:string
}
type Metrics = { first?:number; speed?:number; tokens?:number; limit?:boolean; skipped?:number }
type Turn = { id:string; question:string; answer:string; model:string; status:string; metrics:Metrics }
type State = { chats:{id:string; title:string}[]; preferences:Prefs }
type Catalog = {
  available:boolean
  models:{name:string; size:number; loaded:boolean; quant:string; digest:string; verified?:string}[]
  resources:{ram:number; total:number; gpu:number|null; gpuTotal:number; load:number}
}
type Progress = {status:string; metrics?:Metrics; delta?:string; error?:string}
declare global {
  interface Window {
    chat: {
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

export function Chat({ online, health }:{online:boolean; health:ReactNode}) {
  const [chats, setChats] = useState<State['chats']>([])
  const [prefs, setPrefs] = useState<Prefs>()
  const [catalog, setCatalog] = useState<Catalog>()
  const [selected, setSelected] = useState(uuid)
  const [history, setHistory] = useState<Turn[]>([])
  const [text, setText] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [panel,setPanel] = useState('')
  const [title,setTitle] = useState('')
  const [copied,setCopied] = useState('')
  const job = useRef('')
  const dialog = useRef<HTMLDialogElement>(null)
  const feed = useRef<HTMLDivElement>(null)
  const input = useRef<HTMLTextAreaElement>(null)
  const current = chats.find(c=>c.id === selected)
  const model = catalog?.models.find(m=>m.name === prefs?.model)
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
        setPrefs(p => p && !p.model && data.models.length ? {...p,model:data.models[0].name} : p)
      } catch { if (!disposed) setCatalog(undefined) }
      if (!disposed) timer = window.setTimeout(refresh, 3000)
    }
    call<State>('state').then(data => {
      if (disposed) return
      setChats(data.chats)
      setPrefs(data.preferences)
      if (data.chats.length) setSelected(data.chats[0].id)
      void refresh()
    }).catch(()=>setError('Не удалось открыть хранилище'))
    return () => { disposed = true; clearTimeout(timer) }
  }, [online])

  useEffect(() => {
    let disposed = false
    setHistory([])
    setError('')
    if (online) call<Turn[]>('history',{chat:selected}).then(rows=>{
      if (!disposed) setHistory(rows)
    }).catch(()=>setError('Не удалось открыть диалог'))
    return () => { disposed = true }
  },[selected,online])

  useEffect(()=>window.chat.subscribe((id,e)=>{
    if (job.current !== id) return
    if (e.error) setError(e.error)
    setHistory(rows=>rows.map(r=>r.id !== id ? r : {...r,status:e.status,
      answer:r.answer+(e.delta || ''),metrics:e.metrics || r.metrics}))
  }),[])
  useEffect(()=>{
    if (feed.current) feed.current.scrollTop = feed.current.scrollHeight
  },[history])

  async function send() {
    const question = text.trim()
    if (!question || !prefs || !model || job.current || !online) return
    const id = uuid()
    job.current = id
    setBusy(true)
    setError('')
    setText('')
    setHistory(rows=>[...rows,{id,question,answer:'',model:prefs.model,status:'loading',metrics:{}}])
    try {
      await call('send',{chat:selected,id,text:question,preferences:prefs})
      const rows = await call<Turn[]>('history',{chat:selected})
      if (!rows.some(r=>r.id===id)) setText(question)
      setHistory(rows)
      setChats((await call<State>('state')).chats)
    } catch {
      setError('Не удалось завершить запрос. Проверьте соединение и историю.')
      setHistory(rows=>rows.map(r=>r.id===id ? {...r,status:'error'} : r))
      setText(question)
    } finally {
      job.current = ''
      setBusy(false)
      setStopping(false)
      requestAnimationFrame(()=>input.current?.focus())
    }
  }
  async function cancel() {
    if (!job.current) return
    setStopping(true)
    try {
      const result = await call<{found:boolean}>('cancel',{id:job.current})
      if (!result.found) setStopping(false)
    } catch { setStopping(false); setError('Не удалось подтвердить остановку') }
  }
  function open(chat=uuid()) {
    if (job.current) return
    setSelected(chat)
    setText('')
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
      if (action==='delete') open()
      dialog.current?.close()
    } catch { dialog.current?.close(); setError('Не удалось сохранить. Проверьте значения полей.') }
  }

  return <>
    <aside>
      <div className="brand"><span>✳</span> UniversalAI</div>
      {health}
      <button className="new" disabled={busy} onClick={()=>open()}>＋ Новый чат</button>
      <small className="caption">ДИАЛОГИ</small>
      <nav>{chats.map(c=><button key={c.id} title={c.title} disabled={busy}
        className={selected===c.id?'active':''} onClick={()=>open(c.id)}>{c.title}</button>)}</nav>
      <button className="settings" disabled={busy || !prefs} onClick={()=>show('Настройки')}>⚙ Настройки</button>
    </aside>
    <article>
      <header>
        <select aria-label="Локальная модель" disabled={busy || !catalog?.models.length} value={model?.name || ''}
          title={model && (model.verified?'Чат проверен · '+model.verified:'Модель не проверена')+' · '+model.digest}
          onChange={e=>void change('save',{...prefs,model:e.target.value})}>
          {!model && <option value="">{catalog?.models.length?'Выберите модель':'Нет локальной модели'}</option>}
          {catalog?.models.map(m=><option key={m.name}>{m.name}</option>)}
        </select>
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
            !catalog.available?'Движок недоступен. Проверьте установку Ollama.':
            !model?'Выберите установленную локальную модель.':
            'Диалог останется на этом компьютере.'}</p>
          {model && <small>{model.quant} · {(model.size/1e9).toFixed(2)} ГБ · {model.verified?
            'Чат проверен · '+model.verified:'Модель не проверена'}</small>}
        </div>}
        {history.map(r=><div className="turn" key={r.id}>
          <div className="question">{r.question}</div>
          <small className="byline">✳ {prefs?.name || 'UniversalAI'} · {r.model}</small>
          <div className="answer">{r.answer}</div>
          <div className="meta">
            {labels[r.status] && <span>{labels[r.status]}</span>}
            {r.metrics.first != null && <span>Первый фрагмент {r.metrics.first} с</span>}
            {r.metrics.speed != null && <span>{r.metrics.speed} ток/с · {r.metrics.tokens} ток.</span>}
            {!!r.metrics.skipped && <span>Пропущено пар: {r.metrics.skipped}</span>}
            {r.metrics.limit && <span>Лимит ответа</span>}
            {r.answer && <button onClick={()=>navigator.clipboard.writeText(r.answer).then(()=>setCopied(r.id))
              .catch(()=>setError('Буфер обмена недоступен'))}>{copied===r.id?'Скопировано':'Копировать'}</button>}
          </div>
        </div>)}
      </div>
      {error && <div role="alert">{error}</div>}
      <div className="composer">
        <textarea aria-label="Сообщение" ref={input} value={text} placeholder="Напишите сообщение…" rows={2}
          onChange={e=>setText(e.target.value)} maxLength={16000}
          onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();void send()}}}/>
        {busy?<button className="stop" disabled={stopping} onClick={cancel}>{stopping?'Остановка…':'■ Стоп'}</button>:
          <button className="send" disabled={!online || !model || !text.trim()} onClick={send}>Отправить ↑</button>}
      </div>
      <footer>
        <span>{!catalog?'Проверка…':!catalog.available?'Движок недоступен':model?.loaded?'Модель в памяти':'Ожидание'}</span>
        {stats && <>Свободно RAM {gib(stats.ram)} / {gib(stats.total)} ГиБ · VRAM {stats.gpu==null?'—':
          gib(stats.gpu)+' / '+gib(stats.gpuTotal)+' ГиБ · GPU '+stats.load+'%'}</>}
      </footer>
    </article>
    <dialog ref={dialog} onClose={()=>setPanel('')}>
      <h2>{panel}</h2>
      {panel==='Настройки' && prefs && <form onSubmit={e=>{
        e.preventDefault()
        const values = Object.fromEntries(new FormData(e.currentTarget))
        void change('save',{...prefs,...values,context:Number(values.context),humor:!!values.humor})
      }}>
        <div className="grid">
          {([['name','Имя ассистента'],['user','Ваше имя'],['language','Язык']] as const).map(([k,label])=>
            <label key={k}>{label}<input name={k} defaultValue={prefs[k]} maxLength={k==='language'?32:48}/></label>)}
          <label>Контекст в токенах<input type="number" name="context" min="1024" max="16384" step="512" required defaultValue={prefs.context}/></label>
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
      <button onClick={()=>dialog.current?.close()}>Отмена</button>
    </dialog>
  </>
}
