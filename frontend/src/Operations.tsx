import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { AlertCircle, Check, ChevronRight, ExternalLink, FileText, FolderOpen, Layers, RefreshCw, Search, Upload } from 'lucide-react';
import { api } from './api';
import './operations.css';

type DocumentRow = {
  id: number; filename: string; date?: string; status: string; stage?: string;
  progress?: number; attempts?: number; error?: string; items?: number;
};
type Item = {
  id?: number; name?: string; price?: string; price_rub?: number | string;
  currency?: string; status?: string; evidence?: string; page?: number; model?: string;
};
type Attribute = { key: string; name: string; dtype: string; unit?: string; aliases?: string[] };
type Category = { id: number; name: string; status: string; attributes: Attribute[] };
type Candidate = {
  id: number; name: string; value: unknown; category: string; filename: string;
  document_id: number; evidence?: string; unit?: string; dtype?: string;
};
type SchemaData = { categories: Category[]; candidates: Candidate[] };
type Review = { id: number; document_id: number; offer_id?: number; filename: string; reason: string;
  evidence?: string; page?: number; name?: string; price?: string; currency?: string;
  exchange_rate?: string; supplier?: string };

const states: Record<string,string> = {
  new:'Загружен', queued:'В очереди', pending:'На согласовании', parsing:'Распознавание',
  processing:'Обработка', validation:'Проверка данных', done:'Обработан', partial:'Частично',
  valid:'Проверено', error:'Ошибка', failed:'Ошибка', review:'Требует проверки',
  rejected:'Отклонено', active:'Утверждено', approved:'Утверждено',
};
const types: Record<string,string> = { number:'Число', integer:'Целое', string:'Текст', boolean:'Да / нет', enum:'Выбор' };
const statusLabel = (v?:string) => v ? states[v] || v : '—';
const currencyFmt = (value:unknown, currency='RUB') => {
  if (value == null || value === '' || !Number.isFinite(Number(value))) return '—';
  return Number(value).toLocaleString('ru-RU', { maximumFractionDigits: 2 })+' '+(currency==='RUB'?'₽':currency);
};
const errorText = (error:unknown) => error instanceof Error ? error.message : String(error);
const pdf = (id:number,page=1) => '/api/documents/'+id+'/pdf#page='+page;
const post = (data:unknown):RequestInit => ({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});

function useResource<T>(url:string) {
  const [data,setData] = useState<T | null>(null);
  const [error,setError] = useState('');
  const seq = useRef(0);
  const reload = useCallback(async () => {
    const current=++seq.current;
    try {
      const next:T = await api(url);
      if(current===seq.current){ setData(next); setError(''); }
    } catch(e){ if(current===seq.current) setError(errorText(e)); }
  },[url]);
  useEffect(()=>{setData(null);setError('');void reload();return ()=>{seq.current++;};},[reload]);
  return {data,error,reload};
}

function Notice({error,children}:{error?:boolean;children?:ReactNode}) {
  return children ? <div className={'op-notice '+(error?'op-error':'')} role={error?'alert':'status'}>
    {error?<AlertCircle size={16}/>:<Check size={16}/>} {children}</div> : null;
}
function Empty({children}:{children:ReactNode}){
  return <div className="op-empty"><FolderOpen size={23}/><span>{children}</span></div>;
}
function Status({value}:{value:string}){
  return <span className={'op-status op-s-'+value}>{statusLabel(value)}</span>;
}
function PdfLink({id,page}:{id:number;page?:number}){
  return <a className="op-link" href={pdf(id,page)} target="_blank" rel="noreferrer">Исходный PDF <ExternalLink size={14}/></a>;
}
function Filter({value,onChange,placeholder}:{value:string;onChange:(s:string)=>void;placeholder:string}){
  return <label className="op-filter"><Search size={16}/><input aria-label={placeholder} placeholder={placeholder}
    value={value} onChange={e=>onChange(e.target.value)}/></label>;
}

