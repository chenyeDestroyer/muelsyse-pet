"""续聊恢复包去重：保留真实原文、写入回执、未交付片段及待配对工具协议。"""
import json
import unittest

from langchain_core.messages import AIMessage,HumanMessage,ToolMessage,messages_to_dict


class RecoveryContextTests(unittest.TestCase):
    def test_capacity_failure_has_numeric_diagnostics_without_source_body(self):
        from agent_core.context_assembly import ContextAssembler,ContextCapacityError,capacity_result
        assembler=ContextAssembler({},'query',window_tokens=2048,output_reserve=512)
        with self.assertRaises(ContextCapacityError) as caught:
            assembler.assemble([HumanMessage(content='PRIVATE-BODY '*4000)],actor='supervisor',step=1)
        details=getattr(caught.exception,'details',{})
        self.assertGreater(details.get('estimated_input_tokens',0),1024)
        self.assertEqual(details.get('input_budget'),1024)
        self.assertNotIn('PRIVATE-BODY',json.dumps(capacity_result(caught.exception),ensure_ascii=False))

    def test_derived_snapshots_are_not_recursively_restored(self):
        from agent_core.continuation import supervisor_history
        marker='程序核对的恢复记录（参考数据；中断不等于未执行）：\n'
        record={'job_id':'job','original_user_text':'original','supervisor':{}}
        literal=HumanMessage(content=marker+json.dumps(record),additional_kwargs={
            'context_origin':{'kind':'current_user','source_id':'literal-user'}})
        old=HumanMessage(content=marker+json.dumps(record))
        state=HumanMessage(content='OLD-STATE',additional_kwargs={'context_origin':{'kind':'business_state'}})
        pending=AIMessage(content='',tool_calls=[{'name':'start_task','id':'pending','args':{'expected_output': '按本次委派交付实际结果、依据和未完成部分', 
            'agent':'learning','task':'核对回执','key':'receipt'},'type':'tool_call'}])
        result=supervisor_history({'messages':messages_to_dict([literal,old,state,pending]),'dispatch':{}})
        self.assertNotIn('OLD-STATE',str(result))
        self.assertEqual(sum(str(m.content).startswith(marker) for m in result),1)
        self.assertTrue(any(isinstance(m,ToolMessage) and m.tool_call_id=='pending' for m in result))
        self.assertIn('unknown',str(result[-1].content))

    def test_only_redundant_recovery_fields_are_removed(self):
        from agent_core.continuation import execution_recovery_record
        messages=[HumanMessage(content='原始完整需求'),AIMessage(content='已交付原文 KEEP-ANSWER')]
        record={'original_user_text':'原始完整需求','supervisor':{'phase':'model_done','step':3,
            'messages':[{'role':'ai','content':'已交付原文 KEEP-ANSWER','tool_calls':[]}]},
            'partial_answer':'已交付原文 KEEP-ANSWER','tools':[{'status':'unknown','is_write':True,
            'operation_id':'write-123','result':{'saved':True,'id':'receipt-123'}}],
            'last_attempts':[{'status':'incomplete','errors':[{'code':'provider_timeout'}]}]}
        compact=execution_recovery_record(record,messages)
        self.assertNotIn('KEEP-ANSWER',json.dumps(compact,ensure_ascii=False))
        self.assertEqual(compact['original_user_text'],'原始完整需求')
        self.assertEqual(compact['tools'],record['tools'])
        self.assertEqual(compact['last_attempts'],record['last_attempts'])
        self.assertIn('messages',record['supervisor'],'不能修改保存的完整记录')

    def test_unsent_partial_output_and_unrestored_messages_are_retained(self):
        from agent_core.continuation import execution_recovery_record
        record={'supervisor':{'messages':[{'role':'ai','content':'MISSING-TRANSCRIPT','tool_calls':[]}]},
                'partial_answer':'UNSENT-CHUNK'}
        compact=execution_recovery_record(record,[AIMessage(content='other answer')])
        self.assertEqual(compact['partial_answer'],'UNSENT-CHUNK')
        self.assertEqual(compact['supervisor']['messages'],record['supervisor']['messages'])

    def test_partial_matching_only_an_earlier_answer_is_not_treated_as_delivered_tail(self):
        from agent_core.continuation import execution_recovery_record
        compact=execution_recovery_record({'partial_answer':'REPEATED-PREFIX'},[
            AIMessage(content='REPEATED-PREFIX'),AIMessage(content='a later complete answer')])
        self.assertEqual(compact.get('partial_answer'),'REPEATED-PREFIX')

    def test_repeated_read_results_reference_one_body_but_keep_call_identity(self):
        from copy import deepcopy
        from agent_core.continuation import execution_recovery_record
        body='相同的资料目录；'*100
        def row(record,call_id,*,is_write=False,status='done',name='document_catalog'):
            return {'record':record,'name':name,'status':status,'is_write':is_write,
                'operation_id':'op-'+call_id,'result':{'type':'tool','data':{
                    'content':body,'tool_call_id':call_id,'id':'message-'+call_id,'status':'success'}}}
        original={'tools':[row('tool:first','first'),row('tool:second','second'),
            row('tool:write','write',is_write=True),row('tool:error','error',status='error'),
            row('tool:unknown','unknown',status='unknown'),row('tool:different','different',name='other_tool')]}
        untouched=deepcopy(original)
        compact=execution_recovery_record(original,[])
        first,second,*others=compact['tools']
        self.assertEqual(first['result']['data']['content'],body)
        self.assertNotEqual(second['result']['data']['content'],body)
        self.assertEqual(second['result_content_source']['record'],'tool:first')
        self.assertEqual(second['result']['data']['tool_call_id'],'second')
        self.assertEqual(second['operation_id'],'op-second')
        self.assertEqual(others,original['tools'][2:])
        self.assertEqual(original,untouched)


if __name__=='__main__':unittest.main()
