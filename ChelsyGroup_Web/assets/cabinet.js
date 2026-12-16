(() => {
  'use strict';
  const $ = id=>document.getElementById(id);
  const api = (path,options)=>window.ChelsyAuth.api('/api/v3'+path,options);
  const post = (path,body={},key)=>api(path,{method:'POST',body,key});
  const remove = path=>api(path,{method:'DELETE'});
  const el = (tag,text)=>Object.assign(document.createElement(tag),{textContent:text});
  const status = text=>{ $('account-status').hidden=false; $('account-status').textContent=text; };
  const action = (node,event,handler)=>node.addEventListener(event,async e=>{
    e.preventDefault();
    const button=node.querySelector('[type=submit]') || node;
    button.disabled=true;
    status('Выполняем запрос…');
    try { await handler(); status(''); }
    catch(err) {status(err.message); if(err.status===401) location.replace('login.html');}
    finally {button.disabled=false;}
  });
  const button = (text,fn)=>{
    const b=el('button',text);
    b.type='button'; b.className='btn btn-secondary btn-small';
    action(b,'click',fn);
    return b;
  };
  function save(blob,name) {
    const link=document.createElement('a');
    link.href=URL.createObjectURL(blob); link.download=name; link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),30000);
  }
  let session, timer, requestKey;
  function showProfile(u) {
    $('account-name').textContent=u.display_name;
    $('account-email').textContent=u.email;
    $('account-plan').textContent='Квоту устанавливает Host';
    $('account-verified').textContent=u.email_verified?'Да':'Нет';
    for (const k of ['display_name','locale','timezone']) $('profile-form').elements[k].value=u[k];
    $('memory-enabled').checked=u.memory_enabled;
    $('delete-account').hidden=u.is_admin || !!u.deletion_requested;
    if (u.deletion_requested) $('deletion-state').textContent='Запрос получен '+u.deletion_requested;
  }
  async function overview() {
    const d=await api('/cabinet/overview');
    $('cabinet-overview').replaceChildren(
      el('h3','Host '+d.host.version+' · '+(d.host.model || 'Модель недоступна')),
      el('p','Активных задач — '+d.tasks_active+' · Файлов — '+d.files_count),
      el('p','Хранилище документов — '+d.quota_mb_used+' из '+d.quota_mb_limit+' МБ'));
  }
  async function avatar() {
    const {image}=await api('/me/avatar');
    $('avatar').hidden=!image;
    if(image) $('avatar').src='data:image/png;base64,'+image;
  }
  async function sessions() {
    const d=await api('/me/sessions');
    const box=$('sessions-list');
    box.replaceChildren();
    for(const s of d.sessions) {
      const row=el('p',(s.device_label||'Устройство')+' · '+new Date(s.last_seen).toLocaleString()+
        (s.revoked?' · отозвана':s.id===session?' · текущая':' '));
      if(!s.revoked && s.id!==session) row.append(button('Завершить',async()=>{
        if(confirm('Завершить сеанс на этом устройстве?')) {await remove('/me/sessions/'+s.id); await sessions();}
      }));
      box.append(row);
    }
  }
  async function memory() {
    const data=await api('/memory');
    const box=$('facts');
    box.replaceChildren();
    for (const [key,value] of Object.entries(data.memory)) {
      const row=el('p',key+' — '+value+' ');
      row.append(button('Забыть',async()=>{
        if(confirm('Удалить этот факт?')) {await post('/memory',{key,delete:true});await memory();}
      }));
      box.append(row);
    }
  }
  async function tasks() {
    clearTimeout(timer);
    const {tasks:list}=await api('/tasks');
    const box=$('tasks-list');
    box.replaceChildren();
    const names={queued:'В очереди',running:'В работе',done:'Готово',failed:'Ошибка',cancelled:'Отменено',deleted:'Файл удалён'};
    const errors={invalid_output:'Проверьте запрос и структуру ответа',quota:'Недостаточно места в квоте',
      generation_failed:'Проверьте локальную модель и генератор',storage:'Ошибка хранилища',interrupted:'Host был остановлен',session_closed:'Сеанс завершён'};
    if(!list.length) box.textContent='Задач пока нет.';
    let pending=false;
    for(const t of list) {
      const row=el('article','');
      row.append(el('strong',new Date(t.created).toLocaleString()+' · '+(names[t.status]||t.status)));
      if(t.answer) row.append(el('p',t.answer));
      if(t.error) row.append(el('p',errors[t.error] || t.error));
      if(t.artifact_id) row.append(button('К файлам',()=>select('files')));
      if(['running','queued'].includes(t.status)) {
        pending=true;
        const meter=document.createElement('progress');meter.value=t.progress;meter.max=1;
        meter.setAttribute('aria-label','Прогресс');
        row.append(meter,button('Отменить',async()=>{if(confirm('Отменить задачу?')){await remove('/tasks/'+t.task_id);await tasks();}}));
      } else if(t.status!=='deleted') row.append(repeat(t.task_id));
      box.append(row);
    }
    if(pending && !$('panel-tasks').hidden) timer=setTimeout(()=>tasks().catch(e=>status(e.message)),2000);
  }
  function repeat(tid) {
    const key=crypto.randomUUID();
    return button('Повторить',async()=>{await post('/tasks/'+tid+'/retry',{},key);await select('tasks');});
  }
  async function files() {
    const {artifacts}=await api('/artifacts');
    const box=$('files-list');
    box.replaceChildren();
    if(!artifacts.length) box.textContent='Файлов пока нет.';
    for(const a of artifacts) {
      const path='/artifacts/'+a.id;
      const row=el('article','');
      const preview=el('div','');
      row.append(el('strong',a.filename),el('p',new Date(a.created).toLocaleString()+' · '+a.size_bytes+' байт · v'+a.version+' · '+a.status),
        button('Просмотр',async()=>{
          const d=await api(path+'/preview');
          preview.replaceChildren(el('h3',d.title));
          for (const s of [...d.sections,...d.slides]) preview.append(el('h4',s.heading||s.title),el('p',[...(s.paragraphs||[]),...s.bullets].join('\n')));
          for(const table of d.tables) {
            const grid=el('table','');
            for(const line of [table.headers,...table.rows]) {
              const tr=el('tr','');
              for(const cell of line) tr.append(el('td',cell));
              grid.append(tr);
            }
            preview.append(grid);
          }
        }),
        button('Скачать',async()=>save(await api(path+'/download',{binary:true}),a.filename)),
        repeat(a.task_id),button('Удалить',async()=>{
          if(confirm('Удалить файл с Host? Скачанные копии останутся.')) {await remove(path);await files();}
        }),preview);
      box.append(row);
    }
  }
  async function select(id) {
    clearTimeout(timer);
    for(const b of document.querySelectorAll('[data-panel]')) {
      const on=b.dataset.panel===id;
      b.classList.toggle('is-active',on);b.setAttribute('aria-pressed',String(on));
      $('panel-'+b.dataset.panel).hidden=!on;
      $('panel-'+b.dataset.panel).classList.toggle('is-active',on);
    }
    await ({overview,profile:avatar,security:sessions,memory,files,tasks})[id]?.();
  }
  for(const b of document.querySelectorAll('[data-panel]')) action(b,'click',()=>select(b.dataset.panel));
  action($('profile-form'),'submit',async()=>{
    showProfile((await post('/me',Object.fromEntries(new FormData($('profile-form'))))).user);
    $('profile-status').textContent='Профиль сохранён.';
  });
  action($('avatar-form'),'submit',async()=>{
    const file=$('avatar-input').files[0];
    if(file.size>1048576) throw Error('Выберите изображение до 1 МБ.');
    const image=await new Promise((ok,fail)=>{
      const r=new FileReader(); r.onload=()=>ok(r.result.split(',')[1]); r.onerror=fail; r.readAsDataURL(file);
    });
    await post('/me/avatar',{image});await avatar();
  });
  action($('password-form'),'submit',async()=>{
    await post('/me/password',Object.fromEntries(new FormData($('password-form'))));
    location.replace('login.html');
  });
  action($('email-form'),'submit',async()=>{
    const d=await post('/me/email',Object.fromEntries(new FormData($('email-form'))));
    if(!d.pending) location.replace('login.html');
    else {$('code-label').hidden=false;$('email-status').textContent='Введите код из письма.';}
  });
  action($('revoke-other-sessions'),'click',async()=>{
    if(confirm('Завершить все другие сеансы?')) {await remove('/me/sessions');await sessions();}
  });
  action($('memory-enabled'),'change',async()=>{
    const cb=$('memory-enabled');
    try {await post('/me',{memory_enabled:cb.checked});} catch(e){cb.checked=!cb.checked;throw e;}
  });
  action($('fact-form'),'submit',async()=>{await post('/memory',Object.fromEntries(new FormData($('fact-form'))));$('fact-form').reset();await memory();});
  action($('export'),'click',async()=>save(new Blob([JSON.stringify(await api('/export'),null,2)],{type:'application/json'}),'chelsy.json'));
  action($('delete-account'),'click',async()=>{
    if(confirm('Направить оператору запрос на удаление аккаунта и его данных?')) {
      await post('/me/deletion',{confirm:true});$('deletion-state').textContent='Запрос получен.';$('delete-account').hidden=true;
    }
  });
  action($('signout-button'),'click',async()=>{await post('/auth/logout');location.replace('login.html');});
  $('prompt').addEventListener('input',()=>{requestKey=null;});
  action($('task-form'),'submit',async()=>{
    requestKey ||= crypto.randomUUID();
    const message=$('prompt').value;
    await post('/tasks',{message},requestKey);
    if($('prompt').value===message) $('prompt').value='';
    requestKey=null;await tasks();
  });
  $('density').checked=localStorage.getItem('chelsy_compact')==='1';
  $('density').onchange=()=>{
    document.body.classList.toggle('compact',$('density').checked);
    localStorage.setItem('chelsy_compact',$('density').checked?'1':'0');
  };
  $('density').onchange();
  api('/me').then(async d=>{
    session=d.user.session_id;showProfile(d.user);
    $('email-form').hidden=!d.mail;
    $('account-content').hidden=false;status('');
    if(d.user.must_change) {
      await select('security');
      status('Замените временный пароль и войдите заново.');
    } else await overview();
  }).catch(e=>{if(e.status===401) location.replace('login.html');else status(e.message);});
})();
