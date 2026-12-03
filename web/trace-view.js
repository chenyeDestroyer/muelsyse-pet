/* 把真实执行事件翻译为易读中文。原始顺序和字段由调用方保留，不调用模型。 */
(() => {
  'use strict';
  const roles = {supervisor:'主助手', single:'主助手', followup_router:'主助手的续聊判断', research:'资料助手', learning:'学习助手', practice:'练习助手', memory:'记忆整理'};
  const jobs = {research:'资料检索', learning:'学习管理', practice:'练习与批改'};
  const tools = {
    search_notes:'搜索笔记', list_notes:'查看笔记列表', read_note:'读取笔记', write_note:'保存笔记', save_practice_note:'按原题保存笔记',
    knowledge_search:'搜索知识库', knowledge_read:'读取知识资料', knowledge_graph:'查看知识关联', knowledge_manage:'管理知识资料',
    practice_records:'处理练习与批改', learning_records:'查看学习记录', learning_progress:'同步学习进度',
    memory_profile:'处理学习偏好与记忆', study_plan:'处理学习计划', document_catalog:'查看资料目录',
    document_prepare:'准备资料', document_outline:'查看资料提纲', document_read:'读取资料', document_read_sections:'读取资料章节',
    document_page_source:'查看资料原页', document_analysis_read:'读取资料分析', document_analysis_submit:'提交资料分析',
    document_write:'保存学习文件', inspect_image:'查看图片', web_search:'搜索网络资料',
    deliver_stage:'登记阶段成果', start_task:'安排任务', wait_tasks:'等待任务结果', list_tasks:'列出会话子任务',
    check_task:'查看子任务状态与交付', update_task:'续接原子任务', cancel_task:'取消任务',
    submit_task_result:'提交成果与缺口', resolve_task_gap:'核验补派结果', dismiss_task_gap:'审核无关缺口'
  };
  const reasons = {
    dispatch_error:'阶段或任务操作仍有未解决的问题', subtask_incomplete:'部分任务未完成',
    decision_limit:'已达到本轮处理次数上限', time_budget:'已达到本轮时间上限',
    execution_error:'执行期间发生错误', execution_or_storage_error:'执行或保存期间发生错误',
    tool_call_format_error:'工具调用格式未能修正，本轮未全部完成',
    context_capacity:'上下文容量不足，原问题和已保存成果保留',
    stage_receipt_missing:'缺少真实写入回执', stage_query_missing:'缺少实际查询证据',
    stage_task_not_successful:'关联任务未成功，或任务编号不匹配', stage_task_missing:'缺少关联任务编号',
    explanation_body_missing:'需要先向你展示讲解', progress_pending:'学习进度尚未同步',
    cancelled:'本轮已取消', interrupted:'本轮已中断', read_only_or_empty:'本轮为只读查询，无需更新记忆'
  };
  const role = value => roles[value] || '任务助手';
  const rawExpanded = new Set();
  const short = (value, limit=64) => typeof value === 'string' ? value.replace(/\s+/g, ' ').slice(0, limit) : '';
  function object(value) {
    if (value && typeof value === 'object' && !Array.isArray(value)) return value;
    if (typeof value === 'string') { try { const parsed = JSON.parse(value); return object(parsed); } catch (_) {} }
    return {};
  }
  function outcome(record, prefix) {
    const status = record.status || record.task_status;
    const text = {completed:'处理完成', complete:'处理完成', success:'处理完成', incomplete:'未全部完成',
      failed:'处理失败', error:'处理失败', cancelled:'已取消', interrupted:'已中断'}[status] || '处理已结束';
    const reason = reasons[record.stop_reason]; const warnings = (record.warnings || []).length;
    return {text: `${prefix}${text}${reason ? '：' + reason : ''}${warnings ? `（有 ${warnings} 项提示，详见技术日志）` : ''}`,
      tone: ['failed','error'].includes(status) ? 'error' : ['incomplete','cancelled','interrupted'].includes(status) || warnings ? 'warning' : 'success'};
  }
  function translate(records) {
    const rows = []; const owners = new Map(); let latestOutcome = null;
    (records || []).forEach((record, index) => {
      if (!record || typeof record !== 'object') return;
      if (record.task_id && record.agent) owners.set(record.task_id, record.agent);
      const actor = role(record.agent || owners.get(record.task_id));
      const operation = tools[record.tool] || '执行一项操作';
      const args = object(record.arguments); const result = object(record.result || record.result_preview);
      let text = '', tone = 'normal';
      switch (record.event) {
        case 'execution_config':
          text = record.executor === 'single' ? '本轮使用单 Agent' : '本轮使用多 Agent'; break;
        case 'skills_requested': text='本轮指定技能：'+record.skill_ids.join('、'); break;
        case 'skill_registered': text='已注册项目技能 '+record.name; break;
        case 'skill_selection_result': text='本轮分配或读取：'+(record.assigned_or_read.join('、') || '无')+(record.unassigned.length?'；未分配：'+record.unassigned.join('、'):''); break;
        case 'task_skill_scope': text=record.bound?.length ? actor+'固定加载 '+record.bound.join('、') : actor+'可按需选用 '+(record.catalog || []).join('、'); break;
        case 'skill_file_read': text=actor+'读取技能文件 '+record.skill_id+'/'+record.path; break;
        case 'tools_activated':
          text = '已启用' + record.group + '工具组'; break;
        case 'request_context': case 'usage': case 'usage_updated': case 'answer_link':
          return; // 配置、哈希、计费和内部关联保留在原始记录中。
        case 'model_started':
          if (record.agent && !['supervisor','single'].includes(record.agent)) return;
          text = Number(record.step || 1) <= 1 ? '主助手开始处理你的请求' : '主助手继续判断下一步操作'; break;
        case 'model_finished':
          if (!['supervisor','single'].includes(record.agent) || !short(record.response_preview)) return;
          text = '主助手已生成一段回复'; break;
        case 'main_decision':
          if ((record.tools || []).includes('wait_tasks')) text = '主助手等待后台任务返回结果';
          else return;
          break;
        case 'followup_resolved':
          text = {continue:'主助手结合新要求接续原任务', respond:'主助手仅回答本次问题，原任务保持暂停',
                  clarify:'主助手需要澄清任务要求', new:'主助手开始处理新任务'}[record.action] || '主助手已理解本次消息'; break;
        case 'model_fallback':
          text = `主模型服务暂时不可用，已切换备用模型${short(record.fallback_model) ? '：' + short(record.fallback_model) : ''}`;
          tone = 'warning'; break;
        case 'task_reused': text = `${actor}的已完成结果被复用`; tone = 'success'; break;
        case 'task_started': text = record.revision>1?`主助手让${actor}继续原任务（第 ${record.revision} 版委派）`:`主助手将${jobs[record.agent] || '一项'}任务交给${actor}`; break;
        case 'specialist_thread_opened': text = `${actor}打开任务线程，已有 ${record.history_messages} 条历史消息`; break;
        case 'task_running': text = `${actor}开始执行任务`; break;
        case 'task_waiting_dependencies': text = `${actor}正在等待前置任务完成`; break;
        case 'role_route_started':
          text = `查询交给了不匹配的角色，程序已改派给${({practice:'练习助手',learning:'学习管理助手',research:'资料助手'})[record.required_owner] || '对应助手'}`;
          tone = 'warning'; break;
        case 'role_route_resolved': text = '正确角色已完成对应查询，原来的角色拒绝记录保留'; tone = 'success'; break;
        case 'role_route_failed': text = '对应查询尚未纠正完成，不能声称已经查到'; tone = 'warning'; break;
        case 'role_query_replayed': text = '程序复用原查询参数，交给正确角色执行；这一步不调用模型'; break;
        case 'task_gap_delegated': text = `主 Agent 补派未完成部分 → ${actor}（${record.gap_id || ''}）`; break;
        case 'task_gap_resolved': text = record.reason === 'supervisor_assessment_with_tool_evidence' ? '主 Agent 依据真实工具结果判断缺口已补足（内容质量仍需评测）' : '相同请求已取得实际成功回执，缺口已关联'; tone = 'success'; break;
        case 'task_gap_unresolved': text = '接手任务尚未提供匹配证据，缺口保留'; tone = 'warning'; break;
        case 'task_gap_dismissed': text = '主 Agent 对照交付要求与真实证据，将自报缺口标为不适用；原始报告保留'; tone = 'success'; break;
        case 'task_dependency_resumed': text = '前置交付通过检查，恢复原先尚未执行的依赖任务'; tone = 'success'; break;
        case 'task_gap_review_requested': text = '仍有未完成项，已交回主 Agent 重新判断'; tone = 'warning'; break;
        case 'task_completed': {
          const failed = record.status && !['success','completed','complete'].includes(record.status);
          const issue = result.write_errors?.length || result.errors?.length || (result.status && result.status !== 'completed');
          text = failed || issue ? `${actor}已返回结果，但任务${record.status === 'cancelled' ? '已取消' : '未完成'}` : `${actor}完成任务，向主助手返回结果`;
          tone = ['failed','error'].includes(record.status) ? 'error' : failed || issue ? 'warning' : 'success'; break;
        }
        case 'tool_started': {
          const detail = short(args.query || args.title);
          text = `${actor}开始${operation}${detail ? '：“' + detail + '”' : ''}`; break;
        }
        case 'task_tool_scope': text = `${actor}本任务可用工具：${(record.tools || []).map(t => tools[t.name] || t.name).join('、') || '仅提交结果'}`; break;
        case 'tool_observation':
        case 'tool_rejected':
          text = `${actor}的“${operation}”返回${({not_found:'未找到指定对象', empty:'本次查询无匹配', denied:'权限拒绝', invalid_reference:'引用无效', rejected:'参数或业务前提不满足', unavailable:'能力不可用'})[record.outcome] || '否定结果'}，已记录实际限制`;
          tone = 'warning'; break;
        case 'dispatch_rejected': text = '本次调度请求未执行，已反馈原因；不为消除旧错误额外查询'; tone = 'warning'; break;
        case 'tool_finished': {
          const failed = ['error','failed','incomplete','cancelled'].includes(record.status) || result.saved === false || result.error || result.error_type || ['failed','incomplete','cancelled'].includes(result.status);
          const category = record.operation_outcome?.outcome;
          const expected = ({not_found:'未找到指定对象', empty:'本次查询无匹配', denied:'权限拒绝', invalid_reference:'引用无效', rejected:'参数或业务前提不满足', unavailable:'能力不可用'})[category];
          if (category === 'unknown_write') { text = `${actor}的写入结果尚未确认，需要核对实际成果`; tone = 'error'; }
          else if (category === 'fault') { text = `${actor}的“${operation}”发生执行故障`; tone = 'error'; }
          else if (expected) { text = `${actor}的“${operation}”返回${expected}，已记录实际限制`; tone = 'warning'; }
          else if (failed) { text = `${actor}的“${operation}”操作未完成`; tone = 'error'; }
          else if (record.query_status === 'empty' || result.query_status === 'empty') {
            text = `${actor}在本次范围内未找到匹配，已返回实际查询结果`; tone = 'info';
          } else if (record.tool === 'search_notes' && Array.isArray(result.matches)) {
            text = `${actor}搜索完成，找到 ${result.matches.length} 篇笔记`; tone = 'success';
          } else if (['write_note', 'save_practice_note'].includes(record.tool) && result.saved === true) {
            text = `笔记已保存${short(result.title) ? '：“' + short(result.title) + '”' : ''}`; tone = 'success';
          } else if (record.tool === 'read_note' && result.content !== undefined) {
            text = `${actor}已读取笔记${short(result.title) ? '：“' + short(result.title) + '”' : ''}`; tone = 'success';
          } else text = `${actor}的“${operation}”操作已返回结果`;
          break;
        }
        case 'response_stage':
          if (record.stage_id === 'final_response') {
            text = short(record.title, 100);
            tone = record.status === 'fallback' ? 'warning' : record.status === 'generated' ? 'success' : 'normal';
            break;
          }
          if (record.status === 'delivered') { text = `阶段成果已确认${short(record.title, 100) ? '：' + short(record.title, 100) : ''}`; tone = 'success'; }
          else if (record.status === 'interrupted') { text = '这段回复已中断，已输出内容保留'; tone = 'warning'; }
          else return;
          break;
        case 'dispatch_failed':
          text = `“${tools[record.tool] || '任务处理'}”未完成：${reasons[record.code] || '需要核对参数或执行状态'}`; tone = 'error'; break;
        case 'tool_call_repair_requested':
          text = '主助手正在修正工具调用格式，本批操作尚未执行'; tone = 'warning'; break;
        case 'tool_call_repaired':
          text = '工具调用格式已修正，继续核对并执行'; break;
        case 'tool_call_repair_exhausted':
          text = '工具调用格式未能修正，已停止本批操作'; tone = 'error'; break;
        case 'context_assembled':
          text = `${actor}已准备本次参考材料（${(record.selected || []).length}项；来源清单见技术日志）`; break;
        case 'context_capacity_exceeded':
          text = '本次必需材料超过上下文容量，已停止后续模型调用'; tone = 'error'; break;
        case 'l1_update_candidates':
          text = `已为 L1 更新准备 ${record.snapshot_count || 0} 条旧记忆候选`; break;
        case 'memory_profiles_refreshed':
          if (!record.profiles) return;
          text = `已核对 ${record.profiles} 份 L3 长期要求（无模型调用）`; break;
        case 'memory_scene_updated':
          if (record.saved) {text = `L2 场景已整理，依据 ${record.source_count} 条 L1`; tone = 'success';}
          else if (record.error_type) {text = 'L2 整理未完成，继续使用有效 L1'; tone = 'warning';}
          else return;
          break;
        case 'memory_updated':
          if (record.saved) { text = 'L1 记忆或学习线索已更新'; tone = 'success'; }
          else if (record.error_type) { text = '记忆整理未完成，本轮回答已保留'; tone = 'warning'; }
          else if ((record.operations || []).some(op => ['conflict','rejected'].includes(op.status))) { text = 'L1 部分变更未应用，原记忆已保留'; tone = 'warning'; }
          else return;
          break;
        case 'memory_update_failed': text = '记忆更新未完成，请查看技术详情'; tone = 'warning'; break;
        case 'request_finished': case 'request_outcome': {
          const signature = JSON.stringify([record.status, record.stop_reason, record.errors || [], record.warnings || []]);
          if (latestOutcome === signature) return;
          latestOutcome = signature;
          ({text, tone} = outcome(record, '本轮')); break;
        }
        case 'execution_failed': text = '本轮执行发生错误，尚未确认完成'; tone = 'error'; break;
        case 'checkpoint_restored': text = '主助手已恢复之前的执行进度'; break;
        case 'document_parse_started': text = '开始解析学习资料'; break;
        case 'document_parse_progress': text = `${record.phase === 'page_transcription' ? '学习资料已视觉转写' : '学习资料已解析'} ${record.completed_pages}/${record.total_pages} 个物理页${record.cache_reused ? '（复用缓存）' : ''}`; break;
        case 'document_parse_finished': text = record.status === 'ready' ? '学习资料已解析，可继续读取' : '资料解析已返回结果'; break;
        case 'document_parse_failed': text = '学习资料解析失败'; tone = 'error'; break;
        case 'progress_sync_required': text = '批改已保存，开始同步学习进度'; break;
        case 'document_plan_incomplete': text = '资料相关任务尚未完成，正在核对'; tone = 'warning'; break;
        case 'progress': text = '主助手已输出阶段进展，继续处理后续任务'; break;
        case 'note_loop': {
          const phase = record.phase;
          text = ({search_start:`开始搜索笔记：“${short(record.query)}”`, search_result:`搜索返回 ${record.count ?? '若干'} 条笔记`,
            read_start:'开始读取笔记', read_result:`已读取笔记：“${short(record.title)}”`, tool_error:'笔记操作未完成', stop:'本次笔记查询已结束'})[phase] || '收到一条笔记处理记录';
          if (phase === 'tool_error') tone = 'error'; break;
        }
        case 'search': text = record.phase === 'start' ? `开始联网搜索：“${short(record.query)}”` : record.phase === 'error' ? '联网搜索未完成' : '联网搜索已返回结果'; tone = record.phase === 'error' ? 'error' : 'normal'; break;
        case 'plan': text = '主助手已安排本轮任务'; break;
        case 'start': text = `开始${short(record.label) || '执行任务'}`; break;
        case 'complete': text = `${short(record.label) || '当前任务'}已完成`; tone = 'success'; break;
        case 'clarification': text = '需要你补充信息后继续'; tone = 'warning'; break;
        case 'error': text = '执行遇到问题，请查看回答或技术详情'; tone = 'error'; break;
        default:
          if (['failed','error','incomplete','cancelled','interrupted'].includes(record.status)) {
            text = '收到一条未完成的执行记录，请展开技术日志查看'; tone = 'warning';
          } else text = '收到一条补充执行记录，可展开技术日志查看';
      }
      if (text) rows.push({index, at:record.at, text, tone});
    });
    return rows;
  }
  function displayTime(value) {
    if (value == null) return '';
    const date = new Date(typeof value === 'number' ? value * 1000 : value);
    return Number.isNaN(date.getTime()) ? '' : date.toLocaleTimeString('zh-CN', {hour12:false});
  }
  function render(node, records, {streaming=false, key=''}={}) {
    if (node._traceCount === records.length && node._traceLast === records.at(-1) && node._traceStreaming === streaming) return;
    node._traceCount = records.length; node._traceLast = records.at(-1); node._traceStreaming = streaming;
    const rows = translate(records);
    let raw = node.querySelector('.trace-raw');
    if (!raw) {
      raw = document.createElement('details'); raw.className = 'trace-raw';
      const summary = document.createElement('summary'); const pre = document.createElement('pre');
      raw.append(summary, pre);
      raw.addEventListener('toggle', () => {
        if (raw.open) pre.textContent = JSON.stringify(raw._records, null, 2);
        if (raw._key) { if (raw.open) rawExpanded.add(raw._key); else rawExpanded.delete(raw._key); }
      });
    }
    raw._key = key;
    if (key) raw.open = rawExpanded.has(key);
    raw._records = records;
    raw.querySelector('summary').textContent = `查看原始技术日志（${records.length} 条）`;
    if (raw.open) raw.querySelector('pre').textContent = JSON.stringify(records, null, 2);
    const timeline = document.createElement('ol'); timeline.className = 'trace-timeline';
    timeline.setAttribute('aria-label', '按实际接收顺序显示的中文执行过程');
    rows.forEach((row, i) => {
      const item = document.createElement('li'); item.className = `trace-event ${row.tone}`;
      const text = document.createElement('span'); text.textContent = row.text;
      const time = document.createElement('time'); time.textContent = displayTime(row.at);
      if (streaming && i === rows.length - 1 && row.tone === 'normal') item.classList.add('current');
      item.append(text, time); timeline.append(item);
    });
    if (!rows.length) {
      const empty = document.createElement('li'); empty.className = 'trace-event';
      empty.textContent = streaming ? '正在准备，实际步骤会依次出现在这里。' : '暂无可翻译的步骤，原始记录可在下方查看。'; timeline.append(empty);
    }
    const hint = document.createElement('p'); hint.className = 'trace-hint';
    hint.textContent = '按实际发生顺序显示，配置与技术字段已收起。';
    node.replaceChildren(hint, timeline, raw);
    return rows;
  }
  window.TraceView = {translate, render};
})();
