/* A read-only projection of append-only backend events. No model or scheduler calls. */
(() => {
  'use strict';
  const el = (tag, text, cls) => { const n=document.createElement(tag); if(text!==undefined)n.textContent=text; if(cls)n.className=cls; return n; };
  const roles={supervisor:'主 Agent',single:'单 Agent',final_response:'最终表达',research:'资料检索',practice:'练习批改',learning:'学习管理',memory:'记忆提取',summary:'历史摘要'};
  const actor=r=>r.agent?`${roles[r.agent]||r.agent} · ${r.agent}`:'程序';
  const phases=[['entry','接入与保存'],['context','上下文装配'],['dispatch','决策与调度'],['model','模型调用'],['tool','工具执行'],['delivery','交接与交付']];
  const definitions={
    request_entered:['entry','请求进入执行管线','开始处理本轮用户原话，随后准备资料与执行配置。','companion_harness/request_pipeline.py · run_turn'],
    tools_activated:['tool','扩展单 Agent 工具','能力组已激活，下一次模型调用可见。','agent_core/tool_menu.py'],
    execution_config:['entry','本轮执行配置','查看并发数、决策轮数、子任务与整轮超时。','companion_harness/request_pipeline.py · run_turn'],
    request_context:['entry','固定请求身份与提示配置','用户、项目、会话和固定提示配置标识在这里确定。','companion_harness/request_pipeline.py · run_turn'],
    user_message_saved:['entry','用户消息已登记','原文写入会话账本；相同消息编号可复用已有记录。','agent_core/turn_lifecycle.py · run_saved_turn'],
    history_loaded:['context','装配器读取会话历史','历史进入背景候选，后续调用前再按规则装配。','agent_core/context_assembly.py · RequestContext.load_history'],
    memory_selected:['context','事实卡检索完成','查看入选记忆、检索方式与筛选原因。','agent_core/context_assembly.py · RequestContext.prepare_memory'],
    search_history_selected:['context','历史检索候选准备完成','本轮筛选可复用的查询记录。','agent_core/context_assembly.py · RequestContext.prepare_search_history'],
    context_assembled:['context','模型背景装配完成','展开查看实际入选材料、遗漏原因、来源和容量。','agent_core/context_assembly.py · RequestContext.assemble'],
    context_compaction:['context','执行上下文容量检查','检查压缩是否触发以及消息如何改变。','agent_core/context_assembly.py · RequestContext.prepare_model_input'],
    context_compaction_started:['context','开始压缩执行上下文','在模型请求之前整理过长的执行材料。','agent_core/context_assembly.py · RequestContext.prepare_model_input'],
    model_input_captured:['context','模型调用前输入已留存','消息与工具定义已记录到本次调用快照，可在模型上下文面板查看。','agent_core/context_inspector.py · ContextInputCapture'],
    skills_requested:['dispatch','用户指定本轮技能','选择与请求一同保存。','companion_harness/request_pipeline.py'],
    task_skill_scope:['dispatch','为子任务装载技能','bound 是固定加载的技能，catalog 是该角色可见的目录。','agent_core/agents.py'],
    skill_file_read:['context','读取技能文件','已成功读取项目虚拟文件。','agent_core/agents.py'],
    skill_registered:['dispatch','保存项目技能','同轮即可按技能名委派。','agent_core/project_skills.py'],
    main_decision:['dispatch','主 Agent 决定下一步','查看这一轮提出的工具调用与任务安排。','agent_core/coordination.py · 主循环'],
    task_started:['dispatch','登记子任务并加入事件循环','asyncio.create_task 创建协程；随后检查依赖、申请并发槽。','agent_core/coordination.py · TaskManager.start'],
    specialist_thread_opened:['dispatch','打开子任务图线程','从该子任务的 LangGraph 检查点读取已保存的消息。','agent_core/coordination.py · TaskManager.thread_opened'],
    task_waiting_dependencies:['dispatch','等待前置任务','等待依赖完成，通过检查后申请并发槽；此时未启动子模型。','agent_core/task_dependencies.py · wait_for_parents'],
    task_slot_requested:['dispatch','申请并发执行槽','Semaphore 控制同时执行的子任务数量。','agent_core/coordination.py · TaskManager._execute'],
    task_running:['dispatch','获得槽位，开始子任务','进入子 Agent 执行器。等待网络时协程可让出事件循环。','agent_core/coordination.py · TaskManager._execute'],
    supervisor_waiting:['dispatch','主 Agent 等待结果队列','await 暂停等待；子任务仍可推进，首个结果到达后继续。','agent_core/coordination.py · TaskManager.wait'],
    task_dependency_resumed:['dispatch','依赖条件修复后恢复任务','继续已登记的依赖任务。','agent_core/task_dependencies.py'],
    task_tool_scope:['dispatch','确定子任务工具菜单','查看此任务实际获得的工具与范围。','agent_core/agents.py · make_runner'],
    model_started:['model','进入模型调用循环','这是调用流程起点，后续可能还有上下文装配；网络请求以输入快照与实际用量记录为准。','agent_core/agents.py / agent_core/coordination.py'],
    model_finished:['model','模型已返回','查看输出、工具申请和该次已知用量。','agent_core/agents.py / agent_core/coordination.py'],
    model_failed:['model','模型调用失败','错误记录交给当前执行流程处理。','agent_core/agents.py / agent_core/coordination.py'],
    tool_started:['tool','开始执行工具','模型提出调用后，程序执行对应工具。','agent_core/agents.py · 工具中间件'],
    mcp_receipt:['tool','MCP 服务回执','查看远程工具名、调用编号、正文块数和归档引用。','agent_core/mcp_tools.py'],
    tool_finished:['tool','工具返回结果','展开核对实际返回和业务状态。','agent_core/agents.py · 工具中间件'],
    tool_failed:['tool','工具执行失败','展开查看错误及本次调用身份。','agent_core/agents.py · 工具中间件'],
    tool_error_feedback:['tool','错误反馈给模型','错误信息作为后续修正依据，受重试与预算限制。','agent_core/agents.py · 工具中间件'],
    tool_read_shared:['tool','复用并发只读请求','Single-flight 复用同轮进行中的相同读取。','agent_core/agents.py · 工具中间件'],
    task_handoff_bound:['delivery','前置成果已装入子任务说明','from_tasks 标记实际交接来源；后续模型输入可进一步核对。','agent_core/coordination.py · TaskManager._execute'],
    task_completed:['delivery','子任务结果进入队列','任务状态与结构化交接已保存，等待主 Agent 接收。','agent_core/coordination.py · TaskManager._finish'],
    task_results_received:['delivery','主 Agent 取到子任务结果','结果队列已出队，后续主循环可以据此继续决策。','agent_core/coordination.py · TaskManager.wait'],
    reply_saved:['delivery','回复与业务结果已保存','回答正文和执行结果写入同一个数据库事务。','agent_core/turn_lifecycle.py · run_saved_turn'],
    response_replayed:['delivery','复用已保存回答','此消息已有回复，复用原结果。','agent_core/turn_lifecycle.py · run_saved_turn'],
    request_finished:['delivery','本轮执行结束','核对完成状态、停止原因和耗时。','companion_harness/request_pipeline.py · run_turn'],
    request_usage:['delivery','整轮用量汇总','用量采集器的快照，包含辅助模型调用；复用旧回答时标明旧用量。','companion_harness/request_pipeline.py · run_turn'],
    response_stage:['delivery','更新回复阶段','记录面向用户的回复开始生成、流式展示或生成完成。','agent_core/delivery.py'],
    response_delta:['delivery','发送一段回复文本','本次流式文本片段交给界面展示。','agent_core/delivery.py'],
    task_reused:['dispatch','复用已登记任务','调度器识别稳定任务标识并返回已有任务。','agent_core/coordination.py · TaskManager.start'],
    dispatch_rejected:['dispatch','派单校验未通过','查看工具范围、参数或依赖错误，主循环接收反馈后继续判断。','agent_core/coordination.py'],
    tool_rejected:['tool','工具调用被拒绝','检查权限或业务前提返回的实际限制。','agent_core/agents.py'],
    tool_observation:['tool','登记工具业务结果','程序核对未找到、拒绝或成功等业务结果。','agent_core/agents.py'],
    context_capacity_exceeded:['context','输入容量超出可执行范围','查看当前输入和容量检查结果。','agent_core/context_assembly.py'],
    memory_updated:['delivery','本轮记忆更新结束','核对提取与保存的实际记录。','companion_harness/request_pipeline.py'],
    task_gap_review_requested:['delivery','待补缺口交回主 Agent','主 Agent 对照交付要求继续核验。','agent_core/task_gaps.py'],
    task_gap_delegated:['dispatch','为待补缺口安排后续任务','通过 resolves 关联原任务缺口。','agent_core/task_gaps.py'],
    task_gap_resolved:['delivery','缺口关联到解决依据','展开检查解决原因和真实证据。','agent_core/task_gaps.py'],
    task_gap_dismissed:['delivery','缺口被判为不适用','保留原报告与主 Agent 审核依据。','agent_core/task_gaps.py'],
  };
  const spec=r=>r.event==='task_started' && r.revision>1
    ? ['dispatch','续接原子任务',`第 ${r.revision} 版委派已登记，后台将使用原任务线程。`,'agent_core/coordination.py · TaskManager.update_task']
    : definitions[r.event]||['other',r.event,'该事件保留程序原始记录，展开查看详情。',''];
  const num=n=>Number.isFinite(n)?n.toLocaleString():'未记录';
  const status=s=>({success:'完成',completed:'完成',incomplete:'部分完成',failed:'失败',cancelled:'取消',timeout:'超时',interrupted:'中断',queued:'已登记',running:'已开始'})[s]||s;
  let session='',call=null,epoch=0,busy=false,queued=false,selected='',cursor=0,rows=[],choices=[],more=false,phase='',task='',query='',signature='',skipped=0,source='',pendingLine=false;
  let root,picker,indexMore,info,metrics,stages,tasks,filters,timeline,loadMore,error,usageInfo;
  const nodes=new Map();
  function reset(id){ selected=id;cursor=0;rows=[];more=false;signature='';skipped=0;pendingLine=false;nodes.clear();timeline.replaceChildren();task=''; filters.querySelector('select').value=''; tasks.replaceChildren();metrics.replaceChildren();stages.replaceChildren();usageInfo.textContent='';error.textContent='';info.textContent='正在读取事件…'; }
  function initialize(){
    root=document.getElementById('run-view'); if(!root)return;
    const bar=el('div',undefined,'run-picker');picker=el('select');picker.setAttribute('aria-label','选择本次会话的请求');
    picker.onchange=()=>{epoch++;reset(picker.value);fetchRows();};
    indexMore=el('button','更早请求');indexMore.onclick=()=>refresh(true);bar.append(picker,indexMore);
    error=el('p','', 'run-error');error.setAttribute('role','status');info=el('p','选择请求后查看真实执行记录。','run-meta');
    metrics=el('div',undefined,'run-metrics');usageInfo=el('p','', 'run-meta');stages=el('div',undefined,'run-stages');
    tasks=el('div',undefined,'run-tasks');
    filters=el('div',undefined,'run-filters');const all=el('button','全部阶段');all.onclick=()=>{phase='';filterRows();};
    const taskFilter=el('select');taskFilter.setAttribute('aria-label','按任务筛选');taskFilter.onchange=()=>{task=taskFilter.value;filterRows();};
    const search=el('input');search.type='search';search.placeholder='搜索事件、工具或任务编号';search.setAttribute('aria-label','搜索执行事件');search.oninput=()=>{query=search.value.toLowerCase();filterRows();};
    filters.append(all,taskFilter,search);timeline=el('div',undefined,'run-timeline');
    loadMore=el('button','加载后续事件');loadMore.onclick=()=>fetchRows();
    root.append(bar,error,info,metrics,usageInfo,stages,el('h3','任务并发与依赖'),tasks,el('h3','真实事件顺序'),el('p','按日志写入顺序排列。阶段会反复出现；编号对应本请求中已加载的事件。','run-meta'),filters,timeline,loadMore);
  }
  async function refresh(older=false){
    if(busy){queued=true;return;} busy=true;
    const version=epoch,api=call;
    try{
      const data=await api({action:'run_list',offset:older?choices.length:0});if(version!==epoch)return;
      const combined=older?[...choices,...data.requests]:[...data.requests,...choices.filter(c=>!data.requests.some(n=>n.request_id===c.request_id))];
      choices=combined; const key=JSON.stringify(choices);
      if(picker.dataset.key!==key){picker.replaceChildren(...choices.map(r=>{const o=el('option',`${r.at?new Date(r.at*1000).toLocaleString():''} · ${r.question||r.request_id}`);o.value=r.request_id;return o;}));picker.dataset.key=key;}
      indexMore.hidden=choices.length>=data.total;
      if(!choices.length){info.textContent='当前会话暂无可查看记录。发送消息后，这里会逐步显示执行经过。';return;}
      if(!selected)reset(choices[0].request_id);picker.value=selected;
      await fetchRows();
    }catch(e){if(version===epoch)error.textContent='读取失败：'+e.message;}
    finally{busy=false;if(queued){queued=false;refresh();}}
  }
  let reading=null;
  async function fetchRows(){
    const version=epoch,id=selected,api=call;if(!id||reading===version)return;reading=version;
    try{
      const data=await api({action:'run_events',request_id:id,cursor});if(version!==epoch||id!==selected)return;
      error.textContent='';if(data.reset){reset(id);info.textContent='日志已重建，下一次刷新将从头读取。';return;}
      const previous={cursor,more,skipped,source,pendingLine};
      cursor=data.cursor;more=data.has_more;skipped+=data.skipped||0;source=data.source;pendingLine=Boolean(data.pending_line);
      const fragment=document.createDocumentFragment();let added=0;
      for(const entry of data.events){if(!nodes.has(entry.id)){rows.push(entry);nodes.set(entry.id,eventNode(entry,rows.length));fragment.append(nodes.get(entry.id));added++;}}
      if(added)timeline.append(fragment);
      if(!added&&previous.cursor===cursor&&previous.more===more&&previous.skipped===skipped&&previous.source===source&&previous.pendingLine===pendingLine){loadMore.hidden=!more;return;}
      renderSummary();filterRows();loadMore.hidden=!more;
      if(pendingLine)info.append(' · 最后一条记录正在写入，稍后刷新');
    }catch(e){if(version===epoch)error.textContent='读取失败：'+e.message;}
    finally{if(reading===version)reading=null;}
  }
  function eventNode(entry,index){
    const r=entry.record,[kind,title,explain,code]=spec(r),d=el('details',undefined,`run-event run-${kind}`);d.dataset.phase=kind;d.dataset.task=r.task_id||'';
    d.dataset.search=[title,r.event,r.agent,r.tool,r.task_id,JSON.stringify(r.arguments||{})].join(' ').toLowerCase();
    if(r.event.includes('failed')||['failed','timeout','incomplete'].includes(r.status))d.classList.add('run-failed');
    const s=el('summary');s.append(el('span',String(index).padStart(3,'0'),'run-order'),el('time',r.at?new Date(r.at*1000).toLocaleTimeString():''),el('strong',title+(r.tool?' · '+r.tool:'')),el('span',actor(r),'run-actor'));d.append(s);
    d.addEventListener('toggle',()=>{if(!d.open||d.dataset.built)return;d.dataset.built='1';const body=el('div',undefined,'run-event-body');body.append(el('p',explain));
      if(r.event==='task_slot_requested')body.append(el('p',r.waiting?'当时并发槽已满，协程等待释放。':'当时有空闲槽，可继续申请执行。'));
      if(r.event==='specialist_thread_opened')body.append(el('p',`图线程 ${r.thread_id} · 第 ${r.revision} 版委派 · 检查点已有 ${r.history_messages} 条消息`));
      if(r.task_id)body.append(el('p','任务编号：'+r.task_id));if(code)body.append(el('code','触发代码：'+code,'run-source'));
      const raw=el('details',undefined,'run-raw');raw.append(el('summary','查看原始事件字段'));raw.addEventListener('toggle',()=>{if(raw.open&&!raw.querySelector('pre'))raw.append(el('pre',JSON.stringify(r,null,2)));});
      // Core payload stays immediately readable; full raw fields are optional.
      const payload=r.task||r.answer_preview||r.question_preview||r.summary;
      if(payload)body.append(el('p',String(payload),'run-payload'));
      if(r.event==='execution_config')body.append(el('p',`架构 ${r.executor==='single'?'单 Agent':r.executor==='multi'?'多 Agent':'未记录'} · 并发 ${r.concurrency??'未记录'} · 主循环上限 ${r.max_decisions??'未记录'} · 子任务上限 ${r.max_tasks??'未记录'} · 子任务超时 ${r.task_execution_timeout??'未记录'} 秒 · 整轮超时 ${r.overall_timeout??'未记录'} 秒`));
      if(r.event==='main_decision')body.append(el('p','本次调用：'+(r.tools||[]).join(' → ')+'；尚在进行的任务：'+(r.pending??'未记录')));
      if(r.event==='model_finished')body.append(el('p',`本次已知用量：${num(r.usage?.total_tokens)} token；申请工具：${(r.tool_calls||[]).map(t=>t.name).join('、')||'无记录'}`));
      if(r.event==='tool_started'){body.append(el('small','输入参数'),el('pre',JSON.stringify(r.arguments??{},null,2)));}
      if(r.event==='mcp_receipt')body.append(el('p',r.server+' / '+r.remote_tool+' · '+r.blocks+' 个正文块'),el('pre',JSON.stringify(r.receipt_ref,null,2)));
      if(r.event==='tool_finished'||r.event==='tool_failed'){const value=r.result??r.result_preview??r.error??r;body.append(el('small','日志中的返回记录（preview 字段可能截断）'),el('pre',typeof value==='string'?value:JSON.stringify(value,null,2)));}
      if(r.event==='task_completed'){body.append(el('p','任务状态：'+status(r.status)),el('p',r.result?.summary||'没有摘要'),el('p','待补缺口：'+JSON.stringify(r.result?.handoff?.gaps||r.result?.gaps||[])));}
      if(r.event==='task_tool_scope')body.append(el('pre',JSON.stringify(r.tools||[],null,2)));
      if(r.event==='task_handoff_bound'||r.event==='task_results_received')body.append(el('p','关联任务：'+(r.from_tasks||r.task_ids||[]).join(' → ')));
      if(r.event==='context_assembled'){
        body.append(el('p',`背景入选 ${r.selected?.length||0} 项 · 排除 ${r.omitted?.length||0} 项 · 最终输入估算 ${num(r.estimated_input_tokens)}${r.input_budget == null ? '' : ' / ' + num(r.input_budget)} token`));
        for(const item of r.selected||[])body.append(el('p',`${item.kind} · ${item.source_id} · 版本 ${item.version||'未记录'}`,'run-source'));
      }
      body.append(raw);d.append(body);
    });return d;
  }
  function filterRows(){
    for(const n of nodes.values())n.hidden=!!((phase&&n.dataset.phase!==phase)||(task&&n.dataset.task!==task)||(query&&!n.dataset.search.includes(query)));
    stages.querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.phase===phase)));
  }
  function renderSummary(){
    const records=rows.map(e=>e.record),config=records.find(r=>r.event==='execution_config')||{},end=records.findLast(r=>r.event==='request_finished');
    const first=records.find(r=>Number.isFinite(r.at))?.at,last=records.findLast(r=>Number.isFinite(r.at))?.at;
    const starts=records.filter(r=>r.event==='model_started'),finishes=records.filter(r=>r.event==='model_finished');
    const aggregate=records.findLast(r=>r.event==='request_usage'),known=finishes.reduce((a,r)=>a+(r.usage?.total_tokens||0),0);
    const total=aggregate?.usage?.total_tokens??(finishes.some(r=>r.usage?.total_tokens!==undefined)?known:undefined);
    usageInfo.textContent=(aggregate?`采集器记录 ${aggregate.usage?.calls??'未知'} 次实际模型请求；${aggregate.usage?.complete?'已记录调用的用量完整':'存在缺失或待结算用量'}。`:'当前 token 根据已加载模型返回统计；辅助调用与失败调用的用量可能尚未包含。') + (more?'当前仅加载部分事件。':'');
    info.textContent=`请求 ${selected} · ${end?status(end.status)+(end.stop_reason?' / '+end.stop_reason:''):'尚未读到结束事件'} · 已加载 ${rows.length} 条${more?'，仍有后续':''}${skipped?' · 跳过 '+skipped+' 条损坏或不匹配记录':''}`;info.title=source;
    const key=JSON.stringify([rows.length,more]);if(signature===key)return;signature=key;
    metrics.replaceChildren();
    for(const [label,value] of [['模型循环启动',num(starts.length)],['工具执行',num(records.filter(r=>r.event==='tool_started').length)],[(aggregate?.replayed?'复用回答的原用量':'已记录 token'),num(total)],['已记录跨度',first&&last?((end?.elapsed??(last-first)).toFixed(1)+' s'):'未记录']]){const c=el('div');c.append(el('small',label),el('strong',value));metrics.append(c);}
    stages.replaceChildren();for(const [kind,label] of phases){const count=records.filter(r=>spec(r)[0]===kind).length,b=el('button',`${label} · ${count||'未记录'}`,`run-stage run-${kind}`);b.dataset.phase=kind;b.onclick=()=>{phase=phase===kind?'':kind;filterRows();};stages.append(b);}
    const map=new Map();for(const r of records){if(!r.task_id)continue;const t=map.get(r.task_id)||{id:r.task_id,agent:r.agent,events:[],depends:[]};t.events.push(r);if(r.agent)t.agent=r.agent;if(r.event==='task_started'){t.task=r.task;t.depends=r.depends_on?.length?r.depends_on:(r.after_task_id?[r.after_task_id]:[]);t.queued=r.at;}if(r.event==='task_running')t.start=r.at;if(r.event==='task_completed'){t.end=r.at;t.result=r;}if(r.event==='task_handoff_bound')t.handoff=r.from_tasks;map.set(t.id,t);}
    tasks.replaceChildren();const hint=el('p',`配置并发上限：${config.concurrency??'未记录'}。下列色条共用时间轴；浅色为登记至开工，深色为执行区间。`,'run-meta');tasks.append(hint);
    if(!map.size)tasks.append(el('p','已加载的事件中尚无子任务；主 Agent 可以直接回答。','run-empty'));
    const taskTimes=[...map.values()].flatMap(t=>[t.queued,t.start,t.end]).filter(Number.isFinite);
    const taskFirst=taskTimes.length?Math.min(...taskTimes):first;
    const taskLast=taskTimes.length?Math.max(...taskTimes,...[...map.values()].filter(t=>!t.end).map(()=>last).filter(Number.isFinite)):last;
    const span=Math.max(0.001,(taskLast||0)-(taskFirst||0));
    if(taskTimes.length)hint.append(` 任务时间轴跨度 ${(span*1000).toFixed(0)} ms；对齐起点 ${new Date(taskFirst*1000).toLocaleTimeString()}。`);
    for(const t of map.values()){
      const card=el('article',undefined,'run-task'),line=el('div',undefined,'run-task-head');line.append(el('strong',`${roles[t.agent]||'子任务'} · ${t.agent||''}`),el('span',t.result?status(t.result.status):(t.start?'已记录开工':'等待 / 尚未记录开工'),'run-badge'));card.append(line,el('small',t.id),el('p',t.task||'任务说明未包含在已加载事件中'));
      const track=el('div',undefined,'run-track');track.setAttribute('aria-label','任务等待与执行时间');
      for(const [a,b,cls] of [[t.queued,t.start||t.end||taskLast,'run-wait-bar'],[t.start,t.end||taskLast,'run-work-bar']]){if(a===undefined)continue;const bar=el('span',undefined,cls);bar.style.left=`${Math.max(0,(a-taskFirst)/span*100)}%`;bar.style.width=`${Math.max(.3,(b-a)/span*100)}%`;track.append(bar);}card.append(track);
      const deps=el('div',undefined,'run-deps');deps.append(el('span',t.depends.length?'等待前置：':'已记录依赖：无'));for(const id of t.depends){const b=el('button',id);b.onclick=()=>{task=id;filters.querySelector('select').value=id;filterRows();};deps.append(b);}card.append(deps);
      card.append(el('small',t.handoff?'已绑定交接：'+t.handoff.join('、'):'交接绑定：尚未记录'));
      if(t.result)card.append(el('small',`总排队 ${num(t.result.queue_wait_ms)} ms · 其中依赖等待 ${num(t.result.dependency_wait_ms)} ms · 执行 ${num(t.result.execution_ms)} ms`));
      const modelCalls=t.events.filter(r=>r.event==='model_started').length,toolCalls=t.events.filter(r=>r.event==='tool_started').length;
      card.append(el('small',`模型循环 ${modelCalls} 次 · 工具执行 ${toolCalls} 次`));
      const byTask=el('button','查看此任务事件');byTask.onclick=()=>{task=t.id;filters.querySelector('select').value=t.id;filterRows();};card.append(byTask);tasks.append(card);
    }
    const select=filters.querySelector('select');select.replaceChildren(el('option','全部任务'));select.firstChild.value='';for(const t of map.values()){const o=el('option',`${t.agent} · ${t.id}`);o.value=t.id;select.append(o);}select.value=task;
  }
  window.RunView={update(value){if(!root)initialize();if(!root)return;if(session!==value.session){session=value.session;epoch++;choices=[];reset('');picker.replaceChildren();phase='';query='';filters.querySelector('input').value='';}call=value.action;refresh();}};
})();
