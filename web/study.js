'use strict';
const $ = id => document.getElementById(id);
let sessionId, view, busy = false, editing = null, revising = false, lastMessages = '', refreshTimer;
let studySignature = '', pendingReminder = null;
const emptyRoute = $('route').innerHTML;
const request = async (path, data) => {
  const res = await window.PetRPC.fetch(path, {method:data ? 'POST':'GET', headers:data ? {'Content-Type':'application/json','X-Pet-Request':'1'} : {}, body:data ? JSON.stringify(data):undefined});
  const body = await res.json(); if (!res.ok) throw new Error(body.error || body.detail || '请求未完成'); return body;
};
function button(text, action, cls='') { const b=document.createElement('button'); b.type='button'; b.textContent=text; b.className=cls; b.disabled=busy; b.addEventListener('click',action); return b; }
function planActionButton(text, operation, plan, cls='') {
  const target=sessionId;
  // 旧学习页也绑定绘制按钮时的计划版本，交给后端校验后才操作。
  const payload={operation,plan_id:plan.plan_id,revision:plan.revision,stage_index:plan.current_stage};
  return button(text,()=>{
    if(target!==sessionId||busy)return false;
    if(operation==='confirm')revising=false;
    return send('/plan-action '+JSON.stringify(payload));
  },cls);
}
function friendly(text) {
  try {
    if(text.startsWith('/plan-answer ')) return JSON.parse(text.slice(13)).value;
    if(text.startsWith('/plan-edit ')) return '调整阶段：'+JSON.parse(text.slice(11)).stage.title;
    if(text.startsWith('/plan-dialogue')) return '一起制定学习计划：'+text.slice(15);
    if(text.startsWith('/plan-revise ')) return '希望调整计划：'+text.slice(13);
    if(text.startsWith('/plan-action ')) return ({confirm:'确认这份计划',start:'开始当前阶段',next:'我已完成此阶段'})[JSON.parse(text.slice(13)).operation]||'操作学习计划';
    if(text==='/plan-build') return '根据已有回答，先生成草案';
  } catch (_) { /* 原文作为纯文本展示 */ }
  return text;
}
async function refresh() {
  if(!sessionId)return;
  const target=sessionId;
  const [session, study, reminders] = await Promise.all([request('/api/sessions/'+encodeURIComponent(target)),request('/api/study?session='+encodeURIComponent(target)),request('/api/study/reminders?session='+encodeURIComponent(target))]);
  if(target!==sessionId)return;
  view=study; busy=session.busy;
  renderReminders(reminders.reminders || [], target);
  $('environment').textContent=study.preview ? '交互预览 · 模拟 AI · 临时数据' : '连接当前学习内核';
  const messages=[...session.messages];
  if(session.active_run?.session_id===sessionId && session.active_run.partial_answer) messages.push({role:'缪缪',text:session.active_run.partial_answer});
  const encoded=JSON.stringify(messages);
  if(encoded!==lastMessages){
    lastMessages=encoded;
    if(messages.length) {
      $('messages').replaceChildren();
      for(const row of messages){
        const el=document.createElement('article');el.className='msg '+(row.role==='你'?'user':row.role==='系统'?'system':'assistant');
        const label=document.createElement('div');label.className='msg-label';label.textContent=row.role==='你'?'你':row.role==='系统'?'提示':'缪缪 · 陪你慢慢学';
        const body=document.createElement('div');body.className='msg-body';body.textContent=row.role==='你'?friendly(row.text):row.text;
        el.append(label,body);$('messages').append(el);
      }
      $('messages').scrollTop=$('messages').scrollHeight;
    }
  }
  if(JSON.stringify([view,busy,revising])!==studySignature)renderStudy();
  $('send').disabled=busy;$('answer').disabled=busy;
  $('status').textContent=busy?'正在认真整理你的回答…':revising?'写下希望调整的内容，发送后会生成新的草案。':'选项和自由回答都可以，按你的节奏来。';
}
function renderReminders(reminders,target){
  const list=$('reminder-list'); list.replaceChildren();
  for(const reminder of reminders){
    const row=document.createElement('div'); row.className='review-reminder';
    const label=document.createElement('span');
    label.textContent=`${reminder.status==='due'?'已到复习时间':'待复习'} · ${reminder.topic} · ${new Date(reminder.due_at).toLocaleString()}`;
    row.append(label);
    if(reminder.status==='due') row.append(button('开始复习',()=>{if(target===sessionId)send('请结合我的学习记录，帮我复习：'+reminder.topic);}));
    row.append(button('完成',async()=>{if(target!==sessionId)return;try{await request('/api/study/reminders/complete',{session_id:target,reminder_id:reminder.id});await refresh();}catch(e){$('status').textContent=e.message;}}));
    list.append(row);
  }
}
$('reminder-form').addEventListener('submit',async e=>{
  e.preventDefault(); const target=sessionId, topic=$('reminder-topic').value.trim();
  const when=new Date($('reminder-time').value);
  if(!target||!topic||Number.isNaN(when.getTime()))return;
  const due_at=when.toISOString(), signature=JSON.stringify([target,topic,due_at]);
  if(!pendingReminder || pendingReminder.signature!==signature)pendingReminder={signature,key:crypto.randomUUID()};
  const submit=$('reminder-form').querySelector('button[type=submit]'); submit.disabled=true;
  try{await request('/api/study/reminders',{session_id:target,topic,due_at,operation_key:pendingReminder.key});
    pendingReminder=null;
    if(target===sessionId){$('reminder-topic').value='';$('reminder-time').value='';await refresh();}}
  catch(error){$('status').textContent=error.message;}
  finally{submit.disabled=false;}
});
function renderStudy(){
  studySignature=JSON.stringify([view,busy,revising]);
  const p=view.plan,q=view.question;
  $('question-card').hidden=!q;
  $('options').replaceChildren();$('pet-options').replaceChildren();$('actions').replaceChildren();
  if(q){
    $('question-title').textContent=q.text;$('question-step').textContent=`了解你的需要 · 第 ${(p.round||0)+1} 轮`;
    q.options.forEach((value,i)=>{
      const b=button('',()=>answerQuestion(value),'option');
      const letter=document.createElement('span');letter.className='letter';letter.textContent=String.fromCharCode(65+i);
      const text=document.createElement('span');text.textContent=value;b.append(letter,text);$('options').append(b);
      $('pet-options').append(button(`${String.fromCharCode(65+i)} · ${value}`,()=>answerQuestion(value)));
    });
  } else $('pet-options').append(button('打开学习规划',()=>send('/plan-dialogue')));
  $('build-now').disabled=busy;
  $('chat-mode').textContent=view.mode==='chat'?'切换学习模式':'切换陪伴模式';
  if(!p){$('actions').append(button('开始互动规划',()=>send('/plan-dialogue'),'primary'));return;}
  if(p.status==='draft') $('actions').append(planActionButton('确认这份计划','confirm',p,'primary'),button(revising?'取消修改':'修改草案',()=>{revising=!revising;renderStudy();$('status').textContent=revising?'写下希望调整的内容，发送后会生成新的草案。':'已取消修改草案';$('answer').focus();}));
  if(p.status==='active') $('actions').append(planActionButton('开始这一站','start',p,'primary'),button('来一道练习',()=>send('按当前阶段出一道题')),planActionButton('我已完成这一站','next',p));
  if(p.status==='collecting'&&!q) $('actions').append(button('继续问答',()=>send('继续制定计划')));
  $('route-subtitle').textContent=p.title||p.topic||'正在了解你的学习目标';
  const count=(p.completed_stage_ids||[]).length;
  $('progress-bar').style.width=(p.stages.length?count/p.stages.length*100:0)+'%';
  $('progress-label').textContent=p.stages.length?`${count} / ${p.stages.length} 站 · 用户确认进度`:'回答几个问题，路线就会出现';
  $('plan-badge').textContent=({collecting:'了解中',draft:'待确认',active:'进行中',completed:'已完成'})[p.status];
  if(p.stages.length){
    $('route').replaceChildren();
    p.stages.forEach((stage,i)=>{
      const done=(p.completed_stage_ids||[]).includes(stage.id||`stage-${i}`),current=p.status==='active'&&i===p.current_stage;
      const b=button('',()=>openStage(i),'stage '+(done?'done':current?'current':''));
      const circle=document.createElement('span');circle.className='stage-circle';circle.textContent=done?'✓':String(i+1).padStart(2,'0');
      const text=document.createElement('span');text.className='stage-text';
      const title=document.createElement('strong');title.textContent=stage.title;
      const sub=document.createElement('small');sub.textContent=done?'已确认完成 · 查看记录':current?'正在这里 · 点击查看与调整':'点击查看与调整';text.append(title,sub);b.append(circle,text);$('route').append(b);
    });
  } else $('route').innerHTML=emptyRoute;
}
async function send(text){
  if(busy||!text.trim())return false;
  busy=true;$('send').disabled=true;document.querySelectorAll('#options button,#actions button,#pet-options button').forEach(b=>b.disabled=true);
  try {await request('/api/chat',{session_id:sessionId,message:text});await refresh();return true;}
  catch(e){busy=false;$('status').textContent=e.message;$('send').disabled=false;return false;}
}
async function answerQuestion(value){
  if(!view.question||busy)return;
  const payload={plan_id:view.plan.plan_id,revision:view.plan.revision,question_id:view.question.id,value};
  return send('/plan-answer '+JSON.stringify(payload));
}
function openStage(index){
  const p=view.plan,s=p.stages[index]; editing={index,plan_id:p.plan_id,revision:p.revision};
  $('stage-number').textContent='STAGE '+String(index+1).padStart(2,'0');
  const readonly=(p.completed_stage_ids||[]).includes(s.id||`stage-${index}`);
  for(const key of ['title','objective','activity','check']){$('stage-'+key).value=s[key];$('stage-'+key).readOnly=readonly;}
  $('save-stage').hidden=readonly;$('edit-note').textContent=readonly?'这一站已经完成，保留当时的学习目标。':'保存会更新这一站的内容，保留原版本和已有练习。';
  $('stage-dialog').showModal();
}
$('stage-form').addEventListener('submit',async e=>{e.preventDefault();const stage={};for(const key of ['title','objective','activity','check'])stage[key]=$('stage-'+key).value;if(await send('/plan-edit '+JSON.stringify({...editing,stage})))$('stage-dialog').close();});
$('close-stage').onclick=()=>$('stage-dialog').close();
$('composer').addEventListener('submit',async e=>{
  e.preventDefault();const text=$('answer').value;if(!text.trim()||busy)return;
  const accepted=view.question?await answerQuestion(text):revising?await send('/plan-revise '+text):!view.plan&&view.mode!=='chat'?await send('/plan-dialogue '+text):await send(text);
  if(accepted){$('answer').value='';revising=false;}
});
$('answer').addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();$('composer').requestSubmit();}});
$('build-now').onclick=()=>send('/plan-build');
$('chat-mode').onclick=()=>send(view.mode==='chat'?'学习模式':'陪伴模式');
$('route-toggle').onclick=()=>{const hidden=document.body.classList.toggle('route-hidden');$('route-toggle').setAttribute('aria-expanded',String(!hidden));};
$('pet-toggle').onclick=()=>$('pet-demo').hidden=!$('pet-demo').hidden;
$('close-pet').onclick=()=>$('pet-demo').hidden=true;
$('pet-write').onclick=()=>{$('pet-demo').hidden=true;$('answer').focus();};
document.querySelectorAll('[data-topic]').forEach(b=>b.onclick=()=>send('/plan-dialogue '+b.dataset.topic));
$('fresh').onclick=async()=>{if(busy)return;try{const data=await request('/api/sessions',{title:'新的学习路线'});sessionId=data.session.session_id;location.href='study.html?session='+encodeURIComponent(sessionId);}catch(e){$('status').textContent=e.message;}};
async function init(){
  const state=await request('/api/state');sessionId=new URLSearchParams(location.search).get('session')||state.active_session_id;
  if(innerWidth<760)document.body.classList.add('route-hidden');
  await refresh();
  // 预览和正式页面都读同一结构；有任务时快刷新，空闲时保持轻量。
  const poll=async()=>{try{await refresh();}catch(e){$('status').textContent=e.message;}refreshTimer=setTimeout(poll,busy?800:3000);};
  refreshTimer=setTimeout(poll,3000);
}
init().catch(e=>$('status').textContent='页面未连接：'+e.message);
addEventListener('pagehide',()=>clearTimeout(refreshTimer));
