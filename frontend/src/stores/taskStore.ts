import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import service from '@/utils/request'
import { TaskWebSocket } from '@/utils/websocket'
import { handleApiError } from '@/utils/apiErrorHandler'
import type { QualityReport } from '@/types/quality'

export interface Task {
  id: string
  name: string
  description?: string
  status: 'pending' | 'running' | 'waiting' | 'paused' | 'completed' | 'failed' | 'cancelled'
  language: string
  template_id?: string
  progress: {
    analysis: number
    modeling: number
    coding: number
    paper: number
    overall: number
  }
  agent_status: {
    coordinator: string
    modeler: string
    coder: string
    writer: string
    system?: string  // 系统状态标记（如 real_llm_mode）
  }
  token_usage: Record<string, number>
  tags: string[]
  is_favorite: string
  created_at: string
  updated_at: string
  started_at?: string
  completed_at?: string
  // 详情字段
  problem_text?: string
  problem_pdf_path?: string
  data_files?: any[]
  output_dir?: string
  paper_path?: string
  paper_content?: string
  typst_source?: string
  code?: string
  matlab_code?: string
  figures?: string[]
  literature?: any[]
  notes?: string
  hil_enabled?: boolean
  hil_stages?: string[]
  quality_report?: QualityReport
  checkpoint?: {
    completed_stages?: string[]
    artifacts?: Record<string, unknown>
    quality_records?: unknown[]
  }
}

const API_BASE = '/api/v1'
const V2_API_BASE = '/api/v2'  // 新架构端点

