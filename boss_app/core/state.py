"""全局共享状态 — automation, monitor, lock 等"""
import asyncio
from typing import List, Optional

# 自动化实例
automation = None

# 监控任务
monitor_task: Optional[asyncio.Task] = None

# 监控暂停标志
monitor_paused: bool = False

# 浏览器同步锁（防止并发操作页面）
browser_sync_lock: asyncio.Lock = asyncio.Lock()

# 沟通页使用独立标签页，不能与岗位搜索/投递共用页面锁。
chat_sync_lock: asyncio.Lock = asyncio.Lock()

# 搜索请求不排队，避免重复点击和多个客户端连续切换搜索页。
search_request_lock: asyncio.Lock = asyncio.Lock()

# 后台任务引用（防止被 GC 回收，以及异常丢失）
background_tasks: List[asyncio.Task] = []
