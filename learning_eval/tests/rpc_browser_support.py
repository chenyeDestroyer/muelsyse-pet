"""界面测试等待 RPC 业务回执；继续使用真实 WebSocket，不模拟服务响应。"""
from contextlib import contextmanager
from types import SimpleNamespace


@contextmanager
def expect_rpc_response(page, path='/api/chat'):
    page.evaluate("""() => {
        window.__rpcReceipts=[];
        if(window.__rpcReceiptHook)return;
        window.__rpcReceiptHook=true;
        const original=PetRPC.fetch;
        PetRPC.fetch=async(...args)=>{
            const response=await original(...args);
            window.__rpcReceipts.push({path:new URL(args[0],location.href).pathname,status:response.status});
            return response;
        };
    }""")
    receipt=SimpleNamespace(value=None)
    yield receipt
    page.wait_for_function('path => window.__rpcReceipts.some(item=>item.path===path)',arg=path)
    value=page.evaluate('path => window.__rpcReceipts.find(item=>item.path===path)',path)
    receipt.value=SimpleNamespace(**value)
