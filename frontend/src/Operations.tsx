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
type Category = { id: number; name: string; key?: string; aliases?: string[]; status: string; attributes: Attribute[] };
type Candidate = {
  id: number; name: string; value: unknown; values?: unknown[]; count?: number; category: string; filename: string;
  document_id: number; evidence?: string; unit?: string; dtype?: string;
};
type NotificationRow = {
  id: number; kind: string; message: string; status: string;
  category_id?: number | null; category_name?: string | null;
  attribute_id?: number | null; attribute_key?: string | null;
  attribute_name?: string | null; attribute_dtype?: string | null; attribute_unit?: string | null;
  document_id?: number | null; filename?: string | null; details?: Record<string, unknown>;
};
type SchemaData = { categories: Category[]; candidates: Candidate[]; notifications?: NotificationRow[] };
type Review = { id: number; document_id: number; offer_id?: number; filename: string; reason: string;
  evidence?: string; scanned_text?: string; recognized_text?: string|null; document_status?: string; ocr?: boolean; doc_date?: string; page?: number; name?: string; category?: string;
  price?: string; currency?: string; exchange_rate?: string; suggested_price?: string | null; suggested_reason?: string | null;
  supplier?: string; quantity?:string; line_total?:string; category_id?:number; field_crops?:Record<string,string>; supplier_known?: boolean; suppliers?: string[]; unit?: string; attribute_errors?:Record<string,{name:string;unit?:string;number?:string;crop?:string;value:unknown}>; review_fields?: string[] };

