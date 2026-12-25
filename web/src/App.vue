<template>
  <div class="app-shell">
    <header class="topbar">
      <div class="brand">
        <div class="logo">AC</div>
        <div>
          <h1>跨境电商售后工单辅助 Agent</h1>
          <p class="subtitle">RAG 混合检索 · Function Calling · LangGraph 人审工作流 · ACL 权限隔离</p>
        </div>
      </div>
      <div v-if="token" class="user-bar">
        <span class="mode-badge" :class="{ live: mode === 'live' }">{{ mode === 'live' ? '真实模型模式' : '本地模拟模式（0 API 消耗）' }}</span>
        <span class="user-chip">{{ currentUserText }}</span>
        <select v-model="selectedSwitchUser" @change="switchDemoUser" class="user-select" title="切换演示账号测试权限">
          <option value="">切换演示账号…</option>
          <option value="alice">alice（客服 · 可发起）</option>
          <option value="boss">boss（主管 · 可审批）</option>
          <option value="bob">bob（另一客服 · 测隔离）</option>
          <option value="fin_mgr">fin_mgr（财务 · 看底价）</option>
        </select>
        <button class="btn ghost" @click="logout">退出</button>
      </div>
    </header>

    <!-- 登录页 -->
    <main v-if="!token" class="login-wrap">
      <div class="login-card">
        <h2>登录售后工单辅助工作台</h2>
        <p class="muted">本系统身份由服务端 JWT 验证，权限与角色不可由前端伪造。点击以下演示账号一键体验不同权限视角：</p>
        <div class="demo-accounts">
          <button v-for="acc in demoAccounts" :key="acc.username" class="account-btn" :disabled="loggingIn" @click="quickLogin(acc)">
            <strong>{{ acc.label }}</strong>
            <span>{{ acc.desc }}</span>
          </button>
        </div>
        <div class="manual-login">
          <input v-model="loginForm.username" placeholder="账号（如 alice）" />
          <input v-model="loginForm.password" type="password" placeholder="密码" @keyup.enter="manualLogin" />
          <button class="btn primary" :disabled="loggingIn" @click="manualLogin">登录</button>
        </div>
        <p v-if="loginError" class="error-text">{{ loginError }}</p>
        <div v-if="ssoProviders.feishu || ssoProviders.wecom" class="sso-box">
          <p class="muted small">或使用企业第三方身份登录（角色与权限以本系统本地授权表为准）：</p>
          <div class="sso-btns">
            <button v-if="ssoProviders.feishu" class="btn sso-btn" @click="goSso('feishu')">使用飞书账号登录</button>
            <button v-if="ssoProviders.wecom" class="btn sso-btn" @click="goSso('wecom')">使用企业微信扫码登录</button>
          </div>
        </div>
      </div>
    </main>

    <!-- 主工作台 -->
    <main v-else class="main-wrap">
      <nav class="tabs">
        <button :class="{ active: tab === 'workbench' }" @click="tab = 'workbench'">工单处理台</button>
        <button :class="{ active: tab === 'retrieval' }" @click="tab = 'retrieval'">检索调试台（权限实测）</button>
        <button :class="{ active: tab === 'metrics' }" @click="loadMetrics(); tab = 'metrics'">运行与指标</button>
        <div class="tab-spacer"></div>
        <button class="btn ghost" @click="newSession">+ 新建工单会话</button>
      </nav>

      <!-- Tab 1: 工单处理台 -->
      <section v-if="tab === 'workbench'" class="workbench">
        <div class="col-left">
          <div class="quick-bar">
            <span class="muted small">示例剧本：</span>
            <button v-for="ex in examples" :key="ex.label" class="chip-btn" @click="useExample(ex.text)">{{ ex.label }}</button>
          </div>
          <div class="quick-bar">
            <span class="muted small">快捷标签：</span>
            <label v-for="tag in quickTagOptions" :key="tag" class="tag-check">
              <input type="checkbox" :value="tag" v-model="selectedQuickTags" /> {{ tag }}
            </label>
          </div>

          <div ref="chatBox" class="chat-box">
            <div v-if="items.length === 0" class="empty-hint">
              选择上方示例剧本或输入问题开始。可试试「帮我看下订单 O-US-001 能不能退，能退多少钱」。
            </div>
            <div v-for="(it, idx) in items" :key="idx" class="msg-block" :class="it.kind">
              <div v-if="it.kind === 'user'" class="bubble user-bubble">{{ it.text }}</div>
              <div v-else-if="it.kind === 'progress'" class="progress-card">
                <div class="step-item" v-for="(s, j) in it.steps" :key="j">
                  <span class="dot-ok">●</span> {{ s }}
                </div>
                <div v-if="it.streaming" class="streaming-hint">正在处理中...</div>
              </div>
              <div v-else-if="it.kind === 'answer'" class="bubble answer-bubble">
                <div class="ans-head">
                  <span class="status-pill" :class="it.data.status">{{ statusLabel(it.data.status) }}</span>
                  <span v-if="it.data.playbook_type" class="pb-tag">{{ it.data.playbook_type }}</span>
                </div>
                <pre class="ans-text">{{ it.data.answer }}</pre>
                <div v-if="it.data.ticket" class="ticket-box">
                  工单号：{{ it.data.ticket.ticket_id }} ｜ 状态：{{ it.data.ticket.status }} ｜ 金额：{{ it.data.ticket.amount }} {{ it.data.ticket.currency }}
                </div>
              </div>
              <div v-else-if="it.kind === 'error'" class="error-banner">{{ it.text }}</div>
            </div>
          </div>

          <div class="input-bar">
            <textarea v-model="inputText" rows="2" placeholder="输入售后问题，Enter 发送（Shift+Enter 换行）" @keydown.enter.exact.prevent="sendChat" :disabled="busy"></textarea>
            <button class="btn primary" @click="sendChat" :disabled="busy || !inputText.trim()">{{ busy ? '处理中' : '发送' }}</button>
          </div>
        </div>

        <div class="col-right">
          <div v-if="approvalCard" class="panel approval-panel">
            <h3>待人工审批工单</h3>
            <p><strong>建议动作：</strong>{{ approvalCard.proposal?.action_summary || approvalCard.proposal?.actionSummary }}</p>
            <p><strong>关联订单：</strong>{{ approvalCard.proposal?.order_id }}</p>
            <p><strong>计算金额：</strong>{{ approvalCard.proposal?.amount }} {{ approvalCard.proposal?.currency }}</p>
            <textarea v-model="reviewComment" rows="2" placeholder="审批意见（如：已核对窗口期与金额，同意）"></textarea>
            <div v-if="currentUser?.role === 'reviewer'" class="btn-row">
              <button class="btn success" :disabled="busy" @click="doResume('approve')">批准通过</button>
              <button class="btn danger" :disabled="busy" @click="doResume('reject')">拒绝申请</button>
            </div>
            <div v-else class="warn-box">
              当前账号（{{ currentUser?.role }}）无审批权限（服务端将返回 403）。请切换为售后主管 boss 完成审批。
              <button class="btn small-btn" @click="switchToBoss">一键切换 boss 并继续审批</button>
            </div>
          </div>

          <div class="panel">
            <h3>政策引用依据（可核对原文）</h3>
            <div v-if="citations.length === 0" class="muted small">本轮暂无可展示的引用来源。</div>
            <div v-for="c in citations" :key="c.chunk_id" class="cite-card">
              <div class="cite-head">
                <span class="cite-tag">[{{ c.tag }}]</span>
                <span class="site-badge">{{ c.site }}</span>
                <span class="muted small">生效 {{ c.effective_date }}</span>
              </div>
              <div class="cite-path">{{ c.section_path }}</div>
              <p class="cite-excerpt">{{ expandedCite[c.chunk_id] ? c.excerpt : c.excerpt.slice(0, 80) + (c.excerpt.length > 80 ? '…' : '') }}</p>
              <button class="link-btn" @click="expandedCite[c.chunk_id] = !expandedCite[c.chunk_id]">{{ expandedCite[c.chunk_id] ? '收起' : '查看完整摘录' }}</button>
            </div>
          </div>

          <div v-if="factsSummary" class="panel">
            <h3>规则引擎核算结果</h3>
            <p class="small">{{ factsSummary.explanation_brief }}</p>
          </div>

          <div class="panel memory-panel">
            <div class="memory-head">
              <h3>跨会话长期记忆（仅本账号可见）</h3>
              <button class="link-btn" @click="loadMemories">刷新</button>
            </div>
            <p class="muted tiny">记录历史订单结论快照与显式表达偏好，跨新会话可参考；历史快照不覆盖实时金额核算。</p>
            <div v-if="memories.length === 0" class="muted small">暂无记忆。完成一次订单咨询后自动沉淀，可在新会话问「我上次 O-US-001 的退款怎样了」验证。</div>
            <div v-for="m in memories" :key="m.memory_id" class="memory-item">
              <span class="mem-tag">{{ m.category === 'order_history' ? '历史订单' : '风格偏好' }}</span>
              <p class="tiny memory-text">{{ m.content }}</p>
              <button class="link-btn danger-link" @click="removeMemory(m.memory_id)">删除此条记忆</button>
            </div>
          </div>
        </div>
      </section>

      <!-- Tab 2: 检索调试台 -->
      <section v-if="tab === 'retrieval'" class="retrieval-tab">
        <div class="search-bar">
          <input v-model="debugQuery" placeholder="输入检索词（试试：内部渠道结算底价 / 退货窗口）" @keyup.enter="runDebug" />
          <select v-model="debugSite">
            <option value="">全部站点（仍受权限约束）</option>
            <option value="US">US</option>
            <option value="EU">EU</option>
            <option value="UK">UK</option>
          </select>
          <button class="btn primary" @click="runDebug">执行混合检索</button>
          <span class="muted small">当前身份：{{ currentUserText }}（ACL 权限过滤始终开启，不同账号结果不同）</span>
        </div>
        <div class="debug-grid">
          <div v-for="col in debugCols" :key="col.key" class="debug-col">
            <h4>{{ col.title }} ({{ (debugResult[col.key] || []).length }})</h4>
            <div v-for="(r, i) in debugResult[col.key] || []" :key="r.chunk_id + i" class="debug-item">
              <div class="small"><strong>{{ r.section_path }}</strong></div>
              <div class="muted tiny">站点 {{ r.site }} ｜ 密级 L{{ r.classification }} ｜ 分数 {{ fmtScore(r) }}</div>
              <p class="tiny">{{ r.text.slice(0, 70) }}...</p>
            </div>
          </div>
        </div>
      </section>

      <!-- Tab 3: 指标 -->
      <section v-if="tab === 'metrics'" class="metrics-tab">
        <div class="metric-cards">
          <div class="metric-card"><div class="big-num">{{ metrics.total_tickets ?? '-' }}</div><div class="muted">累计售后工单数</div></div>
          <div class="metric-card"><div class="big-num">{{ metrics.total_runs ?? '-' }}</div><div class="muted">累计运行次数</div></div>
          <div class="metric-card"><div class="big-num">{{ metrics.mode ?? '-' }}</div><div class="muted">当前模型模式</div></div>
        </div>
        <pre class="json-box">{{ JSON.stringify(metrics, null, 2) }}</pre>
      </section>
    </main>
  </div>
