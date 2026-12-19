/** V2 质量门禁报告类型（与后端 quality_gate.build_report 对齐） */

export interface QualityIssue {
  severity: 'error' | 'warning' | 'info' | string
  category?: string
  message: string
  suggestion?: string
}

export interface QualityHistoryEntry {
  attempt: number
  score: number
  passed: boolean
  issues: QualityIssue[]
  tokens: number
}

export interface QualityStage {
  phase: 'analysis' | 'modeling' | 'coding' | 'paper' | string
  score: number
  passed: boolean
  attempts: number
  issues: QualityIssue[]
  suggestions: string[]
  summary: string
  history?: QualityHistoryEntry[]
  retry_tokens?: number
}

export interface QualityReport {
  status: 'passed' | 'needs_attention' | 'not_evaluated' | string
  mode: 'full' | 'shadow' | 'off' | string
  overall_score: number
  retries: number
  stages: QualityStage[]
  checked_at?: string
}
