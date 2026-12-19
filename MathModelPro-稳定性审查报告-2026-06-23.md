# MathModelPro 运行时稳定性审查报告

> **审查日期**：2026-06-23
> **审查范围**：后端启动链路、任务执行链路、LLM 调用链路、API 层异常处理、前端运行时
> **方法论**：5 个 Agent 并行审查，覆盖约 70+ 发现问题，按"是否导致进程崩溃/资源泄漏"筛选

---

## 一、已修复（3 项 — 会导致崩溃或资源泄漏）

### 1.1 `interpreter.py` — 子进程超时后变僵尸进程

**文件**：`backend/app/core/engine/interpreter.py` 第 93-141 行

**问题**：`asyncio.wait_for(proc.communicate(), timeout=self.timeout)` 超时后，`TimeoutError` 分支直接返回错误结果，**没有调用 `proc.kill()` 和 `await proc.wait()`**。子进程继续占用 CPU 和内存。每次超时重试产生一个新僵尸进程。

**影响**：长时间运行积累僵尸进程，最终耗尽系统进程表 → 服务器不可用。

**修复**：`TimeoutError` 和 `Exception` 两个分支增加子进程清理，使用 `ProcessLookupError`/`NameError` 防御。

```python
except asyncio.TimeoutError:
    try:
        proc.kill()
        await proc.wait()
    except (ProcessLookupError, NameError):
        pass  # 进程已退出或未创建
    return ExecutionResult(...)
```

### 1.2 `progress.py` — WebSocket 回调永不释放（内存泄漏）

**文件**：`backend/app/api/progress.py` 第 50-69 行

**问题**：每次 WebSocket 连接通过 `redis_manager.subscribe()` 注册 `message_handler` 回调，但 `finally` 块中只清理 `connections` 字典，**从不取消订阅**。回调闭包捕获 `websocket` 和 `task_id` 引用，阻止 GC 回收。`pubsub_channels` 字典无限增长。

**影响**：长时间运行（多任务、多次连接断开）→ `pubsub_channels` 无限增长 → 内存泄漏 OOM。

**修复**：
- `RedisManager` 新增 `unsubscribe(channel, callback)` 方法
- `progress.py` 的 `finally` 块中调用 `redis_manager.unsubscribe()` 清理

### 1.3 `workflow.py` — Redis 故障导致工作流崩溃

**文件**：`backend/app/core/engine/workflow.py` 第 95-99 行

**问题**：`_publish()` 方法直接 `await redis_manager.publish_message()`，无任何异常处理。Redis 服务中断（超时、连接重置等）时，异常向上传播 → `_run_real()` 捕获 → 任务以 `failed` 结束。

**影响**：一个无关的缓存服务（Redis）的中断会导致核心数学建模任务失败，即使 LLM 调用和代码执行全部成功。

**修复**：`try/except` 包裹，Redis 发布失败仅记录 `logger.warning`，不影响任务继续。

---

## 二、未修复 — 按严重程度排列

### 🔴 严重（建议尽快处理，但非本次优化范围）

#### 2.1 `preview.py` — 路径遍历漏洞（安全）

**文件**：`backend/app/api/preview.py` 6 个端点（第 28-235 行）

**问题**：`task_id` 和 `filename` 参数直接拼接到文件路径，无白名单校验。攻击者可通过 `task_id=../../data` 读取 `config.json`（含 API Key）。

**建议修复**：`re.match(r'^[a-zA-Z0-9_-]+$', task_id)` 白名单校验。

#### 2.2 `tasks.py` — UploadFile 无大小限制（OOM 风险）

**文件**：`backend/app/api/tasks.py` 第 258, 313, 390 行

**问题**：`await f.read()` 将整个上传文件读入内存，无 `Content-Length` 校验。

**建议修复**：添加 `MAX_FILE_SIZE = 50 * 1024 * 1024`（50MB），超限返回 413。

#### 2.3 `main.py:10-14` — 模块级导入链无保护（单点故障）

**问题**：`from app.api import ... knowledge` 触发 `knowledge.py` 中 14 个模块级导入链。任一子模块 `import` 失败 → 整个进程崩溃退出，无任何提示。

**建议修复**：将高风险路由（`knowledge`、`skills`）改为惰性导入。

#### 2.4 `settings.py:76` — 部分更新清空其他 agent 配置

**问题**：`cfg["api"] = request.api` 整体替换，如果前端只发送 1 个 agent 配置，其余 3 个被静默清空。

**建议修复**：改为深度合并 `cfg.setdefault("api", {})[agent_name] = agent_cfg`。

### 🟡 高

#### 2.5 `llm.py:56-64` — litellm 调用无超时

