<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import service from '@/utils/request'
import { useTaskStore } from '@/stores/taskStore'
import { useNotify } from '@/composables/useNotify'
import { useConfirm } from '@/composables/useConfirm'

interface VersionSummary {
  id: string
  created_at: string
  trigger: string
  paper_chars: number
  code_chars: number
  figures: number
  quality_status: string
  quality_score: number
  total_tokens: number
  literature_count: number
}

const props = defineProps<{ taskId: string; taskStatus?: string }>()
const emit = defineEmits<{ restored: [] }>()

const taskStore = useTaskStore()
const notify = useNotify()
const { confirm } = useConfirm()

const versions = ref<VersionSummary[]>([])
const loading = ref(false)
const restoringId = ref<string | null>(null)

const stageNames: Record<string, string> = {
  analysis: '问题分析',
  modeling: '数学模型',
  coding: '求解代码',
  paper: '论文撰写',
}

const terminalStatuses = ['completed', 'failed', 'cancelled', 'paused']
const canRestore = computed(() => terminalStatuses.includes(props.taskStatus || ''))

const orderedVersions = computed(() => [...versions.value].reverse())

const triggerLabel = (trigger: string) => {
  if (!trigger || trigger === 'start') return '首次运行'
  if (trigger === 'resume') return '断点恢复'
  if (trigger === 'retry') return '重新生成'
  if (trigger.startsWith('regenerate:')) {
    const stage = trigger.split(':')[1] || ''
    return `重跑阶段：${stageNames[stage] || stage}`
  }
  if (trigger.startsWith('restore:')) return `还原自版本 ${trigger.split(':')[1] || ''}`
  return trigger
}

const formatTime = (value: string) => {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', { hour12: false })
}

const statusText = (status: string) => {
  if (status === 'passed') return '全部通过'
  if (status === 'needs_attention') return '待改进'
  if (status === 'not_evaluated') return '未评估'
  return status || '未评估'
}

const fetchVersions = async () => {
  loading.value = true
  try {
    const res = await service.get(`/api/v2/tasks/${props.taskId}/versions`)
    versions.value = res.data.versions || []
  } catch (e) {
    console.warn('加载版本历史失败:', e)
  } finally {
    loading.value = false
  }
}

const restoreVersion = async (version: VersionSummary) => {
  const ok = await confirm({
    title: '还原到此版本',
    description: `将把论文、代码、图表、质量报告、Token 用量和断点恢复到 ${formatTime(version.created_at)} 的版本。当前结果会被覆盖（但仍保留在版本历史中）。`,
    confirmText: '还原',
    variant: 'default',
  })
  if (!ok) return
  restoringId.value = version.id
  try {
    await taskStore.restoreVersion(props.taskId, version.id)
    notify.success('已还原版本', '任务结果已恢复到所选版本')
    await fetchVersions()
    emit('restored')
  } catch {
    notify.error('还原失败', '请确认任务当前不处于运行或等待审批状态')
  } finally {
    restoringId.value = null
  }
}

onMounted(fetchVersions)
watch(() => props.taskStatus, (status) => {
  if (status && terminalStatuses.includes(status)) fetchVersions()
})
</script>

<template>
  <div class="h-full overflow-y-auto p-6">
    <div class="max-w-3xl mx-auto">
      <div class="flex items-center justify-between mb-4">
        <h3 class="text-sm font-medium text-white">🗂️ 运行版本历史</h3>
        <button @click="fetchVersions" :disabled="loading"
          class="px-3 py-1.5 text-xs text-zinc-400 hover:text-white hover:bg-white/10 rounded-lg transition-colors">
          {{ loading ? '刷新中...' : '↻ 刷新' }}
        </button>
      </div>

      <div v-if="loading && versions.length === 0" class="text-center py-12 text-zinc-500 text-sm">加载中...</div>
      <div v-else-if="versions.length === 0" class="text-center py-12">
        <div class="text-4xl mb-3 opacity-30">🗂️</div>
        <p class="text-sm text-zinc-500">暂无版本快照</p>
        <p class="text-[10px] text-zinc-600 mt-1">任务成功生成一次结果后，会自动在这里保存快照</p>
      </div>

      <div v-else class="space-y-3">
        <div v-for="(version, index) in orderedVersions" :key="version.id"
          class="p-4 bg-zinc-900/50 border border-white/5 rounded-xl">
          <div class="flex items-center gap-2 mb-2">
            <span class="text-xs font-medium text-white">{{ formatTime(version.created_at) }}</span>
            <span class="text-[10px] px-2 py-0.5 rounded bg-white/5 text-zinc-400">{{ triggerLabel(version.trigger) }}</span>
            <span v-if="index === 0" class="text-[10px] px-2 py-0.5 rounded bg-green-900/30 text-green-400">当前版本</span>
            <span class="ml-auto text-[10px] font-mono text-zinc-600">#{{ version.id }}</span>
          </div>
          <div class="flex flex-wrap items-center gap-x-4 gap-y-1 text-[10px] text-zinc-500 mb-3">
            <span>论文 {{ version.paper_chars }} 字</span>
            <span>代码 {{ version.code_chars }} 字</span>
            <span>图表 {{ version.figures }} 张</span>
            <span>文献 {{ version.literature_count }} 篇</span>
            <span>质量 {{ version.quality_score }} 分 · {{ statusText(version.quality_status) }}</span>
            <span>🪙 {{ version.total_tokens }} tokens</span>
          </div>
          <button v-if="index !== 0" :disabled="!canRestore || restoringId === version.id"
            @click="restoreVersion(version)"
            class="px-3 py-1.5 text-xs bg-white/10 text-white rounded-lg hover:bg-white/20 transition-colors disabled:opacity-40 disabled:cursor-not-allowed">
            {{ restoringId === version.id ? '还原中...' : '↩ 还原到此版本' }}
          </button>
          <span v-else class="text-[10px] text-zinc-600">这是任务当前展示的结果</span>
          <span v-if="!canRestore && index !== 0" class="text-[10px] text-zinc-600 ml-2">任务运行/等待中不可还原</span>
        </div>
      </div>
    </div>
  </div>
</template>
