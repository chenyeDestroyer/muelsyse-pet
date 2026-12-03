window.createProjectSkills = function ({api, session, toast}) {
  const byId = id => document.getElementById(id);
  const dialog = byId('skill-dialog'), list = byId('skill-list'), editor = byId('skill-editor');
  const source = byId('skill-source'), notice = byId('skill-notice'), chips = byId('skill-chips');
  const selected = new Map();
  let owner = '', editing = null, choosing = false, generation = 0;
  function ids(id) { return [...(selected.get(id) || [])]; }
  function clear(id) { selected.delete(id); renderChips(); }
  function toggle(id, name) {
    const names = new Set(ids(id));
    if (names.has(name)) names.delete(name); else names.add(name);
    selected.set(id, names); renderChips();
  }
  function renderChips() {
    chips.replaceChildren();
    for (const name of ids(session())) {
      const btn = document.createElement('button');
      btn.type = 'button'; btn.className = 'button secondary'; btn.textContent = name + ' ×';
      btn.setAttribute('aria-label','移除技能 '+name);
      btn.onclick = () => toggle(session(),name); chips.append(btn);
    }
  }
  const roles = () => [...dialog.querySelectorAll('[name=skill-role]')];
  function write(item, text) {
    editing = item; editor.hidden = false; source.value = text;
    source.readOnly = !!item && !item.editable;
    for (const input of roles()) {
      input.checked = !item || item.roles.includes(input.value); input.disabled = source.readOnly;
    }
    byId('skill-save').hidden = source.readOnly;
    byId('skill-preview').textContent = text;
  }
  async function refresh() {
    const token = ++generation, sid = owner;
    const data = await api('/api/skills?session_id='+encodeURIComponent(sid));
    if (token !== generation || session() !== sid) return;
    list.replaceChildren();
    for (const item of data.skills) {
      const button = document.createElement('button');
      button.type='button'; button.className='settings-tab';
      const label = () => {
        button.textContent = item.name + ' · ' + item.description;
        if (choosing) button.setAttribute('aria-pressed', String(ids(sid).includes(item.name)));
      };
      label();
      button.onclick = async () => {
        if (choosing) { toggle(sid,item.name); label(); return; }
        const ticket = ++generation;
        try {
          const r = await api('/api/skills?'+new URLSearchParams({session_id:sid,name:item.name}));
          if (ticket===generation && session()===sid) write(item,r.markdown);
        } catch(e) { notice.textContent=e.message; }
      };
      list.append(button);
    }
  }
  async function open(pick) {
    owner=session(); if (!owner) { toast('请先打开一个会话',true); return; }
    choosing=pick; notice.textContent=''; editor.hidden=true; list.replaceChildren(); editing=null;
    byId('skill-title').textContent=pick?'选择本轮技能':'项目技能';
    byId('skill-actions').hidden=pick; dialog.showModal();
    try {await refresh();} catch(e){notice.textContent=e.message;}
  }
  byId('manage-skills').onclick=()=>open(false);
  byId('attach-skills').onclick=()=>{byId('attachment-menu').hidden=true;byId('attach-image').setAttribute('aria-expanded','false');open(true);};
  byId('skill-close').onclick=()=>dialog.close();
  byId('skill-new').onclick=()=>{++generation;write(null,'---\nname: \ndescription: \n---\n');source.focus();};
  byId('skill-import').onchange=async e=>{
    const file=e.target.files[0];e.target.value='';if(!file)return;
    const ticket=++generation;
    try{
      if(file.size>262144)throw Error('SKILL.md 超过 256 KiB');
      const text=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
      if(ticket!==generation || !dialog.open)return;
      write(null,text);
      byId('skill-save').disabled=true;
      try {
        const draft=await api('/api/skills/preview',{method:'POST',body:{session_id:owner,markdown:text}});
        if(ticket===generation && source.value===text)for(const input of roles())input.checked=draft.roles.includes(input.value);
      } finally {
        byId('skill-save').disabled=false;
      }
    }catch(err){notice.textContent=err.message;}
  };
  source.oninput=()=>{byId('skill-preview').textContent=source.value;};
  byId('skill-save').onclick=async()=>{
    const sid=owner;
    const body={session_id:sid, markdown:source.value, roles:roles().filter(i=>i.checked).map(i=>i.value),
                expected_hash:editing?.content_sha256 || null};
    try {
      const item=await api('/api/skills',{method:'POST',body});
      if(session()===sid && dialog.open){await refresh();write({...item,editable:true},body.markdown);notice.textContent='已保存 · v'+item.version;}
    }catch(err){notice.textContent=err.message;}
  };
  window.addEventListener('pet-session-selected',()=>{
    if (dialog.open && owner!==session()) {++generation;dialog.close();}
    renderChips();
  });
  return {ids,clear};
};