`litellm.acompletion()` 没有 `timeout` 参数。API hang 时请求无限阻塞。

**建议修复**：`resp = await litellm.acompletion(..., timeout=60)`

#### 2.6 `llm.py:65,100` — `resp.choices[0]` 空索引越界

API 异常格式下 `choices` 可能为空列表，`[0]` 引发 `IndexError`。

**建议修复**：访问前检查 `if not resp.choices or len(resp.choices) == 0`

#### 2.7 `tasks.py:114,131` — Fire-and-forget 协程异常静默吞掉

`asyncio.ensure_future(redis_manager.publish_progress(...))` 从未被 await，异常被事件循环静默丢弃。

**建议修复**：收集 Future 并在任务完成时 gather。

#### 2.8 `tasks.py:548-551` — 暂停/完成竞态条件

`pause_task` 先设 `status="paused"` 再 `cancel()`，与工作流完成之间存在竞态。

**建议修复**：先 cancel 再设状态，或使用数据库乐观锁。

#### 2.9 `tasks.py` — 服务器重启后僵尸任务

`_running_tasks` 字典仅存进程内存，重启后所有 "running" 状态任务永久停滞。

**建议修复**：启动时扫描状态为 "running" 的任务并清理。

#### 2.10 `workflow.py:139-167` — `_chat` 无整体超时

`llm.chat()` 本身无应用层超时保护，LLM 提供商挂起时工作流无限阻塞。

**建议修复**：`asyncio.wait_for(llm.chat(...), timeout=120)`

#### 2.11 `workflow.py:148-167` — 重试退避缺少 jitter

```python
asyncio.sleep(2 ** attempt)  # 固定 1s, 2s, 4s
```

多任务并发失败时同时重试造成"雷鸣般的人群"效应。

**建议修复**：`asyncio.sleep((2 ** attempt) + random.uniform(0, 1))`

#### 2.12 `database.py:14-18` — SQLite 连接池配置

未显式设置 `pool_size`/`max_overflow`，高并发下可能耗尽。

**建议修复**：`create_engine(..., pool_size=5, max_overflow=5, pool_timeout=30)`

### 🟢 中低

#### 2.13 前端 `router/index.ts` — 无 `onError` 守卫

懒加载 chunk 失败 → 白屏，无重试或降级 UI。

**建议修复**：添加 `router.onError()` 显示错误页。

#### 2.14 前端 `main.ts` — 无全局 `errorHandler`

Vue 渲染异常静默丢失，组件空白但无任何提示。

**建议修复**：`app.config.errorHandler = ...` + `window.onunhandledrejection = ...`

#### 2.15 前端 `taskStore.ts:459` — 轮询恢复 `setTimeout` 泄漏

导航离开后未清除恢复定时器，后台轮询永久运行。

**建议修复**：`stopPolling()` 中增加 `clearTimeout(recoveryTimer)`。

#### 2.16 前端 `websocket.ts:57` — `JSON.parse` 无 try/catch

非法 JSON → `SyntaxError` 在 WebSocket 回调中被浏览器静默吞掉 → 消息丢失。

**建议修复**：`try { JSON.parse(...) } catch { console.warn(...) }`

#### 2.17 前端 `taskStore.ts:479` — `connectWebSocket` 不关闭旧连接

切换任务时旧 WebSocket 保持连接，进度回调交叉污染。

**建议修复**：`connectWebSocket` 开头 `if (ws) ws.close()`。

---

## 三、误报澄清

审查中标记为 P0 但经验证不成立：

| 误报 | 实际情况 |
|------|---------|
| `workflow.py:44` `has_api_key` 字段名 `api_key` vs `apiKey` 不一致 | `llm_config.py:56-58` 已做双向兼容 `agent_config.get("apiKey") or agent_config.get("api_key")`，`to_legacy_llm_config()` 统一输出 `api_key` |
| `progress.py:22-32` `_safe_send_and_prune` 竞态 | asyncio 单线程协作式调度，`if` 检查和 `for` 循环之间无 `await`，不存在真正的竞态窗口 |

---

## 四、修复历史

| 轮次 | 日期 | 修复数量 | 关键词 |
|------|------|---------|--------|
| 第 1-14 轮 | 2026-06-09~22 | 130 项 | 基础可用性 → 架构重构 → 功能增强 |
| 第 15 轮 | 2026-06-23 | 4 项 | `import datetime`、`token_usage` 链路、`pypdf` 依赖、前端消息 |
| **第 16 轮** | **2026-06-23** | **3 项** | **子进程僵尸清理、WebSocket 回调泄漏、Redis 故障隔离** |

> **总计**：137 项修复与优化

---

*报告由 5 个 Explore Agent 并行审查生成，人工验证后合并*