function DocumentDetail({doc,onChange}:{doc:DocumentRow;onChange:()=>Promise<void>}){
  const detail = useResource<Item[]>('/api/documents/'+doc.id+'/items');
  const [tab,setTab] = useState('items');
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState('');
  useEffect(()=>{void detail.reload();},[doc.status,doc.items,detail.reload]);
  async function retry(){
    setError('');setBusy(true);
    try{await api('/api/documents/'+doc.id+'/retry?paid=false',{method:'POST'});await onChange();await detail.reload();}
    catch(e){setError(errorText(e));}finally{setBusy(false);}
  }
  return <section className="panel op-detail">
    <div className="op-head"><div className="op-icon"><FileText size={21}/></div><div><h3>{doc.filename}</h3>
      <p>{doc.date||'Дата в КП не указана'}</p></div></div>
    <div className="op-facts"><div><small>Статус</small><Status value={doc.status}/></div>
    <div><small>Товарные строки</small><strong>{doc.items??detail.data?.length??'—'}</strong></div>
    <div><small>Попытки</small><strong>{doc.attempts??'—'}</strong></div></div>
    {['processing','queued','new'].includes(doc.status)&&<div role="status" className="op-progress">
      {statusLabel(doc.stage)} · {doc.progress??0}% <progress max="100" value={doc.progress??0}/></div>}
    <Notice error>{doc.error||error||detail.error}</Notice>
    <div className="op-tabs">{[['items','Позиции'],['pdf','Оригинал']].map(([key,label])=>
      <button type="button" className={tab===key?'selected':''} key={key} onClick={()=>setTab(key)}>{label}</button>)}</div>
    {tab==='pdf'?<iframe className="op-pdf" title={'Оригинал '+doc.filename} src={pdf(doc.id)}/>:
      detail.data===null?<p className="muted">Загрузка позиций…</p>:detail.data.length===0?<Empty>Извлечённых позиций пока нет</Empty>:
      <div className="op-lines">{detail.data.map((item,i)=><details key={item.id??i}>
        <summary><span>{item.name||item.model||'Без названия'}</span><strong>{currencyFmt(item.price_rub??item.price,item.price_rub!=null?'RUB':item.currency)}</strong></summary>
        <p>{item.evidence||'Исходный фрагмент не сохранён'}</p>
        <PdfLink id={doc.id} page={item.page}/>
      </details>)}</div>}
    <div className="op-footer"><PdfLink id={doc.id}/>
      {!['processing','queued','new'].includes(doc.status)&&<button className="btn" disabled={busy||(doc.attempts??0)>=4} onClick={retry}><RefreshCw size={15}/> Повторить локально</button>}</div>
  </section>;
}

