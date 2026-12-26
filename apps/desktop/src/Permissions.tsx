import {useEffect,useState} from 'react'

type Rule={id:string;tool:string;deny:boolean;resource:string;operation:string;project:string
  recursive:boolean;duration:string;expires:number;limit:number;exact:boolean}
type State={mode:number;tools:number;durable:boolean;rules:Rule[];pending:string[]}
const modes=['Только общение','Чтение','Подготовка без изменений','С подтверждением','Ограниченная автономность']
const duration:Record<string,string>={once:'Разово',task:'На задачу',session:'До закрытия',temporary:'Временно',permanent:'До отзыва'}

export function Permissions(){
  const [data,set]=useState<State>()
  const [note,status]=useState('')
  async function act(action='state',key=''){
    try{
      if(action!=='state'){
        const ok=await window.chat.permissions(action,key)
        status(ok?'Политика обновлена':'Отменено или запрос устарел')
      }
      set(await window.chat.permissions('state','') as State)
    }catch{status('Проверить права не удалось. Проверьте соединение с ядром.')}
  }
  useEffect(()=>{void act()},[])
  return <section className="permissions">
    <p>Режим определяет предел доступа до закрытия приложения. Для каждого объекта нужны отдельные права.</p>
    <button className="stop" onClick={()=>void act('reset')}>Отозвать все разрешения</button>
    <button onClick={()=>void act()}>Обновить</button>
    <p role="status">{note}</p>
    {data&&<>
      <label>Режим доступа <select value={data.mode} onChange={e=>void act('level',e.target.value)}>
        {modes.map((m,i)=><option key={i} value={i}>{i} · {m}</option>)}</select></label>
      {!data.tools&&<p>Инструменты компьютера пока не подключены. Выбор режима сам по себе не даёт доступ к файлам и приложениям.</p>}
      {!data.durable&&<p>В этом профиле доступные разрешения действуют максимум до закрытия приложения.</p>}
      <h3>Ожидают подтверждения</h3>
      {!data.pending.length&&<p>Новых запросов нет</p>}
      {data.pending.map(id=><button key={id} onClick={()=>void act('review',id)}>Проверить запрос · {id.slice(0,8)}</button>)}
      <h3>Разрешения и запреты</h3>
      {!data.rules.length&&<p>Нет выданных прав и дополнительных запретов.</p>}
      {data.rules.map(r=><div key={r.id}>
        <strong>{r.deny?'Запрет':'Разрешение'} · {r.tool} · {r.operation}</strong>
        <p>{r.resource} · {r.exact?'Точная операция':r.recursive?'Включая вложенные объекты':'Только выбранный объект'}</p>
        <p>Проект {r.project||'не выбран'} · {duration[r.duration]}
          {r.expires>0&&' до '+new Date(r.expires*1000).toLocaleString()}
          {r.limit>0&&' · осталось '+r.limit}</p>
        <button onClick={()=>void act('revoke',r.id)}>{r.deny?'Снять запрет':'Отозвать'}</button>
      </div>)}
    </>}
  </section>
}
