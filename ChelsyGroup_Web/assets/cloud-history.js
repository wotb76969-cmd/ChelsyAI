(() => {
  const box=document.querySelector('#history'), status=document.querySelector('#status');
  const api=(path,options)=>window.ChelsyAuth.api('/api/v3/history'+path,options);
  const el=(tag,text)=>Object.assign(document.createElement(tag),{textContent:text});
  function button(label,fn) {
    const b=el('button',label);
    b.onclick=async()=>{b.disabled=true;try{await fn();}catch(e){status.textContent=e.message;}finally{b.disabled=false;}};
    return b;
  }
  async function load() {
    status.textContent='Загрузка…';
    const {conversations}=await api('');
    const q=document.querySelector('#search').value.toLocaleLowerCase();
    box.replaceChildren();
    for(const c of conversations.filter(c=>c.title.toLocaleLowerCase().includes(q))) {
      const wrap=el('article',''),items=el('div',''),path='/'+c.id;
      wrap.append(el('h2',c.title),button('Открыть',async()=>{
        const {messages}=await api(path);
        items.replaceChildren();
        for(const m of messages) {
          const block=el('div',m.content);
          block.className='bubble '+(m.role==='user'?'user':'ai');items.append(block);
        }
      }),button(c.favorite?'Убрать из избранного':'В избранное',async()=>{
        await api(path,{method:'POST',body:{favorite:!c.favorite}});await load();
      }),button('Удалить',async()=>{
        if(confirm('Удалить диалог из истории?')) {await api(path,{method:'DELETE'});await load();}
      }),items);
      box.append(wrap);
    }
    status.textContent='Диалогов на экране — '+box.childElementCount;
  }
  const reload=()=>load().catch(e=>{status.textContent=e.message;});
  document.querySelector('#refresh').onclick=reload;
  document.querySelector('#search').onchange=reload;
  reload();
})();
