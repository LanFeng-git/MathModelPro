import service from '@/utils/request'

/** API 配置状态 */
export interface ApiConfigStatus {
  configured: boolean
  agents: {
    coordinator: boolean
    modeler: boolean
    coder: boolean
    writer: boolean
  }
  message: string
}

/** 检查 API 是否已配置（识别脱敏 Key） */
export async function checkApiConfig(): Promise<ApiConfigStatus> {
  try {
    const res = await service.get('/api/v2/settings')
    const api = res.data?.api

    if (!api) {
      return {
        configured: false,
        agents: { coordinator: false, modeler: false, coder: false, writer: false },
        message: '未找到 API 配置'
      }
    }

    // 识别有效 Key：
    //   - 脱敏 Key（如 sk-c****71b6）→ 后端已有真实 Key，应视为已配置
    //   - 明文 Key（如 sk-abc123...）→ 直接有效
    //   - 空字符串 → 未配置
    const isRealKey = (key: string) => {
      if (!key || key.length === 0) return false
      // 脱敏 Key 格式：sk-前缀 + **** + 后缀（4+ 字符剩余），表明后端存储了真实 Key
      if (key.includes('****')) return key.length > 8
      // 明文 Key：长度足够即可
      return key.length >= 8
    }

    const agents = {
      coordinator: isRealKey(api.coordinator?.apiKey),
      modeler: isRealKey(api.modeler?.apiKey),
      coder: isRealKey(api.coder?.apiKey),
      writer: isRealKey(api.writer?.apiKey)
    }

    const configuredCount = Object.values(agents).filter(Boolean).length
    const configured = configuredCount > 0

    return {
      configured,
      agents,
      message: configured
        ? `已配置 ${configuredCount}/4 个 Agent`
        : '请先配置至少一个 Agent 的 API Key（当前 Key 无效或未配置）'
    }
  } catch {
    return {
      configured: false,
      agents: { coordinator: false, modeler: false, coder: false, writer: false },
      message: '无法连接后端服务'
    }
  }
}
