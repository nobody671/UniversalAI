import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './styles.css'
import { Chat } from './Chat'

declare global {
  interface Window { core: { check(): Promise<string> } }
}
const messages: Record<string, string> = {
  starting: 'Запуск ядра…', online: 'Ядро подключено',
  offline: 'Ядро остановлено. Перезапустите приложение.',
  missing: 'Python недоступен. Проверьте установку по README.',
  timeout: 'Время запуска истекло. Перезапустите приложение.',
  error: 'Нет ответа от ядра', stopping: 'Завершение работы…'
}

function App() {
  const [status, setStatus] = useState('starting')
  const [time, setTime] = useState('')
  const [feedback, setFeedback] = useState('')
  const manual = useRef(() => {})
  useEffect(() => {
    let timer: number
    let disposed = false
    let current = 'starting'
    let checking = false
    let pending: Promise<string> | undefined

    // A click can share an in-flight probe. Only its manual caller publishes the result.
    async function check(byHand = false) {
      if (checking || disposed) return
      checking = byHand
      clearTimeout(timer)
      if (byHand) setFeedback('checking')
      const visible = byHand && new Promise(resolve => setTimeout(resolve, 450))
      pending ??= window.core.check().catch(() => 'error')
      const result = await pending
      pending = undefined
      if (!byHand && checking) return
      if (visible) await visible
      if (disposed) return

      const stamp = new Date().toLocaleTimeString('ru-RU')
      if (byHand) {
        setFeedback(result === 'online' ? 'Проверка пройдена · ' + stamp : 'Проверка не пройдена · ' + stamp)
      } else if (current !== result) {
        setFeedback('')
      }
      current = result
      setStatus(result)
      setTime(stamp)
      checking = false
      timer = window.setTimeout(() => void check(), result === 'starting' ? 200 : 3000)
    }
    manual.current = () => void check(true)
    void check()
    return () => { disposed = true; clearTimeout(timer) }
  }, [])
  const busy = feedback === 'checking'
  const health = <section className="health">
      <strong>{messages[status]}</strong>
      <button onClick={() => manual.current()} disabled={busy || status === 'starting'} aria-busy={busy}>
        {busy ? 'Проверяем…' : 'Проверить соединение'}
      </button>
      <p className="feedback" aria-live="polite" data-ok={status === 'online'}>
        {busy ? 'Проверяем связь с ядром…' : feedback}
      </p>
      <small>Проверено <time>{time || '—'}</time></small>
    </section>
  return <Chat online={status === 'online'} health={health}
    core={<h1 role="status" data-state={status}>{messages[status]}</h1>}/>
}

createRoot(document.getElementById('root')!).render(<App/>)