export function Documents(){
  const {data,error,reload}=useResource<DocumentRow[]>('/api/documents');
  const [query,setQuery]=useState(''), [state,setState]=useState('');
  const [selected,setSelected]=useState<number|null>(null);
  const [busy,setBusy]=useState(false),[notice,setNotice]=useState(''),[failure,setFailure]=useState('');
  const file=useRef<HTMLInputElement>(null);
  const pending=data?.some(d=>['queued','processing','new'].includes(d.status));
  useEffect(()=>{if(!pending)return;const id=window.setInterval(()=>void reload(),1400);return ()=>clearInterval(id);},[pending,reload]);
  async function upload(f?:File){
    if(!f||busy)return;
    setBusy(true);setFailure('');setNotice('');
    try{const body=new FormData();body.append('file',f);
      const response=await api('/api/documents',{method:'POST',body});
      setQuery('');setState('');await reload();
      const first=response.documents?.[0];
      if(first)setSelected(first.id);
      setNotice(response.queued===0?'Все загруженные документы уже есть в базе.':
        'Принято в обработку: '+response.queued+(response.duplicates?' · Дубликатов: '+response.duplicates:''));}
    catch(e){setFailure(errorText(e));}finally{setBusy(false);if(file.current)file.current.value='';}
  }
  const rows=(data||[]).filter(d=>(!state||d.status===state)&&d.filename.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  const doc=rows.find(d=>d.id===selected)||rows[0];
  return <div className="op-workspace">
    <div className="op-upload" onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault();void upload(e.dataTransfer.files[0]);}}>
      <div className="op-icon"><Upload size={22}/></div><div><h3>Загрузить предложение</h3><p>Перетащите PDF или ZIP в эту область</p></div>
      <input ref={file} type="file" accept=".pdf,.zip" hidden onChange={e=>void upload(e.target.files?.[0])}/>
      <button className="btn primary" disabled={busy} onClick={()=>file.current?.click()}>{busy?'Загрузка…':'Выбрать файл'}</button></div>
    <Notice error>{error||failure}</Notice><Notice>{notice}</Notice>
    <div className="op-split"><section className="panel op-list">
      <div className="op-listhead"><h3>Документы</h3><span className="op-count">{data?.length??'…'}</span></div>
      <div className="op-controls"><Filter value={query} onChange={setQuery} placeholder="Найти по имени файла"/>
      <select aria-label="Статус документа" value={state} onChange={e=>setState(e.target.value)}><option value="">Все статусы</option>
      {[...new Set(data?.map(d=>d.status))].map(s=><option key={s} value={s}>{statusLabel(s)}</option>)}</select></div>
      <div className="op-scroll">{rows.map(d=><button type="button" key={d.id} className={'op-listrow '+(doc?.id===d.id?'current':'')} onClick={()=>setSelected(d.id)}>
        <FileText size={18}/><span><b>{d.filename}</b><small>{d.date||'Дата не указана'} · {d.items??0} поз.</small></span><Status value={d.status}/></button>)}
        {!rows.length&&<Empty>{data?'Нет документов по выбранным условиям':'Загрузка документов…'}</Empty>}</div></section>
      {doc?<DocumentDetail key={doc.id} doc={doc} onChange={reload}/>:<section className="panel"><Empty>Выберите документ</Empty></section>}</div>
  </div>;
}

function CandidateForm({c,categories,save,busy}:{c:Candidate;categories:Category[];save:(url:string,d:unknown)=>Promise<void>;busy:boolean}){
  const [name,setName]=useState(c.name),[dtype,setDtype]=useState(c.dtype||'string'),[unit,setUnit]=useState(c.unit||''),[target,setTarget]=useState('');
  const attrs=categories.find(cat=>cat.name===c.category)?.attributes||[];
  const url='/api/candidates/'+c.id;
  return <article className="op-proposal">
    <div className="op-listhead"><h4>{c.name}</h4><span className="op-tag">{c.category}</span></div>
    <p>Извлечено значение <b>{String(c.value??'—')}</b> · <PdfLink id={c.document_id}/></p>
    <details><summary>Основание · {c.filename}</summary><blockquote>{c.evidence||'Фрагмент не указан'}</blockquote></details>
    <div className="op-fields"><label>Название<input value={name} onChange={e=>setName(e.target.value)}/></label>
      <label>Тип<select value={dtype} onChange={e=>setDtype(e.target.value)}>{Object.entries(types).map(([v,t])=><option key={v} value={v}>{t}</option>)}</select></label>
      <label>Единица<input value={unit} placeholder="Например, Вт" onChange={e=>setUnit(e.target.value)}/></label></div>
    <div className="op-actions"><button className="btn primary" disabled={busy||!name.trim()} onClick={()=>void save(url,{action:'approve',name:name.trim(),dtype,unit:unit.trim()||null})}>Утвердить</button>
    <button className="btn" disabled={busy} onClick={()=>void save(url,{action:'reject'})}>Отклонить</button></div>
    {attrs.length>0&&<div className="op-merge"><select aria-label="Существующая характеристика" value={target} onChange={e=>setTarget(e.target.value)}>
      <option value="">Выберите существующую характеристику</option>{attrs.map(a=><option key={a.key} value={a.key}>{a.name}</option>)}</select>
      <button className="btn" disabled={busy||!target} onClick={()=>void save(url,{action:'merge',key:target})}>Объединить</button></div>}
  </article>;
}

