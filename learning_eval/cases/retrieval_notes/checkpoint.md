# SQLite 对话持久化

LangGraph checkpointer 将图状态保存到本地数据库。thread_id 标识会话，同一会话有多个 checkpoint，默认读取最新状态。重启后仍可接续历史。
