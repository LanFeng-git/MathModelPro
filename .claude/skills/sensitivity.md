---
name: sensitivity
description: 使用 SALib 进行全局敏感性分析（Sobol/Morris/FAST）。触发词：敏感性分析、灵敏度、Sobol、SALib、参数敏感性、模型检验
---

# 全局敏感性分析（SALib）

## 一、何时使用

数学建模论文的"模型检验"章节**必须**包含敏感性分析。以下情况必须触发：
- 模型有多个输入参数（≥ 3 个）
- 需要量化各参数对输出的影响程度
- 需要识别关键参数（对输出影响最大的参数）
- 需要验证模型的鲁棒性

## 二、方法选择

| 方法 | 适用场景 | 样本量 |
|------|---------|--------|
| **Sobol** | 非线性/非单调模型，需要一阶+总阶灵敏度指数 | N × (2D+2)，D=参数个数 |
| **Morris** | 参数较多时的快速筛选（≥10 个参数） | N × (D+1) |
| **FAST/eFAST** | 周期/振荡模型的频率分析 | N × D |

默认选择：Sobol（最全面，SCI 论文标配）。

## 三、标准模板

### Sobol 敏感性分析
```python
import numpy as np
from SALib.sample import saltelli
from SALib.analyze import sobol

# 1. 定义问题
problem = {
    'num_vars': 4,
    'names': ['alpha', 'beta', 'gamma', 'delta'],
    'bounds': [[0.1, 10.0], [0.01, 1.0], [0.5, 5.0], [100, 1000]]
}

# 2. 生成样本（N 越大精度越高，建议 1024 或 2048）
param_values = saltelli.sample(problem, 1024, calc_second_order=True)

# 3. 运行模型（Y 是模型输出，shape = (N*(2D+2),)）
Y = np.array([your_model(row) for row in param_values])

# 4. 分析
Si = sobol.analyze(problem, Y, calc_second_order=True, print_to_console=True)

# 5. 输出关键结果
print("【敏感性分析结果 - Sobol 方法】")
print(f"   一阶灵敏度指数 S1: {dict(zip(problem['names'], Si['S1']))}")
print(f"   总阶灵敏度指数 ST: {dict(zip(problem['names'], Si['ST']))}")
print(f"   最关键参数: {problem['names'][np.argmax(Si['ST'])]}")
print(f"   参数交互作用最强的对: ...")
```

### Morris 快速筛选
```python
from SALib.sample import morris
from SALib.analyze import morris as morris_analyze

param_values = morris.sample(problem, 100, num_levels=4)
Y = np.array([your_model(row) for row in param_values])
Mi = morris_analyze.analyze(problem, param_values, Y, print_to_console=True)

# μ* 高 → 影响大；σ 高 → 非线性/交互强
print("【Morris 筛选结果】")
for name, mu_star, sigma in zip(problem['names'], Mi['mu_star'], Mi['sigma']):
    print(f"   {name}: μ*={mu_star:.4f}, σ={sigma:.4f}")
```

## 四、必绑图表

分析完成后必须生成 2 张图：

### 图 1：Sobol 指数图（分组柱状图）
```python
import matplotlib.pyplot as plt
plt.style.use(['science', 'nature', 'no-latex'])
plt.rcParams['font.sans-serif'] = ['SimHei', 'Microsoft YaHei', 'DejaVu Sans']

fig, ax = plt.subplots(figsize=(8.5/2.54, 6/2.54))  # cm → inches

x = np.arange(len(problem['names']))
width = 0.35
ax.bar(x - width/2, Si['S1'], width, label='一阶 S₁', color='#4DBBD5')
ax.bar(x + width/2, Si['ST'], width, label='总阶 Sₜ', color='#E64B35')
ax.set_xticks(x)
ax.set_xticklabels(problem['names'])
ax.set_ylabel('灵敏度指数')
ax.legend(frameon=False)
ax.spines['top'].set_visible(False)
ax.spines['right'].set_visible(False)
plt.savefig(f'figure_{fig_num}.png', dpi=600, bbox_inches='tight')
```

### 图 2：收敛曲线图（Sobol 指数 vs 样本量）
- X 轴：样本数量（逐步增加）
- Y 轴：每个参数的 ST 值
- 目的：证明样本量足够，指数已收敛

## 五、论文撰写规范

敏感性分析结果写入论文时必须包含：
1. **方法说明**：使用了 Sobol 全局敏感性分析（样本量 N=1024）
2. **结果描述**：参数 XX 的总阶灵敏度指数最高（ST=0.XX），是对输出影响最大的参数
3. **物理解释**：为什么这个参数最敏感？（结合模型物理意义）
4. **鲁棒性结论**：所有 ST < 0.05 的参数对输出影响可忽略，模型对这些参数稳健

## 六、常见错误避免

| ❌ 错误做法 | ✅ 正确做法 |
|-----------|-----------|
| 只改变一个参数（单因素法） | 同时改变所有参数（全局敏感性） |
| 样本量太少（N < 512） | N ≥ 1024 |
| 不输出置信区间 | 输出 S1_conf 和 ST_conf |
| 不做收敛性检验 | 画出收敛曲线证明样本量足够 |
| 不解释参数敏感性的物理原因 | 结合模型机制说明 |
