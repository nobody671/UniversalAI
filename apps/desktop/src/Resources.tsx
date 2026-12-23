import { useEffect, useState } from 'react'

type Memory = {ram:number; gpu:number}
type Policy = {
  mode:'manual'|'auto'; residents:number; parallel:number; unit:'GiB'|'%'
  ram:number; gpu:number; retention:'release'|'timer'|'pressure'; seconds:number
}
type Report = {
  policy:Policy; effective:Policy; guard:Memory; reserved:Memory; age:number; notice:string
  stats:{ram:number; total:number; cpu:number; gpu:number|null; gpuTotal:number; load:number}
  sessions:{id:string; title:string; state:string; engine:string; task:string; cost:Memory
    placement:string; context:number; remaining:number|null; vram:number|null}[]
  waiting:{id:string; title:string; reason:string; seconds:number}[]
}
const labels:Record<string,string> = {
  idle:'В памяти', active:'Отвечает', loading:'Загрузка', releasing:'Выгрузка', uncertain:'Выгрузка не подтверждена',
  dynamic:'Размещение движка', gpu:'GPU', cpu:'CPU'
}
const size = (n:number)=>(n/2**30).toFixed(2)
const pair = (m:Memory)=>size(m.ram)+' ГиБ RAM · '+size(m.gpu)+' ГиБ VRAM'
const {call} = window.chat

function Meter({label,free,total}:{label:string;free:number|null;total:number}) {
  return <div><small>{label}</small>
    {free==null ? <p>Нет точных данных</p> : <>
      <strong>{size(free)} ГиБ свободно</strong>
      <meter aria-label={label+' занято'} max={total} value={total-free}/>
      <small>Занято {size(total-free)} из {size(total)} ГиБ</small>
    </>}
  </div>
}

export function Resources() {
  const [data,set] = useState<Report>()
  const [draft,edit] = useState<Policy>()
  const [message,tell] = useState('')
  const [saving,save] = useState(false)
  const [failed,fail] = useState(false)
  useEffect(()=>{
    let active=true, timer=0
    async function refresh(){
      try {
        const d=await call<Report>('resources')
        if(active){set(d);edit(old=>old || d.policy);fail(false)}
      } catch { if(active) fail(true) }
      if(active) timer=window.setTimeout(refresh,1000)
    }
    void refresh()
    return ()=>{active=false;clearTimeout(timer)}
  },[])
  if(failed) return <p role="alert">Нет актуальных данных. Повторяем запрос…</p>
  if(!data || !draft) return <p>Проверяем память…</p>
  const d=data, p=draft
  async function action(kind:'release'|'cancel',id:string){
    try {
      const result=await call<{released?:boolean;found?:boolean}>(kind,{id})
      tell(result.released?'Выгружено':result.found?'Остановка запрошена':'Состояние изменилось. Проверьте список.')
    } catch {tell('Операция не подтверждена')}
  }
  async function apply(){
    save(true)
    try {edit(await call<Policy>('policy',p));tell('Сохранено. Текущие ответы продолжатся.')}
    catch {tell('Проверьте значения и соединение с ядром.')}
    finally {save(false)}
  }
  return <section className="resources">
    <div className="grid">
      <Meter label={'RAM · CPU '+d.stats.cpu+'%'} free={d.stats.ram} total={d.stats.total}/>
      <Meter label={d.stats.gpu==null?'VRAM':'VRAM · GPU '+d.stats.load+'%'} free={d.stats.gpu} total={d.stats.gpuTotal}/>
    </div>
    <small>Замер {d.age} с назад · Системный запас {pair(d.guard)}</small>
    <small>Оценка для сеансов {pair(d.reserved)}</small>
    <h3>В памяти {d.sessions.filter(s=>['active','idle'].includes(s.state)).length} · Отвечают {d.sessions.filter(s=>s.state==='active').length} · В очереди {d.waiting.length}</h3>
    {d.sessions.map(s=><div className="allocation" key={s.id}>
      <strong>{s.title}</strong>
      <small>{s.engine} · {labels[s.placement]} · {s.context} токенов</small>
      <small>Оценка {pair(s.cost)}{s.vram!=null?' · Движок сообщает '+size(s.vram)+' ГиБ VRAM':''}</small>
      <div>{labels[s.state]}{s.remaining!=null?' · выгрузка через '+s.remaining+' с':''}
        {s.task?<button className="stop" onClick={()=>action('cancel',s.task)}>Остановить</button>:
          <button disabled={s.state==='releasing'} onClick={()=>action('release',s.id)}>Выгрузить</button>}
      </div>
    </div>)}
    {d.waiting.map(w=><div className="allocation" key={w.id}>
      <strong>{w.title}</strong>
      <div>{w.reason || 'Проверка памяти'} · {w.seconds} с <button onClick={()=>action('cancel',w.id)}>Отменить</button></div>
      <small>Можно дождаться освобождения памяти, сократить контекст или выбрать меньшую модель.</small>
    </div>)}
    {d.notice && <small>Последнее событие · {d.notice}</small>}
    <form onSubmit={e=>{e.preventDefault();void apply()}}>
      <label>Управление ресурсами<select name="mode" value={p.mode} onChange={e=>edit({...p,mode:e.target.value as Policy['mode']})}>
        <option value="auto">Автоматически</option><option value="manual">Вручную</option>
      </select></label>
      {p.mode==='auto'?<p>Приложение само проверит память, сохранит недавно использованные модели и при необходимости освободит место.</p>:<>
        <p>Ноль снимает выбранный лимит. Проверка свободной памяти остаётся включённой. Лимиты относятся к оценке перед запуском.</p>
        <div className="grid">
          {(['residents','parallel','ram','gpu'] as const).map((field,i)=>
            <label key={field}>{['Моделей в памяти','Ответов одновременно','Бюджет RAM','Бюджет VRAM'][i]}
              <input type="number" name={field} min="0" step={i<2?1:0.1} max={i>=2 && p.unit==='%'?100:undefined}
                value={p[field] || ''} placeholder="0 · без лимита" onChange={e=>edit({...p,[field]:Number(e.target.value)})}/>
            </label>)}
          <label>Единицы бюджета<select value={p.unit} onChange={e=>edit({...p,unit:e.target.value as Policy['unit']})}>
            <option value="GiB">ГиБ</option><option value="%">% от полной памяти</option>
          </select></label>
          <label>После ответа<select name="retention" value={p.retention} onChange={e=>edit({...p,retention:e.target.value as Policy['retention']})}>
            <option value="timer">Удерживать по таймеру</option><option value="release">Выгружать сразу</option>
            <option value="pressure">До нехватки памяти</option>
          </select></label>
          {p.retention==='timer' && <label>Простой в секундах<input type="number" min="1" max="86400" required
            value={p.seconds || ''} onChange={e=>edit({...p,seconds:Number(e.target.value)})}/></label>}
        </div>
      </>}
      <button className="send" disabled={saving}>Применить</button>
      <span role="status">{message}</span>
    </form>
  </section>
}
