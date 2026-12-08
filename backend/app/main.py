from collections import defaultdict
import csv
import io
import json
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool
from . import auth
from .catalog import attribute_labels_map, offers_stmt, product_scope, run_filters, search, serialize
from .db import (DATA,ROOT, Activity,Attribute,Candidate,Category,Document,Job,Notification,Offer,Product,
                 Review,SessionLocal,Supplier)
from .files import MAX_BYTES,store_upload
from .ingest import supplier_problem,definitions,notification_visible,one,process_batch,register
from .llm import LLMClient,LLMError
from .normalization import infer,norm,stem_tokens,suggested_unit_price
from .review import recognition_text,review_attributes,acknowledge_notifications,attribute_decision,candidate_decision,category_decision,review_decision

write_lock=threading.RLock()
worker_lock=threading.Lock()


def session():
    with SessionLocal() as s:
        yield s


def required(s,cls,id):
    row=s.get(cls,id)
    if row is None:
        raise HTTPException(404,'Запись не найдена')
    return row


def work(ids,paid=False):
    with worker_lock:
        process_batch(SessionLocal,ids,paid=paid)


@asynccontextmanager
async def lifespan(app):
    with SessionLocal() as s:
        # Paid requests interrupted in flight are never repeated by the startup worker.
        waiting=list(s.scalars(select(Document.id).where(Document.status.in_(['queued','processing']))))
    if waiting:
        threading.Thread(target=work,args=(waiting,),daemon=True).start()
    yield