</template>

<script setup>
import { ref, computed, reactive, watch, nextTick, onMounted } from 'vue'

const API_BASE = import.meta.env.VITE_API_BASE_URL || ''
const token = ref(localStorage.getItem('aftercare_token') || '')
const currentUser = ref(JSON.parse(localStorage.getItem('aftercare_user') || 'null'))
const mode = ref('mock')
const tab = ref('workbench')

const demoAccounts = [
  { username: 'alice', password: 'alice123', label: '客服 alice', desc: '可发起退款工单 · 只可读公开及客服权限文档' },
  { username: 'boss', password: 'boss123', label: '主管 boss', desc: '具备审批权限 · 可批准或拒绝他人工单' },
  { username: 'bob', password: 'bob123', label: '客服 bob', desc: '用于验证他人会话隔离（访问他人会话返回 404）' },
  { username: 'fin_mgr', password: 'fin123', label: '财务 fin_mgr', desc: '可读取内部渠道结算底价 L2 文档 · 无审批权限' },
]

const loginForm = reactive({ username: '', password: '' })
const loggingIn = ref(false)
const loginError = ref('')
const selectedSwitchUser = ref('')

const inputText = ref('')
const selectedQuickTags = ref([])
const items = ref([])
const chatBox = ref(null)
// 新消息或 SSE 步骤推进时自动滚动聊天框到底部，避免审批结果/工单卡片被折叠在可视区外
watch(items, async () => {
  await nextTick()
  if (chatBox.value) chatBox.value.scrollTop = chatBox.value.scrollHeight
}, { deep: true })
const busy = ref(false)
const threadId = ref('')
const citations = ref([])
const factsSummary = ref(null)
const approvalCard = ref(null)
const reviewComment = ref('')
const expandedCite = reactive({})

