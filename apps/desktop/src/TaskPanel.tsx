import {useEffect,useImperativeHandle,useRef,useState,type Ref} from 'react'

type Snapshot={key:string;state:string;done:number;total:number;busy:boolean;final:boolean;reason:string}
export type TaskHandle={capture:()=>undefined|(()=>void)}
type Props={ref:Ref<TaskHandle>;chat:string;project:string;temporary:boolean;note?:string}
const labels:Record<string,string>={
  ready:'Готово к запуску',waiting_approval:'Нужно подтверждение',waiting_resources:'Ожидание ресурсов',
  running:'Выполняется',verifying:'Проверка',completed:'Выполнено',failed:'Ошибка или отказ',
  cancelled:'Отменено',paused:'Пауза',timeout:'Время истекло',partial:'Выполнено частично',
  interrupted:'Прервано',unknown:'Результат неизвестен · не повторять без проверки'
}

export function TaskPanel({ref,chat,project,temporary,note}:Props){
  const [job,set]=useState<Snapshot|null>(null)
  const [scenario,choose]=useState('normal')
  const [error,warn]=useState('')
  const [pending,lock]=useState(false)
  const seq=useRef(0)
  async function act(action:string,key=''){
    const n=++seq.current
    if(action!=='state')lock(true)
    try{
      const data=await window.chat.call<Snapshot|null>('taskLab',{
        chat,project,temporary,key,action,scenario,note:action==='start'?note:undefined})
      if(n===seq.current){set(data);if(action!=='state')warn('')}
    }catch{
      if(n===seq.current)warn('Проверьте состояние задачи, проект и доступ к памяти.')
    }finally{if(n===seq.current)lock(false)}
  }
  useImperativeHandle(ref,()=>({capture:()=>job&&!job.final?()=>void act('cancel',job.key):undefined}))
  useEffect(()=>{
    if(pending || (job?.final && !job.busy))return
    const id=window.setTimeout(()=>void act('state'),seq.current?400:0)
    return ()=>clearTimeout(id)
  },[job,pending,error])
  const button=(action:string,text:string)=><button data-act={action} disabled={pending}
    onClick={()=>void act(action,job?.key)}>{text}</button>
  return <section className="task-lab" data-state={job?.state||'empty'}>
    <strong>ТЕСТ · изолированный профиль</strong>
    {!job?<><select aria-label="Тестовый сценарий" value={scenario} onChange={e=>choose(e.target.value)}>
      <option value="normal">Счётчик · 3 шага</option><option value="slow">Долгий шаг</option>
      <option value="failure">Ошибка на шаге 2</option><option value="hang">Поздний ответ</option>
      <option value="ram">Дефицит RAM</option><option value="gpu">Дефицит VRAM</option>
    </select>{button('start','Начать тест')}</>:<>
      <span role="status">{job.key.slice(0,8)} · {labels[job.state]} · {job.done}/{job.total}</span>
      <progress aria-label="Завершено шагов" value={job.done} max={job.total}/>
      {job.final?job.busy?'Ждём выхода обработчика':button('dismiss','Закрыть результат'):<>
        {job.state==='waiting_approval'&&!job.busy&&button('confirm','Решить')}
        {job.state==='paused'?(!job.busy&&button('resume','Продолжить')):button('pause','Пауза')}
        {button('cancel','Стоп задачу')}
      </>}
      <small>{job.reason || (!job.final?'PTT · «Останови задачу». Пауза между шагами.':'')}</small>
    </>}
    {error&&<span role="alert">{error}</span>}
  </section>
}
