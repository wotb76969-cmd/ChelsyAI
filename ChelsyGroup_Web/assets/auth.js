(() => {
  'use strict';
  for (const key of ['chelsy_access','chelsy_refresh']) sessionStorage.removeItem(key);
  let refresh;
  async function api(path, {method='GET',body,binary=false,key}={}, retry=true) {
    if (!path.startsWith('/api/v3/')) throw Error('Неверный адрес Host');
    const headers = {'X-Chelsy':'cabinet','Accept':'application/json'};
    if (body !== undefined) headers['Content-Type']='application/json';
    if (key) headers['Idempotency-Key']=key;
    let r;
    try {
      r = await fetch(path,{method,headers,body:JSON.stringify(body),credentials:'same-origin',
        redirect:'error',cache:'no-store',signal:AbortSignal.timeout(20000)});
    } catch {
      throw Error('Host недоступен. Проверьте соединение и повторите запрос.');
    }
    if (r.status===401 && retry && !['/api/v3/auth/login','/api/v3/auth/refresh'].includes(path)) {
      if (!refresh) {
        const rotate = () => api('/api/v3/auth/refresh',{method:'POST',body:{}},false);
        refresh = (navigator.locks ? navigator.locks.request('chelsy-session',rotate) : rotate())
          .finally(()=>{ refresh=null; });
      }
      await refresh;
      return api(path,{method,body,binary,key},false);
    }
    if (r.ok && binary) return r.blob();
    const d = await r.json().catch(()=>({}));
    if (!r.ok) throw Object.assign(Error(d.message || d.error || 'Ошибка Host '+r.status),{status:r.status});
    return d;
  }
  window.ChelsyAuth={api};
  document.addEventListener('DOMContentLoaded',()=>{
    const login = document.getElementById('login-form');
    if (login) login.addEventListener('submit',async e=>{
      e.preventDefault();
      const button=login.querySelector('[type=submit]');
      const status=document.getElementById('login-status');
      status.hidden=false;
      status.textContent='Проверяем данные…';
      button.disabled=true;
      try {
        await api('/api/v3/auth/login',{method:'POST',body:{
          email:login.elements.email.value.trim(),password:login.elements.password.value,device_label:'Кабинет'
        }});
        location.replace('account.html');
      } catch(err) {status.textContent=err.message;} finally {button.disabled=false;}
    });
    if (!login && !document.getElementById('account-content') && !document.getElementById('history')) {
      api('/api/v3/me',{},false).then(()=>document.querySelectorAll('.header-login').forEach(a=>{
        a.href='account.html'; a.textContent='Личный кабинет';
      })).catch(()=>{});
    }
  });
})();
