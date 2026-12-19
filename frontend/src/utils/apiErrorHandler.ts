/**
 * 统一的 API 错误处理工具。
 *
 * 用于替换项目中所有的空 catch {} 块，
 * 确保用户始终能看到错误提示。
 */

export interface ErrorHandlerOptions {
  /** 静默模式：仅 console.warn，不弹 Toast */
  silent?: boolean
  /** 失败时的回退值（用于 .catch() 链中返回默认值） */
  fallback?: unknown
}

/**
 * 处理 API 调用错误。
 *
 * @param error  捕获的异常对象
 * @param context  出错的上下文描述（如 "加载知识库列表"）
 * @param options  可选配置
 * @returns 如果设置了 fallback，返回它；否则返回 undefined
 */
export function handleApiError(
  error: unknown,
  context: string,
  options?: ErrorHandlerOptions,
): unknown {
  if (options?.silent) {
    console.warn(`[API 静默] ${context}:`, error)
    return options.fallback
  }

  // 提取错误信息
  const message =
    (error as any)?.response?.data?.message
    || (error as any)?.response?.data?.detail
    || (error as any)?.message
    || '未知错误'

  console.error(`[API 错误][${context}]`, message, error)

  // 动态导入 toast，避免循环依赖
  import('@/components/ui/toast/use-toast')
    .then(({ toast }) => {
      toast({
        title: `❌ ${context}`,
        description: typeof message === 'string' ? message : String(message),
        variant: 'destructive',
      })
    })
    .catch(() => {
      // toast 不可用时（极端情况），至少输出到控制台
      console.error(`[${context}] ${message}`)
    })

  return options?.fallback
}

/**
 * 适用于 Pinia store 中操作的错误处理。
 * 自动设置 error ref 的值。
 */
export function handleStoreError(
  error: unknown,
  context: string,
  errorRef?: { value: string | null },
): void {
  const message =
    (error as any)?.response?.data?.message
    || (error as any)?.message
    || '操作失败'

  console.error(`[Store 错误][${context}]`, message, error)

  if (errorRef) {
    errorRef.value = typeof message === 'string' ? message : String(message)
  }

  import('@/components/ui/toast/use-toast')
    .then(({ toast }) => {
      toast({
        title: `❌ ${context}`,
        description: typeof message === 'string' ? message : String(message),
        variant: 'destructive',
      })
    })
    .catch(() => {
      console.error(`[${context}] ${message}`)
    })
}
