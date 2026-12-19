# CLAUDE.md — MathModelPro 项目规则

## 语言规则

请始终用中文回复。变量名保持英文。

## 开发三原则（每次编码必须遵守）

### 原则一：代码经济性与可扩展性的平衡
1. **消灭重复** — 相同逻辑出现两次就提取为共享函数。V1/V2 双轨优先统一到 V2。
2. **拆长函数** — 函数不超过 80 行。`_run_real()` 这种长函数必须拆解。
3. **预留扩展点** — 引擎、Agent、评估器等核心接口设计为可扩展。V2 架构（domain/pipeline/infrastructure）就是正确的方向。
4. **适度抽象** — 数据源（文献/知识库）和 LLM 提供商已有多种实现趋势，保持接口抽象。单一实现的不提前抽象。
5. **删除死代码** — 无引用的模块、未使用的 import、注释掉的代码，立即删。

### 原则二：运行稳定性（不崩不漏）
1. **禁止裸 `except: pass`** — 必须指定异常类型，必须处理或记录日志。
2. **异常链完整** — `except Exception as e: raise ... from e`。
3. **所有外部调用 try/except + 降级** — DB、网络、LLM 调用必须有 fallback。
4. **函数参数默认值不可变** — `def f(x=None)` 替代 `def f(x=[])`。
5. **先测试后重构** — 改代码前确保测试通过，改后测试全绿。
6. **新功能带测试** — 覆盖正常路径和异常路径。

### 原则三：代码质量（清晰一致）
1. **命名即文档** — 函数名要自解释。`do_stuff()` 不行，`export_paper_to_docx()` 可以。
2. **类型标注** — 所有函数参数和返回值都必须有类型注解。
3. **文件不超过 500 行** — 超过就拆分。
4. **提交前 `ruff check .`** — 零警告才能提交。
5. **公共函数写 docstring** — 说清参数、返回值、什么情况下抛异常。

## 核心设计规则

**所有改动必须从整体设计或模块设计层面来修改，禁止零散的、孤立的修补。**

### 具体含义

1. 修改某项功能时，先想清楚它属于哪个模块，模块的职责边界是什么
2. 不要头疼医头——如果 Word 格式有问题、PDF 格式也有问题，应该统一模板系统，而不是分别改 docx_exporter.py 和 PaperPreview.vue
3. 新功能的添加应该考虑它在整体架构中的位置，与现有模块的关系
4. 修改前先回答：这个改动在哪个模块？会影响哪些其他模块？有没有重复代码可以合并？

### 应用方式

- 遇到问题时：先分析模块架构 → 设计统一方案 → 再动手
- 看到重复代码/样式 → 提取为共享模块
- 双轨问题（V1/V2）：逐步收敛到统一架构
- 硬编码配置 → 提取到统一配置模块

## 项目结构

```
backend/
├── app/
│   ├── utils/          # 共享工具（paper_style, docx_exporter, llm_config）
│   ├── api/            # API 路由（tasks, preview, settings, chat, progress）
│   ├── core/engine/    # 核心引擎（workflow, evaluator, interpreter）
│   ├── domain/         # 新架构领域模型
│   ├── models/         # 数据库模型
│   └── services/       # 服务层（redis_manager）
├── data/               # 配置和模板
└── main.py             # 启动入口（@app.on_event）
frontend/
└── src/
    ├── pages/task/components/  # PaperPreview, TaskDetail
    ├── stores/                 # taskStore
    └── utils/                  # markdown.ts
```

## 关键约定

- 统一样式：`paper_style.py` 是 Word/PDF 的唯一样式源
- 前端 PDF 打印：通过 `GET /api/v1/template/styles` 获取 CSS
- 服务器启动：`main.py` 使用 `@app.on_event`，不再用 `@asynccontextmanager` + `yield`
- Launcher：`launcher.py` 的 `log()` 函数兼容 GBK 终端