export const useTaskStore = defineStore('task', () => {
  const tasks = ref<Task[]>([])
  const currentTask = ref<Task | null>(null)
  const loading = ref(false)
  const error = ref<string | null>(null)

  // WebSocket 连接（带自动重连）
  let ws: TaskWebSocket | null = null
  const wsCallbacks: Map<string, (data: any) => void> = new Map()

  // 获取任务列表
  const fetchTasks = async () => {
    loading.value = true
    error.value = null
    try {
      const response = await service.get(`${V2_API_BASE}/tasks`)
      tasks.value = response.data.tasks
    } catch (e: any) {
      error.value = e.message
      console.error('Failed to fetch tasks:', e)
    } finally {
      loading.value = false
    }
  }

  // 获取任务详情
  const fetchTask = async (taskId: string) => {
    loading.value = true
    error.value = null
    try {
      const response = await service.get(`${V2_API_BASE}/tasks/${taskId}`)
      currentTask.value = response.data

      // 更新列表中的任务
      const index = tasks.value.findIndex(t => t.id === taskId)
      if (index !== -1) {
        tasks.value[index] = response.data
      }
    } catch (e: any) {
      const status = e?.response?.status
      if (status === 404) {
        // 任务不存在 — 清理无效的 localStorage 记录
        console.warn(`任务 ${taskId} 不存在，已从列表中移除`)
        tasks.value = tasks.value.filter(t => t.id !== taskId)
        if (currentTask.value?.id === taskId) {
          currentTask.value = null
        }
        // 同步清理 taskChat store 中的无效 ID
        window.localStorage.removeItem('currentTaskId')
        stopPolling()
        error.value = `任务 ${taskId} 已被删除或不存在`
      } else {
        error.value = e.message
        console.error('获取任务失败:', e)
      }
    } finally {
      loading.value = false
    }
  }

  // 创建任务（支持文件上传）
  const createTask = async (data: any, files?: File[]): Promise<string> => {
    loading.value = true
    error.value = null
    try {
      let response: any

      if (files && files.length > 0) {
        // 有附件 → 使用 V1 multipart/form-data 端点（保存文件 + 提取文本 + 自动启动）
        const formData = new FormData()
        formData.append('name', data.name || '')
        formData.append('description', data.description || '')
        formData.append('problem_text', data.problem_text || '')
        formData.append('language', data.language || 'python')
        formData.append('template_id', data.template_id || 'cumcm')
        formData.append('notes', data.notes || '')
        formData.append('hil_enabled', data.hil_enabled ? 'true' : 'false')
        formData.append('hil_stages', (data.hil_stages || []).join(','))
        for (const file of files) {
          formData.append('files', file)
        }
        response = await service.post(`${V2_API_BASE}/tasks/upload`, formData, {
          headers: { 'Content-Type': 'multipart/form-data' },
          timeout: 60000,
        })
      } else {
        // 无附件 → 使用 V2 JSON 端点（纯文本任务）
        response = await service.post(`${V2_API_BASE}/tasks`, {
          name: data.name || '',
          description: data.description || '',
          problem_text: data.problem_text || '',
          language: data.language || 'python',
          template_id: data.template_id || 'cumcm',
          notes: data.notes || '',
          hil_enabled: data.hil_enabled || false,
          hil_stages: data.hil_stages || [],
        }, { timeout: 60000 })
      }

      const newTask = response.data
      tasks.value.unshift(newTask)
      return newTask.id
    } catch (e: any) {
      error.value = e.message
      console.error('Failed to create task:', e)
      throw e
    } finally {
      loading.value = false
    }
  }

  // 更新任务
  const updateTask = async (taskId: string, data: any) => {
    loading.value = true
    error.value = null
    try {
      const response = await service.put(`${V2_API_BASE}/tasks/${taskId}`, data)
      const updatedTask = response.data
      
      // 更新列表
      const index = tasks.value.findIndex(t => t.id === taskId)
      if (index !== -1) {
        tasks.value[index] = updatedTask
      }
      
      // 更新当前任务
      if (currentTask.value?.id === taskId) {
        currentTask.value = { ...currentTask.value, ...updatedTask }
      }
    } catch (e: any) {
      error.value = e.message
      console.error('Failed to update task:', e)
      throw e
    } finally {
      loading.value = false
    }
  }

  // 删除任务
  const deleteTask = async (taskId: string) => {
    loading.value = true
    error.value = null
    try {
      await service.delete(`${V2_API_BASE}/tasks/${taskId}`)
      tasks.value = tasks.value.filter(t => t.id !== taskId)
      
      if (currentTask.value?.id === taskId) {
        currentTask.value = null
      }
    } catch (e: any) {
      error.value = e.message
      console.error('Failed to delete task:', e)
      throw e
    } finally {
      loading.value = false
    }
  }

  // 开始任务
  const startTask = async (taskId: string) => {
    try {
      await service.post(`${V2_API_BASE}/tasks/${taskId}/start`)
      await fetchTask(taskId)
    } catch (e: any) {
      console.error('Failed to start task:', e)
      throw e
    }
  }

  // 暂停任务
  const pauseTask = async (taskId: string) => {
    try {
      await service.post(`${V2_API_BASE}/tasks/${taskId}/pause`)
      await fetchTask(taskId)
    } catch (e: any) {
      console.error('Failed to pause task:', e)
      throw e
    }
  }

  // 恢复任务
  const resumeTask = async (taskId: string) => {
    try {
      await service.post(`${V2_API_BASE}/tasks/${taskId}/resume`)
      await fetchTask(taskId)
    } catch (e: any) {
      console.error('Failed to resume task:', e)
      throw e
    }
  }

  // 取消任务
  const cancelTask = async (taskId: string) => {
    try {
      await service.post(`${V2_API_BASE}/tasks/${taskId}/cancel`)
      await fetchTask(taskId)
    } catch (e: any) {
      console.error('Failed to cancel task:', e)
      throw e
    }
  }

  // 重试任务
  const retryTask = async (taskId: string) => {
    try {
      await service.post(`${V2_API_BASE}/tasks/${taskId}/retry`)
      await fetchTask(taskId)
    } catch (e: any) {
      console.error('Failed to retry task:', e)
      throw e
    }
  }

  // 保留前置产物，从指定阶段重新生成
  const regenerateFromStage = async (taskId: string, stage: string, feedback = '') => {
    try {
      await service.post(`${V2_API_BASE}/tasks/${taskId}/stages/${stage}/regenerate`, { feedback })
      await fetchTask(taskId)
    } catch (e: any) {
      console.error('Failed to regenerate stage:', e)
      throw e
    }
  }

  // 还原历史版本
  const restoreVersion = async (taskId: string, versionId: string) => {
    try {
      await service.post(`${V2_API_BASE}/tasks/${taskId}/versions/${versionId}/restore`)
      await fetchTask(taskId)
    } catch (e: any) {
      console.error('Failed to restore version:', e)
      throw e
    }
  }

  // 导出任务
  const exportTask = async (taskId: string) => {
    try {
      const response = await service.post(`${V2_API_BASE}/tasks/${taskId}/export`, null, {
        responseType: 'blob'
      })
      
      // 下载文件
      const url = URL.createObjectURL(response.data)
      const a = document.createElement('a')
      a.href = url
      a.download = `task_${taskId}.zip`
      a.click()
      URL.revokeObjectURL(url)
    } catch (e: any) {
      console.error('Failed to export task:', e)
      throw e
    }
  }

  // 导出论文为 Word (.docx)
  const exportDocx = async (taskId: string, taskName?: string) => {
    try {
      const response = await service.post(`${V2_API_BASE}/tasks/${taskId}/export/docx`, null, {
        responseType: 'blob'
      })
      const url = URL.createObjectURL(response.data)
      const a = document.createElement('a')
      a.href = url
      a.download = `${taskName || '论文'}.docx`
      a.click()
      URL.revokeObjectURL(url)
    } catch (e: any) {
      console.error('Failed to export docx:', e)
      throw e
    }
  }

  // 获取论文预览
  const fetchPaperPreview = async (taskId: string) => {
    try {
      const response = await service.get(`${V2_API_BASE}/preview/${taskId}/paper/content`)
      const index = tasks.value.findIndex(t => t.id === taskId)
      if (index !== -1) {
        tasks.value[index].paper_content = response.data.content
      }
    } catch (e) {
      console.error('Failed to fetch paper preview:', e)
    }
  }

  // 更新论文内容
  const updatePaperContent = async (taskId: string, content: string) => {
    try {
      await service.put(`${V2_API_BASE}/preview/${taskId}/paper/content`, { content })
      const index = tasks.value.findIndex(t => t.id === taskId)
      if (index !== -1) {
        tasks.value[index].paper_content = content
      }
    } catch (e) {
      console.error('Failed to update paper content:', e)
      throw e
    }
  }

  // 获取代码
  const fetchCode = async (taskId: string) => {
    try {
      const response = await service.get(`${V2_API_BASE}/preview/${taskId}/code`)
      const index = tasks.value.findIndex(t => t.id === taskId)
      if (index !== -1) {
        if (response.data.language === 'matlab') {
          tasks.value[index].matlab_code = response.data.content
        } else {
          tasks.value[index].code = response.data.content
        }
      }
    } catch (e) {
      console.error('Failed to fetch code:', e)
    }
  }

  // 更新代码
  const updateCode = async (taskId: string, content: string, language: string) => {
    try {
      await service.put(`${V2_API_BASE}/preview/${taskId}/code`, { content, language })
      const index = tasks.value.findIndex(t => t.id === taskId)
      if (index !== -1) {
        if (language === 'matlab') {
          tasks.value[index].matlab_code = content
        } else {
          tasks.value[index].code = content
        }
      }
    } catch (e) {
      console.error('Failed to update code:', e)
      throw e
    }
  }

  // 运行代码
  const runCode = async (taskId: string, language: string) => {
    try {
      const response = await service.post(`${V2_API_BASE}/preview/${taskId}/code/run`, { language })
      return response.data
    } catch (e) {
      console.error('Failed to run code:', e)
      throw e
    }
  }

  // 获取图表列表
  const fetchFigures = async (taskId: string) => {
    try {
      const response = await service.get(`${V2_API_BASE}/preview/${taskId}/figures`)
      const index = tasks.value.findIndex(t => t.id === taskId)
      if (index !== -1) {
        tasks.value[index].figures = response.data.figures.map((f: any) => f.name)
      }
    } catch (e) {
      console.error('Failed to fetch figures:', e)
    }
  }

  // 导出图表
  const exportFigure = async (taskId: string, filename: string, format: string) => {
    try {
      const response = await service.post(`${V2_API_BASE}/preview/${taskId}/figures/${filename}/export`, { format }, {
        responseType: 'blob'
      })
      
      const url = URL.createObjectURL(response.data)
      const a = document.createElement('a')
      a.href = url
      a.download = `${filename.split('.')[0]}.${format}`
      a.click()
      URL.revokeObjectURL(url)
    } catch (e) {
      console.error('Failed to export figure:', e)
      throw e
    }
  }

  // 导出所有图表
  const exportAllFigures = async (taskId: string) => {
    try {
      const response = await service.post(`${V2_API_BASE}/tasks/${taskId}/export`, { type: 'figures' }, {
        responseType: 'blob'
      })
      
      const url = URL.createObjectURL(response.data)
      const a = document.createElement('a')
      a.href = url
      a.download = `figures_${taskId}.zip`
      a.click()
      URL.revokeObjectURL(url)
    } catch (e) {
      console.error('Failed to export all figures:', e)
      throw e
    }
  }

  // WebSocket 连接（带自动重连 + 连接状态跟踪）
  const wsConnectionStatus = ref<'connecting' | 'connected' | 'disconnected' | 'reconnecting'>('disconnected')

  // HTTP 轮询降级（当 WebSocket 断开时自动切换）
  let pollingTimer: ReturnType<typeof setInterval> | null = null
  const isPolling = ref(false)

  let pollFailCount = 0
  const MAX_POLL_FAILS = 5

  const startPolling = (taskId: string) => {
    if (pollingTimer) return

    // 防止轮询不存在的任务
    const taskExists = tasks.value.some(t => t.id === taskId)
    if (!taskExists) {
      console.warn(`[轮询] 任务 ${taskId} 不在列表中，跳过轮询`)
      return
    }

    isPolling.value = true
    pollFailCount = 0
    pollingTimer = setInterval(async () => {
      try {
        const response = await service.get(`${V2_API_BASE}/tasks/${taskId}`)
        const updatedTask = response.data
        // 成功后重置失败计数
        pollFailCount = 0
        if (updatedTask) {
          const index = tasks.value.findIndex(t => t.id === taskId)
          if (index !== -1) {
            tasks.value[index] = { ...tasks.value[index], ...updatedTask }
          }
          // 任务已结束，停止轮询
          if (updatedTask.status === 'completed' || updatedTask.status === 'failed' || updatedTask.status === 'cancelled') {
            stopPolling()
          }
        }
      } catch (e: any) {
        // 404 立即停止（任务已被删除）
        if (e?.response?.status === 404) {
          console.warn(`[轮询] 任务 ${taskId} 不存在，停止轮询`)
          tasks.value = tasks.value.filter(t => t.id !== taskId)
          stopPolling()
          return
        }
        pollFailCount++
        console.warn(`[轮询] 第 ${pollFailCount} 次失败 (taskId=${taskId}):`, e)
        // 连续失败 5 次后通知用户并停止轮询
        if (pollFailCount >= MAX_POLL_FAILS) {
          handleApiError(e, '任务状态轮询异常（将在 30s 后恢复）')
          stopPolling()
          // 30 秒后尝试恢复轮询
          setTimeout(() => {
            if (pollingTimer === null) {
              console.info('[轮询] 尝试恢复轮询...')
              pollFailCount = 0
              startPolling(taskId)
            }
          }, 30000)
        }
      }
    }, 3000)
  }

  const stopPolling = () => {
    if (pollingTimer) {
      clearInterval(pollingTimer)
      pollingTimer = null
    }
    isPolling.value = false
  }

  const connectWebSocket = (taskId: string, callback: (data: any) => void) => {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const wsUrl = `${protocol}//${window.location.host}${V2_API_BASE}/ws/progress/${taskId}`

    // 使用带重连的 TaskWebSocket
    ws = new TaskWebSocket(
      wsUrl,
      (data: any) => {
        // 更新任务进度（从 WebSocket 推送的进度消息）
        if (data.type === 'progress') {
          const index = tasks.value.findIndex(t => t.id === taskId)
          if (index !== -1) {
            // 合并各阶段进度 + 整体进度
            const phases = data.data?.phases || {}
            tasks.value[index].progress = {
              ...tasks.value[index].progress,
              analysis: phases.analysis ?? tasks.value[index].progress.analysis,
              modeling: phases.modeling ?? tasks.value[index].progress.modeling,
              coding: phases.coding ?? tasks.value[index].progress.coding,
              paper: phases.paper ?? tasks.value[index].progress.paper,
              overall: data.data?.overall_progress ?? tasks.value[index].progress.overall,
            }
            tasks.value[index].agent_status = data.data?.agents
              ? { ...tasks.value[index].agent_status, ...data.data.agents }
              : tasks.value[index].agent_status
            }
        }
        if (data.type === 'status' && data.data?.status) {
          const nextStatus = data.data.status
          const index = tasks.value.findIndex(t => t.id === taskId)
          if (index !== -1) {
            tasks.value[index] = { ...tasks.value[index], status: nextStatus }
          }
          if (currentTask.value?.id === taskId) {
            currentTask.value = { ...currentTask.value, status: nextStatus }
          }
          // 终态/等待审批时拉取一次完整任务，同步 agent_status、质量报告、产物等
          if (['completed', 'failed', 'cancelled', 'paused', 'waiting'].includes(nextStatus)) {
            void fetchTask(taskId)
          }
        }
        callback(data)
      },
      (status) => {
        wsConnectionStatus.value = status
        // WebSocket 断开时启动 HTTP 轮询降级
        if (status === 'disconnected' || status === 'reconnecting') {
          startPolling(taskId)
        } else if (status === 'connected') {
          stopPolling()
        }
      }
    )

    ws.connect()
    wsCallbacks.set(taskId, callback)
  }

  // 断开 WebSocket
  const disconnectWebSocket = (taskId: string) => {
    ws?.close()
    ws = null
    wsCallbacks.delete(taskId)
    stopPolling()
  }

  // 获取任务（带缓存）
  const getTaskById = (taskId: string) => {
    return tasks.value.find(t => t.id === taskId) || null
  }

  return {
    // 状态
    tasks,
    currentTask,
    loading,
    error,
    
    // 方法
    fetchTasks,
    fetchTask,
    createTask,
    updateTask,
    deleteTask,
    startTask,
    pauseTask,
    resumeTask,
    cancelTask,
    retryTask,
    regenerateFromStage,
    restoreVersion,
    exportTask,
    exportDocx,

    // 论文
    fetchPaperPreview,
    updatePaperContent,
    
    // 代码
    fetchCode,
    updateCode,
    runCode,
    
    // 图表
    fetchFigures,
    exportFigure,
    exportAllFigures,
    
    // WebSocket
    wsConnectionStatus,
    connectWebSocket,
    disconnectWebSocket,

    // 工具
    getTaskById
  }
})
