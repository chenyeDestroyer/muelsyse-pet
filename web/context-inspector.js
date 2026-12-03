/* Actual model-input browser. Bodies are loaded only when a call is selected. */
(() => {
  'use strict';
  const trigger = document.getElementById('open-context-inspector');
  if (!trigger) return;
  const names = {system:'系统提示', tools:'工具定义', user:'用户与历史', context:'装配与交接', assistant:'助手与调用', tool_result:'工具结果'};
  const roles = {
    supervisor:'主 Agent · supervisor', single:'单 Agent · single', final_response:'最终表达 · final_response',
    research:'资料检索 · research · 子 Agent',
    practice:'练习批改 · practice · 子 Agent',
    learning:'学习管理 · learning · 子 Agent',
    context_compaction:'上下文压缩 · 辅助调用', skill_routing:'技能路由（旧快照）',
    memory:'记忆提取 · memory · 辅助调用', memory_consolidation:'L2 场景整理 · 辅助调用',
  };
  const statuses = {running:'调用中', completed:'已返回', failed:'调用失败'};
  const node = (tag, cls, text) => {const n=document.createElement(tag); n.className=cls || ''; if(text!==undefined)n.textContent=text; return n;};
  const button = (text, action, cls='ci-button') => {const b=node('button',cls,text); b.type='button'; b.addEventListener('click',action); return b;};
  const number = n => Number(n || 0).toLocaleString('zh-CN');
  const pretty = value => typeof value === 'string' ? value : JSON.stringify(value, null, 2);
  const labels={system:'系统提示',ai:'助手回复',human:'用户消息',tool:'工具回执',business_state:'当前业务状态',assembled_background:'检索记忆与背景材料',delegated_task:'本次委派与交付要求',current_user:'本次用户原话',history_message:'历史消息'};
  Object.assign(labels,{event_history:'历史执行摘要',task_delivery:'后台子任务交付'});
  function readable(payload){
    if(!payload || typeof payload!=='object' || !Object.hasOwn(payload,'content'))return payload;
    let content=pretty(payload.content);
    if(typeof payload.content==='string'){try{content=pretty(JSON.parse(payload.content));}catch{/* Ordinary prose stays literal. */}}
    const newline=typeof payload.content==='string'?payload.content.indexOf('\n'):-1;
    if(newline>=0){try{content=payload.content.slice(0,newline)+'\n'+pretty(JSON.parse(payload.content.slice(newline+1)));}catch{/* Plain text stays literal. */}}
    if(payload.tool_calls)content+='\n\n工具调用申请：\n'+pretty(payload.tool_calls);
    if(payload.invalid_tool_calls)content+='\n\n格式异常的调用：\n'+pretty(payload.invalid_tool_calls);
    if(payload.tool_call_id)content=`调用编号：${payload.tool_call_id} · 状态：${payload.status}\n\n`+content;
    if(payload.hidden_reasoning_omitted)content+='\n\n[隐藏推理内容已省略]';
    return content;
  }
  let sessionId=new URL(location.href).searchParams.get('session') || '', calls=[], selected='', epoch=0, detailEpoch=0, loading=false, timer=null, more=false;
  let currentDetail=null;
  let pendingCall='';
  const opened=new Set();
  let view='final';
  const omissionNames={capacity:'受本次上下文容量限制',duplicate:'重复来源已去重',duplicate_projection:'重复历史已去重',role_mismatch:'不属于当前角色的材料',history_supervisor_only:'聊天历史由主 Agent 统一处理',specialist_history_limit:'达到子任务历史数量限制（旧记录）',not_relevant:'与当前任务相关性不足',not_in_final_messages:'最终输入中未找到对应项'};
  Object.assign(omissionNames,{duplicate_body:'相同资料、版本和范围的正文已去重',no_task_dependency:'当前任务未依赖此资料的生产任务',dependency_not_ready:'前置任务尚未就绪',recipient_role_mismatch:'接收角色与任务不一致',producer_request_mismatch:'生产任务不属于本轮请求',recipient_request_mismatch:'接收任务不属于本轮请求',source_version_changed:'资料已更新，旧正文停止交接',source_unavailable:'来源当前不可读取',unverified_body:'旧证据缺少可核对的正文来源'});
  const messageTypes={system:'SystemMessage',human:'HumanMessage',ai:'AIMessage',tool:'ToolMessage'};
  function blockLabel(b){
    if(b.category==='tools')return `tools · ${b.title}`;
    const protocol=b.protocol_role || ({human:'user',ai:'assistant'}[b.role] || b.role);
    return `#${b.message_index+1} · ${b.message_type || messageTypes[b.role] || b.role} · role=${protocol}`;
  }
  function blockText(b){let payload;try{payload=JSON.parse(b.content);}catch{payload=b.content;}return pretty(readable(payload));}
  async function api(path,options) {const r=await window.PetRPC.fetch(path,options); const d=await r.json(); if(!r.ok)throw Error(d.error || d.detail || '读取失败'); return d;}
  const panel=node('dialog','context-inspector'); panel.id='context-inspector'; panel.hidden=true;
  panel.setAttribute('aria-label','模型上下文浏览器');
  const heading=node('header','ci-header');
  const titles=node('div'); titles.append(node('span','technical','CONTEXT / INPUT OBSERVATORY'),node('h2','','模型看到了什么'));
  const close=button('×',hide,'ci-close'); close.setAttribute('aria-label','关闭模型上下文'); heading.append(titles,close);
  const filters=node('div','ci-filters');
  const session=node('select'); session.setAttribute('aria-label','选择上下文会话');
  const role=node('select'); role.setAttribute('aria-label','筛选 Agent');
  const all=node('option','','全部角色与辅助调用'); all.value=''; role.append(all);
  const request=node('select'); request.setAttribute('aria-label','筛选用户请求');
  const task=node('select'); task.setAttribute('aria-label','按子任务跨请求筛选');
  const search=node('input'); search.type='search'; search.placeholder='搜索本次输入正文、工具、来源…'; search.setAttribute('aria-label','搜索输入内容');
  filters.append(session,role,request,task);
  const toolbar=node('div','ci-toolbar');
  const count=node('span','ci-muted'); toolbar.append(count,button('刷新',()=>refresh()));
  const timeline=node('div','ci-timeline'); timeline.setAttribute('aria-label','模型调用列表');
  const loadMore=button('加载更早调用',()=>refresh(true)); loadMore.hidden=true;
  const detail=node('div','ci-detail');
  const notice=node('p','ci-notice'); notice.setAttribute('role','status');
  panel.append(heading,filters,toolbar,timeline,loadMore,search,detail,notice); document.body.append(panel);
  function hide(){panel.close();panel.hidden=true;epoch++;detailEpoch++;loading=false;pendingCall='';if(!currentDetail)selected='';trigger.setAttribute('aria-expanded','false'); clearInterval(timer); trigger.focus();}
  async function show(){
    panel.hidden=false; if(!panel.open)panel.showModal(); trigger.setAttribute('aria-expanded','true'); close.focus();
    const generation=epoch;
    try {
      const catalog=await api('/api/catalog');
      if(generation!==epoch || panel.hidden)return;
      session.replaceChildren();
      for(const s of catalog.sessions || []){const o=node('option','',s.title || '未命名会话');o.value=s.session_id;session.append(o);}
      sessionId=sessionId || catalog.active_session_id || session.options[0]?.value || '';
      session.value=sessionId;
      await refresh();
    } catch(e){notice.textContent=e.message;}
    clearInterval(timer); if(!panel.hidden)timer=setInterval(()=>{if(!document.hidden)refresh();},4000);
  }
  trigger.addEventListener('click',()=>panel.hidden?show():hide());
  panel.addEventListener('cancel',event=>{event.preventDefault();hide();});
  panel.addEventListener('keydown',event=>{if(event.key==='Escape'){event.preventDefault();event.stopPropagation();hide();}});
  window.addEventListener('pet-session-selected',event=>{
    if(event.detail.sessionId && event.detail.sessionId!==sessionId){sessionId=event.detail.sessionId;reset();if(!panel.hidden)show();}
  });
  function reset(){epoch++; detailEpoch++; loading=false; calls=[]; selected=''; currentDetail=null;pendingCall='';opened.clear();detail.replaceChildren();timeline.replaceChildren();role.value='';for(const filter of [request,task]){filter.replaceChildren();delete filter.dataset.entries;}search.value='';}
  session.addEventListener('change',()=>{sessionId=session.value;reset();refresh();});
  task.addEventListener('change',()=>{request.value='';role.value='';renderTimeline();});
  role.addEventListener('change',renderTimeline); request.addEventListener('change',renderTimeline);
  let searchTimer;search.addEventListener('input',()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{if(currentDetail)renderDetail(currentDetail);},150);});
  function options(select, entries, label){const signature=JSON.stringify(entries);if(select.dataset.entries===signature)return;select.dataset.entries=signature;const value=select.value;select.replaceChildren();const empty=node('option','',label);empty.value='';select.append(empty);for(const [id,text] of entries){const o=node('option','',text);o.value=id;select.append(o);}select.value=[...select.options].some(o=>o.value===value)?value:'';}
  async function refresh(append=false){
    if(loading || panel.hidden || !sessionId)return;
    loading=true; const generation=epoch, sid=sessionId;
    try {
      const wanted=append?100:Math.max(100,calls.length), rows=[];
      let data;
      do {
        data=await api(`/api/sessions/${encodeURIComponent(sid)}/model-inputs?limit=${Math.min(200,wanted-rows.length)}&offset=${(append?calls.length:0)+rows.length}`);
        if(generation!==epoch || sid!==sessionId)return;
        rows.push(...data.calls);
      } while(data.has_more && rows.length<wanted);
      if(generation!==epoch || sid!==sessionId)return;
      calls=append?[...new Map([...calls,...rows].map(c=>[c.call_id,c])).values()]:rows;
      more=data.has_more;loadMore.hidden=!more;
      options(role,[...new Set(calls.map(c=>c.actor))].map(r=>[r,roles[r] || r]),'全部角色与辅助调用');
      options(request,[...new Set(calls.map(c=>c.request_id))].map(r=>[r,`请求 ${r.slice(0,10)}`]),'全部用户请求');
      options(task,[...new Set(calls.map(c=>c.task_id).filter(Boolean))].map(id=>[id,id]),'全部子任务');
      count.textContent=`已载入 ${calls.length} / ${data.total} 次调用`;
      notice.textContent=calls.length?'本地调用前快照 · 组成 token 为估算；附件二进制与隐藏推理省略。':'此会话尚无输入快照。更新后发送消息，主 Agent 和子 Agent 的调用会出现在这里。';
      renderTimeline();
      const active=calls.find(c=>c.call_id===selected);
      if(active && currentDetail && active.call_id===currentDetail.call_id){
        // Input bodies are immutable. Updating completion/usage must preserve the reader's DOM.
        currentDetail={...currentDetail,...active};updateUsage(currentDetail);
      }
    }catch(e){if(generation===epoch)notice.textContent=`读取失败：${e.message}。可点击刷新重试。`;}
    finally{if(generation===epoch)loading=false;}
  }
  function bar(composition){const b=node('div','ci-composition');for(const [key,label] of Object.entries(names)){const value=composition?.[key] || 0;if(value){const segment=node('span',`ci-color-${key}`);segment.style.flexGrow=String(value);segment.title=`${label} ≈ ${number(value)} token`;b.append(segment);}}return b;}
  function renderTimeline(){
    const rows=calls.filter(c=>(!role.value || c.actor===role.value)&&(!request.value || c.request_id===request.value)&&(!task.value || c.task_id===task.value)).slice().reverse();
    if(!rows.length){timeline.replaceChildren(node('p','ci-muted','当前筛选下没有模型调用。'));detailEpoch++;pendingCall='';detail.replaceChildren();currentDetail=null;selected='';return;}
    if(!rows.some(c=>c.call_id===selected)){detailEpoch++;pendingCall='';selected='';currentDetail=null;opened.clear();}
    const oldScroll=timeline.scrollLeft, existing=new Map([...timeline.querySelectorAll('.ci-call')].map(b=>[b.dataset.callId,b]));
    for(const child of [...timeline.children])if(!rows.some(c=>c.call_id===child.dataset.callId))child.remove();
    let position=0;
    for(const c of rows){
      const b=existing.get(c.call_id) || button('',()=>selectCall(calls.find(item=>item.call_id===c.call_id) || c),'ci-call');b.dataset.callId=c.call_id;b.setAttribute('aria-pressed',String(selected===c.call_id));
      if(!b.children.length)b.append(node('strong','',`${roles[c.actor] || c.actor} · ${c.step?`第 ${c.step} 次`:'模型调用'}`),bar(c.composition),node('small'));
      const revision=c.task_thread?.revision;
      const compressed=c.history_compacted==null?'已压缩':c.history_compacted?'已压缩事件':'已压缩正文';
      const caption=`${new Date(c.at*1000).toLocaleTimeString('zh-CN')}${revision?` · 第 ${revision} 版委派`:''} · ≈ ${number(c.estimated_tokens)} token · ${statuses[c.status] || c.status}${c.compaction_changed?' · '+compressed:''}`;
      if(b.lastChild.textContent!==caption)b.lastChild.textContent=caption;
      if(c.task_id)b.title=`子任务 ${c.task_id}`;
      if(timeline.children[position]!==b)timeline.insertBefore(b,timeline.children[position] || null);
      position++;
    }
    timeline.scrollLeft=oldScroll;
    if(!currentDetail && !pendingCall)selectCall(rows.find(c=>c.call_id===selected) || rows[rows.length-1]);
  }
  async function selectCall(call){
    if(selected===call.call_id && (currentDetail || pendingCall===call.call_id))return;
    currentDetail=null;pendingCall=call.call_id;opened.clear();detail.scrollTop=0;
    selected=call.call_id; const serial=++detailEpoch, generation=epoch;
    for(const b of timeline.querySelectorAll('.ci-call'))b.setAttribute('aria-pressed',String(b.dataset.callId===selected));
    detail.replaceChildren(node('p','ci-muted','正在读取这次调用的输入…'));
    try{
      const data=await api(`/api/sessions/${encodeURIComponent(sessionId)}/model-inputs/${encodeURIComponent(call.request_id)}/${encodeURIComponent(call.call_id)}`);
      if(serial!==detailEpoch || generation!==epoch)return;
      pendingCall='';currentDetail=data;renderDetail(data);
    }catch(e){if(serial===detailEpoch){pendingCall='';detail.replaceChildren(node('p','ci-error',`快照读取失败：${e.message}`));}}
  }
  function disclosure(d,key,mount){
    let mounted=false;
    const ensure=()=>{if(!mounted){mount();mounted=true;}};
    // Build before the native click opens details: no one-frame empty body or height jump.
    d.querySelector('summary').addEventListener('click',()=>{if(!d.open){ensure();opened.add(key);}else opened.delete(key);});
    d.addEventListener('toggle',()=>{if(!d.isConnected)return;if(d.open){ensure();opened.add(key);}else opened.delete(key);});
    if(opened.has(key)){ensure();d.open=true;}
    return d;
  }
  function fold(title,content,cls=''){
    const d=node('details',`ci-block ${cls}`);d.append(node('summary','',title));
    return disclosure(d,'final:'+title,()=>d.append(node('pre','',pretty(content))));
  }
  const sourceKinds={memory_profile:'L3 长期要求',memory_scene:'L2 场景背景',history_pair:'历史问答',history_message:'历史消息',memory:'项目记忆',preference:'用户偏好',relationship:'陪伴关系记忆',session_memory:'会话记忆',material_index:'资料目录',knowledge_excerpt:'知识库片段',external_reference:'外部参考',record_search_context:'历史检索候选',tool_evidence:'工具证据',task_handoff:'任务交接',business_state:'业务状态',delegated_task:'委派要求',legacy_tail:'历史记录'};
  const sourceGroup=kind=>kind.startsWith('history') || kind.startsWith('legacy')?'history':kind.includes('memory') || ['preference','relationship'].includes(kind)?'memory':kind.includes('handoff') || kind.includes('evidence')?'handoff':['material_index','knowledge_excerpt','external_reference','record_search_context'].includes(kind)?'material':'state';
  const groupNames={history:'历史原文',memory:'记忆与偏好',material:'资料与检索',handoff:'证据与交接',state:'状态与其他材料'};
  const representations={derived:'派生视图（以L1为准）',original:'原文',summary:'摘要',snapshot:'状态快照',index:'目录索引',excerpt:'节选',reference:'参考',tool_result:'工具结果',prior_candidates_not_selection:'历史候选'};
  const materialReasons={current_attachment:'本轮附件／导入文件',explicit_id:'用户明确指定编号',explicit_name:'用户名称匹配',metadata_match:'目录内容匹配',conversation_reference:'承接历史对话',task_reference:'当前任务关联资料'};
  function catalogExplanation(source){
    const content=source.content || {}, reasons=source.origin?.selection_reasons || content.selection_reasons || [];
    const box=node('div','ci-catalog-reasons');
    box.append(node('strong','',`${{note:'笔记',document:'文档',attachment:'附件'}[content.resource_type] || '资料'} · ${content.title || content.name || content.filename || source.source_id}`));
    box.append(node('p','ci-muted','目录定位线索；正文通过对应工具读取。以下为进入候选池的依据，最终是否装入还受容量限制。'));
    for(const reason of reasons){
      let line=materialReasons[reason.code] || reason.code;
      if(reason.matched_fields)line+=' · '+Object.entries(reason.matched_fields).map(([k,v])=>`${{title:'标题',summary:'简介',description:'描述',tags:'标签'}[k] || k}：${v.join('、')}`).join('；');
      if(reason.message_id)line+=` · 历史消息 ${reason.message_id}`;
      if(reason.ordinal)line+=` · 候选序号 ${reason.ordinal}`;
      box.append(node('p','ci-catalog-reason',line));
    }
    if(!reasons.length)box.append(node('p','ci-muted','旧快照未记录目录候选依据。'));
    return box;
  }
  const fieldNames={message_id:'当前消息编号',thread_id:'会话编号',plan:'当前计划',document_requirement:'资料要求',current_practice:'当前练习',pending_progress:'待完成进度',retrieval_policy:'检索约束',read_only:'只读状态',original_user_text:'用户原话',current_user_instructions:'本轮要求'};
  const materialSize=s=>Array.from(JSON.stringify(s.field?{[s.field]:s.content}:s)).length;
  function materialRows(block){
    let content;
    try{content=JSON.parse(block.content).content;}catch{return null;}
    if(typeof content==='string'){
      try{content=JSON.parse(content);}catch{
        try{content=JSON.parse(content.slice(content.indexOf('\n')+1));}catch{return null;}
      }
    }
    if(block.title==='assembled_background')return Array.isArray(content) && content.every(s=>s && typeof s==='object' && !Array.isArray(s) && typeof s.kind==='string' && Object.hasOwn(s,'content'))?content:null;
    if(content && typeof content==='object' && !Array.isArray(content))return Object.entries(content).map(([key,value])=>({...block.origin,kind:block.title,source_id:block.origin?.source_id || '',field:key,content:value}));
    return null;
  }
  function finalBlock(data,b){
    let content;try{content=JSON.parse(b.content);}catch{content=b.content;}
    const label=`${blockLabel(b)} · ${names[b.category]} · ${labels[b.title] || b.title} · ≈ ${number(b.estimated_tokens)}${b.redacted?' · 已脱敏':''}`;
    const d=fold(label,readable(content),`ci-block-${b.category}`);d.dataset.blockIndex=String(b.index);return d;
  }
  function showOriginal(data,b){
    view='final';search.value='';renderDetail(data);
    const d=[...detail.querySelectorAll('[data-block-index]')].find(e=>e.dataset.blockIndex===String(b.index));
    if(d){if(!d.open)d.querySelector('summary').click();d.scrollIntoView({block:'start'});}
  }
  function sourceLinks(data,b,index){
    const targets=data.source_locations?.[`${b.index}:${index}`] || [];
    const box=node('div','ci-source-locations');
    if(!targets.length){box.append(node('p','ci-muted','此快照尚未提供可定位的文件信息。'));return box;}
    box.append(node('strong','','读取来源'),node('p','ci-muted','双击来源可查看匹配的数据库记录或打开原文件。'));
    if(!targets.some(t=>!t.purpose || t.purpose==='origin'))box.append(node('p','ci-muted','此项尚无可核对的独立读取文件，可能来自运行状态或旧记录。可展开下方代码了解组装入口。'));
    for(const purpose of ['origin','artifact','code','snapshot']){
      const entries=targets.map((target,n)=>({target,n})).filter(({target})=>(target.purpose || 'origin')===purpose);
      if(!entries.length)continue;
      if(purpose!=='origin')box.append(node('strong','ci-location-heading',{artifact:'关联原件',code:'获取代码 · 当前实现',snapshot:'调用留档'}[purpose]));
      if(purpose==='code')box.append(node('p','ci-muted','读取／生成 → 接收材料 → 容量筛选与装配。函数位置由当前源码定位，可展开只读查看；旧调用的完整函数栈未记录。'));
      if(purpose==='snapshot')box.append(node('p','ci-muted','这里保留当时实际传入的内容，便于与当前来源核对。'));
      entries.forEach(({target,n})=>{
      if(target.kind==='code'){
        const preview=fold(`${target.label} · ${target.path}:${target.line}`,target.excerpt+(target.truncated?'\n…其余代码见该文件':''),'ci-code-preview');
        preview.dataset.symbol=target.label;box.append(preview);return;
      }
      const entry=node('div','ci-source-location'),link=node('a','ci-source-link',`${target.label} · ${target.kind==='mysql' ? target.database+'.'+target.physical_table : target.path}`);
      link.href='#';link.title='双击打开来源（键盘 Enter 也可打开）';
      const status=node('span','ci-muted');status.setAttribute('role','status');let opening=false;
      const open=async()=>{if(opening)return;opening=true;status.textContent='正在打开…';try{
        const result=await api(`/api/sessions/${encodeURIComponent(sessionId)}/model-inputs/${encodeURIComponent(data.request_id)}/${encodeURIComponent(data.call_id)}/sources/${b.index}/${index}/${n}/open`,{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
        if(target.kind==='mysql'){
          entry.querySelector('.ci-db-preview')?.remove();
          entry.append(fold('MySQL 当前记录',pretty(result.rows || []),'ci-db-preview'));
        }
        status.textContent=result.message || '已打开';
      }catch(error){status.textContent=error.message;}finally{opening=false;}};
      link.addEventListener('click',event=>{event.preventDefault();if(event.detail===0)open();});
      link.addEventListener('dblclick',event=>{event.preventDefault();open();});entry.append(link);
      if(target.table)entry.append(node('p','ci-muted',`表：${target.table} · 条件：${pretty(target.where)}`),fold('定位 SQL · '+target.label,target.query));
      if(target.pointer)entry.append(node('p','ci-muted',target.pointer));entry.append(status);box.append(entry);
    });}return box;
  }
  function compressionView(data){
    const c=data.manifest?.compaction;
    if(!c)return;
    const b=c.budget || {}, replacements=c.replacements || [];
    const reasons={below_trigger:'未达到压缩触发线',disabled:'本次关闭压缩',no_eligible_body:'达到触发线，暂无符合条件的旧只读正文',no_replacement:'已检查，未替换正文',summarized:'已生成正文摘要',cache_reused:'复用本轮已有摘要',history_summarized:'已生成历史事件摘要',history_cache_reused:'已复用历史事件摘要'};
    const box=node('details','ci-compression');
    box.append(node('summary','',`执行中上下文压缩 · ${reasons[b.reason] || (c.changed?'输入已压缩':'未发生替换')}`));
    disclosure(box,'compression-panel',()=>{
    if(b.before_tokens!=null)box.append(node('p','ci-compression-metric',`必需输入估算 ${number(b.before_tokens)} → ${number(b.after_tokens)} token · 触发线 ${number(b.trigger_tokens)} · 目标线 ${number(b.target_tokens)}`));
    box.append(node('p','ci-muted',`检查位置：RequestContext.prepare_model_input → ContextCompactor.project。摘要尝试 ${c.attempted || 0} 次，缓存命中 ${c.cache_hits || 0} 次。估算涵盖执行消息、系统提示与工具定义；随后装入的背景材料另行计入最终输入。`));
    function body(blocks,r){
      for(const block of blocks || []){
        const delivery=r.tool==='task_delivery' && block.origin?.kind==='task_delivery';
        if(!delivery && block.category!=='tool_result')continue;
        try{
          const payload=JSON.parse(block.content);
          if(!delivery && payload.tool_call_id!==r.tool_call_id)continue;
          const content=delivery?payload.content.replace(/^后台事件（参考数据）：/,''):payload.content;
          const raw=typeof content==='string'?JSON.parse(content):content;
          if(delivery && !(r.source_ref?.task_id && raw.events?.[r.field[1]]?.task_id===r.source_ref.task_id))continue;
          const atPath=value=>r.field.reduce((v,key)=>v?.[key],value);
          let value=atPath(raw);
          if(raw.facts && Array.isArray(raw.content_blocks)){
            const field=atPath(raw.facts);
            if(Number.isInteger(field?.content_block))value=raw.content_blocks[field.content_block]?.text;
            else if(value===undefined)value=field;
          }
          if(value!==undefined)return {block,value};
        }catch{}
      }
      return null;
    }
    replacements.forEach((r,i)=>{
      if(r.kind==='event_history'){
        const block=(data.blocks || []).find(b=>b.origin?.kind==='event_history' && b.origin.source_id===r.history_ref);
        const row=node('details','ci-compression-change');
        row.append(node('summary','',`历史事件 · ${r.original_messages} 条消息 → 1 条摘要${r.cached?' · 缓存':''}`));
        disclosure(row,`compression:${i}`,()=>{
          row.append(node('p','ci-muted','原文引用 '+r.history_ref));
          if(block)row.append(node('strong','',blockLabel(block)),node('pre','',blockText(block)));
        });box.append(row);return;
      }
      if(!Array.isArray(r.field)){box.append(fold('压缩记录',r));return;}
      const row=node('details','ci-compression-change');row.append(node('summary','',`${r.tool} · ${r.field.join('.')} · ${number(r.original_chars)} → ${number(r.summary_chars)} 字符${r.cached?' · 缓存':''}`));
      disclosure(row,`compression:${i}`,()=>{
        row.append(node('p','ci-muted',`工具调用 ${r.tool_call_id} · 来源 ${pretty(r.source_ref)}`));
        if(r.source_ref?.pointer) row.append(node('p','ci-muted','MCP 原始回包字段 '+r.source_ref.pointer));
        const sides=node('div','ci-diff-bodies');
        for(const [label,blocks] of [['压缩前',data.original_blocks],['压缩后',data.blocks]]){
          const match=body(blocks,r),cell=node('section','ci-diff-cell');
          cell.append(node('strong','',`${label} · ${r.tool==='task_delivery'?'HumanMessage / role=user':'ToolMessage / role=tool'}`),node('pre','',match?pretty(match.value):'本次输入未单列这段正文，可查看历史事件摘要或原始消息。'));sides.append(cell);
        }
        row.append(sides,node('p','ci-footnote','仅替换本次模型输入副本中的这一处正文；工具调用编号、来源、状态及业务回执保留。原始执行记录仍可查看。'));
      });box.append(row);
    });
    if(c.failures?.length)box.append(fold('压缩未完成的原因',c.failures));
    if(data.compaction_components?.length){
      const code=node('details','ci-block ci-compression-code');code.append(node('summary','','压缩代码来源'));
      disclosure(code,'compression-code',()=>{
        for(const entry of data.compaction_components)code.append(fold(`${entry.label} · ${entry.path}:${entry.line}`,entry.excerpt+(entry.truncated?'\n…其余代码见该文件':''),'ci-code-preview'));
      });box.append(code);
    }
    });
    detail.append(box);
  }
  const memoryMethods={bm25:'BM25 关键词检索',hybrid_rrf:'BM25＋向量 · RRF 融合',scope_recent:'作用域内有效原卡'};
  const memoryReasons={scope_match:'作用域匹配',keyword_match:'关键词命中',semantic_match:'语义命中',role_scope:'当前角色关系',valid_fact:'当前有效事实',embedding_failed:'向量服务失败，本轮使用关键词检索',embedding_not_configured:'未配置向量服务，使用关键词检索',index_time_limit:'本轮向量建索引时间已用完，剩余原卡下次继续'};
  function assemblyView(data,filter){
    const region=node('section','ci-materials');detail.append(region);
    const knowledge=data.manifest?.knowledge_reuse;
    if(knowledge){
      const box=node('section','ci-knowledge-reuse ci-packet');
      box.append(node('h4','','本会话已读知识'),node('p','ci-footnote',`快照 ${knowledge.available_count} 项 · 当前有效 ${knowledge.valid_count} 项 · 相关候选 ${knowledge.selected_count} 项 · ${knowledge.method==='hybrid_rrf'?'关键词＋语义 RRF':knowledge.method==='bm25'?'BM25 关键词':'快照暂不可用'}`));
      box.append(node('p','ci-muted','片段来自之前真实的知识工具读取，按当前任务选择，不与历史问答穿插。完整性仅针对所标注的读取范围；实际入选仍受容量限制。'));
      if(knowledge.already_in_tool_messages?.length)box.append(node('p','ci-muted',`${knowledge.already_in_tool_messages.length} 项已在本 Agent 的工具消息中，背景不重复加入。`));
      if(knowledge.selection_cached)box.append(node('p','ci-muted','复用本轮选择结果；来源版本与权限已重新核对。'));
      if(knowledge.pending_index_count)box.append(node('p','ci-muted',`${knowledge.pending_index_count} 项尚无当前模型向量，关键词仍可检索。`));
      const reasons={source_missing:'来源已删除',source_changed:'来源版本已变化',source_not_authorized:'来源当前不可访问',source_unavailable:'来源暂不可读'};
      for(const row of knowledge.invalid || [])box.append(node('p','ci-footnote',`未进入候选：${reasons[row.reason] || row.reason} · ${row.snapshot_id}`));
      if(knowledge.warnings?.length)box.append(node('p','ci-footnote',knowledge.warnings.map(w=>w==='embedding_not_configured'?'未配置向量服务，使用关键词':w.startsWith('embedding_failed:')?'语义检索失败，保留关键词结果':w==='index_time_limit'?'本轮索引时间已用完':w).join('；')));
      region.append(box);
    }
    const searches=data.manifest?.search_history_selection;
    if(searches){
      const box=node('section','ci-search-history ci-packet');
      box.append(node('h4','','历史搜索与问答关联'),node('p','ci-footnote',`当前会话 ${searches.available_count} 次历史搜索 · 相关候选 ${searches.selected_count} 次 · ${searches.method==='hybrid_rrf'?'关键词＋语义 RRF':'BM25 关键词'}`));
      box.append(node('p','ci-muted',`向量已索引 ${searches.indexed_count} 条，待索引 ${searches.pending_index_count} 条。搜索候选顺序与助手展示顺序分别保留；历史回答按已保存的公开回复组织，中途流式发言顺序未重建。`));
      if(searches.warnings?.length)box.append(node('p','ci-footnote',searches.warnings.map(w=>w==='embedding_not_configured'?'未配置向量服务，使用关键词':w.startsWith('embedding_failed:')?'向量服务失败，已回退关键词（'+w.split(':')[1]+'）':w==='index_time_limit'?'本轮索引时间已用完，剩余下次继续':w).join('；')));
      if(searches.dialogue_status==='unresolved')box.append(node('p','ci-footnote','对话承接尚未绑定到最近回答对应的搜索，需结合原文核对。'));
      for(const link of searches.links || [])box.append(node('p','ci-muted',`${link.search_id} → ${link.message_id || '缺少触发消息编号'} · ${{linked:'已关联原始问答',legacy_unlinked:'旧快照未建立关联',message_missing:'对应原文缺失',source_unavailable:'原文暂不可读'}[link.status] || link.status}`));
      region.append(box);
    }
    for(const group of data.manifest?.history_groups || [])if(!group.complete)region.append(node('p','ci-footnote',`历史组 ${group.group_id}：${group.selected_count}/${group.expected_count} 项进入本次输入，部分材料受角色或容量限制。`));
    const layers=data.manifest?.layered_memory;
    if(layers){
      const box=node('section','ci-layered-memory ci-packet');
      box.append(node('h4','','L1 / L2 / L3 实际候选'),node('p','ci-footnote',`L3 ${layers.delivered_profiles} 份 · L2 ${layers.delivered_scenes} 份 · 合计 ${number(layers.estimated_tokens)} / ${number(layers.shared_budget)} token`));
      box.append(node('p','ci-muted',`已去重 L1 ${(layers.deduped_l1_ids||[]).length} 条；失效派生 ${layers.stale_skipped||0} 份、失效 L1 ${layers.stale_l1_skipped||0} 条不进入本次候选。来源版本在每次装配时核对。`));
      if(layers.shared_omitted?.length)box.append(fold('共享预算省略',layers.shared_omitted));
      region.append(box);
    }
    const memory=data.manifest?.memory_selection;
    if(memory){
      const box=node('section','ci-memory-selection ci-packet');
      box.append(node('h4','','L1 长期事实卡检索'),node('p','ci-footnote',`检索入选候选 ${memory.selected_count} 条 / 合计上限 ${memory.total_limit} 条 · 估算 ${number(memory.estimated_tokens)} / ${number(memory.token_budget)} token · ${memory.history_expanded?'已参考近期用户话题':'使用本轮问题检索'}`),node('p','ci-muted','统一检索项目事实、通用偏好、当前角色约定与既有会话卡，不全量注入。以下是本轮共享的候选；实际进入当前角色的材料列在下方，继续受角色和上下文容量限制。'));
      for(const [kind,stats] of Object.entries(memory.scopes || {}))box.append(node('p','ci-muted',`${sourceKinds[kind] || kind}：有效 ${stats.active_count} 条，相关 ${stats.matched_count} 条，返回上限 ${stats.limit} 条 · ${memoryMethods[stats.method] || stats.method}${stats.pending_index_count?` · ${stats.pending_index_count} 条待建立向量`:''}`));
      if(memory.query_hints?.includes('explanation_style'))box.append(node('p','ci-footnote','本轮讲解类问题补充了表达风格检索词，用于寻找跨主题讲解偏好；命中不表示该偏好一定适用。'));
      if(memory.warnings?.length)box.append(node('p','ci-footnote',memory.warnings.map(w=>memoryReasons[w.reason] || w.reason).join('；')));
      if(memory.omitted_count)box.append(fold(`检索候选省略原因 · ${memory.omitted_count} 条`,memory.omitted));
      region.append(box);
    }
    const selection=data.manifest?.material_selection;
    if(selection){
      const text=`目录定位：检查 ${selection.catalog_count} 项，候选 ${selection.candidate_count} 项，额外主题命中 ${selection.deferred_count} 项未进入本次候选。目录匹配范围为当前项目及角色元数据。`;
      region.append(node('p','ci-footnote',text));
      if(['ambiguous','unresolved'].includes(selection.dialogue_status))region.append(node('p','ci-footnote',selection.dialogue_status==='ambiguous'?'对话承接存在多个目录候选，交给主 Agent 核对。':'对话指代暂未明确匹配，保留原问题供主 Agent 核对。'));
      if(selection.read_errors?.length)region.append(node('p','ci-error','部分目录读取失败：'+selection.read_errors.map(e=>e.catalog+' / '+e.error_type).join('；')));
    }
    const history=data.manifest?.history_snapshot;
    if(history)region.append(node('p','ci-footnote','本轮读取原始会话 '+history.recent_message_count+' 条；预览省略 '+(history.omitted_messages || 0)+' 条。执行事件按现有容量策略压缩。'));
    region.append(node('p','ci-footnote','按最终模型输入的消息顺序展示；背景包内保持 JSON 材料数组的原始顺序。候选经过优先级、相关性、去重和容量筛选，读取数据的时间顺序可能不同。分布按材料 JSON 字符数计算。'));
    const packets=(data.blocks || []).filter(b=>b.category==='context');
    if(!packets.length){region.append(node('p','ci-muted','本次调用没有装配背景消息。'));return;}
    let shown=0;
    for(const b of packets){
      const all=materialRows(b);
      const rows=all?.filter(s=>!filter || pretty(s).toLowerCase().includes(filter));
      if(filter && !(rows?.length) && !blockText(b).toLowerCase().includes(filter))continue;
      shown++;
      const box=node('section','ci-packet');
      const head=node('div','ci-packet-head');
      const heading=node('div');heading.append(node('span','ci-eyebrow','ASSEMBLED MESSAGE'),node('h4','',labels[b.title] || b.title),node('p','ci-muted',blockLabel(b)));
      head.append(heading,button('查看这条消息原文',()=>showOriginal(data,b)));box.append(head);
      box.append(node('p','ci-footnote',b.title==='business_state' ? '程序生成的业务状态：计划、当前练习与待处理进度，由 state_message 读取并组成这条 HumanMessage。下方字段沿用原始 JSON 的键顺序。' : '背景材料：由 ContextAssembler 筛选后装入 HumanMessage；下方编号对应消息正文中的材料位置。'));
      if(!all){box.append(node('p','ci-muted','这条消息保留为原文展示，尚无可解析的材料目录。'),finalBlock(data,b));region.append(box);continue;}
      const total=rows.reduce((sum,s)=>sum+materialSize(s),0);
      const chart=node('div','ci-distribution');chart.dataset.characters=String(total);
      const groups={};for(const s of rows){const k=sourceGroup(s.kind);groups[k]=(groups[k] || 0)+materialSize(s);}
      const legend=node('div','ci-source-legend');
      for(const [k,size] of Object.entries(groups)){
        const segment=node('span',`ci-source-${k}`);segment.style.flexGrow=String(size);segment.title=`${groupNames[k]} · ${number(size)} 字符`;chart.append(segment);
        legend.append(node('span',`ci-source-label-${k}`,`${groupNames[k]} ${(100*size/total).toFixed(1)}%`));
      }
      box.append(node('p','ci-packet-stats',`${rows.length}${filter?` / ${all.length}`:''} 份材料 · ${number(total)} 字符${filter?' · 当前筛选范围':''}`),chart,legend);
      rows.forEach((s,i)=>{
        const chars=materialSize(s);
        const card=node('details',`ci-source-card ci-source-edge-${sourceGroup(s.kind)}`);card.dataset.characters=String(chars);
        const summary=node('summary');
        const title=node('div');title.append(node('span','ci-source-order',`#${all.indexOf(s)+1}`),node('strong','',fieldNames[s.field] || s.field || sourceKinds[s.kind] || s.kind),node('span','ci-source-id',s.source_id || '未记录来源编号'));
        const tags=node('div','ci-source-tags');tags.append(node('span','',representations[s.representation] || s.representation || '未标注形态'),node('span','',`${(100*chars/(total || 1)).toFixed(1)}%`));
        const memoryChoice=s.origin?.selection;
        if(s.origin?.selector==='memory_retrieval' && memoryChoice){
          tags.append(node('span','',memoryMethods[memoryChoice.method] || memoryChoice.method));
          for(const reason of memoryChoice.reasons || [])tags.append(node('span','',memoryReasons[reason] || reason));
        }
        if(s.kind==='material_index'){
          if(s.content?.title)title.append(node('span','',s.content.title));
          for(const r of s.origin?.selection_reasons || [])tags.append(node('span','',materialReasons[r.code] || r.code));
        }
        if(s.origin?.history_group_id)tags.append(node('span','','问答组 '+s.origin.history_group_id));
        if(s.origin?.selector==='session_knowledge')tags.append(node('span','','会话已读复用'),node('span','',s.content?.complete?'标注范围已完整读取':'已读部分范围'));
        if(s.presentation_part)tags.append(node('span','',s.presentation_part==='question'?'当时用户提问':'当时助手回复'));
        if(s.truncated)tags.append(node('span','ci-error','已截断'));summary.append(title,tags);card.append(summary);
        disclosure(card,`source:${b.index}:${s.kind}:${s.source_id}:${s.field || i}`,()=>{
          const meta=node('dl','ci-source-meta');
          for(const [label,value] of [['来源类型',s.kind],['来源编号',s.source_id],['版本',s.version],['读取状态',s.read_state],['产出任务',s.producer_task],['读取时间',s.loaded_at],['作用域',s.scope],['来源关联',s.origin]]){
            if(value && (typeof value!=='object' || Object.keys(value).length)){meta.append(node('dt','',label),node('dd','',pretty(value)));}
          }
          if(s.kind==='material_index')card.append(catalogExplanation(s));
          if(s.origin?.selector==='session_knowledge'){
            const choice=s.origin.selection || {},names={keyword_match:'关键词匹配',semantic_match:'语义匹配',explicit_id:'资料编号关联'};
            card.append(node('p','ci-knowledge-reasons','进入候选的理由：'+(choice.reasons || []).map(r=>names[r] || r).join('、')),
              node('p','ci-muted',`来源：${s.content?.knowledge_scope} · 编号：${s.content?.read_id} · 读取范围：${s.content?.read_kind} · 起点：${s.content?.start ?? 0} · 读取时间：${s.content?.read_at}`));
            if(choice.matched_terms?.length)card.append(node('p','ci-muted','匹配词：'+choice.matched_terms.join('、')));
            if(choice.semantic_score!=null)card.append(node('p','ci-muted','语义相似度：'+choice.semantic_score.toFixed(3)));
          }
          if(s.origin?.selector==='search_history'){
            const choice=s.origin.selection || {};
            const names={explicit_id:'明确编号命中',dialogue_reference:'承接近期回答',keyword_match:'关键词匹配',semantic_match:'语义匹配'};
            card.append(node('p','ci-search-reasons',`进入候选的理由：${(choice.reasons || []).map(r=>names[r] || r).join('、')}。${choice.notice || ''}`));
            if(choice.matched_terms?.length)card.append(node('p','ci-muted','匹配词：'+choice.matched_terms.join('、')));
            if(choice.semantic_score!=null)card.append(node('p','ci-muted','语义相似度：'+choice.semantic_score.toFixed(3)));
          }
          if(s.origin?.selector==='memory_retrieval' && memoryChoice){
            card.append(node('p','ci-footnote',`检索方式：${memoryMethods[memoryChoice.method] || memoryChoice.method} · 来源版本：${s.version}`));
            if(memoryChoice.matched_terms?.length)card.append(node('p','ci-muted','匹配词：'+memoryChoice.matched_terms.join('、')));
            if(memoryChoice.semantic_score!=null)card.append(node('p','ci-muted',`语义相似度：${memoryChoice.semantic_score}（用于排序）`));
          }
          card.append(meta,sourceLinks(data,b,all.indexOf(s)),node('pre','ci-source-body',pretty(s.content)));
          if(s.kind==='history_pair' && Array.isArray(s.content))card.append(node('p','ci-footnote',`包内原角色：${s.content.map(m=>messageTypes[m.role] || m.role).join(' → ')}；外层协议为 HumanMessage / user。`));
        });box.append(card);
      });
      region.append(box);
    }
    if(!shown)region.append(node('p','ci-muted','没有匹配的装配材料。'));
    const omitted=data.manifest?.omitted || [];
    if(omitted.length){
      const omittedBox=node('details','ci-block ci-omitted');omittedBox.append(node('summary','',`未选入材料 · ${omitted.length} 项`));
      disclosure(omittedBox,'omitted-materials',()=>{for(const s of omitted)omittedBox.append(node('p','ci-omitted-row',`${sourceKinds[s.kind] || s.kind} · ${s.source_id || '未披露编号'} · ${omissionNames[s.reason] || s.reason}`));});region.append(omittedBox);
    }
  }
  function renderDetail(data){
    const scroll=detail.scrollTop;
    detail.replaceChildren();
    panel.classList.toggle('ci-comparing',view!=='final');
    const title=node('div','ci-detail-title');title.append(node('h3','',`${roles[data.actor] || data.actor} · ${data.step?`第 ${data.step} 次调用`:'模型输入'}`),node('span','ci-status',statuses[data.status] || data.status));detail.append(title);
    detail.append(node('p','ci-meta',`${data.model || '模型未标注'} · 请求 ${data.request_id.slice(0,12)}${data.task_id?` · 子任务 ${data.task_id}`:''}`));
    if(data.skills && Object.values(data.skills).some(ids=>ids?.length))
      detail.append(fold('本次调用的技能', {'用户指定':data.skills.requested,'本任务固定加载':data.skills.bound,'可见目录':data.skills.catalog || [],'本次输入含技能正文':data.skills.in_messages || [],'此前文件读取':data.skills.read}));
    if(data.task_thread){
      const t=data.task_thread;
      detail.append(node('p','ci-meta',`图线程 ${t.thread_id} · 第 ${t.revision} 版委派 · 打开检查点时已有 ${t.history_messages} 条消息`));
    }
    const stats=node('div','ci-stats');
    stats.append(node('div','',`组成估算\n≈ ${number(data.estimated_tokens)} token`),node('div','',`实际输入\n${data.usage?.input_tokens == null?'待返回 / 未提供':number(data.usage.input_tokens)}`),node('div','',`实际输出\n${data.usage?.output_tokens == null?'待返回 / 未提供':number(data.usage.output_tokens)}`));detail.append(stats,bar(data.composition));
    const legend=node('div','ci-legend');for(const [key,label] of Object.entries(names))legend.append(node('span',`ci-label-${key}`,`${label} ≈ ${number(data.composition[key])}`));detail.append(legend);
    const tabs=node('div','ci-view-tabs');
    for(const [key,title] of [['final','最终输入'],['assembly','装配来源']]){
      const tab=button(title,()=>{view=key;renderDetail(data);});tab.setAttribute('aria-pressed',String(view===key));tabs.append(tab);
    }
    detail.append(tabs);
    const filter=search.value.trim().toLowerCase();
    if(view==='assembly')assemblyView(data,filter);
    else {
    const blocks=data.blocks.filter(b=>!filter || `${b.title} ${blockLabel(b)} ${b.content}`.toLowerCase().includes(filter));
    detail.append(node('p','ci-muted',`输入顺序 · ${blocks.length} 项（工具定义单列，消息按发送顺序）`));
    for(const b of blocks){
      detail.append(finalBlock(data,b));
    }
    if(!blocks.length)detail.append(node('p','ci-muted','没有匹配内容。'));
    }
    const allocation = data.manifest?.background_allocation;
    if(allocation){
      const section=node('section','ci-allocation');
      section.append(node('h4','','可选背景分配'));
      for(const [key,label] of Object.entries({background:'学习背景与记忆',sources:'资料证据',progress:'工作进度'})){
        const target=allocation.target_percent?.[key], estimate=allocation.estimated_tokens?.[key];
        section.append(node('p','ci-footnote',label+' · 目标 '+(target==null?'未记录':target+'%')+' · 实际'+(estimate==null?'未记录':'约 '+number(estimate)+' token')));
      }
      const visible=data.manifest.visible_tools, added=data.manifest.added_tools;
      section.append(node('p','ci-footnote','本步可见工具 · '+(Array.isArray(visible)?(visible.join('、') || '无'):'未记录')));
      if(Array.isArray(added) && added.length)section.append(node('p','','本步新增 · '+added.join('、')));
      detail.append(section);
    }
    if(data.manifest && Object.keys(data.manifest).length){
      detail.append(fold('来源清单与未选入材料', {history_snapshot:data.manifest.history_snapshot,selected:data.manifest.selected,omitted:data.manifest.omitted,tool_sources:data.manifest.tool_sources,task_handoff:data.manifest.task_handoff,compaction:data.manifest.compaction}));
    }
    compressionView(data);
    detail.append(node('p','ci-footnote',data.disclosure));
    detail.scrollTop=scroll;
  }
  function updateUsage(data){
    const status=detail.querySelector('.ci-status'),stats=detail.querySelector('.ci-stats');
    if(status)status.textContent=statuses[data.status] || data.status;
    if(stats){
      stats.children[1].textContent=`实际输入\n${data.usage?.input_tokens==null?'待返回 / 未提供':number(data.usage.input_tokens)}`;
      stats.children[2].textContent=`实际输出\n${data.usage?.output_tokens==null?'待返回 / 未提供':number(data.usage.output_tokens)}`;
    }
  }
})();
