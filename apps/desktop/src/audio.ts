// PCM mono, 16 kHz, no MediaRecorder blobs or file-backed URLs.
export class Capture {
  private stream?: MediaStream
  private context?: AudioContext
  private node?: ScriptProcessorNode
  private closed=false
  private samples=new Int16Array(480000)
  private length=0

  async start(device:string, full:()=>void, failed:()=>void){
    const stream=await navigator.mediaDevices.getUserMedia({
      audio:{channelCount:1,...(device?{deviceId:{exact:device}}:{})},video:false
    })
    if(this.closed){stream.getTracks().forEach(t=>t.stop());return}
    this.stream=stream
    stream.getAudioTracks()[0].onended=failed
    const ctx=this.context=new AudioContext({sampleRate:16000})
    const src=ctx.createMediaStreamSource(stream)
    const node=this.node=ctx.createScriptProcessor(1024,1,1)
    node.onaudioprocess=e=>{
      if(this.closed)return
      for(const sample of e.inputBuffer.getChannelData(0)){
        this.samples[this.length++]=Math.round(32767*Math.min(1,Math.max(-1,sample)))
        if(this.length===this.samples.length){full();break}
      }
    }
    src.connect(node)
    node.connect(ctx.destination) // output remains silent
    await ctx.resume()
  }

  close(send=false){
    this.closed=true
    this.stream?.getTracks().forEach(t=>t.stop())
    if(this.node){this.node.onaudioprocess=null;this.node.disconnect()}
    if(this.context)void this.context.close()
    let raw=''
    if(send){
      const bytes=new Uint8Array(this.samples.buffer,0,this.length*2)
      for(let i=0;i<bytes.length;i+=8192)raw+=String.fromCharCode(...bytes.subarray(i,i+8192))
    }
    this.samples.fill(0)
    return btoa(raw)
  }
}

export function phrases(value:string,final=false){
  const parts:string[]=[]
  let rest=value
  while(rest){
    const end=rest.match(/^.{1,280}?(?:[.!?…](?=\s)|\n)/s)
    const cut=end?.[0].length || (rest.length>280?Math.max(160,rest.lastIndexOf(' ',280)):final?rest.length:0)
    if(!cut)break
    const phrase=rest.slice(0,cut).replace(/https?:\/\/\S+|[*#_`>]/g,' ').trim()
    if(phrase)parts.push(phrase)
    rest=rest.slice(cut)
  }
  return {parts,rest}
}

export class Speaker {
  private context?:AudioContext
  private source?:AudioBufferSourceNode
  private pending=''
  private code=false
  private queue:string[]=[]
  private working=false
  private final=false
  private closed=false
  private task=''
  private finish?:()=>void

  constructor(readonly id:string,private settings:{tts:string;voice:string;sink:string;volume:number;rate:number},
    private report:(status:string)=>void,private done=()=>{}){}

  stop(){
    this.closed=true
    this.pending=''
    this.queue=[]
    if(this.task)void window.chat.call('stopSpeech',{id:this.task}).catch(()=>{})
    this.source?.stop()
    this.finish?.()
    if(this.context)void this.context.close()
    this.report('')
  }

  push(delta:string,final=false){
    if(this.closed||this.final)return
    this.final=final
    this.pending+=delta
    let pos
    while((pos=this.pending.indexOf('```'))>=0){
      if(!this.code)this.queue.push(...phrases(this.pending.slice(0,pos),true).parts)
      this.code=!this.code
      this.pending=this.pending.slice(pos+3)
    }
    if(!this.code){
      const {parts,rest}=phrases(this.pending,final)
      this.pending=rest
      this.queue.push(...parts)
    }else this.pending=this.pending.slice(-2)
    if(!this.working && this.queue.length)void this.play()
    else if(!this.working && final)this.done()
  }

  private async play(){
    this.working=true
    try{
      const {tts,voice,sink,volume,rate}=this.settings
      const ctx=this.context??=new AudioContext()
      if(sink)await (ctx as AudioContext & {setSinkId:(id:string)=>Promise<void>}).setSinkId(sink)
      await ctx.resume()
      while(this.queue.length&&!this.closed){
        this.task=crypto.randomUUID()
        this.report('Синтез…')
        const r=await window.chat.call<{wav:string;error?:string}>('speech',{
          kind:'tts',id:this.task,engine:tts,voice,text:this.queue.shift()
        })
        this.task=''
        if(this.closed)return
        if(r.error){this.report(r.error);this.queue=[];break}
        const bytes=Uint8Array.from(atob(r.wav),c=>c.charCodeAt(0))
        const audio=await ctx.decodeAudioData(bytes.buffer)
        if(this.closed)return
        const src=this.source=ctx.createBufferSource()
        src.buffer=audio
        src.playbackRate.value=rate
        const gain=ctx.createGain()
        gain.gain.value=volume
        src.connect(gain).connect(ctx.destination)
        this.report('Говорю')
        await new Promise<void>(resolve=>{
          this.finish=resolve
          src.onended=()=>resolve()
          src.start()
        })
        if(!this.closed)this.report('')
      }
    }catch{
      if(!this.closed)this.report('Звук недоступен. Проверьте голос и устройство.')
      this.queue=[]
    }finally{
      this.working=false
      if(!this.closed && this.final && !this.queue.length)this.done()
    }
  }
}

export function isTaskStop(text:string){
  return /^(стоп задачу|останови задачу)[.!?]*$/iu.test(text.trim())
}
