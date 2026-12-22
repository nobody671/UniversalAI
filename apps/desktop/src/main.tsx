import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './styles.css'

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
  async function check() {
    try { setStatus(await window.core.check()) }
    catch { setStatus('error') }
    setTime(new Date().toLocaleTimeString('ru-RU'))
  }
  useEffect(() => {
    void check()
    const timer = setInterval(check, status === 'starting' ? 200 : 3000)
    return () => clearInterval(timer)
  }, [status])
  return <>
    <header><b>UniversalAI</b><small>v0.1.0</small></header>
    <section>
      <svg width="86" height="72" viewBox="0 0 86 72" aria-hidden="true">
        {[0, 1, 2].map(i => <ellipse key={i} cx="43" cy="36" rx="38" ry="14"
          transform={'rotate(' + (i*60) + ' 43 36)'} fill="none" stroke="#61ddce" strokeWidth="2"/>)}
        <circle cx="43" cy="36" r="5" fill="#61ddce"/>
      </svg>
      <p>Локальный режим</p>
      <h1 role="status" data-state={status}>{messages[status]}</h1>
      <button onClick={check}>Проверить соединение</button>
    </section>
    <footer>Последняя проверка <time>{time || '—'}</time></footer>
  </>
}

createRoot(document.getElementById('root')!).render(<App/>)