const states: Record<string,string> = {
  new:'Загружен', queued:'В очереди', pending:'На согласовании', parsing:'Распознавание', extraction:'Извлечение Gemini',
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
    try{await api('/api/documents/'+doc.id+'/retry',{method:'POST'});await onChange();await detail.reload();}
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
    <div className="op-tabs">{[['items','Позиции'],['pdf',/\.(docx|eml)$/i.test(doc.filename)?'Предпросмотр':'Оригинал']].map(([key,label])=>
      <button type="button" className={tab===key?'selected':''} key={key} onClick={()=>setTab(key)}>{label}</button>)}</div>
    {tab==='pdf'?<iframe className="op-pdf" title={'Оригинал '+doc.filename} src={pdf(doc.id)}/>:
      detail.data===null?<p className="muted">Загрузка позиций…</p>:detail.data.length===0?<Empty>Извлечённых позиций пока нет</Empty>:
      <div className="op-lines">{detail.data.map((item,i)=><details key={item.id??i}>
        <summary><span>{item.name||item.model||'Без названия'}</span><strong>{currencyFmt(item.price_rub??item.price,item.price_rub!=null?'RUB':item.currency)}</strong></summary>
        <p>{item.evidence||'Исходный фрагмент не сохранён'}</p>
        <PdfLink id={doc.id} page={item.page}/>
      </details>)}</div>}
    <div className="op-footer"><PdfLink id={doc.id}/>
      {/\.(docx|eml)$/i.test(doc.filename)&&<a className="btn" href={'/api/documents/'+doc.id+'/original'} download>Скачать оригинал</a>}
      {!['processing','queued','new'].includes(doc.status)&&<button className="btn" disabled={busy||(doc.attempts??0)>=4} onClick={retry}><RefreshCw size={15}/> Повторить обработку</button>}</div>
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
  async function upload(files:FileList|null){
    if(!files?.length||busy)return;
    setBusy(true);setFailure('');setNotice('');
    try{const body=new FormData();
      for(const picked of Array.from(files))body.append('file',picked);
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
    <div className="op-upload" onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault();void upload(e.dataTransfer.files);}}>
      <div className="op-icon"><Upload size={22}/></div><div><h3>Загрузить предложения</h3><p>Перетащите PDF, DOCX, EML, ZIP или RAR</p></div>
      <input ref={file} type="file" accept=".pdf,.docx,.eml,.zip,.rar" multiple hidden onChange={e=>void upload(e.target.files)}/>
      <button className="btn primary" disabled={busy} onClick={()=>file.current?.click()}>{busy?'Загрузка…':'Выбрать файлы'}</button></div>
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
  const sampleValues = c.values?.length ? c.values.map(v=>String(v)).join(', ') : String(c.value??'—');
  return <article className="op-proposal">
    <div className="op-listhead"><h4>{c.name} {(c.count??1)>1&&<span className="op-count">в {c.count} поз.</span>}</h4><span className="op-tag">{c.category}</span></div>
    <p>Извлечено: <b>{sampleValues}</b> · <PdfLink id={c.document_id}/></p>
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

function NotificationCard({n,categories,save,busy}:{n:NotificationRow;categories:Category[];save:(url:string,d:unknown)=>Promise<void>;busy:boolean}){
  const cat = categories.find(c=>c.id===n.category_id);
  const [catName,setCatName] = useState(n.category_name||cat?.name||'');
  const [mergeCat,setMergeCat] = useState('');
  const [attrName,setAttrName] = useState(n.attribute_name||'');
  const [attrDtype,setAttrDtype] = useState(n.attribute_dtype||'string');
  const [attrUnit,setAttrUnit] = useState(n.attribute_unit||'');
  const [mergeAttr,setMergeAttr] = useState('');
  const isCat = n.kind==='category_added' || (n.kind==='critical' && !n.attribute_key);
  const otherCats = categories.filter(c=>c.id!==n.category_id && c.status==='active');
  const otherAttrs = (cat?.attributes||[]).filter(a=>a.key!==n.attribute_key);
  return <article className="op-proposal">
    <div className="op-listhead">
      <h4>{n.message}</h4>
      <span className={'op-tag '+(n.kind==='critical'?'op-tag-warn':'op-tag-new')}>{n.kind==='critical'?'Требует проверки':'Автодобавлено'}</span>
    </div>
    <p>{n.filename ? <>Источник: {n.filename}{n.document_id && <> · <PdfLink id={n.document_id}/></>}</> : 'Проверьте название и при необходимости исправьте'}</p>
    {isCat && n.category_id && <>
      <div className="op-inline">
        <input aria-label="Название категории" value={catName} onChange={e=>setCatName(e.target.value)} placeholder="Название категории"/>
        <button className="btn" disabled={busy||!catName.trim()} onClick={()=>void save('/api/categories/'+n.category_id,{action:'rename',name:catName.trim()})}>Переименовать</button>
        <button className="btn primary" disabled={busy} onClick={()=>void save('/api/notifications/'+n.id+'/ack',{})}>Подтвердить</button>
      </div>
      {otherCats.length>0 && <div className="op-merge">
        <select aria-label="Объединить с категорией" value={mergeCat} onChange={e=>setMergeCat(e.target.value)}>
          <option value="">Объединить с существующей категорией…</option>
          {otherCats.map(c=><option key={c.id} value={String(c.id)}>{c.name}</option>)}
        </select>
        <button className="btn" disabled={busy||!mergeCat} onClick={()=>void save('/api/categories/'+n.category_id,{action:'merge',key:mergeCat})}>Объединить</button>
      </div>}
    </>}
    {!isCat && n.category_id && n.attribute_key && <>
      <div className="op-fields">
        <label>Название<input value={attrName} onChange={e=>setAttrName(e.target.value)}/></label>
        <label>Тип<select value={attrDtype} onChange={e=>setAttrDtype(e.target.value)}>{Object.entries(types).map(([v,t])=><option key={v} value={v}>{t}</option>)}</select></label>
        <label>Единица<input value={attrUnit} placeholder="Например, дБ" onChange={e=>setAttrUnit(e.target.value)}/></label>
      </div>
      <div className="op-actions">
        <button className="btn" disabled={busy||!attrName.trim()} onClick={()=>void save('/api/categories/'+n.category_id+'/attributes/'+n.attribute_key,{action:'rename',name:attrName.trim(),dtype:attrDtype,unit:attrUnit.trim()})}>Сохранить правки</button>
        <button className="btn primary" disabled={busy} onClick={()=>void save('/api/notifications/'+n.id+'/ack',{})}>Подтвердить</button>
        <button className="btn" disabled={busy} onClick={()=>void save('/api/categories/'+n.category_id+'/attributes/'+n.attribute_key,{action:'reject'})}>Удалить</button>
      </div>
      {otherAttrs.length>0 && <div className="op-merge">
        <select aria-label="Объединить с характеристикой" value={mergeAttr} onChange={e=>setMergeAttr(e.target.value)}>
          <option value="">Объединить с существующей характеристикой…</option>
          {otherAttrs.map(a=><option key={a.key} value={a.key}>{a.name}</option>)}
        </select>
        <button className="btn" disabled={busy||!mergeAttr} onClick={()=>void save('/api/categories/'+n.category_id+'/attributes/'+n.attribute_key,{action:'merge',key:mergeAttr})}>Объединить</button>
      </div>}
    </>}
    {!n.category_id && <div className="op-actions"><button className="btn primary" disabled={busy} onClick={()=>void save('/api/notifications/'+n.id+'/ack',{})}>Подтвердить</button></div>}
  </article>;
}

function PendingCategoryCard({c,categories,save,busy}:{c:Category;categories:Category[];save:(url:string,d:unknown)=>Promise<void>;busy:boolean}){
  const [name,setName]=useState(c.name),[mergeTo,setMergeTo]=useState('');
  const targets=categories.filter(x=>x.id!==c.id&&x.status==='active');
  return <article className="op-proposal">
    <div className="op-listhead"><h4>{c.name}</h4><span className="op-tag op-tag-warn">Требует проверки</span></div>
    <div className="op-inline"><input aria-label="Название категории" value={name} onChange={e=>setName(e.target.value)}/>
      <button className="btn primary" disabled={busy||!name.trim()} onClick={()=>void save('/api/categories/'+c.id,{action:'approve',name:name.trim()})}>Утвердить</button>
      <button className="btn" disabled={busy} onClick={()=>void save('/api/categories/'+c.id,{action:'reject'})}>Отклонить</button></div>
    {targets.length>0&&<div className="op-merge"><select aria-label="Объединить с категорией" value={mergeTo} onChange={e=>setMergeTo(e.target.value)}>
      <option value="">Объединить с существующей категорией…</option>{targets.map(t=><option key={t.id} value={String(t.id)}>{t.name}</option>)}</select>
      <button className="btn" disabled={busy||!mergeTo} onClick={()=>void save('/api/categories/'+c.id,{action:'merge',key:mergeTo})}>Объединить</button></div>}
  </article>;
}

export function Schema(){
  const {data,error,reload}=useResource<SchemaData>('/api/schema');
  const [target]=useState(()=>new URLSearchParams(location.hash.split('?')[1]));
  const [tab,setTab]=useState('registry'),[selected,setSelected]=useState<number|null>(Number(target.get('category'))||null),[q,setQ]=useState('');
  const [failure,setFailure]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false);
  const [editingCat,setEditingCat]=useState(false),[catName,setCatName]=useState(''),[mergeCat,setMergeCat]=useState('');
  const [editingAttr,setEditingAttr]=useState<Attribute|null>(null),[attrForm,setAttrForm]=useState({name:'',dtype:'string',unit:'',mergeTo:''});
  async function save(url:string,d:unknown){setFailure('');setNotice('');setBusy(true);try{await api(url,post(d));await reload();setNotice('Решение сохранено');setEditingCat(false);setEditingAttr(null);}
    catch(e){setFailure(errorText(e));}finally{setBusy(false);}}
  const cats=data?.categories||[], pending=cats.filter(c=>c.status==='pending'), candidates=data?.candidates||[], notifications=data?.notifications||[];
  const visible=cats.filter(c=>c.name.toLocaleLowerCase().includes(q.toLocaleLowerCase()));
  const cat=visible.find(c=>c.id===selected)||visible[0];
  useEffect(()=>{if(cat){setCatName(cat.name);setMergeCat('');setEditingCat(false);setEditingAttr(null);}},[cat?.id,cat?.name]);
  useEffect(()=>{const row=document.getElementById('attribute-'+target.get('attribute'));if(row){row.scrollIntoView({block:'center'});row.animate([{backgroundColor:'#ffe4a3'},{backgroundColor:'transparent'}],{duration:2400});}},[cat?.id,target]);
  const unreadCat=notifications.some(n=>n.category_id===cat?.id);
  const inboxCount=notifications.length+pending.length+candidates.length;
  return <div className="op-workspace"><div className="op-tabs">
    <button className={tab==='registry'?'selected':''} onClick={()=>setTab('registry')}>Реестр категорий</button>
    <button className={tab==='inbox'?'selected':''} onClick={()=>setTab('inbox')}>Уведомления и проверка <span className="op-count">{inboxCount}</span></button></div>
    <Notice error>{error||failure}</Notice><Notice>{notice}</Notice>
    {tab==='registry'?<div className="op-split"><section className="panel op-list">
      <div className="op-controls"><Filter value={q} onChange={setQ} placeholder="Найти категорию"/></div>
      <div className="op-scroll">{visible.map(c=><button key={c.id} className={'op-listrow '+(c.id===cat?.id?'current':'')} onClick={()=>setSelected(c.id)}>
        <Layers size={18}/><span><b>{c.name}</b><small>Характеристик · {c.attributes?.length??0}</small></span><ChevronRight size={15}/></button>)}
        {!visible.length&&<Empty>{data?'Категории не найдены':'Загрузка реестра…'}</Empty>}</div></section>
      <section className="panel op-detail">{cat?<><div className="op-listhead"><h3>{cat.name}</h3>
        <div className="row">{unreadCat&&<span className="op-tag op-tag-new">Новое</span>}<Status value={cat.status}/>
        <button type="button" className="op-textbtn" onClick={()=>{setCatName(cat.name);setEditingCat(!editingCat);}}>Изменить</button></div></div>
      {editingCat&&<div className="op-proposal">
        <div className="op-inline"><input aria-label="Название категории" value={catName} onChange={e=>setCatName(e.target.value)}/>
          <button className="btn primary" disabled={busy||!catName.trim()} onClick={()=>void save('/api/categories/'+cat.id,{action:'rename',name:catName.trim()})}>Сохранить название</button></div>
        {cats.filter(x=>x.id!==cat.id&&x.status==='active').length>0&&<div className="op-merge">
          <select aria-label="Объединить с категорией" value={mergeCat} onChange={e=>setMergeCat(e.target.value)}>
            <option value="">Объединить с другой категорией…</option>
            {cats.filter(x=>x.id!==cat.id&&x.status==='active').map(x=><option key={x.id} value={String(x.id)}>{x.name}</option>)}
          </select>
          <button className="btn" disabled={busy||!mergeCat} onClick={()=>void save('/api/categories/'+cat.id,{action:'merge',key:mergeCat})}>Объединить</button>
        </div>}
      </div>}
      {editingAttr&&<div className="op-proposal">
        <div className="op-listhead"><h4>Редактирование «{editingAttr.name}»</h4><button type="button" className="op-textbtn" onClick={()=>setEditingAttr(null)}>Отмена</button></div>
        <div className="op-fields">
          <label>Название<input value={attrForm.name} onChange={e=>setAttrForm({...attrForm,name:e.target.value})}/></label>
          <label>Тип<select value={attrForm.dtype} onChange={e=>setAttrForm({...attrForm,dtype:e.target.value})}>{Object.entries(types).map(([v,t])=><option key={v} value={v}>{t}</option>)}</select></label>
          <label>Единица<input value={attrForm.unit} onChange={e=>setAttrForm({...attrForm,unit:e.target.value})}/></label>
        </div>
        <div className="op-actions">
          <button className="btn primary" disabled={busy||!attrForm.name.trim()} onClick={()=>void save('/api/categories/'+cat.id+'/attributes/'+editingAttr.key,{action:'rename',name:attrForm.name.trim(),dtype:attrForm.dtype,unit:attrForm.unit.trim()})}>Сохранить</button>
          <button className="btn" disabled={busy} onClick={()=>void save('/api/categories/'+cat.id+'/attributes/'+editingAttr.key,{action:'reject'})}>Убрать из категории</button>
        </div>
        {cat.attributes.filter(a=>a.key!==editingAttr.key).length>0&&<div className="op-merge">
          <select aria-label="Объединить с характеристикой" value={attrForm.mergeTo} onChange={e=>setAttrForm({...attrForm,mergeTo:e.target.value})}>
            <option value="">Объединить с другой характеристикой…</option>
            {cat.attributes.filter(a=>a.key!==editingAttr.key).map(a=><option key={a.key} value={a.key}>{a.name}</option>)}
          </select>
          <button className="btn" disabled={busy||!attrForm.mergeTo} onClick={()=>void save('/api/categories/'+cat.id+'/attributes/'+editingAttr.key,{action:'merge',key:attrForm.mergeTo})}>Объединить</button>
        </div>}
      </div>}
      <div className="op-tablewrap"><table><thead><tr><th>Характеристика</th><th>Тип</th><th>Ед.</th><th></th></tr></thead><tbody>
      {cat.attributes?.map(a=><tr key={a.key} id={'attribute-'+a.key}><td><b>{a.name}</b><small>{a.key}</small>{!!a.aliases?.length&&<small>{a.aliases.join(', ')}</small>}</td><td>{types[a.dtype]||a.dtype}</td><td>{a.unit||'—'}</td>
        <td><button type="button" className="op-textbtn" onClick={()=>{setEditingAttr(a);setAttrForm({name:a.name,dtype:a.dtype,unit:a.unit||'',mergeTo:''});}}>Изменить</button></td></tr>)}</tbody></table></div>
      {!cat.attributes?.length&&<Empty>Характеристик пока нет</Empty>}</>:<Empty>Выберите категорию</Empty>}</section></div>:
      <section className="panel op-detail"><div className="op-listhead"><h3>Уведомления и критическая проверка</h3>
        {notifications.length>0&&<button type="button" className="btn" disabled={busy} onClick={()=>void save('/api/notifications/ack-all',{})}>Подтвердить все</button>}</div>
      {notifications.map(n=><NotificationCard key={'n-'+n.id} n={n} categories={cats} save={save} busy={busy}/>)}
      {pending.map(c=><PendingCategoryCard key={'c-'+c.id} c={c} categories={cats} save={save} busy={busy}/>)}
      {candidates.map(c=><CandidateForm key={'cand-'+c.id} c={c} categories={cats} save={save} busy={busy}/>)}
      {!inboxCount&&<Empty>{data?'Новых уведомлений и критических проверок нет':'Загрузка предложений…'}</Empty>}</section>}
  </div>;
}

