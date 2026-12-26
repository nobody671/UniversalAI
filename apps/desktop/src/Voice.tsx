import {useEffect,useImperativeHandle,useRef,useState,type Ref} from 'react'
import {Capture,Speaker,isTaskStop} from './audio'
import {createPortal} from 'react-dom'

const defaults={mic:'',sink:'',stt:'',tts:'',voice:'',key:'F8',language:'ru',
  output:'text',auto:false,mute:false,volume:0.8,rate:1}
type Options={stt:Record<string,string[]>;tts:Record<string,string[]>}
const keys=['F2','F4','F7','F8','F9']
export type Control={
  reset():void
  begin(id:string):void
  stop():void
  event(id:string,status:string,delta?:string):void
}
type Props={captureStop?:()=>undefined|(()=>void);ref:Ref<Control>;online:boolean;draft:(value:string,auto:boolean)=>void
  hide:(id:string)=>void}

export function Voice({ref,online,draft,hide,captureStop}:Props){
  const [prefs,set]=useState(defaults)
  const [options,available]=useState<Options>({stt:{},tts:{}})
  const [devices,list]=useState<MediaDeviceInfo[]>([])
  const [state,status]=useState('')
  const [sound,report]=useState('')
  const [ready,loaded]=useState(false)
  const panel=useRef<HTMLDialogElement>(null)
  const capture=useRef<Capture|null>(null)
  const timer=useRef(0)
  const speaker=useRef<Speaker|null>(null)
  const task=useRef('')
  const captureAction=useRef(captureStop)
  captureAction.current=captureStop
  const stopTarget=useRef<undefined|(()=>void)>(undefined)
  const deliver=useRef(draft)
  deliver.current=draft
  const canRecord=online && ready && !prefs.mute && !!options.stt[prefs.stt]?.length
  function devicesNow(){
    void navigator.mediaDevices.enumerateDevices().then(list).catch(()=>status('Устройства недоступны'))
  }
  useEffect(()=>{
    if(!online){reset();return}
    let disposed=false
    Promise.all([window.chat.voiceSettings(),window.chat.call<Options>('voices')]).then(([saved,data])=>{
      if(disposed)return
      const p={...defaults,...saved}
      if(!keys.includes(p.key))p.key=defaults.key
      p.auto=p.auto===true
      if(!['both','audio','text'].includes(p.output))p.output='text'
      if(!data.stt[p.stt])p.stt=Object.keys(data.stt)[0]||''
      if(!data.tts[p.tts])p.tts=Object.keys(data.tts)[0]||''
      if(!p.voice)p.voice=data.tts[p.tts]?.[0]||''
      available(data);set(p);loaded(true)
    }).catch(()=>status('Голос недоступен'))
    return ()=>{disposed=true;reset()}
  },[online])

  function stop(){
    speaker.current?.stop()
    speaker.current=null
    report('')
  }
  function abort(){
    clearTimeout(timer.current)
    capture.current?.close()
    capture.current=null
    if(task.current)void window.chat.call('stopSpeech',{id:task.current}).catch(()=>{})
    task.current=''
    status('')
  }
  function reset(){abort();stop()}
  function update(change:Partial<typeof defaults>){
    const value={...prefs,...change}
    reset()
    set(value)
    void window.chat.voiceSettings(value).catch(()=>status('Настройки не сохранены'))
  }
  useImperativeHandle(ref,()=>({
    reset,stop,
    begin(id){
      reset()
      if(prefs.output==='text')return
      if(!options.tts[prefs.tts]?.includes(prefs.voice)){report('Голос недоступен');return}
      if(prefs.output==='audio')hide(id)
      speaker.current=new Speaker(id,prefs,report,()=>{
        if(speaker.current?.id===id)stop()
      })
    },
    event(id,s,delta){
      if(speaker.current?.id!==id)return
      if(['error','cancelled','interrupted'].includes(s))stop()
      else speaker.current.push(delta||'',s==='done')
    }
  }))

  async function release(){
    const c=capture.current
    if(!c)return
    clearTimeout(timer.current)
    capture.current=null
    const pcm=c.close(true)
    if(!pcm){status('Удерживайте до появления «Слушаю»');return}
    const id=task.current=crypto.randomUUID()
    status('Распознаю…')
    try{
      const result=await window.chat.call<{text?:string;error?:string}>('speech',{
        id,engine:prefs.stt,language:prefs.language,kind:'stt',pcm
      })
      if(id!==task.current)return
      task.current=''
      status(result.error||'')
      if(result.text && stopTarget.current && isTaskStop(result.text)){
        stopTarget.current()
        status('Запрошена остановка задачи')
        return
      }
      if(result.text)deliver.current(result.text,prefs.auto)
    }catch{
      if(task.current===id){task.current='';status('Распознавание прервано')}
    }
  }
  function start(){
    if(!canRecord || capture.current || task.current)return
    stop()
    stopTarget.current=captureAction.current?.()
    const c=capture.current=new Capture()
    status('Подключаю…')
    const fail=()=>{
      if(capture.current===c){abort();status('Микрофон недоступен. Проверьте устройство и разрешения.')}
    }
    void c.start(prefs.mic,()=>void release(),fail).then(()=>{
      if(capture.current!==c)return
      status('Слушаю · до 30 с')
      devicesNow()
      timer.current=window.setTimeout(()=>void release(),30000)
    }).catch(fail)
  }
  useEffect(()=>{
    const down=(e:KeyboardEvent)=>{
      if(e.isTrusted && e.code===prefs.key && !e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey &&
        !document.querySelector('dialog[open]') && canRecord){
        e.preventDefault()
        if(!e.repeat)start()
      }
    }
    const up=(e:KeyboardEvent)=>{if(e.code===prefs.key)void release()}
    const blur=()=>{if(capture.current)abort()}
    window.addEventListener('keydown',down)
    window.addEventListener('keyup',up)
    window.addEventListener('blur',blur)
    return ()=>{
      window.removeEventListener('keydown',down)
      window.removeEventListener('keyup',up)
      window.removeEventListener('blur',blur)
    }
  },[prefs,canRecord])

  function audioChoices(kind:MediaDeviceKind){
    return devices.filter(d=>d.kind===kind && d.deviceId).map((d,i)=>
      <option key={d.deviceId} value={d.deviceId}>{d.label||'Устройство '+(i+1)}</option>)
  }
  const voices=options.tts[prefs.tts]||[]
  return <div className="voice">
    <button disabled={!canRecord||!!task.current} data-ptt={prefs.key}
      onPointerDown={e=>{if(e.isTrusted && e.button===0){e.currentTarget.setPointerCapture(e.pointerId);start()}}}
      onPointerUp={()=>void release()} onPointerCancel={abort} onLostPointerCapture={()=>{if(capture.current)abort()}}>
      {prefs.mute?'Микрофон выкл.':'● Удерживайте · '+prefs.key}</button>
    <button disabled={!ready} onClick={()=>{abort();devicesNow();panel.current?.showModal()}}>Голос · {prefs.output==='text'?'текст':prefs.output==='audio'?'звук':'текст + звук'}</button>
    {state&&<span role="status">{state}</span>}
    {(capture.current||task.current)&&<button onClick={abort}>Отменить ввод</button>}
    {sound&&<span role="status">{sound}</span>}
    {speaker.current&&<button onClick={stop}>Стоп звук</button>}
    {createPortal(<dialog className="voice-panel" ref={panel} onClose={()=>{if(speaker.current?.id==='preview')stop()}}>
      <h2>Голос</h2>
      <div className="voice-grid">
        <fieldset><legend>Ввод · Push-to-Talk</legend>
          <label>Микрофон<select value={prefs.mic} onChange={e=>update({mic:e.target.value})}>
            <option value="">Системный</option>{audioChoices('audioinput')}</select></label>
          <small>Названия могут появиться после первого нажатия микрофона.</small>
          <label>Распознавание<select value={prefs.stt} onChange={e=>update({stt:e.target.value})}>
            {Object.keys(options.stt).map(n=><option key={n}>{n}</option>)}</select></label>
          {!options.stt[prefs.stt]?.length&&<p>Нет модели распознавания. Доступен текстовый ввод.</p>}
          <label>Язык<select value={prefs.language} onChange={e=>update({language:e.target.value})}>
            <option value="ru">Русский</option><option value="en">English</option><option value="auto">Авто</option></select></label>
          <label>Удерживать в окне приложения<select value={prefs.key} onChange={e=>update({key:e.target.value})}>
            {keys.map(k=><option key={k}>{k}</option>)}</select></label>
          <label><input type="checkbox" checked={prefs.mute} onChange={e=>update({mute:e.target.checked})}/> Отключить микрофон</label>
          <label><input type="checkbox" checked={prefs.auto} onChange={e=>update({auto:e.target.checked})}/> Отправлять без проверки</label>
          <small>По умолчанию текст можно исправить перед отправкой.</small>
        </fieldset>
        <fieldset><legend>Ответ</legend>
          <label>Вывод<select value={prefs.output} onChange={e=>update({output:e.target.value})}>
            <option value="text">Текст</option><option value="both">Текст и голос</option><option value="audio">Голос · текст свёрнут</option></select></label>
          <label>Устройство<select value={prefs.sink} onChange={e=>update({sink:e.target.value})}>
            <option value="">Системное</option>{audioChoices('audiooutput')}</select></label>
          <label>Синтез<select value={prefs.tts} onChange={e=>update({tts:e.target.value,voice:options.tts[e.target.value][0]||''})}>
            {Object.keys(options.tts).map(n=><option key={n}>{n}</option>)}</select></label>
          <label>Голос<select value={prefs.voice} onChange={e=>update({voice:e.target.value})}>
            {voices.map(n=><option key={n}>{n}</option>)}</select></label>
          {!voices.length&&<p>Русские голоса недоступны. Ответ останется текстовым.</p>}
          <label>Темп ×{prefs.rate}<input type="range" min=".75" max="1.5" step=".05" value={prefs.rate} onChange={e=>update({rate:+e.target.value})}/></label>
          <label>Громкость {Math.round(prefs.volume*100)}%<input type="range" min="0" max="1" step=".05" value={prefs.volume} onChange={e=>update({volume:+e.target.value})}/></label>
          <button disabled={!voices.includes(prefs.voice)} onClick={()=>{
            stop()
            speaker.current=new Speaker('preview',prefs,report)
            speaker.current.push('Здравствуйте! Так звучит мой голос.',true)
          }}>Прослушать</button>
          {sound&&<button onClick={stop}>Стоп · {sound}</button>}
        </fieldset>
      </div>
      <button className="send" onClick={()=>panel.current?.close()}>Готово</button>
    </dialog>,document.body)}
  </div>
}