export function Schema(){
  const {data,error,reload}=useResource<SchemaData>('/api/schema');
  const [tab,setTab]=useState('registry'),[selected,setSelected]=useState<number|null>(null),[q,setQ]=useState('');
  const [failure,setFailure]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false);
  async function save(url:string,d:unknown){setFailure('');setNotice('');setBusy(true);try{await api(url,post(d));await reload();setNotice('Решение сохранено');}
    catch(e){setFailure(errorText(e));}finally{setBusy(false);}}
  const cats=data?.categories||[], pending=cats.filter(c=>c.status==='pending'), candidates=data?.candidates||[];
  const visible=cats.filter(c=>c.name.toLocaleLowerCase().includes(q.toLocaleLowerCase()));
  const cat=visible.find(c=>c.id===selected)||visible[0];
  return <div className="op-workspace"><div className="op-tabs">
    <button className={tab==='registry'?'selected':''} onClick={()=>setTab('registry')}>Реестр категорий</button>
    <button className={tab==='inbox'?'selected':''} onClick={()=>setTab('inbox')}>Согласование <span className="op-count">{pending.length+candidates.length}</span></button></div>
    <Notice error>{error||failure}</Notice><Notice>{notice}</Notice>
    {tab==='registry'?<div className="op-split"><section className="panel op-list">
      <div className="op-controls"><Filter value={q} onChange={setQ} placeholder="Найти категорию"/></div>
      <div className="op-scroll">{visible.map(c=><button key={c.id} className={'op-listrow '+(c.id===cat?.id?'current':'')} onClick={()=>setSelected(c.id)}>
        <Layers size={18}/><span><b>{c.name}</b><small>Характеристик · {c.attributes?.length??0}</small></span><ChevronRight size={15}/></button>)}
        {!visible.length&&<Empty>{data?'Категории не найдены':'Загрузка реестра…'}</Empty>}</div></section>
      <section className="panel op-detail">{cat?<><div className="op-listhead"><h3>{cat.name}</h3><Status value={cat.status}/></div>
      <div className="op-tablewrap"><table><thead><tr><th>Характеристика</th><th>Тип</th><th>Ед.</th></tr></thead><tbody>
      {cat.attributes?.map(a=><tr key={a.key}><td><b>{a.name}</b><small>{a.key}</small>{!!a.aliases?.length&&<small>{a.aliases.join(', ')}</small>}</td><td>{types[a.dtype]||a.dtype}</td><td>{a.unit||'—'}</td></tr>)}</tbody></table></div>
      {!cat.attributes?.length&&<Empty>Характеристик пока нет</Empty>}</>:<Empty>Выберите категорию</Empty>}</section></div>:
      <section className="panel op-detail"><h3>На согласовании</h3>
      {pending.map(c=><article className="op-proposal" key={c.id}><div className="op-listhead"><h4>{c.name}</h4><span className="op-tag">Новая категория</span></div>
      <div className="op-actions"><button className="btn primary" disabled={busy} onClick={()=>void save('/api/categories/'+c.id,{action:'approve',name:c.name})}>Утвердить категорию</button>
      <button className="btn" disabled={busy} onClick={()=>void save('/api/categories/'+c.id,{action:'reject'})}>Отклонить</button></div></article>)}
      {candidates.map(c=><CandidateForm key={c.id} c={c} categories={cats} save={save} busy={busy}/>)}
      {!pending.length&&!candidates.length&&<Empty>{data?'Все изменения рассмотрены':'Загрузка предложений…'}</Empty>}</section>}
  </div>;
}

