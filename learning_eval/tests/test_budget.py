import asyncio
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from agent_core.budget import (BudgetConfig, BudgetExceeded, BudgetedChatOpenAI,
                               CURRENT_BUDGET, EpisodeBudget, budget_scope, estimate_input_tokens)
from agent_core.usage import UsageLedger, usage_complete


class BudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_atomic_race_and_missing_usage_reservation(self):
        budget = EpisodeBudget(BudgetConfig(max_model_calls=1))
        async def reserve():
            try:
                return await budget.admit(100, 200)
            except BudgetExceeded:
                return 'rejected'
        results = await asyncio.gather(reserve(), reserve())
        self.assertEqual(results.count('rejected'), 1)
        identifier = next(r for r in results if r != 'rejected')
        budget.settle(identifier, None, 'failed')
        self.assertEqual(budget.snapshot()['charged_tokens'], 300)
        self.assertTrue(budget.snapshot()['usage_incomplete'])

    async def test_concurrency_and_context_isolation(self):
        budget = EpisodeBudget(BudgetConfig(max_inflight_model_calls=1))
        seen = []
        async def worker():
            self.assertIs(CURRENT_BUDGET.get(), budget)
            identifier = await budget.admit(1, 1)
            seen.append(budget.inflight)
            await asyncio.sleep(.02)
            budget.settle(identifier, {'input_tokens': 1, 'output_tokens': 1, 'total_tokens': 2})
        with budget_scope(budget):
            await asyncio.gather(worker(), worker())
        self.assertIsNone(CURRENT_BUDGET.get())
        self.assertEqual(seen, [1, 1])
        self.assertEqual(budget.snapshot()['total_tokens'], 4)

    async def test_actual_overrun_and_idempotent_settlement(self):
        budget = EpisodeBudget(BudgetConfig(max_total_tokens=10))
        identifier = await budget.admit(1, 1)
        usage = dict(input_tokens=10, output_tokens=10, total_tokens=20)
        budget.settle(identifier, usage)
        budget.settle(identifier, usage)
        self.assertEqual(budget.inflight, 0)
        self.assertTrue(budget.snapshot()['budget_overrun'])
        with self.assertRaises(BudgetExceeded):
            await budget.admit(1, 1)

    async def test_model_boundary_output_tools_and_timeout(self):
        model = BudgetedChatOpenAI(model='fake', api_key='fake', max_retries=0)
        observed = []
        async def fake(_self, messages, stop=None, run_manager=None, **kwargs):
            observed.append(kwargs)
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content='ok',
                usage_metadata=dict(input_tokens=4, output_tokens=2, total_tokens=6)))])
        tool = {'type': 'function', 'function': {'name': 'read', 'description': 'test',
                'parameters': {'type': 'object', 'properties': {}}}}
        budget = EpisodeBudget(BudgetConfig(max_output_tokens_per_call=7))
        with patch('langchain_openai.ChatOpenAI._agenerate', fake), budget_scope(budget):
            answer = await model.bind_tools([tool]).ainvoke([HumanMessage(content='hello')])
        self.assertEqual(answer.content, 'ok')
        self.assertEqual(observed[0]['max_tokens'], 7)
        self.assertTrue(observed[0]['tools'])
        self.assertEqual(budget.snapshot()['total_tokens'], 6)
        self.assertEqual(budget.snapshot()['calls'], 1)
        async def slow(*args, **kwargs):
            await asyncio.sleep(.1)
        timeout_budget = EpisodeBudget(BudgetConfig(max_elapsed_seconds=.02))
        with patch('langchain_openai.ChatOpenAI._agenerate', slow), budget_scope(timeout_budget):
            with self.assertRaises(TimeoutError):
                await model.ainvoke('hi')
        self.assertEqual(timeout_budget.inflight, 0)
        self.assertTrue(timeout_budget.snapshot()['usage_incomplete'])

    async def test_stream_counts_once_and_no_scope_unchanged(self):
        model = BudgetedChatOpenAI(model='fake', api_key='fake', max_retries=0)
        kwargs_seen = []
        async def stream(_self, *args, **kwargs):
            kwargs_seen.append(kwargs)
            yield ChatGenerationChunk(message=AIMessageChunk(content='hi'))
            yield ChatGenerationChunk(message=AIMessageChunk(content='',
                usage_metadata=dict(input_tokens=3, output_tokens=2, total_tokens=5)))
        budget = EpisodeBudget()
        with patch('langchain_openai.ChatOpenAI._astream', stream):
            with budget_scope(budget):
                chunks = [chunk async for chunk in model.astream('hello')]
            self.assertTrue(chunks)
            self.assertEqual(budget.snapshot()['total_tokens'], 5)
            self.assertEqual(budget.snapshot()['calls'], 1)
            _ = [chunk async for chunk in model.astream('hello')]
        self.assertTrue(all('max_tokens' not in call for call in kwargs_seen))

    async def test_usage_merge_dedup(self):
        turn, episode = UsageLedger(), UsageLedger()
        turn.start('id', ['usage:single'])
        turn.finish('id', dict(input_tokens=2, output_tokens=1, total_tokens=3))
        episode.merge(turn.snapshot())
        episode.merge(turn.snapshot())
        self.assertEqual(episode.snapshot()['calls'], 1)
        self.assertEqual(episode.snapshot()['total_tokens'], 3)

    async def test_tool_schema_in_estimate(self):
        self.assertGreater(estimate_input_tokens([], {'tools': ['x' * 1000]}),
                           estimate_input_tokens([], {}))

    async def test_partial_or_inconsistent_usage_retains_reservation(self):
        for usage in ({'total_tokens': 1}, dict(input_tokens=1, output_tokens=2, total_tokens=1),
                      dict(input_tokens=True, output_tokens=1, total_tokens=2),
                      dict(input_tokens=-1, output_tokens=2, total_tokens=1)):
            self.assertFalse(usage_complete(usage))
            budget = EpisodeBudget()
            identifier = await budget.admit(10, 10)
            budget.settle(identifier, usage)
            self.assertEqual(budget.snapshot()['charged_tokens'], 20)
            ledger = UsageLedger()
            ledger.finish('id', usage)
            self.assertFalse(ledger.snapshot()['complete'])
        self.assertTrue(usage_complete(dict(input_tokens=0, output_tokens=0, total_tokens=0)))


if __name__ == '__main__':
    unittest.main()

