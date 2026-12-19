---
name: visualize
description: 生成符合 SCI/Nature 期刊标准的数学建模图表。触发词：图表、可视化、绑图、画图、plot、chart、figure
---

# 学术图表生成规范

## 零、知识库注入（每次生成前自行回顾）

### SciencePlots（替代所有手写 rcParams）
```python
# 一行替代 100 行 rcParams 配置
plt.style.use(['science', 'nature', 'no-latex'])
# no-latex 模式避免中文 LaTeX 乱码，字体回退到系统字体
```

可用期刊风格（组合使用）：
- `science` — 基础科学风格（必须）
- `nature` / `ieee` / `acs` / `aps` — 特定期刊风格
- `no-latex` — 中文/特殊字符场景（必须）
- `high-vis` — 高对比度色盲友好模式
- `grid` — 带网格线

### 色盲友好配色
```python
# 方案一：Nature 推荐色板（优先）
NATURE_COLORS = ['#E64B35', '#4DBBD5', '#00A087', '#3C5488', '#F39B7F', '#8491B4', '#91D1C2', '#DC0000']

# 方案二：Seaborn 色盲调色板
sns.set_palette('colorblind')
```

### adjustText — 标签自动避让
```python
from adjustText import adjust_text

texts = []
for x, y, label in zip(xs, ys, labels):
    texts.append(plt.text(x, y, label, fontsize=7))
adjust_text(texts, arrowprops=dict(arrowstyle='->', color='gray', lw=0.5))
```

## 一、绑定规范（每条都是硬性要求）

### 1.1 初始设置（每个脚本开头）
```python
import matplotlib.pyplot as plt
import seaborn as sns
import numpy as np

plt.style.use(['science', 'nature', 'no-latex'])
plt.rcParams['font.sans-serif'] = ['SimHei', 'Microsoft YaHei', 'DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False
```

### 1.2 画布尺寸
- 单栏图：8.5cm × 6cm
- 双栏图：17.8cm × 12cm
- 黄金比例：16:10

### 1.3 线条与标记（必须遵守）
- 主曲线线宽 1.5pt
- 网格/参考线线宽 0.5pt
- 标记大小 4-6pt
- 标记样式循环：○ △ □ ◇（至少用 2 种不同形状）
- 虚线只用 `'--'` 或 `':'`，禁止 `'-.'`（缩放后模糊）
- 同色系不同曲线用 `linestyle` 区分，确保黑白打印可辨认

### 1.4 边框与刻度
- 只保留左 + 下边框：`ax.spines['top'].set_visible(False); ax.spines['right'].set_visible(False)`
- 刻度标签字号 7pt
- 网格线只能一个方向（推荐仅 Y 轴）

## 二、防重叠规则（automated）

### 2.1 图例
- 优先外置右侧：`ax.legend(bbox_to_anchor=(1.02, 1), loc='upper left', frameon=False)`
- 内置时必需 `loc='best'`，且用 `framealpha=0.8` 半透明背景
- **图例不可遮挡任何数据点/曲线**

### 2.2 数据标签
- 优先用 `adjustText` 自动避让（不要手动设 `xytext` 偏移量）
- 标注字号 ≤ 7pt
- 箭头指向数据点，标注偏移 ≥ 5pt

### 2.3 刻度标签
- X 轴标签旋转 ≥ 30° 时，对齐方式 `ha='right'`
- 用 `MaxNLocator` 限制刻度数量，防止重叠

## 三、输出规格（出版质量）

### 3.1 保存命令
```python
plt.savefig('figure_N.png', dpi=600, bbox_inches='tight', pad_inches=0.1)
```
- 格式：PNG（位图，600dpi）或 SVG（矢量，可选）
- **禁止 JPG**（有损压缩导致文字模糊）

### 3.2 中文字体保障
- 系统自动注入 `SimHei` / `Microsoft YaHei` 配置
- 如果图表中文显示为方块，检查 `matplotlib.font_manager` 缓存

## 四、禁止事项（kill-list）

| 禁止 | 替代方案 |
|------|---------|
| 3D 图表（除非真 3D 数据） | 等高线图 / 热力图 |
| 饼图 | 水平条形图 |
| 四边完整边框 | 只保留左下 |
| 双向网格线 | 只用 Y 轴网格 |
| 图表内 `ax.set_title()` | 论文 caption 中写标题 |
| 彩虹/光谱配色 | Nature 色板 / 色盲友好 |
| 柱状图 + 误差棒作对比 | 箱线图 / 小提琴图 |
| 密集标注（30+ 标签） | Top-N + "其他" |
| `'-.'` 虚线 | `'--'` 或 `':'` |

## 五、数据特征输出（每条必须）

每个图表的绑图代码后，必须用 `print()` 输出该图的关键数据特征：
- 时间序列图：时间范围、起点/终点值、趋势方向、峰值/谷值
- 模型评估图：R² / MAE / RMSE / MAPE + 拟合质量判断
- 相关性热力图：最强正/负相关变量对及 r 值
- 特征重要性图：Top-5 特征及重要性数值
- 预测图：点预测值 + 95% 置信区间

## 六、质量检查清单

生成图表代码时确保：
- [ ] plt.style.use(['science', 'nature', 'no-latex']) 在代码中
- [ ] 中文字体已在 rcParams 中设置
- [ ] 标题为描述性（"风电功率预测误差分布"而非"折线图"）
- [ ] X/Y 轴有物理意义标签（含单位）
- [ ] 多曲线有完整图例
- [ ] 图例不遮挡数据
- [ ] 标签用 adjustText 避让
- [ ] dpi=600, bbox_inches='tight'
- [ ] 色盲友好配色
- [ ] print() 输出数据特征
