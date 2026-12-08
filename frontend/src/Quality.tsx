import { useEffect, useState } from 'react'
import { api } from './api'
import './quality.css'

type Offer = { name: string; document?: string; filename?: string; price_rub: string | number }
type Position = { rank: number; expected: Offer[]; actual: Offer | null; match: boolean; reason: string }
type Observation = { points: number; seconds: number; notes: string; answers_raw: string }
type Team = {
  name: string; points: number; maximum: number; ratio: number; seconds: number; source: string
  metric: string; summary_text?: string; summary_source?: string; exact_points: number; set_points: number
  observations?: Observation[]
}
type Query = {
  id: string; query: string; seconds: number; points: number; set_points: number
  returned: number; positions: Position[]; warnings: string[]; historical: Record<string, number>
}
type Report = {
  generated_at: string; note: string; preparation?: {seconds: number}
  corpus: {documents: number; file: string; ocr?: number}; comparison: Team[]; queries: Query[]
  reference_note?: string | null
}

const num = (v: number, digits = 1) => v.toLocaleString('ru-RU', {maximumFractionDigits: digits})
const duration = (seconds: number) => seconds < 1 ? num(seconds * 1000, 3) + ' мс' : num(seconds) + ' с'
const offerLabel = (offer: Offer) =>
  [offer.document || offer.filename, offer.name, num(Number(offer.price_rub), 2) + ' ₽'].join(' · ')

function Chart({teams, time}: {teams: Team[]; time?: boolean}) {
  const max = time ? Math.max(...teams.map(t => t.seconds), 0.001) : 1
  return <section className="card panel q-chart">
    <h3>{time ? 'Время ответа' : 'Точное совпадение позиций'}</h3>
    <p className="muted">{time ? 'Среднее по пяти запросам' : 'Документ, модель и цена на одном месте в выдаче'}</p>
    <ul>{teams.map(team => {
      const value = time ? team.seconds : team.exact_points / team.maximum
      const label = time ? duration(value) : num(value * 100) + '%'
      return <li key={team.name}>
        <span>{team.name}</span>
        <span className="q-track" aria-hidden="true">
          <i className={team.observations ? '' : 'q-current'}
             style={{width: (100 * value / max) + '%', minWidth: value ? '2px' : 0}} />
        </span>
        <b>{label}</b>
      </li>
    })}</ul>
  </section>
}

function QueryDetail({q, index, teams}: {q: Query; index: number; teams: Team[]}) {
  return <details className="q-case">
    <summary>
      <b>{q.id}</b><span>{q.query}</span><strong>{q.points} / {q.positions.length}</strong>
      <span className="q-time">{duration(q.seconds)}</span>
    </summary>
    <div className="q-detail">
      {q.warnings?.length > 0 && <p>{q.warnings.join('. ')}</p>}
      <div className="q-scroll"><table className="table">
        <thead><tr><th>Место</th><th>Эталон</th><th>Supplier AI</th><th>Проверка</th></tr></thead>
        <tbody>{q.positions.map(p => <tr key={p.rank}><td>{p.rank}</td>
          <td>{p.expected.map(offerLabel).join(' или ')}</td>
          <td>{p.actual ? offerLabel(p.actual) : '—'}</td><td>{p.reason}</td></tr>)}</tbody>
      </table></div>
      <details className="q-observations"><summary>Исторические ответы и замечания проверяющего</summary>
        {teams.filter(t => t.observations).map(team => {
          const obs = team.observations![index]
          return <article key={team.name}><h4>{team.name}</h4>
            <p className="q-text">{obs.answers_raw}</p><p className="q-text muted">{obs.notes}</p>
          </article>
        })}
      </details>
    </div>
  </details>
}

export default function Quality() {
  const [report, setReport] = useState<Report | null>(null)
  const [hasSmartphones, setHasSmartphones] = useState<boolean | null>(null)
  const [loading, setLoading] = useState(true)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    let live = true
    api('/api/quality').then((value: Report | {report: null; has_smartphones?: boolean}) => {
      if (!live) return
      if (value && 'comparison' in value) {
        setReport(value)
        setHasSmartphones(true)
      } else {
        setReport(null)
        if (value && 'has_smartphones' in value) setHasSmartphones(Boolean(value.has_smartphones))
      }
    }).catch((err: Error) => { if (live) setError(err.message) })
      .finally(() => { if (live) setLoading(false) })
    return () => { live = false }
  }, [])
  async function run() {
    setRunning(true)
    setError('')
    try {
      const value = await api('/api/quality', {method: 'POST'})
      setReport(value)
      setHasSmartphones(true)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось выполнить оценку')
    } finally {
      setRunning(false)
    }
  }
  return <div className="stack quality-view">
    <div className="toolbar q-tools">
      <button className="btn primary" onClick={run} disabled={running || loading}>
        {running ? 'Выполняется оценка…' : 'Запустить оценку'}</button>
      {report && <div className="q-export"><span className="muted">Скачать отчёт</span>
        {['csv', 'json', 'md'].map(ext => <a key={ext} className="btn"
            href={'/api/quality/export?format=' + ext} download={'supplier-ai.' + ext}>{ext.toUpperCase()}</a>)}
      </div>}
    </div>
    {error && <p role="alert" className="q-warning">{error}</p>}
    {loading && <p role="status">Загрузка…</p>}
    {!loading && !error && !report && <p className="muted">
      {hasSmartphones === false
        ? 'Сначала загрузите КП со смартфонами в разделе «Документы», затем нажмите «Запустить оценку».'
        : 'Нажмите «Запустить оценку», чтобы проверить качество поиска по загруженным КП смартфонов.'}
    </p>}
    {report && <>
      <section className="card panel q-panel">
        <header><h3>Сравнение решений</h3><span className="muted">Замер {new Date(report.generated_at).toLocaleString('ru-RU')}</span></header>
        <div className="q-scroll"><table className="table">
          <thead><tr><th>Решение</th><th>Баллы</th><th>Доля</th><th>Среднее время</th><th>Источник</th></tr></thead>
          <tbody>{report.comparison.map(t => <tr key={t.name}><td><strong>{t.name}</strong></td>
            <td>{t.points} / {t.maximum}</td><td>{num(100 * t.ratio)}%</td><td>{duration(t.seconds)}</td>
            <td>{t.metric} · {t.source}</td></tr>)}</tbody>
        </table></div>
        <p className="muted q-note">У Школы 21 в сводке Excel указано 14/25 (56%). Сумма оценок по запросам даёт 12/25 (48%).</p>
        {report.reference_note && <p className="muted q-note">{report.reference_note}</p>}
      </section>
      <div className="q-grid"><Chart teams={report.comparison} /><Chart teams={report.comparison} time /></div>
      <section className="card panel q-panel">
        <header><h3>Результаты по запросам</h3><span className="muted">{report.corpus.documents} PDF · {report.queries.length} запросов</span></header>
        <p className="muted q-note">Откройте запрос, чтобы сравнить выдачу с эталоном и увидеть исходные ответы команд.</p>
        {report.queries.map((q, index) => <QueryDetail key={q.id} q={q} index={index} teams={report.comparison} />)}
        {report.preparation && <p className="muted q-note">Наполнение базы с доступным кэшем заняло {duration(report.preparation.seconds)}. Время первоначального OCR отдельно не измерялось.</p>}
      </section>
    </>}
  </div>
}
