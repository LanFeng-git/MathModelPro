<script setup lang="ts">
import { computed } from 'vue'
import type { QualityReport } from '@/types/quality'

const props = defineProps<{ report?: QualityReport | null; taskStatus?: string }>()
const emit = defineEmits<{ regenerate: [phase: string] }>()

const regenerableStatuses = ['completed', 'failed', 'cancelled', 'paused']
const canRegenerate = (phase: string) =>
  ['analysis', 'modeling', 'coding', 'paper'].includes(phase)
  && regenerableStatuses.includes(props.taskStatus || '')

const phaseLabels: Record<string, string> = {
  analysis: '问题分析',
  modeling: '数学模型',
  coding: '代码实现',
  paper: '论文撰写',
  code_paper_consistency: '代码-论文一致性',
  formula_consistency: '公式自洽性',
}

const phaseIcons: Record<string, string> = {
  analysis: '🧭',
  modeling: '📐',
  coding: '💻',
  paper: '📄',
  code_paper_consistency: '🔍',
  formula_consistency: '🧮',
}

const modeLabels: Record<string, string> = {
  full: '全量门禁 · 未通过自动修复',
  shadow: '影子评估 · 仅记录不重试',
  off: '质量门禁已关闭',
}

const severityIcons: Record<string, string> = {
  error: '❌',
  warning: '⚠️',
  info: 'ℹ️',
}

const severityClasses: Record<string, string> = {
  error: 'border-red-500/20 bg-red-950/20',
  warning: 'border-yellow-500/20 bg-yellow-950/20',
  info: 'border-blue-500/20 bg-blue-950/20',
}

const stages = computed(() => props.report?.stages ?? [])
const hasReport = computed(() => stages.value.length > 0)

const overallColor = computed(() => {
  const score = props.report?.overall_score ?? 0
  if (score >= 85) return 'text-green-400'
  if (score >= 60) return 'text-yellow-400'
  return 'text-red-400'
})

const statusText = computed(() => {
  if (!props.report || !hasReport.value) return '暂无质量报告'
  return props.report.status === 'passed' ? '全部阶段通过' : '存在待改进项'
})

const statusClass = computed(() => {
  if (!hasReport.value) return 'bg-zinc-800 text-zinc-400'
  return props.report?.status === 'passed'
    ? 'bg-green-900/30 text-green-400'
    : 'bg-yellow-900/30 text-yellow-400'
})

const scoreColor = (score: number) => {
  if (score >= 85) return 'text-green-400'
  if (score >= 60) return 'text-yellow-400'
  return 'text-red-400'
}

const formatTime = (value?: string) => {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', { hour12: false })
}
</script>

<template>
  <div class="h-full overflow-y-auto p-6">
    <div class="max-w-3xl mx-auto">
      <!-- 暂无报告 -->
      <div v-if="!hasReport" class="text-center py-12">
        <div class="text-4xl mb-3 opacity-30">🛡️</div>
        <p class="text-sm text-zinc-500">暂无质量报告</p>
        <p class="text-[10px] text-zinc-600 mt-1">
          任务运行时会对分析、建模、代码、论文四个阶段自动评估；完成后在此展示结果
        </p>
      </div>

      <template v-else>
        <!-- 总览 -->
        <div class="p-5 bg-zinc-900/50 border border-white/5 rounded-xl mb-4">
          <div class="flex items-center justify-between mb-3">
            <div>
              <h3 class="text-sm font-medium text-white">阶段质量报告</h3>
              <p class="text-[10px] text-zinc-500 mt-1">
                {{ modeLabels[report?.mode || ''] || report?.mode || '质量门禁' }}
                <span v-if="report?.checked_at"> · {{ formatTime(report.checked_at) }}</span>
              </p>
            </div>
            <span :class="['text-[10px] px-2 py-0.5 rounded', statusClass]">{{ statusText }}</span>
          </div>
          <div class="flex items-end gap-4">
            <div>
              <span :class="['text-4xl font-bold', overallColor]">{{ report?.overall_score ?? 0 }}</span>
              <span class="text-xs text-zinc-500 ml-1">/ 100 综合得分</span>
            </div>
            <div class="text-[11px] text-zinc-500 pb-1">
              自动修复 {{ report?.retries ?? 0 }} 次 · 共 {{ stages.length }} 个阶段
            </div>
          </div>
        </div>

        <!-- 阶段卡片 -->
        <div v-for="stage in stages" :key="stage.phase"
          class="p-4 bg-zinc-900/40 border border-white/5 rounded-xl mb-3">
          <div class="flex items-center gap-2 mb-2">
            <span>{{ phaseIcons[stage.phase] || '•' }}</span>
            <span class="text-sm font-medium text-white">{{ phaseLabels[stage.phase] || stage.phase }}</span>
            <span :class="['text-[10px] px-2 py-0.5 rounded', stage.passed ? 'bg-green-900/30 text-green-400' : 'bg-yellow-900/30 text-yellow-400']">
              {{ stage.passed ? '通过' : '待改进' }}
            </span>
            <button v-if="canRegenerate(stage.phase)" @click="emit('regenerate', stage.phase)"
              class="text-[10px] px-2 py-0.5 rounded bg-white/5 text-zinc-400 hover:text-white hover:bg-white/10 transition-colors">
              ↻ 重跑此阶段及后续
            </button>
            <span class="ml-auto text-sm font-semibold" :class="scoreColor(stage.score)">{{ stage.score }} 分</span>
          </div>
          <p class="text-[11px] text-zinc-400 mb-2">{{ stage.summary }}</p>
          <p v-if="stage.attempts > 0" class="text-[10px] text-blue-400 mb-2">
            🔁 自动反馈修复 {{ stage.attempts }} 次
            <span v-if="stage.retry_tokens" class="text-zinc-500"> · 额外消耗 {{ stage.retry_tokens }} tokens</span>
          </p>
          <div v-if="stage.history && stage.history.length > 1" class="mb-2 space-y-1">
            <div v-for="(entry, i) in stage.history" :key="i" class="flex items-center gap-2 text-[10px] text-zinc-500">
              <span>{{ entry.attempt === 0 ? '首次评估' : `第 ${entry.attempt} 次修复后` }}</span>
              <span :class="entry.passed ? 'text-green-400' : 'text-yellow-400'">
                {{ entry.score }} 分 · {{ entry.passed ? '通过' : '未通过' }}
              </span>
              <span v-if="entry.tokens">+{{ entry.tokens }} tokens</span>
            </div>
          </div>

          <div v-if="stage.issues?.length" class="space-y-1.5">
            <div v-for="(issue, i) in stage.issues" :key="i"
              :class="['p-2.5 rounded-lg border text-[11px]', severityClasses[issue.severity] || 'border-white/5 bg-zinc-900/30']">
              <div class="flex items-start gap-2">
                <span class="shrink-0">{{ severityIcons[issue.severity] || '•' }}</span>
                <div class="flex-1">
                  <p class="text-zinc-300">{{ issue.message }}</p>
                  <p v-if="issue.suggestion" class="text-[10px] text-zinc-500 mt-1">💡 {{ issue.suggestion }}</p>
                </div>
                <span v-if="issue.category" class="text-[9px] text-zinc-600 shrink-0">{{ issue.category }}</span>
              </div>
            </div>
          </div>

          <ul v-if="stage.suggestions?.length" class="mt-2 space-y-1">
            <li v-for="(tip, i) in stage.suggestions" :key="i" class="text-[10px] text-zinc-500">💡 {{ tip }}</li>
          </ul>
        </div>
      </template>
    </div>
  </div>
</template>