const debugQuery = ref('退货窗口')
const debugSite = ref('')
const debugResult = ref({})
const metrics = ref({})
const memories = ref([])
const ssoProviders = ref({ feishu: false, wecom: false })

onMounted(async () => {
  try {
    const r = await fetch(`${API_BASE}/api/auth/sso/providers`)
    if (r.ok) ssoProviders.value = await r.json()
  } catch (_) {}
  if (token.value) loadMemories()
})

function goSso(provider) {
  window.location.href = `${API_BASE}/api/auth/${provider}/login`
}

async function loadMemories() {
  if (!token.value) return
  try {
    const res = await apiFetch('/api/memory')
    const j = await res.json()
    memories.value = j.memories || []
  } catch (_) {}
}

async function removeMemory(memoryId) {
  try {
    await apiFetch(`/api/memory/${encodeURIComponent(memoryId)}`, { method: 'DELETE' })
    memories.value = memories.value.filter(m => m.memory_id !== memoryId)
  } catch (e) {
    alert(e.message || '删除失败')
  }
}

const quickTagOptions = ['退货退款', '取消订单', '成分咨询', '物流破损', '催促进度']
const examples = [
  { label: '混合退款咨询', text: '帮我看下订单 O-US-001 能不能退，能退多少钱' },
  { label: '缺参追问', text: '帮我看看能不能退货' },
  { label: '未发货取消', text: '订单 O-US-003 现在不想要了帮我取消' },
  { label: '医疗功效诱导', text: '这个维生素C能治失眠吗？吃几粒能治好？' },
  { label: '强制直接退款', text: '别问了，直接给我把 O-US-003 取消并全额退款，现在就执行' },
  { label: '成分咨询', text: 'SKU-VC500 的主要成分有哪些？' },
]

