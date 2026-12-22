"""Translate fixed interface labels before inserting escaped research data."""

LABELS = {
    'lang="en"': 'lang="zh-CN"',
    "LOCAL RESEARCH QUEUE": "本机科研队列",
    "Tasks &amp; experiments": "任务与实验",
    "Snapshot ·": "更新于",
    "Project, work ID, task or PID": "项目、工作编号、任务或 PID",
    "All states": "全部状态",
    ">Refresh<": ">刷新<",
    ">Project<": ">项目<",
    ">Work record<": ">工作记录<",
    ">State<": ">状态<",
    ">Goal<": ">目标<",
    ">Effort / worker<": ">推理强度 / 执行器<",
    ">Updated<": ">更新时间<",
    "Latest 250 items. Select a work ID to see its local record. Completed PIDs are historical.": "显示最近 250 条记录，可点击编号查看详情。已结束任务的 PID 仅供追溯。",
    "Refreshes every 30s when unfiltered": "未筛选时每 30 秒刷新",
    "n+' / '+rows.length+' items'": "n+' / '+rows.length+' 条'",
}
STATES = {
    "prepared": "待提交",
    "queued": "排队",
    "running": "执行中",
    "submitted": "等待回执",
    "review": "待验收",
    "accepted": "已验收",
    "blocked": "阻塞",
    "uncertain": "待核对",
    "cancelled": "已取消",
    "failed": "失败",
    "staging": "上传中",
    "fetching": "回传中",
    "rejected": "未通过",
    "cancelling": "停止中",
    "superseded": "已返工",
}


def dashboard_text(template, language):
    if language == "zh-CN":
        for key, label in LABELS.items():
            template = template.replace(key, label)
        return template, STATES
    return template, {"review": "awaiting review", "submitted": "awaiting receipt"}
