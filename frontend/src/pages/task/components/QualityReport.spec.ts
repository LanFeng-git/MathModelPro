import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import type { QualityReport as QualityReportData } from '@/types/quality'
import QualityReport from './QualityReport.vue'

const baseReport: QualityReportData = {
  status: 'needs_attention',
  mode: 'full',
  overall_score: 82.5,
  retries: 2,
  stages: [
    {
      phase: 'paper',
      score: 70,
      passed: true,
      attempts: 1,
      summary: '论文评估: 70/100 通过',
      issues: [],
      suggestions: [],
      retry_tokens: 1234,
      history: [
        {
          attempt: 0,
          score: 50,
          passed: false,
          issues: [
            {
              severity: 'error',
              category: '完整性',
              message: '缺少摘要',
              suggestion: '请补充摘要',
            },
          ],
          tokens: 0,
        },
        { attempt: 1, score: 70, passed: true, issues: [], tokens: 1234 },
      ],
    },
    {
      phase: 'formula_consistency',
      score: 60,
      passed: false,
      attempts: 0,
      summary: '公式存在量纲问题',
      issues: [
        {
          severity: 'error',
          category: '公式自洽-量纲',
          message: '目标函数两边量纲不一致',
          suggestion: '统一量纲',
        },
      ],
      suggestions: [],
      history: [],
      retry_tokens: 0,
    },
    {
      phase: 'code_paper_consistency',
      score: 100,
      passed: true,
      attempts: 0,
      summary: '代码与论文一致',
      issues: [],
      suggestions: [],
    },
  ],
  checked_at: '2026-12-19T22:30:00',
}

describe('QualityReport.vue', () => {
  it('renders empty state when there is no report', () => {
    const wrapper = mount(QualityReport, { props: { report: null } })
    expect(wrapper.text()).toContain('暂无质量报告')
    expect(wrapper.findAll('button')).toHaveLength(0)
  })

  it('renders overall score, stage labels, retry history and token cost', () => {
    const wrapper = mount(QualityReport, {
      props: { report: baseReport, taskStatus: 'completed' },
    })
    const text = wrapper.text()
    expect(text).toContain('82.5')
    expect(text).toContain('论文撰写')
    expect(text).toContain('公式自洽性')
    expect(text).toContain('代码-论文一致性')
    expect(text).toContain('自动反馈修复 1 次')
    expect(text).toContain('额外消耗 1234 tokens')
    expect(text).toContain('首次评估')
    expect(text).toContain('第 1 次修复后')
    expect(text).toContain('+1234 tokens')
    expect(text).toContain('目标函数两边量纲不一致')
    expect(text).toContain('统一量纲')
  })

  it('only shows regenerate buttons for main stages in terminal states', async () => {
    const wrapper = mount(QualityReport, {
      props: { report: baseReport, taskStatus: 'running' },
    })
    expect(wrapper.findAll('button')).toHaveLength(0)

    await wrapper.setProps({ taskStatus: 'completed' })
    const buttons = wrapper.findAll('button')
    expect(buttons).toHaveLength(1)
    expect(buttons[0].text()).toContain('重跑此阶段及后续')

    await buttons[0].trigger('click')
    expect(wrapper.emitted('regenerate')?.[0]).toEqual(['paper'])
  })

  it('shows buttons for paused/failed tasks but not for pending/waiting', async () => {
    const wrapper = mount(QualityReport, {
      props: { report: baseReport, taskStatus: 'failed' },
    })
    expect(wrapper.findAll('button')).toHaveLength(1)

    await wrapper.setProps({ taskStatus: 'paused' })
    expect(wrapper.findAll('button')).toHaveLength(1)

    await wrapper.setProps({ taskStatus: 'waiting' })
    expect(wrapper.findAll('button')).toHaveLength(0)

    await wrapper.setProps({ taskStatus: 'pending' })
    expect(wrapper.findAll('button')).toHaveLength(0)
  })
})
