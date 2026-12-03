"""学习地图的展示资料；关注点不代表任务授权、进度或掌握程度。"""


def current_focus(plan):
    """旧计划、已完成计划或不同阶段的旧摘要都不显示。"""
    focus = plan.get('current_focus') if plan else None
    if (not plan or plan.get('status') != 'active' or not isinstance(focus, dict)
            or type(focus.get('stage_index')) is not int
            or focus['stage_index'] != plan.get('current_stage')
            or not isinstance(focus.get('text'), str) or not focus['text'].strip()):
        return None
    return focus


def overall_goal(plan):
    """已有计划未保存总体能力目标时，明确标记为主题/标题回退。"""
    goal = plan.get('overall_goal', '').strip()
    return (goal, False) if goal else (plan.get('intake', {}).get('goal') or plan.get('title', ''), True)
