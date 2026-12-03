window.createProjectMcp = function ({api, session, toast}) {
  const get = id => document.getElementById('mcp-' + id);
  const dialog = get('dialog'), source = get('source'), notice = get('notice');
  const roles = {supervisor:'主管', research:'资料检索', practice:'练习批改', learning:'学习管理', single:'单 Agent'};
  let owner, generation = 0, templates = {}, saved = {}, selected = '', ticket = null, entries = {}, busy = false;
  const el = (tag, text) => {const node = document.createElement(tag); node.textContent = text; return node;};
  function status(text) {notice.textContent = text;}
  function controls() {
    get('save').disabled = busy || !Object.keys(entries).length;
    get('test').disabled = busy || !templates.stdio;
    get('remove').hidden = !selected || !saved[selected];
    for (const id of ['source','mode','file','remove']) get(id).disabled = busy;
    for (const node of dialog.querySelectorAll('nav button,fieldset')) node.disabled = busy;
  }
  function clearDiscovery() {
    ticket = null; entries = {}; get('tools').replaceChildren(); controls();
  }
  function template() {return JSON.stringify(templates[get('mode').value], null, 2) || '';}
  function renderTools(items) {
    entries = items;
    const area = get('tools'); area.replaceChildren();
    for (const [name, item] of Object.entries(items)) {
      area.append(el('h3',name+' · '+item.tools.length+' 个工具'));
      for (const tool of item.tools) {
        const box = el('fieldset',''); box.append(el('legend',tool.name),el('p',tool.description));
        const grant = Object.hasOwn(item.grants,tool.name) ? item.grants[tool.name] : {roles:[],readonly:false};
        for (const [value, label] of [...Object.entries(roles), ['readonly','确认为只读工具']]) {
          const input = document.createElement('input'); input.type = 'checkbox'; input.value = value;
          input.dataset.server = name; input.dataset.tool = tool.name;
          input.checked = value === 'readonly' ? grant.readonly : grant.roles.includes(value);
          const wrapper = el('label',''); wrapper.append(input,document.createTextNode(label)); box.append(wrapper);
        }
        area.append(box);
      }
    }
    controls();
  }
  function select(name) {
    selected = name; source.value = ''; clearDiscovery(); status('');
    source.placeholder = name ? '已保存连接。可直接测试，或粘贴新配置进行替换。' : template();
    if (name) renderTools({[name]:saved[name]});
    for (const btn of get('saved').children) btn.setAttribute('aria-pressed',String(btn.dataset.name === name));
    controls();
  }
  function nav() {
    get('saved').replaceChildren();
    for (const name of ['',...Object.keys(saved)]) {
      const button = el('button',name || '新增服务'); button.type='button'; button.className='button secondary';
      button.dataset.name=name; button.onclick=()=>select(name); get('saved').append(button);
    }
  }
  async function operation(work) {
    const seq = ++generation, sid = owner; busy = true; controls();
    const current = () => dialog.open && generation === seq && session() === sid;
    try {await work(current);}
    catch (err) {if (current()) status(err.message || '操作失败');}
    finally {if (current()) {busy=false; controls();}}
  }
  document.getElementById('manage-mcp').onclick = async () => {
    owner = session(); if (!owner) {toast('请先打开一个会话',true); return;}
    saved={}; templates={}; nav(); select(''); dialog.showModal();
    await operation(async current => {
      const data = await api('/api/mcp?'+new URLSearchParams({session_id:owner}));
      if (!current()) return;
      saved=data.servers; templates=data.templates; nav(); select('');
    });
  };
  get('close').onclick=()=>dialog.close();
  dialog.onclose=()=>{++generation; busy=false; source.value=''; clearDiscovery();};
  window.addEventListener('pet-session-selected',()=>{if(dialog.open && session()!==owner) dialog.close();});
  get('mode').onchange=()=>{select(''); source.focus();};
  source.oninput=()=>{selected=''; clearDiscovery(); status('');};
  source.onkeydown=event=>{
    if(event.key==='Enter' && !event.isComposing && !source.value && !selected && template()){
      event.preventDefault(); source.value=template(); source.oninput(); source.setSelectionRange(source.value.length,source.value.length);
    }
  };
  get('file').onchange=async event=>{
    const file=event.target.files[0]; event.target.value=''; if(!file)return;
    await operation(async current=>{
      const text=await file.text(); if(!current())return;
      source.value=text.replace(/^\uFEFF/,''); source.oninput(); source.focus();
    });
  };
  get('test').onclick=()=>operation(async current=>{
    const server = selected;
    clearDiscovery();
    let request;
    if(server && !source.value.trim()) request={server};
    else {
      if(!source.value.trim()) throw Error('请先输入配置，或在空白输入框按 Enter 填入模板');
      try {request={config:JSON.parse(source.value)};} catch {throw Error('JSON 格式无效，请检查引号、逗号和括号');}
    }
    status('正在初始化连接并读取工具目录…');
    const data=await api('/api/mcp/test',{method:'POST',body:{session_id:owner,...request}});
    if(!current())return;
    ticket=data.ticket; renderTools(data.servers);
    status('连接成功。勾选允许使用各工具的角色，保存后在下一次请求生效。');
  });
  get('save').onclick=()=>operation(async current=>{
    const grants=Object.create(null), versions=Object.create(null);
    for(const [name,item] of Object.entries(entries)){grants[name]=Object.create(null); versions[name]=item.version;}
    for(const field of get('tools').querySelectorAll('input:checked')){
      const tools=grants[field.dataset.server];
      const grant=tools[field.dataset.tool] ||= {roles:[],readonly:false};
      if(field.value==='readonly') grant.readonly=true; else grant.roles.push(field.value);
    }
    const first=Object.keys(entries)[0];
    const data=await api('/api/mcp/save',{method:'POST',body:{session_id:owner,ticket,grants,versions}});
    if(!current())return;
    saved=data.servers; nav(); select(first); status('服务与角色授权已保存。');
  });
  get('remove').onclick=()=>operation(async current=>{
    const data=await api('/api/mcp/remove',{method:'POST',body:{session_id:owner,server:selected,version:saved[selected].version}});
    if(!current())return;
    saved=data.servers; nav(); select(''); status('已移除服务。');
  });
};