app=FastAPI(title='Supplier AI',lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
router=APIRouter(prefix='/api',dependencies=[Depends(auth.authenticated)])


@app.middleware('http')
async def same_origin(request:Request,call_next):
    if request.method not in ('GET','HEAD','OPTIONS'):
        origin=request.headers.get('origin')
        if origin and urlsplit(origin).netloc!=request.headers.get('host'):
            return JSONResponse({'detail':'Недопустимый источник запроса'},403)
    response=await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Referrer-Policy']='same-origin'
    response.headers['X-Frame-Options']='SAMEORIGIN'
    if request.url.path.startswith('/api/'):
        response.headers['Cache-Control']='no-store'
    return response


@app.exception_handler(ValueError)
async def invalid(request,exc):
    return JSONResponse({'detail':str(exc)},422)


@app.exception_handler(LLMError)
async def llm_error(request,exc):
    return JSONResponse({'detail':str(exc)},503)


class Login(BaseModel):
    username:str=Field(max_length=80)
    password:str=Field(max_length=1024)


class Decision(BaseModel):
    action:Literal['approve','reject','merge','rename']
    name:str|None=Field(default=None,max_length=200)
    key:str|None=Field(default=None,max_length=80)
    dtype:str|None=None
    quantity:str|None=None
    line_total:str|None=None
    price:str|float|None=None
    currency:str|None=None
    exchange_rate:str|float|None=None
    supplier:str|None=Field(default=None,max_length=200)
    unit:str|None=Field(default=None,max_length=50)
    attributes:dict[str,str]=Field(default_factory=dict)
    evidence:str|None=Field(default=None,max_length=10000)


@app.post('/api/login')
def login(data:Login,request:Request):
    token=auth.login(request,data.username,data.password)
    response=JSONResponse({'username':'admin'})
    response.set_cookie('supplier_session',token,max_age=43200,httponly=True,samesite='strict',secure=request.url.scheme=='https')
    return response


@router.get('/me')
def me():
    return {'username':'admin'}


@router.post('/logout')
def logout(request:Request):
    auth.logout(request)
    res=JSONResponse({'ok':True})
    res.delete_cookie('supplier_session')
    return res


@router.get('/dashboard')
def dashboard(s=Depends(session)):
    def count(cls,*conditions):
        return s.scalar(select(func.count()).select_from(cls).where(*conditions))
    stats={k:count(cls) for k,cls in [('documents',Document),('products',Product),('offers',Offer),('suppliers',Supplier)]}
    stats.update(done=count(Document,Document.status=='done'),categories=count(Category,Category.status=='active'),
                 attributes=count(Attribute),valid=count(Offer,Offer.status=='valid'),reviews=count(Review,Review.status=='pending'),
                 candidates=count(Candidate,Candidate.status=='pending'),
                 notifications=sum(notification_visible(s,n) for n in s.scalars(select(Notification).where(Notification.status=='unread'))),
                 errors=count(Document,Document.status.in_(['error','partial','review'])))
    cats=s.execute(select(Category.name,func.count(Offer.id)).join(Product,Product.category_id==Category.id).join(
        Offer,Offer.product_id==Product.id).group_by(Category.name).order_by(func.count(Offer.id).desc())).all()
    log=s.scalars(select(Activity).order_by(Activity.id.desc()).limit(6))
    return dict(stats=stats,categories=[dict(name=n,count=c) for n,c in cats],budget=LLMClient().status(),
                activity=[dict(message=a.message,at=a.created_at,id=a.document_id) for a in log])


@router.get('/search')
def find(q:str=Query(min_length=1,max_length=1200),actual_only:bool=False,include_undated:bool=False,s=Depends(session)):
    return search(s,q,actual_only=actual_only,include_undated=include_undated)


@router.post('/search/understand')
def paid_search(q:str=Query(min_length=1,max_length=1200),actual_only:bool=False,include_undated:bool=False,s=Depends(session)):
    from .paid import understand
    start=time.monotonic()
    plan=understand(s,q)
    cat=one(s,Category,name=plan['category'],status='active')
    registry = {a.key: a for a in definitions(s, cat)} if cat else {}
    labels = {key: (attr.name, attr.unit) for key, attr in registry.items()}
    labels['price_rub'] = ('Цена', '₽')
    filters = [dict(attribute=f['key'], label=labels[f['key']][0], unit=labels[f['key']][1],
                    operator=f['operator'], value=f['value']) for f in plan['filters']]
    product_ids, terms = None, []
    if cat and not plan['unresolved']:
        product_ids, terms = product_scope(s, cat, q, plan.get('product_term'))
    results = run_filters(s, cat, filters,
                          actual_only=actual_only, include_undated=include_undated,
                          product_ids=product_ids) if cat and not plan['unresolved'] else []
    filters.extend(dict(attribute='product_name', label='Название', operator='contains', value=term) for term in terms)
    return dict(category=plan['category'], filters=filters, warnings=plan['unresolved'], results=results,
                actual_only=actual_only, include_undated=include_undated, seconds=time.monotonic()-start)


@router.get('/search/export')
def export_search(q:str=Query(max_length=1200),actual_only:bool=False,include_undated:bool=False,s=Depends(session)):
    found=search(s,q,actual_only=actual_only,include_undated=include_undated)
    out=io.StringIO()
    writer=csv.writer(out,delimiter=';')
    writer.writerow(['Позиция','Товар','Цена, ₽','Поставщик','Документ','Дата','Действительно до'])
    for idx,r in enumerate(found['results'],1):
        cells=[idx,r['name'],r['price_rub'],r['supplier'],r['filename'],r['date'],r['valid_until']]
        writer.writerow(["'"+c if isinstance(c,str) and c.lstrip().startswith(('=','+','-','@')) else c for c in cells])
    return Response('\ufeff'+out.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename=offers.csv'})


@router.get('/catalog')
def catalog(s=Depends(session),category:str='',brand:str='',supplier:str=''):
    stmt=offers_stmt().where(Offer.status=='valid',Category.status=='active')
    for field,value in [(Category.name,category),(Product.brand,brand),(Supplier.name,supplier)]:
        if value:
            stmt=stmt.where(field==value)
    labels=attribute_labels_map(s)
    return [serialize(row,attr_labels=labels) for row in s.execute(stmt.order_by(Offer.price_rub,Offer.id))]


@router.get('/documents')
def documents(s=Depends(session)):
    counts=dict(s.execute(select(Offer.document_id,func.count()).group_by(Offer.document_id)).all())
    rows=s.execute(select(Document,Job).join(Job,Job.document_id==Document.id).order_by(Document.id.desc()))
    return [dict(id=d.id,filename=d.filename,date=d.date,status=d.status,stage=j.stage,progress=j.progress,
                 attempts=j.attempts,error=j.error,items=counts.get(d.id,0)) for d,j in rows]


@router.get('/documents/{id}/items')
def document_items(id:int,s=Depends(session)):
    required(s,Document,id)
    labels=attribute_labels_map(s)
    return [serialize(r,attr_labels=labels) for r in s.execute(offers_stmt().where(Offer.document_id==id).order_by(Offer.line))]


@router.get('/documents/{id}/pdf')
def pdf(id:int,s=Depends(session)):
    d=required(s,Document,id)
    path=Path(d.path).resolve()
    if not any(path.is_relative_to((DATA/p).resolve()) for p in ('raw','uploads')) or not path.is_file():
        raise HTTPException(404,'Файл отсутствует в хранилище')
    return FileResponse(path,media_type='application/pdf',filename=Path(d.filename).with_suffix('.pdf').name,
                        content_disposition_type='inline')


@router.get('/documents/{id}/original')
def original_document(id:int,s=Depends(session)):
    doc=required(s,Document,id)
    suffix=Path(doc.filename).suffix.lower()
    if suffix not in ('.docx','.eml'):
        return pdf(id,s)
    path=Path(doc.path).with_suffix(suffix).resolve()
    if not path.is_relative_to((DATA/'uploads').resolve()) or not path.is_file():
        raise HTTPException(404,'Оригинал отсутствует в хранилище')
    return FileResponse(path,filename=doc.filename,content_disposition_type='attachment')


def register_upload(saved):
    result, ids = [], []
    with write_lock, SessionLocal() as s:
        for name, path in saved:
            doc, new = register(s, path, name)
            result.append(dict(id=doc.id, filename=name, duplicate=not new))
            if new:
                ids.append(doc.id)
        s.commit()
    return result, ids


@router.post('/documents')
async def upload(tasks: BackgroundTasks, file: list[UploadFile] = File(...)):
    saved = []
    for upload_file in file:
        filename = upload_file.filename or ''
        contents = await upload_file.read(MAX_BYTES + 1)
        try:
            saved.extend(await run_in_threadpool(store_upload, filename, contents))
        except ValueError as exc:
            raise ValueError(f'Файл «{filename}»: {exc}') from exc
    result, ids = await run_in_threadpool(register_upload, saved)
    if ids:
        tasks.add_task(work, ids)
    return dict(documents=result, queued=len(ids), duplicates=len(result) - len(ids))


@router.post('/documents/{id}/retry')
def retry(id:int,tasks:BackgroundTasks,paid:bool=False,s=Depends(session)):
    with write_lock:
        d=required(s,Document,id)
        j=one(s,Job,document_id=id)
        if d.status in ('queued','processing') or j.attempts>=4:
            raise HTTPException(409,'Обработка уже запущена или исчерпаны четыре попытки')
        if s.scalar(select(Review.id).where(Review.document_id==id,Review.status.in_(['approved','rejected']))) or s.scalar(
                select(Candidate.id).where(Candidate.document_id==id,Candidate.status.in_(['approved','rejected']))):
            raise HTTPException(409,'Документ содержит ручные решения. Для него доступны адресные исправления.')
        d.status,j.stage,j.progress='queued','queued',0
        s.commit()
    tasks.add_task(work,[id],paid)
    return {'queued':1}


@router.get('/schema')
def schema(s=Depends(session)):
    cats=[]
    for c in s.scalars(select(Category).where(Category.status!='rejected').order_by(Category.name)):
        attrs=[dict(name=a.name,key=a.key,dtype=a.dtype,unit=a.unit,aliases=a.aliases) for a in definitions(s,c)]
        cats.append(dict(id=c.id,name=c.name,key=c.key,aliases=c.aliases,status=c.status,attributes=attrs,schema_version=c.schema_version))
    rows=s.execute(select(Candidate,Product,Category,Document,Offer).join(Product,Product.id==Candidate.product_id)
                   .join(Category,Category.id==Product.category_id).join(Document,Document.id==Candidate.document_id)
                   .join(Offer,Offer.product_id==Product.id).where(Candidate.status=='pending').order_by(Candidate.id))
    grouped_cands={}
    for c,p,cat,d,o in rows:
        stems=tuple(stem_tokens(c.name))
        gkey=(cat.id,stems or (norm(c.name),))
        entry=grouped_cands.get(gkey)
        if not entry:
            dtype,unit=infer(c.value)
            grouped_cands[gkey]=dict(id=c.id,name=c.name,value=c.value,values=[c.value],count=1,category=cat.name,
                                     document_id=d.id,evidence=o.evidence,filename=d.filename,dtype=dtype,unit=unit)
        else:
            entry['count']+=1
            if c.value not in entry['values'] and len(entry['values'])<4:
                entry['values'].append(c.value)
    notes=[]
    for n in s.scalars(select(Notification).where(Notification.status=='unread').order_by(Notification.id.desc())):
        if not notification_visible(s,n):
            continue
        cat=s.get(Category,n.category_id) if n.category_id else None
        attr=s.get(Attribute,n.attribute_id) if n.attribute_id else None
        doc=s.get(Document,n.document_id) if n.document_id else None
        notes.append(dict(
            id=n.id,kind=n.kind,message=n.message,status=n.status,created_at=n.created_at,
            category_id=n.category_id,category_name=cat.name if cat else None,
            attribute_id=n.attribute_id,attribute_key=attr.key if attr else None,
            attribute_name=attr.name if attr else None,attribute_dtype=attr.dtype if attr else None,
            attribute_unit=attr.unit if attr else None,
            document_id=n.document_id,filename=doc.filename if doc else None,details=n.details or {},
        ))
    return dict(
        categories=cats,
        candidates=list(grouped_cands.values()),
        notifications=notes,
    )


@router.post('/categories/{id}')
def decide_category(id:int,data:Decision,s=Depends(session)):
    category_decision(s,id,data)
    s.commit()
    return {'ok':True}


@router.post('/categories/{id}/attributes/{key}')
def decide_attribute(id:int,key:str,data:Decision,s=Depends(session)):
    attribute_decision(s,id,key,data)
    s.commit()
    return {'ok':True}


@router.post('/notifications/{id}/ack')
def ack_notification(id:int,s=Depends(session)):
    acknowledge_notifications(s,id)
    s.commit()
    return {'ok':True}


@router.post('/notifications/ack-all')
def ack_all_notifications(s=Depends(session)):
    acknowledge_notifications(s)
    s.commit()
    return {'ok':True}


@router.post('/candidates/{id}')
def decide_candidate(id:int,data:Decision,s=Depends(session)):
    candidate_decision(s,id,data)
    s.commit()
    return {'ok':True}


@router.get('/reviews')
def reviews(s=Depends(session)):
    rows=s.execute(select(Review,Document,Offer,Product,Category,Supplier).join(Document,Document.id==Review.document_id)
        .outerjoin(Offer,Offer.id==Review.offer_id).outerjoin(Product,Product.id==Offer.product_id)
        .outerjoin(Category,Category.id==Product.category_id)
        .outerjoin(Supplier,Supplier.id==Document.supplier_id).where(Review.status=='pending').order_by(Review.id.desc())).all()
    documents = {d.id: (d, sup) for _, d, _, _, _, sup in rows}
    offers = defaultdict(list)
    if documents:
        for offer, product in s.execute(select(Offer, Product).join(Product).where(
                Offer.document_id.in_(documents)).order_by(Offer.document_id, Offer.line)):
            offers[offer.document_id].append((offer, product))
    labels = attribute_labels_map(s) if documents else {}
    recognized = {key: recognition_text(d, sup, offers[key], labels)
                  for key, (d, sup) in documents.items()}
    known_suppliers=list(dict.fromkeys(s.scalars(select(Supplier.name).order_by(Supplier.name))))
    suggestions = {}
    for _, _, offer, _, _, _ in rows:
        raw = offer.raw or {} if offer else {}
        if offer and raw.get('suggested_price'):
            suggestion = suggested_unit_price(raw.get('line_total'), raw.get('quantity'), offer.unit)
            if suggestion is not None:
                suggestions[offer.id] = str(suggestion)
    return [dict(
        id=r.id,document_id=d.id,filename=d.filename,offer_id=r.offer_id,reason=r.reason,
        evidence=o.evidence if o else (d.text or '')[:2000],scanned_text=d.text or '',
        recognized_text=recognized[d.id],document_status=d.status,
        ocr=bool((d.details or {}).get('ocr')),doc_date=d.date,
        page=o.page if o else 1,name=p.name if p else None,category=cat.name if cat else None,
        price=str(o.price) if o and o.price is not None else None,currency=o.currency if o else 'RUB',
        exchange_rate=str(o.rate) if o and o.rate else None,
        quantity=(o.raw or {}).get('quantity') if o else None,
        line_total=(o.raw or {}).get('line_total') if o else None,
        suggested_price=suggestions.get(o.id) if o else None,
        suggested_reason=(o.raw or {}).get('suggested_reason') if o else None,
        attribute_errors=review_attributes(s,o,p,r.reason) if o else {},
        review_fields=(o.raw or {}).get('review_fields', []) if o else (['name', 'price'] + (['supplier'] if not d.supplier_id else [])),
        unit=o.unit if o else None,
        supplier=sup.name if sup else ((d.details or {}).get('supplier') or None),
        supplier_known=bool(sup),suppliers=[name for name in known_suppliers if not supplier_problem(name)],category_id=p.category_id if p else None,
        field_crops={**((o.raw or {}).get("field_crops", {}) if o else {}), "supplier": (d.details or {}).get("supplier_crop")},
    ) for r,d,o,p,cat,sup in rows]


@router.post('/reviews/{id}')
def review(id:int,data:Decision,s=Depends(session)):
    review_decision(s,id,data)
    s.commit()
    return {'ok':True}


def _quality_report_path():
    return DATA/'runtime/quality-latest.json'


def _has_smartphone_offers(s):
    phone_cat_ids=[c.id for c in s.scalars(select(Category).where(Category.status=='active'))
                   if any(stem in norm(c.name) for stem in ('смартфон','телефон'))]
    if not phone_cat_ids:
        return 0
    return s.scalar(
        select(func.count()).select_from(Offer)
        .join(Product,Product.id==Offer.product_id)
        .where(Product.category_id.in_(phone_cat_ids),Offer.status=='valid',Offer.price_rub.is_not(None))
    ) or 0


@router.get('/quality')
def quality(s=Depends(session)):
    p=_quality_report_path()
    if not p.exists():
        return {'report':None,'has_smartphones':_has_smartphone_offers(s)>0}
    return json.loads(p.read_text(encoding='utf-8'))


@router.post('/quality')
def run_quality(s=Depends(session)):
    from evaluation.benchmark import evaluate
    phone_offers=_has_smartphone_offers(s)
    if phone_offers==0:
        raise HTTPException(422,'В базе пока нет КП смартфонов. Сначала загрузите КП со смартфонами в разделе «Документы», затем запустите оценку.')
    docs=s.query(Document).all()
    corpus={
        'file':'Текущая база документов',
        'documents':len(docs),
        'ocr':sum(bool((d.details or {}).get('ocr')) for d in docs),
        'offers':phone_offers,
    }
    report=evaluate(lambda q:search(s,q,limit=5),corpus=corpus,catalog_reference=True)
    out=_quality_report_path()
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    return report


@router.get('/quality/export')
def quality_export(format:Literal['json','csv','md']='csv'):
    from evaluation.benchmark import report_csv, report_md
    p=_quality_report_path()
    if not p.exists():
        raise HTTPException(404,'Сначала запустите оценку')
    report=json.loads(p.read_text(encoding='utf-8'))
    if format=='json':
        return Response(json.dumps(report,ensure_ascii=False,indent=2),media_type='application/json',
                        headers={'Content-Disposition':'attachment; filename=supplier-ai.json'})
    if format=='md':
        return Response(report_md(report),media_type='text/markdown; charset=utf-8',
                        headers={'Content-Disposition':'attachment; filename=supplier-ai.md'})
    return Response('\ufeff'+report_csv(report),media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition':'attachment; filename=supplier-ai.csv'})


app.include_router(router)
if (ROOT/'frontend/dist').is_dir():
    app.mount('/', StaticFiles(directory=ROOT/'frontend/dist',html=True),name='ui')