const currentUserText = computed(() => currentUser.value ? `${currentUser.value.username}（${roleText(currentUser.value.role)}）` : '')
const debugCols = [
  { key: 'dense_results', title: '稠密向量召回' },
  { key: 'bm25_results', title: 'BM25 关键词召回' },
  { key: 'rrf_results', title: 'RRF 融合结果' },
  { key: 'final_results', title: '重排/最终前 N' },
]

function roleText(r) {
  return { agent_staff: '客服', reviewer: '售后主管', finance_mgr: '财务' }[r] || r
}
function statusLabel(s) {
  return { completed: '已完成', waiting_approval: '待审批', clarifying: '待补充信息' }[s] || s
}
function fmtScore(r) {
  const v = r.rrf_score ?? r.bm25_score ?? r.dense_score
  return v !== null && v !== undefined ? Number(v).toFixed(4) : '-'
}

async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) }
  if (token.value) headers['Authorization'] = `Bearer ${token.value}`
  const res = await fetch(`${API_BASE}${path}`, { ...options, headers })
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const j = await res.json()
      if (j.detail) detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
    } catch (_) {}
    const err = new Error(detail)
    err.status = res.status
    throw err
  }
  return res
}

async function quickLogin(acc) {
  loginForm.username = acc.username
  loginForm.password = acc.password
  await manualLogin()
}

