import unittest

from agent_core.dispatch_recovery import stalled_dispatch


class DispatchTests(unittest.TestCase):
    def test_redelegation_cannot_reset_an_unchanged_user_authorization_rejection(self):
        from types import SimpleNamespace
        from agent_core.context import TurnContext
        from agent_core.dispatch_recovery import authorization_key, repeated_authorization_failure
        turn=TurnContext('u','thread','one','按已确认的图纸登记，不要签收。')
        call={'name':'learning_records','args':{'action':'record','record_id':'x','operation_key':'first'}}
        key=authorization_key(call,turn)
        self.assertEqual(key, authorization_key({**call,'args':{**call['args'],'operation_key':'second'}},turn))
        def item(i,outcomes):
            return {'task_id':i,'request_id':'request','status':'incomplete','result':{'stop_reason':'tool_no_progress',
                'operation_outcomes':[{'tool':'learning_records','outcome':o,'reason_code':'intent_needs_clarification',
                    'execution_state':'finished' if o=='saved' else 'not_started','authorization_key':key} for o in outcomes]}}
        manager=SimpleNamespace(request_id='request',turn=turn,tasks={'first':item('first',['rejected','rejected'])})
        self.assertIsNone(repeated_authorization_failure(manager))
        manager.tasks['second']=item('second',['rejected'])
        self.assertEqual(repeated_authorization_failure(manager)['attempts'],3)
        manager.turn=TurnContext('u','thread','two','我现在明确允许签收。')
        self.assertIsNone(repeated_authorization_failure(manager))
        manager.turn=turn
        manager.tasks['verified']=item('verified',['saved'])
        self.assertIsNone(repeated_authorization_failure(manager))

    def test_ids_and_idempotency_keys_do_not_reset_same_rejection(self):
        counts={}
        def run(n,field='action'):
            call={'name':'start_task','id':str(n),'args':{'key':str(n),'agent':'learning'}}
            receipt={'ok':False,'error':{'code':'invalid_tool_scope','field':field}}
            return stalled_dispatch(counts,[call],{str(n):receipt},pending=False)
        self.assertIsNone(run(1))
        self.assertIsNone(run(2))
        self.assertIsNone(run(3,'agent'))
        self.assertIsNotNone(run(4))

    def test_waiting_on_real_work_does_not_consume_idle_streak(self):
        counts={}
        call={'name':'start_task','id':'x','args':{}}
        def run(payload,pending=False):
            return stalled_dispatch(counts,[call],{'x':payload},pending=pending)
        for _ in range(2):
            self.assertIsNone(run({'duplicate': True, 'task_id':'same'}))
        self.assertIsNone(run({'task_id':'new','status':'queued'}))
        for _ in range(4):
            self.assertIsNone(run({'duplicate': True, 'task_id':'same'},True))
        self.assertIsNone(run({'duplicate': True, 'task_id':'same'}))
        self.assertIsNone(run({'duplicate': True, 'task_id':'same'}))
        self.assertIsNotNone(run({'duplicate': True, 'task_id':'same'}))
