"""Skill 数据模型"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel


class Skill(BaseModel):
    """Skill 定义"""

    id: str
    name: str
    description: str
    agent_type: str  # coordinator/modeler/coder/writer/all
    system_prompt: str
    tools: list[str] = []  # 可用工具列表
    config: dict[str, Any] = {}  # 额外配置
    created_at: datetime = datetime.now()
    updated_at: datetime = datetime.now()
    is_builtin: bool = False  # 是否内置


class SkillCreateRequest(BaseModel):
    """创建 Skill 请求"""

    name: str
    description: str
    agent_type: str
    system_prompt: str
    tools: list[str] = []
    config: dict[str, Any] = {}


class SkillUpdateRequest(BaseModel):
    """更新 Skill 请求"""

    name: str | None = None
    description: str | None = None
    system_prompt: str | None = None
    tools: list[str] | None = None
    config: dict[str, Any] | None = None


class AgentSkillConfig(BaseModel):
    """Agent Skill 配置"""

    agent_type: str
    skill_id: str
    overrides: dict[str, Any] = {}  # 覆盖配置


class SkillRunRequest(BaseModel):
    """独立执行 Skill 请求"""

    skill_id: str
    params: dict[str, Any] = {}  # 用户输入的参数（数据描述、图表配置等）
    execute: bool = False  # 是否执行生成的代码
    language: str = "python"  # 代码语言


class SkillRunResponse(BaseModel):
    """独立执行 Skill 响应"""

    skill_id: str
    skill_name: str
    code: str = ""  # 生成的代码
    language: str = "python"
    execution_result: dict[str, Any] | None = None  # 执行结果（如 execute=True）
    mermaid: str = ""  # Mermaid 图表代码（流程图 Skill）


class ChartPipelineRequest(BaseModel):
    """图表管线请求 — 串联多个 Skill"""

    pipeline: list[dict[str, Any]]  # [{"skill_id": "...", "params": {...}}, ...]
    execute: bool = True  # 是否执行代码
    parallel: bool = False  # 是否并行执行
    language: str = "python"