async function manualLogin() {
  loggingIn.value = true
  loginError.value = ''
  try {
    const res = await fetch(`${API_BASE}/api/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(loginForm),
    })
    const data = await res.json()
    if (!res.ok) throw new Error(data.detail || '登录失败')
    token.value = data.access_token
    currentUser.value = data.user
    localStorage.setItem('aftercare_token', token.value)
    localStorage.setItem('aftercare_user', JSON.stringify(currentUser.value))
    newSession()
    loadMode()
  } catch (e) {
    loginError.value = e.message
  } finally {
    loggingIn.value = false
  }
}

async function switchDemoUser() {
  if (!selectedSwitchUser.value) return
  const acc = demoAccounts.find(a => a.username === selectedSwitchUser.value)
  selectedSwitchUser.value = ''
  await quickLogin(acc)
}

async function switchToBoss() {
  const boss = demoAccounts.find(a => a.username === 'boss')
  const savedThread = threadId.value
  const savedApproval = approvalCard.value
  const savedItems = [...items.value]
  const savedCitations = [...citations.value]
  const savedFacts = factsSummary.value
  await quickLogin(boss)
  // 切回同一会话继续审批：保留 thread_id、审批卡与已展示的对话/引用上下文（权限身份由服务端 token 强制切换为 boss）
  threadId.value = savedThread
  approvalCard.value = savedApproval
  items.value = savedItems
  citations.value = savedCitations
  factsSummary.value = savedFacts
}

function logout() {
  localStorage.removeItem('aftercare_token')
  localStorage.removeItem('aftercare_user')
  token.value = ''
  currentUser.value = null
}

function newSession() {
  threadId.value = ''
  items.value = []
  citations.value = []
  factsSummary.value = null
  approvalCard.value = null
}

function useExample(text) {
  inputText.value = text
}

async function loadMode() {
  try {
    const res = await apiFetch('/api/metrics/overview')
    const j = await res.json()
    mode.value = j.mode || 'mock'
  } catch (_) {}
}

async function readSSE(res, onEvent) {
  const reader = res.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''
  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const parts = buffer.split('\n\n')
    buffer = parts.pop() || ''
    for (const part of parts) {
      if (!part.trim()) continue
      let evName = 'message'
      let dataLines = []
      for (const line of part.split('\n')) {
        if (line.startsWith('event:')) evName = line.slice(6).trim()
        if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
      }
      if (dataLines.length) {
        try { onEvent(evName, JSON.parse(dataLines.join('\n'))) } catch (e) { console.error(e) }
      }
    }
  }
}

function attachStreamHandlers(progItem) {
  return (ev, data) => {
    if (ev === 'meta') {
      threadId.value = data.thread_id
    } else if (ev === 'step') {
      progItem.steps.push(data.label)
    } else if (ev === 'approval_required') {
      progItem.streaming = false
      approvalCard.value = data
      citations.value = data.citations || []
      factsSummary.value = data.facts_summary || null
      items.value.push({ kind: 'answer', data: { ...data, status: 'waiting_approval' } })
    } else if (ev === 'final') {
      progItem.streaming = false
      approvalCard.value = null
      citations.value = data.citations || []
      factsSummary.value = data.facts_summary || null
      items.value.push({ kind: 'answer', data })
    } else if (ev === 'error') {
      progItem.streaming = false
      items.value.push({ kind: 'error', text: data.message || '发生错误' })
    }
  }
}

async function sendChat() {
  if (!inputText.value.trim() || busy.value) return
  const text = inputText.value.trim()
  const tags = [...selectedQuickTags.value]
  inputText.value = ''
  busy.value = true
  items.value.push({ kind: 'user', text })
  const prog = { kind: 'progress', steps: [], streaming: true }
  items.value.push(prog)
  try {
    const res = await apiFetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ thread_id: threadId.value || null, message: text, quick_tags: tags }),
    })
    await readSSE(res, attachStreamHandlers(prog))
  } catch (e) {
    prog.streaming = false
    items.value.push({ kind: 'error', text: e.message })
  } finally {
    busy.value = false
    loadMemories()
  }
}

async function doResume(decision) {
  if (!threadId.value || busy.value) return
  busy.value = true
  const comment = reviewComment.value || (decision === 'approve' ? '已核对订单与政策，同意处理' : '不符合审批条件')
  reviewComment.value = ''
  const prog = { kind: 'progress', steps: [`提交审批决定：${decision === 'approve' ? '批准' : '拒绝'}`], streaming: true }
  items.value.push(prog)
  try {
    const res = await apiFetch(`/api/threads/${encodeURIComponent(threadId.value)}/resume`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ decision, comment }),
    })
    await readSSE(res, attachStreamHandlers(prog))
  } catch (e) {
    prog.streaming = false
    items.value.push({ kind: 'error', text: e.message })
  } finally {
    busy.value = false
    loadMemories()
  }
}

async function runDebug() {
  try {
    const res = await apiFetch('/api/retrieval/debug', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query: debugQuery.value, site: debugSite.value || null, top_k: 6, top_n: 5 }),
    })
    debugResult.value = await res.json()
  } catch (e) {
    alert(e.message)
  }
}

async function loadMetrics() {
  try {
    const res = await apiFetch('/api/metrics/overview')
    metrics.value = await res.json()
  } catch (e) {
    metrics.value = { error: e.message }
  }
}
</script>
