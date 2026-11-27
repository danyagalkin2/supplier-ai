export async function api(path:string,options:RequestInit={}) {
  const headers=new Headers(options.headers);
  if(options.body && !(options.body instanceof FormData) && !headers.has('Content-Type')) headers.set('Content-Type','application/json');
  const response=await fetch(path,{...options,headers,credentials:'same-origin'});
  if(!response.ok){
    let message='Не удалось выполнить запрос';
    try {const body=await response.json(); if(typeof body.detail==='string')message=body.detail;}catch{}
    if(response.status===401 && !['/api/login','/api/me'].includes(path)) window.dispatchEvent(new Event('session-expired'));
    throw new Error(message);
  }
  return response.json();
}