function Correction({review,onChange}:{review:Review;onChange:()=>Promise<void>}){
  const [fields,setFields]=useState({name:review.name||'',supplier:review.supplier||'',price:review.price??'',currency:review.currency||'RUB',exchange_rate:review.exchange_rate??''});
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[showPdf,setShowPdf]=useState(false);
  function update(key:keyof typeof fields,value:string){setFields(prev=>({...prev,[key]:value}));}
  async function submit(action:'approve'|'reject'){
    setBusy(true);setError('');
    const data=action==='reject'?{action}:{action,...fields,price:String(fields.price).replace(',','.'),exchange_rate:fields.currency==='RUB'?undefined:String(fields.exchange_rate).replace(',','.')};
    try{await api('/api/reviews/'+review.id,post(data));await onChange();}
    catch(e){setError(errorText(e));}finally{setBusy(false);}
  }
  async function retry(){
    setBusy(true);setError('');
    try{await api('/api/documents/'+review.document_id+'/retry?paid=false',{method:'POST'});await onChange();}
    catch(e){setError(errorText(e));}finally{setBusy(false);}
  }
  const save=(e:FormEvent)=>{e.preventDefault();void submit('approve');};
  return <section className="panel op-detail"><div className="op-listhead"><h3>{review.offer_id?'Проверка предложения':'Проверка документа'}</h3><PdfLink id={review.document_id} page={review.page}/></div>
    <div className="op-reason"><AlertCircle size={17}/><span>{review.reason}</span></div>
    <div className="op-evidence"><div className="op-listhead"><h4>Фрагмент источника</h4><button className="op-textbtn" onClick={()=>setShowPdf(!showPdf)}>{showPdf?'Показать текст':'Показать PDF'}</button></div>
      {showPdf?<iframe className="op-pdf" title="Исходная страница" src={pdf(review.document_id,review.page)}/>:<blockquote>{review.evidence||'Фрагмент не извлечён. Откройте оригинал для сверки.'}</blockquote>}</div>
    {!review.offer_id?<><Notice error>{error}</Notice><div className="op-actions">
      <button className="btn primary" disabled={busy} onClick={()=>void retry()}>Повторить извлечение</button>
      <button className="btn" disabled={busy} onClick={()=>void submit('reject')}>Отклонить документ</button></div></>:
    <form onSubmit={save}><div className="op-formgrid">
    <label>Наименование<input value={fields.name} onChange={e=>update('name',e.target.value)} required/></label>
    <label>Поставщик<input value={fields.supplier} readOnly={Boolean(review.supplier)} onChange={e=>update('supplier',e.target.value)} required/></label>
    <label>Цена за единицу<input inputMode="decimal" value={fields.price} onChange={e=>update('price',e.target.value)} required/></label>
    <label>Валюта<select value={fields.currency} onChange={e=>update('currency',e.target.value)}>{['RUB','USD','EUR','CNY'].map(c=><option key={c}>{c}</option>)}</select></label>
    {fields.currency!=='RUB'&&<label>Курс из документа<input inputMode="decimal" value={fields.exchange_rate} onChange={e=>update('exchange_rate',e.target.value)} required/></label>}</div>
    <Notice error>{error}</Notice><div className="op-actions"><button className="btn primary" disabled={busy}>Сохранить и утвердить</button>
    <button type="button" className="btn" disabled={busy} onClick={()=>void submit('reject')}>Отклонить</button></div></form>}
  </section>;
}

export function ReviewPanel(){
  const {data,error,reload}=useResource<Review[]>('/api/reviews'),[selected,setSelected]=useState<number|null>(null),[q,setQ]=useState('');
  const visible=(data||[]).filter(r=>(r.filename+' '+r.name+' '+r.reason).toLocaleLowerCase().includes(q.toLocaleLowerCase()));
  const row=visible.find(r=>r.id===selected)||visible[0];
  return <div className="op-workspace"><Notice error>{error}</Notice><div className="op-split"><section className="panel op-list">
    <div className="op-listhead"><h3>Очередь проверки</h3><span className="op-count">{data?.length??'…'}</span></div>
    <div className="op-controls"><Filter value={q} onChange={setQ} placeholder="Найти документ или позицию"/></div>
    <div className="op-scroll">{visible.map(r=><button key={r.id} className={'op-listrow '+(row?.id===r.id?'current':'')} onClick={()=>setSelected(r.id)}>
      <FileText size={18}/><span><b>{r.name||r.filename}</b><small>{r.filename}</small></span><ChevronRight size={15}/></button>)}
      {!visible.length&&<Empty>{data?'Нет позиций для проверки':'Загрузка очереди…'}</Empty>}</div></section>
    {row?<Correction key={row.id} review={row} onChange={reload}/>:<section className="panel"><Empty>Нет выбранной позиции</Empty></section>}</div></div>;
}
