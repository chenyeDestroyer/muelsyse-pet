'use strict';
const $=id=>document.getElementById(id);
const initialParams = new URLSearchParams(location.search);
let state=null, session=initialParams.get('session'), editing=null, refreshing=false;
const embedded = initialParams.get('embedded') === '1';
let hostActive = initialParams.get('active') !== '0', activeTab = '', refreshAgain = false;
let headerRevision = 0, headerSession = '', headerProject = '', headerTitle = '';
function showHeader(id, project, title) {
 headerSession=id; headerProject=project; headerTitle=title;
 $('scope').textContent=[state?.character_name,project,title].filter(Boolean).join(' · ');
 document.title=title+' · 伙伴工作台';
 $('back-chat').href='/?session='+encodeURIComponent(id);
}
const rendered = new Map();
if (embedded) document.body.classList.add('embedded');
function sectionChanged(tab, data) {
 if (tab !== activeTab) return false;
 const signature = JSON.stringify([session, data]);
 if (rendered.get(tab) === signature) return false;
 rendered.set(tab, signature); return true;
}
function selectTab(tab) {
 if (!document.querySelector(`[data-tab="${tab}"]`)) return;
 if (tab === activeTab) return false;
 activeTab = tab;
 if(embedded)document.querySelector('header h1').textContent = document.querySelector(`[data-tab="${tab}"]`).textContent;
 document.querySelectorAll('.tab').forEach(s => s.hidden = s.id !== tab);
 document.querySelectorAll('[data-tab]').forEach(b => {b.classList.toggle('active', b.dataset.tab === tab);b.setAttribute('aria-pressed',String(b.dataset.tab === tab));});
 return true;
}
window.WorkbenchHost = {update(value) {
 const changedSession = value.session && session !== value.session;
 const waking = !hostActive && value.active;
 hostActive = value.active;
 document.documentElement.dataset.theme = value.theme || 'rhine';
 if (changedSession) {
   session = value.session; state = null; rendered.clear();
   document.querySelectorAll('dialog[open]').forEach(d => d.close());
   $('memory-form').reset();
   document.querySelector('main').hidden = true;
 }
 const changedTab = value.tab !== 'chat' && selectTab(value.tab);
 if (hostActive && (changedSession || waking || changedTab)) refresh();
}};
const tell=text=>{$('notice').textContent=text;};
async function request(path,body){const res=await window.PetRPC.fetch(path,{method:body?'POST':'GET',headers:body?{'Content-Type':'application/json','X-Pet-Request':'1'}:{},body:body?JSON.stringify(body):undefined});const value=await res.json();if(!res.ok)throw Error(value.error||'请求失败');return value;}
const action=data=>request('/api/harness/action',{...data,session_id:session});
function element(tag,text,cls){const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(cls)el.className=cls;return el;}
function btn(text,fn){const b=element('button',text);b.type='button';b.onclick=()=>Promise.resolve(fn()).catch(e=>tell(e.message));return b;}
function card(title,body,actions=[]){const el=element('article',undefined,'card');el.append(element('strong',title),element('p',body));const controls=element('div',undefined,'actions');controls.append(...actions);el.append(controls);return el;}
function showEditor(title,text,note=null){editing=note;$('editor-title').textContent=title;$('editor-content').value=text;$('editor-content').readOnly=!note;$('note-title').hidden=!note;$('note-title').value=note?.title||'';$('save-note').hidden=!note;$('editor-info').textContent=note?'修改旧笔记会检查读取时的版本并备份。':'只读查看；长文件可以在聊天中继续读取。';$('editor').showModal();}
async function refresh(){
 if(refreshing){refreshAgain=true;return;}
 refreshing=true;
 const requestedSession=session;
 const requestedTab=activeTab;
 const revision=headerRevision;
 let target=requestedSession;
 try{
  let app, next;
  function showSessionTitle(catalog) {
   if(!hostActive || target!==session || requestedTab!==activeTab || revision!==headerRevision)return catalog;
   const item=(catalog.sessions || []).find(row=>row.session_id===target);
   if(item){
    const project=(catalog.projects || []).find(row=>row.project_id===item.project_id);
    showHeader(target,project?.name || '未分组',item.title || '新会话');
   }
   return catalog;
  }
  if(target){
   [app,next]=await Promise.all([
    request('/api/catalog').then(showSessionTitle),
    request('/api/harness/state?session='+encodeURIComponent(target)+'&tab='+encodeURIComponent(requestedTab)),
   ]);
  }else{
   app=await request('/api/state');
   if(requestedSession!==session||requestedTab!==activeTab){refreshAgain=true;return;}
   target=app.active_session_id;session=target;showSessionTitle(app);
   next=await request('/api/harness/state?session='+encodeURIComponent(target)+'&tab='+encodeURIComponent(requestedTab));
  }
  if(target!==session||requestedTab!==activeTab){refreshAgain=true;return;}
  if(!hostActive)return;
  const projects=app.projects||[], sessions=app.sessions||[];
  const names=new Map(projects.map(p=>[p.project_id,p.name]));
  const choices=JSON.stringify(sessions.map(item=>[item.session_id,item.title,names.get(item.project_id)]));
  if($('session-picker').dataset.choices!==choices){
   $('session-picker').replaceChildren(...sessions.map(item=>{const opt=element('option',`${names.get(item.project_id)||'独立会话'} / ${item.title}`);opt.value=item.session_id;return opt;}));
   $('session-picker').dataset.choices=choices;
  }
  $('session-picker').value=session;
  state={...(state||{}),...next};
  if(revision!==headerRevision && headerSession===target)state.session_title=headerTitle;
  document.querySelector('main').hidden=false;render();
 }catch(e){if(hostActive&&requestedTab===activeTab&&target===session)tell(e.message);}finally{
  refreshing=false;
  if(refreshAgain){refreshAgain=false;if(hostActive&&!document.hidden)refresh();}
 }
}
function render(){
 const renderSession=session;
 const action=data=>request('/api/harness/action',{...data,session_id:renderSession});
 const presentEditor=(...args)=>{if(session===renderSession)showEditor(...args);};
 if(sectionChanged('shared',state.shared_library) && window.renderSharedLibrary)window.renderSharedLibrary(state,{session,request,refresh,tell,showEditor:presentEditor});
 showHeader(session,state.project_name || '未分组',state.session_title || '新会话');
 if(activeTab==='trace')window.RunView.update({session,action});
 if(sectionChanged('knowledge',[state.knowledge,state.character_knowledge,state.notes,state.assets,state.pdf_documents,state.outputs,$('knowledge-scope').value])){
 const scope=$('knowledge-scope').value;const docs=scope==='character'?state.character_knowledge:state.knowledge;
 $('documents').replaceChildren(...docs.map(doc=>card(doc.title,`${doc.chars} 字符 · ${doc.id}`,[btn('读取',async()=>{const d=await action({action:'knowledge_read',id:doc.id,scope});presentEditor(d.title,d.content+(d.truncated?'\n[有后续内容]':''));}),btn('移除',async()=>{if(confirm('从该知识库移除此条？上传原件保留。')){await action({action:'knowledge_delete',id:doc.id,scope});await refresh();}})])));
 $('notes').replaceChildren(...state.notes.map(n=>card(n.title,n.id,[btn('查看 / 编辑',async()=>{const d=await action({action:'note_read',id:n.id});presentEditor(n.title,d.content,{...d,id:n.id});}),btn('移入回收目录',async()=>{if(confirm('移除笔记并保留回收原件？')){const d=await action({action:'note_read',id:n.id});await action({action:'note_delete',id:n.id,version:d.version});await refresh();}})])));
 $('assets').replaceChildren(...(state.assets||[]).map(a=>{const c=card(a.name,`${a.scope} · ${a.filename}`);const link=element('a','下载原件');link.href='/api/harness/download?kind=asset&name='+encodeURIComponent(a.filename)+'&session='+encodeURIComponent(session);link.download=a.name;c.append(link);return c;}));
 for(const d of state.pdf_documents||[]){const status={registered:'待解析',processing:'解析中',ready:'解析完成（公式待核对）',partial:'部分解析',failed:'解析失败'};const c=card(d.name,`${status[d.status]||d.status} · ${d.pages||'?'}页 · ${d.document_id}`);if(['ready','partial'].includes(d.status)){c.append(btn('查看 Markdown / 来源',async()=>{const r=await action({action:'document_read',id:d.document_id});presentEditor(d.name,r.markdown);}));for(const [name,label] of [['document.md','下载 Markdown'],['document.json','下载结构与来源'],['bundle.zip','下载完整资料包']]){const a=element('a',label);a.href='/api/harness/download?kind=document&name='+encodeURIComponent(d.document_id+'__'+name)+'&session='+encodeURIComponent(session);a.download=name;c.append(a);}}$('assets').append(c);}
 $('outputs').replaceChildren(...state.outputs.map(o=>{const c=card(o.name,`${o.size} 字节`);const link=element('a','下载');link.href='/api/harness/download?name='+encodeURIComponent(o.name)+'&session='+encodeURIComponent(session);link.download=o.name;c.append(link);return c;}));
 }
 if(sectionChanged('memory',[state.memory,state.memory_layers])){
 $('memory-derived').replaceChildren(...(state.memory_layers||[]).map(d=>card(`${d.layer} · ${d.title} · v${d.version} · ${d.status==='valid'?'有效':'已失效'}`,d.status==='valid'?d.content+`\n来源：${d.source_refs.map(r=>r.memory_id+'@'+r.version).join('、')}`:'来源已变化，已停止注入；请核对L1原卡。')));
 $('memories').replaceChildren();Object.entries(state.memory).forEach(([scope,items])=>items.forEach(m=>$('memories').append(card(`L1 · ${{project:'本项目',preferences:'通用偏好',relationship:'当前角色'}[scope]||scope} / ${m.key}`,m.content+`\n版本：${m.version||1} · 编号：${m.id}\n来源：${m.source_id}\n原话依据：${m.quote||'未记录'}`,[btn('纠正',()=>{$('memory-scope').value=scope;$('memory-key').value=m.key;$('memory-content').value=m.content;$('memory-projection').value=m.projection||'relevant';}),btn('撤销',async()=>{await action({action:'memory_forget',scope,id:m.id});await refresh();})]))));
 }
 if(sectionChanged('learning',[state.report,state.graph])){
 $('learning-report').textContent=JSON.stringify(state.report,null,2);renderGraph(state.graph);
 }
}
function renderGraph(graph){const svg=$('graph');svg.replaceChildren();const ns='http://www.w3.org/2000/svg';const nodes=graph.nodes.slice(0,50),positions=new Map();nodes.forEach((n,i)=>{const angle=2*Math.PI*i/Math.max(1,nodes.length);positions.set(n.id,[500+380*Math.cos(angle),240+180*Math.sin(angle)]);});for(const e of graph.edges){if(!positions.has(e.source)||!positions.has(e.target))continue;const [a,b]=[positions.get(e.source),positions.get(e.target)];const line=document.createElementNS(ns,'line');Object.entries({x1:a[0],y1:a[1],x2:b[0],y2:b[1],stroke:'#b8cdbd'}).forEach(([k,v])=>line.setAttribute(k,v));svg.append(line);}for(const n of nodes){const [x,y]=positions.get(n.id),g=document.createElementNS(ns,'g'),circle=document.createElementNS(ns,'circle'),text=document.createElementNS(ns,'text');Object.entries({cx:x,cy:y,r:n.type==='document'?9:5,fill:n.type==='document'?'#275b43':'#9bb796'}).forEach(([k,v])=>circle.setAttribute(k,v));text.setAttribute('x',x+12);text.setAttribute('y',y+4);text.setAttribute('font-size','12');text.textContent=n.label.slice(0,18);const title=document.createElementNS(ns,'title');title.textContent=n.label+' / '+n.id;g.append(circle,text,title);svg.append(g);}$('graph-empty').textContent=nodes.length?`显示前${nodes.length}个节点。点击上方知识页查看原始出处。`:'导入知识资料后生成关系图。';}
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>{const changed=selectTab(b.dataset.tab);if(changed&&hostActive)refresh();if(embedded)parent.postMessage({type:'workbench-tab',tab:b.dataset.tab},location.origin);});
const requestedTab=initialParams.get('tab')||'trace';selectTab(requestedTab);
$('session-picker').onchange=()=>window.WorkbenchHost.update({active:true,tab:activeTab,session:$('session-picker').value,theme:document.documentElement.dataset.theme});$('refresh').onclick=refresh;$('knowledge-scope').onchange=()=>state&&render();
async function upload(files){for(const file of [...files].slice(0,50)){tell('导入：'+file.name);if(file.size>16*1024*1024){tell(file.name+' 超过16MB');continue;}const bytes=new Uint8Array(await file.arrayBuffer());let binary='';for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));try{const r=await action({action:'upload',name:file.name,content_base64:btoa(binary),scope:$('knowledge-scope').value});tell('已导入 '+file.name+' · '+r.filename+(r.truncated?'（内容提取有截断）':''));}catch(e){tell(file.name+'：'+e.message);}}await refresh();}
for(const id of ['upload','upload-folder'])$(id).onchange=e=>upload(e.target.files).catch(e=>tell(e.message));
$('new-note').onclick=()=>showEditor('新建笔记','',{title:'',id:''});$('save-note').onclick=async()=>{try{await action({action:'note_save',id:editing.id,version:editing.version,title:$('note-title').value,content:$('editor-content').value});$('editor').close();await refresh();}catch(e){tell(e.message);}};
$('memory-form').onsubmit=async e=>{e.preventDefault();try{await action({action:'memory_save',scope:$('memory-scope').value,key:$('memory-key').value,content:$('memory-content').value,projection:$('memory-projection').value});tell('记忆已更新');await refresh();}catch(e){tell(e.message);}};
$('save-report').onclick=async()=>{try{await action({action:'save_report'});tell('事实报告已保存，可在知识与文件页下载');await refresh();}catch(e){tell(e.message);}};
let namingSession = null;
$('rename-session').onclick = () => {
 namingSession = session; $('session-name-input').value = headerSession===session ? headerTitle : '';
 $('session-name-error').textContent = ''; $('session-name-dialog').showModal();
 $('session-name-input').focus(); $('session-name-input').select();
};
$('cancel-session-name').onclick = () => $('session-name-dialog').close();
$('session-name-form').onsubmit = async event => {
 event.preventDefault();
 try {
  const result = await window.PetRPC.fetch('/api/sessions/'+encodeURIComponent(namingSession), {
   method:'PATCH',headers:{'Content-Type':'application/json','X-Pet-Request':'1'},
   body:JSON.stringify({title:$('session-name-input').value.trim()})});
  const payload = await result.json(); if (!result.ok) throw Error(payload.error || '保存失败');
  if(namingSession===session){
   headerRevision++;
   if(state)state.session_title=payload.session.title;
   showHeader(session,headerProject,payload.session.title);
  }
  $('session-name-dialog').close(); await refresh();
 } catch(error) { $('session-name-error').textContent = error.message; }
};
if(embedded)$('back-chat').onclick=event=>{event.preventDefault();parent.postMessage({type:'workbench-chat'},location.origin);};
$('back-chat').textContent='返回聊天';
async function autoRefresh(){
 if(hostActive&&!document.hidden&&!refreshing&&$('auto').checked&&!document.querySelector('dialog[open]'))await refresh();
 setTimeout(autoRefresh,5000);
}
if(hostActive)refresh();setTimeout(autoRefresh,5000);