function Correction({review,onChange}:{review:Review;onChange:()=>Promise<void>}){
  const [fields,setFields]=useState({name:review.name||'',quantity:review.quantity||'',line_total:review.line_total||'',supplier:review.supplier_known ? review.supplier||'' : '',price:review.price??'',currency:review.currency||(review.offer_id?'':'RUB'),exchange_rate:review.exchange_rate??'',unit:review.unit||'шт',evidence:review.evidence||''});
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[view,setView]=useState<'evidence'|'recognized'|'scan'|'pdf'>('evidence');
  function update(key:keyof typeof fields,value:string){setFields(prev=>({...prev,[key]:value}));}
  const [attributes,setAttributes]=useState<Record<string,string>>(Object.fromEntries(Object.entries(review.attribute_errors||{}).map(([k,v])=>[k,String(v.value??'')])));
  async function submit(action:'approve'|'reject', overridePrice?:string){
    setBusy(true);setError('');
    const nextPrice = overridePrice ?? fields.price;
    const changed = Object.fromEntries(Object.entries(fields).filter(([k])=>needs(k)));
    if(needs('price')) changed.price = String(nextPrice).replace(',','.');
    if(fields.currency && fields.currency!=='RUB' && (needs('exchange_rate')||needs('currency'))) changed.exchange_rate=fields.exchange_rate.replace(',','.');
    const data=action==='reject'?{action}:{action,...changed,attributes};
    try{await api('/api/reviews/'+review.id,post(data));await onChange();}
    catch(e){setError(errorText(e));}finally{setBusy(false);}
  }
  async function retry(){
    setBusy(true);setError('');
    try{await api('/api/documents/'+review.document_id+'/retry',{method:'POST'});await onChange();}
    catch(e){setError(errorText(e));}finally{setBusy(false);}
  }
  const save=(e:FormEvent)=>{e.preventDefault();void submit('approve');};
  const suppliers = review.suppliers || [];
  const [newSupplier,setNewSupplier]=useState(false);
  const needs = (field:string) => (review.review_fields||[]).includes(field);
  const label = (field:string, title:string) => <>{title}{needs(field)&&<span className="op-field-warning"> · проверьте</span>}</>;
  const fragment = (field:string, crop?:string) => crop
    ? <img className="op-field-crop" src={'data:image/png;base64,'+crop} alt={'Фрагмент документа · '+field}/>
    : <a className="op-textbtn" href={pdf(review.document_id,field==='Поставщик'?1:review.page)} target="_blank" rel="noreferrer">Сверить со страницей PDF</a>;
  return <section className="panel op-detail"><div className="op-listhead"><h3>{review.offer_id?'Проверка предложения':'Проверка документа'}</h3><PdfLink id={review.document_id} page={review.page}/></div>
    <div className="op-reason"><AlertCircle size={17}/><span><b>Что не прошло проверку:</b> {review.reason}</span></div>
    {review.suggested_price&&<div className="op-notice op-inline" style={{justifyContent:'space-between'}}>
      <span><b>Расчётная подсказка:</b> {currencyFmt(review.suggested_price,fields.currency)} {review.suggested_reason?`(${review.suggested_reason})`:''}</span>
      <button type="button" className="btn primary" disabled={busy} onClick={()=>{
        const sp = review.suggested_price!;
        update('price', sp);

      }}>Подставить {currencyFmt(review.suggested_price,fields.currency)}</button>
    </div>}
    <div className="op-facts">
      <div className="op-fact-wide"><small>Товар в проверке</small><strong>{review.name||'Не распознан'}</strong>{review.category&&<span className="op-fact-sub">{review.category}</span>}</div>
      <div><small>Распознавание</small><strong>{review.ocr?'Скан (OCR)':'Текстовый PDF'}</strong></div>
      <div><small>Поставщик в документе</small><strong>{review.supplier||'Не распознан'}</strong></div>
      <div><small>Дата КП</small><strong>{review.doc_date||'Не указана'}</strong></div>
    </div>
    <div className="op-evidence">
      <div className="op-tabs">
        <button type="button" className={view==='evidence'?'selected':''} onClick={()=>setView('evidence')}>Строка в документе</button>
        <button type="button" className={view==='recognized'?'selected':''} onClick={()=>setView('recognized')}>Всё распознанное</button>
        <button type="button" className={view==='scan'?'selected':''} onClick={()=>setView('scan')}>Первичный текст</button>
        <button type="button" className={view==='pdf'?'selected':''} onClick={()=>setView('pdf')}>Оригинал PDF</button>
      </div>
      {view==='pdf'?<iframe className="op-pdf" title="Исходная страница" src={pdf(review.document_id,review.page)}/>:
        view==='recognized'?<blockquote>{review.recognized_text || (['queued','processing','new'].includes(review.document_status||'')
          ?'Итог появится после завершения обработки.'
          :'Итог распознавания недоступен. Откройте первичный текст или PDF.')}</blockquote>:
        view==='scan'?<div><blockquote onMouseUp={()=>{const selection=window.getSelection()?.toString().trim();if(needs('evidence')&&selection&&review.scanned_text?.includes(selection))update('evidence',selection);}}>{review.scanned_text||'Распознанный текст пуст. Откройте оригинал PDF.'}</blockquote>{needs('evidence')&&<small>Выделите строку с товаром и ценой мышкой, чтобы подставить её в проверку.</small>}</div>:
        <blockquote>{review.evidence||'Строка не сопоставилась автоматически. Откройте «Всё распознанное» или «Оригинал PDF».'}</blockquote>}
    </div>
    <form onSubmit={save}><div className="op-formgrid">
    {needs('name')&&<label className={review.field_crops?.name?'op-field-has-crop':''}>{label('name','Наименование')}{fragment('Наименование',review.field_crops?.name)}<input value={fields.name} onChange={e=>update('name',e.target.value)} placeholder="Название и модель товара" required/></label>}
    {needs('supplier')&&<label className={review.field_crops?.supplier?'op-field-has-crop':''}>{label('supplier','Поставщик')}{fragment('Поставщик',review.field_crops?.supplier)}<select value={newSupplier ? '__new__' : fields.supplier} onChange={e=>{if(e.target.value==='__new__'){setNewSupplier(true);update('supplier','');}else{setNewSupplier(false);update('supplier',e.target.value);}}} required>
      <option value="">Выберите поставщика</option>{suppliers.map(s=><option key={s} value={s}>{s}</option>)}<option value="__new__">Другой поставщик…</option>
    </select></label>}
    {newSupplier&&<label>Название поставщика<input value={fields.supplier} onChange={e=>update('supplier',e.target.value)} placeholder="Введите название" required/></label>}
    {needs('quantity')&&<label className={review.field_crops?.quantity?'op-field-has-crop':''}>Количество{fragment('Количество',review.field_crops?.quantity)}<input required inputMode="decimal" value={fields.quantity} onChange={e=>update('quantity',e.target.value)}/></label>}
    {needs('line_total')&&<label className={review.field_crops?.line_total?'op-field-has-crop':''}>Сумма строки{fragment('Сумма строки',review.field_crops?.line_total)}<input required inputMode="decimal" value={fields.line_total} onChange={e=>update('line_total',e.target.value)}/></label>}
    {needs('price')&&<label className={review.field_crops?.price?'op-field-has-crop':''}>{label('price','Цена за единицу')}{fragment('Цена за единицу',review.field_crops?.price)}<input inputMode="decimal" value={fields.price} onChange={e=>update('price',e.target.value)} placeholder="Например, 3420.00" required/></label>}
    {needs('currency')&&<label className={review.field_crops?.currency?'op-field-has-crop':''}>{label('currency','Валюта')}{fragment('Валюта',review.field_crops?.currency)}<select required value={fields.currency} onChange={e=>update('currency',e.target.value)}><option value="">Выберите валюту</option>{['RUB','USD','EUR','CNY'].map(c=><option key={c}>{c}</option>)}</select></label>}
    {fields.currency && fields.currency!=='RUB'&&(needs('exchange_rate')||needs('currency'))&&<label className={review.field_crops?.exchange_rate?'op-field-has-crop':''}>{label('exchange_rate','Курс из документа')}{fragment('Курс из документа',review.field_crops?.exchange_rate)}<input inputMode="decimal" value={fields.exchange_rate} onChange={e=>update('exchange_rate',e.target.value)} required/></label>}
    {needs('unit')&&<label className={review.field_crops?.unit?'op-field-has-crop':''}>{label('unit','Единица продажи')}{fragment('Единица продажи',review.field_crops?.unit)}<input value={fields.unit} onChange={e=>update('unit',e.target.value)} required/></label>}
    {needs('evidence')&&<label className="op-evidence-field">{label('evidence','Строка с товаром и ценой')}{fragment('Строка с товаром и ценой',review.field_crops?.evidence)}<textarea value={fields.evidence} onChange={e=>update('evidence',e.target.value)} placeholder="Выделите нужную строку на вкладке «Первичный текст» или скопируйте её сюда" required/></label>}</div>
    {Object.entries(review.attribute_errors||{}).map(([key,attr])=><label className="op-attr-correction" key={key}>{attr.number ? 'Единица измерения · '+attr.name+' · '+attr.number : attr.name}{review.category_id&&!key.startsWith('unit:')&&<a href={'#schema?category='+review.category_id+'&attribute='+encodeURIComponent(key)}>Открыть характеристику</a>}{fragment(attr.name,attr.crop)}{attr.unit?' ('+attr.unit+')':''}<input required value={attributes[key]||''} onChange={e=>setAttributes({...attributes,[key]:e.target.value})}/></label>)}
    <Notice error>{error}</Notice><div className="op-actions"><button className="btn primary" disabled={busy}>Сохранить и утвердить</button>
    {!review.offer_id&&<button type="button" className="btn" disabled={busy} onClick={()=>void retry()}>Повторить извлечение</button>}
    <button type="button" className="btn" disabled={busy} onClick={()=>void submit('reject')}>{review.offer_id?'Отклонить':'Отклонить документ'}</button></div></form>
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
