<template>
  <div class="app">
    <!-- 工具栏：品牌在leading，身份与账号操作在trailing -->
    <header class="toolbar glass">
      <div class="brand">
        <div class="logo" aria-hidden="true">
          <Icon name="layers" :size="18" :weight="2" />
        </div>
        <div class="brand-text">
          <h1>跨境电商售后工单辅助 Agent</h1>
          <p class="subtitle">政策检索 · 订单核实 · 规则算钱 · 人工审批 · 权限隔离</p>
        </div>
      </div>

      <div v-if="token" class="user-bar">
        <span class="mode-badge" :class="{ live: mode === 'live' }">
          <i class="dot" aria-hidden="true"></i>{{ mode === 'live' ? '真实模型' : '本地模拟 · 0 API 消耗' }}
        </span>

        <span class="user-chip">
          <span class="avatar" aria-hidden="true">{{ (currentUser?.username || '?').slice(0, 1).toUpperCase() }}</span>
          <span class="user-meta">
            <strong>{{ currentUser?.username }}</strong>
            <em>{{ roleText(currentUser?.role) }}</em>
          </span>
        </span>

        <div class="segmented switcher" role="group" aria-label="切换演示账号验证权限">
          <button
            v-for="acc in demoAccounts"
            :key="acc.username"
            class="switch-btn"
            :data-switch-user="acc.username"
            :aria-pressed="currentUser?.username === acc.username"
            :title="`切换为 ${acc.label}：${acc.desc}`"
            @click="switchUser(acc.username)"
          >
            {{ acc.short }}
          </button>
        </div>

        <button class="icon-btn" title="退出登录" aria-label="退出登录" @click="logout">
          <Icon name="logout" :size="18" />
        </button>
      </div>
    </header>

    <!-- 登录页 -->
    <main v-if="!token" class="login">
      <div class="login-inner">
        <section class="login-brand">
          <h2>售后工单辅助工作台</h2>
          <p class="lead">把政策依据、订单事实、退款规则与人工审批放进同一条可追溯流程，模型只负责理解与表达。</p>
          <ul class="feature-list">
            <li><Icon name="search" :size="16" /><span>混合检索政策依据，答案带可核对引用</span></li>
            <li><Icon name="lock" :size="16" /><span>退款金额由规则引擎计算，模型不碰钱</span></li>
            <li><Icon name="shield" :size="16" /><span>高风险动作必须主管审批，权限由服务端校验</span></li>
          </ul>
        </section>

        <section class="login-card">
          <p class="list-section-header">选择演示身份登录</p>
          <p class="muted small">身份由服务端 JWT 验证，角色权限无法由前端伪造，点击任一身份进入。</p>
          <div class="list account-list">
            <button
              v-for="acc in demoAccounts"
              :key="acc.username"
              class="list-row account-btn"
              :disabled="loggingIn"
              @click="quickLogin(acc)"
            >
              <span class="acc-role">{{ acc.badge }}</span>
              <strong>{{ acc.label }}</strong>
              <span class="acc-desc">{{ acc.desc }}</span>
            </button>
          </div>

          <p class="list-section-header">或手动输入账号</p>
          <form class="manual-login" @submit.prevent="manualLogin">
            <div>
              <label class="field-label" for="login-username">账号</label>
              <input
                id="login-username"
                v-model="loginForm.username"
                class="field"
                placeholder="如 alice"
                autocomplete="username"
              />
            </div>
            <div>
              <label class="field-label" for="login-password">密码</label>
              <input
                id="login-password"
                v-model="loginForm.password"
                class="field"
                type="password"
                placeholder="演示账号密码"
                autocomplete="current-password"
              />
            </div>
            <button class="btn btn--prominent btn--block" type="submit" :disabled="loggingIn">
              {{ loggingIn ? '登录中…' : '登录' }}
            </button>
          </form>

          <p v-if="loginError" class="error-text"><Icon name="alert" :size="15" />{{ loginError }}</p>

          <div v-if="ssoProviders.feishu || ssoProviders.wecom" class="sso-box">
            <p class="list-section-header">企业身份登录</p>
            <p class="muted small">角色与权限以本系统本地授权表为准。</p>
            <div class="sso-btns">
              <button v-if="ssoProviders.feishu" class="btn btn--tinted btn--block" @click="goSso('feishu')">使用飞书账号登录</button>
              <button v-if="ssoProviders.wecom" class="btn btn--tinted btn--block" @click="goSso('wecom')">使用企业微信扫码登录</button>
            </div>
          </div>

          <p class="disclaimer small">演示数据全部为合成政策、虚构订单与测试账号，不含真实公司或消费者信息。</p>
        </section>
      </div>
    </main>

    <!-- 主工作台：宽屏为侧边栏 + 内容区，窄屏由同一份导航变成底部标签栏 -->
    <div v-else class="split">
      <nav class="tabs glass" aria-label="主导航">
        <button class="btn btn--tinted btn--block new-session" @click="newSession">
          <Icon name="plus" :size="16" /><span class="label">新建工单会话</span>
        </button>
        <button class="sidebar-item" :aria-current="tab === 'workbench' ? 'page' : undefined" @click="tab = 'workbench'">
          <Icon name="doc" :size="20" />工单处理台
        </button>
        <button class="sidebar-item" :aria-current="tab === 'retrieval' ? 'page' : undefined" @click="tab = 'retrieval'">
          <Icon name="search" :size="20" />检索调试台
          <span class="tab-hint">权限实测</span>
        </button>
        <button class="sidebar-item" :aria-current="tab === 'metrics' ? 'page' : undefined" @click="loadMetrics(); tab = 'metrics'">
          <Icon name="chart" :size="20" />运行与指标
        </button>
      </nav>

      <main class="screen">
        <!-- Tab 1: 工单处理台 -->
        <section v-if="tab === 'workbench'" class="workbench">
          <div class="col-left">
            <div class="quick-bars">
              <div class="quick-bar">
                <span class="bar-label">示例剧本</span>
                <button v-for="ex in examples" :key="ex.label" class="chip-btn" @click="useExample(ex.text)">{{ ex.label }}</button>
              </div>
              <div class="quick-bar">
                <span class="bar-label">快捷标签</span>
                <label v-for="tag in quickTagOptions" :key="tag" class="tag-check" :class="{ on: selectedQuickTags.includes(tag) }">
                  <input type="checkbox" :value="tag" v-model="selectedQuickTags" />
                  <Icon v-if="selectedQuickTags.includes(tag)" name="check" :size="13" :weight="2.6" />
                  <span>{{ tag }}</span>
                </label>
              </div>
            </div>

            <div ref="chatBox" class="chat-box" aria-live="polite">
              <div v-if="items.length === 0" class="empty-hint">
                <div class="empty-icon"><Icon name="spark" :size="22" /></div>
                <p class="empty-title">开始一次售后咨询</p>
                <p class="muted small">点上方示例剧本，或直接输入顾客问题。试试「帮我看下订单 O-US-001 能不能退，能退多少钱」。</p>
              </div>

              <div v-for="(it, idx) in items" :key="idx" class="msg-block" :class="it.kind">
                <!-- 用户消息 -->
                <div v-if="it.kind === 'user'" class="bubble user-bubble">{{ it.text }}</div>

                <!-- 流程进度：阶段条 + 步骤明细 -->
                <div v-else-if="it.kind === 'progress'" class="progress-card">
                  <ol class="stage-rail" aria-label="处理阶段">
                    <li
                      v-for="(st, sIdx) in STAGES"
                      :key="st.key"
                      class="stage"
                      :class="stageState(it, st.key, sIdx)"
                    >
                      <span class="stage-dot">
                        <Icon v-if="stageState(it, st.key, sIdx) === 'done'" name="check" :size="12" :weight="2.6" />
                        <template v-else>{{ sIdx + 1 }}</template>
                      </span>
                      <span class="stage-label">{{ st.label }}</span>
                    </li>
                  </ol>
                  <details class="step-details" :open="it.streaming">
                    <summary>执行明细 · {{ it.steps.length }} 步<Icon name="chevron" :size="13" class="sum-chev" /></summary>
                    <ul class="step-list">
                      <li v-for="(s, j) in it.steps" :key="j" class="step-item">
                        <i class="dot-ok" aria-hidden="true"></i>{{ s }}
                      </li>
                    </ul>
                  </details>
                  <div v-if="it.streaming" class="streaming-hint">
                    <span class="pulse" aria-hidden="true"></span>正在处理中…
                  </div>
                </div>

                <!-- 答复 -->
                <div v-else-if="it.kind === 'answer'" class="bubble answer-bubble" :class="'status-' + it.data.status">
                  <div class="ans-head">
                    <span class="status-pill" :class="it.data.status">{{ statusLabel(it.data.status) }}</span>
                    <span v-if="it.data.playbook_type" class="pb-tag">{{ it.data.playbook_type }}</span>
                  </div>
                  <pre class="ans-text">{{ it.data.answer }}</pre>
                  <div v-if="it.data.ticket" class="ticket-box">
                    <div class="ticket-title"><Icon name="check" :size="15" :weight="2.4" />工单已生成并落库</div>
                    <dl class="ticket-grid">
                      <div><dt>工单号</dt><dd class="mono">{{ it.data.ticket.ticket_id }}</dd></div>
                      <div><dt>状态</dt><dd>{{ it.data.ticket.status }}</dd></div>
                      <div><dt>金额</dt><dd class="num">{{ it.data.ticket.amount }} {{ it.data.ticket.currency }}</dd></div>
                    </dl>
                  </div>
                </div>

                <div v-else-if="it.kind === 'error'" class="error-banner">
                  <Icon name="alert" :size="16" />{{ it.text }}
                </div>
              </div>
            </div>

            <div class="input-bar">
              <textarea
                v-model="inputText"
                class="field"
                rows="2"
                aria-label="输入售后问题"
                placeholder="输入售后问题，Enter 发送（Shift+Enter 换行）"
                @keydown.enter.exact.prevent="sendChat"
                :disabled="busy"
              ></textarea>
              <div class="input-actions">
                <span class="hint">Enter 发送 · Shift+Enter 换行</span>
                <button class="btn btn--prominent send-btn" @click="sendChat" :disabled="busy || !inputText.trim()">
                  <Icon name="send" :size="15" />{{ busy ? '处理中' : '发送' }}
                </button>
              </div>
            </div>
          </div>

          <!-- 右侧证据与审批栏 -->
          <aside class="col-right">
            <div v-if="approvalCard" class="card approval-panel">
              <div class="approval-head">
                <span class="approval-flag"><i class="pulse" aria-hidden="true"></i>待人工审批</span>
                <span class="risk-chip">高风险动作</span>
              </div>

              <div class="approval-amount">
                <span class="amount num">{{ approvalCard.proposal?.amount }}</span>
                <span class="currency">{{ approvalCard.proposal?.currency }}</span>
              </div>
              <p class="approval-note">规则引擎核算金额，审批通过后才进入待后台执行</p>

              <dl class="kv">
                <div><dt>建议动作</dt><dd>{{ approvalCard.proposal?.action_summary || approvalCard.proposal?.actionSummary }}</dd></div>
                <div><dt>关联订单</dt><dd class="mono">{{ approvalCard.proposal?.order_id }}</dd></div>
              </dl>

              <template v-if="currentUser?.role === 'reviewer'">
                <label class="field-label" for="review-comment">审批意见</label>
                <textarea
                  id="review-comment"
                  v-model="reviewComment"
                  class="field"
                  rows="2"
                  placeholder="如：已核对窗口期与金额，同意"
                ></textarea>
                <div class="btn-row">
                  <button class="btn btn--prominent" :disabled="busy" @click="doResume('approve')">
                    <Icon name="check" :size="15" :weight="2.4" />批准通过
                  </button>
                  <button class="btn btn--destructive" :disabled="busy" @click="doResume('reject')">拒绝申请</button>
                </div>
              </template>
              <div v-else class="warn-box">
                <p>当前账号（{{ roleText(currentUser?.role) }}）无审批权限，服务端会返回 403。</p>
                <button class="btn btn--tinted btn--block" @click="switchToBoss">
                  一键切换 boss 并继续审批<Icon name="arrowRight" :size="14" />
                </button>
              </div>
            </div>

            <details class="panel" :open="citations.length > 0">
              <summary>
                <span class="sum-title"><Icon name="doc" :size="16" />政策引用依据</span>
                <span class="sum-right">
                  <span class="count-chip num">{{ citations.length }}</span>
                  <Icon name="chevron" :size="14" class="sum-chev" />
                </span>
              </summary>
              <div class="panel-body">
                <p v-if="citations.length === 0" class="muted small">本轮暂无可展示的引用来源。</p>
                <div v-for="c in citations" :key="c.chunk_id" class="cite-card">
                  <div class="cite-head">
                    <span class="cite-tag">[{{ c.tag }}]</span>
                    <span class="site-badge">{{ c.site }}</span>
                    <span class="muted tiny">生效 {{ c.effective_date }}</span>
                  </div>
                  <div class="cite-path">{{ c.section_path }}</div>
                  <p class="cite-excerpt" :class="{ expanded: expandedCite[c.chunk_id] }">
                    {{ expandedCite[c.chunk_id] ? c.excerpt : c.excerpt.slice(0, 80) + (c.excerpt.length > 80 ? '…' : '') }}
                  </p>
                  <button class="link-btn" @click="expandedCite[c.chunk_id] = !expandedCite[c.chunk_id]">
                    {{ expandedCite[c.chunk_id] ? '收起' : '查看完整摘录' }}
                  </button>
                </div>
              </div>
            </details>

            <details v-if="factsSummary" class="panel" open>
              <summary>
                <span class="sum-title"><Icon name="chart" :size="16" />规则引擎核算结果</span>
                <span class="sum-right"><Icon name="chevron" :size="14" class="sum-chev" /></span>
              </summary>
              <div class="panel-body">
                <p class="facts-text">{{ factsSummary.explanation_brief }}</p>
              </div>
            </details>

            <details class="panel memory-panel" open>
              <summary>
                <span class="sum-title"><Icon name="brain" :size="16" />跨会话长期记忆</span>
                <span class="sum-right">
                  <span class="count-chip num">{{ memories.length }}</span>
                  <Icon name="chevron" :size="14" class="sum-chev" />
                </span>
              </summary>
              <div class="panel-body">
                <p class="muted tiny">仅本账号可见。记录历史订单结论快照与表达偏好，跨新会话可参考；历史快照不覆盖实时金额核算。</p>
                <p v-if="memoryError" class="error-text"><Icon name="alert" :size="15" />{{ memoryError }}</p>
                <p v-if="memories.length === 0" class="muted small empty-mem">
                  暂无记忆。完成一次订单咨询后自动沉淀，可在新会话问「我上次 O-US-001 的退款怎样了」验证。
                </p>
                <div v-for="m in memories" :key="m.memory_id" class="memory-item">
                  <div class="memory-head">
                    <span class="mem-tag">{{ m.category === 'order_history' ? '历史订单' : '风格偏好' }}</span>
                    <button class="icon-link" title="删除此条记忆" aria-label="删除此条记忆" @click="removeMemory(m.memory_id)">
                      <Icon name="trash" :size="15" />
                    </button>
                  </div>
                  <p class="memory-text">{{ m.content }}</p>
                </div>
                <button class="link-btn" @click="loadMemories"><Icon name="refresh" :size="13" />刷新记忆</button>
              </div>
            </details>
          </aside>
        </section>

        <!-- Tab 2: 检索调试台 -->
        <section v-if="tab === 'retrieval'" class="retrieval-tab">
          <div class="search-bar">
            <div class="search-input">
              <Icon name="search" :size="16" />
              <input
                v-model="debugQuery"
                placeholder="输入检索词（试试：内部渠道结算底价 / 退货窗口）"
                aria-label="检索词"
                @keyup.enter="runDebug"
              />
              <button v-if="debugQuery" class="search-clear" aria-label="清除检索词" @click="debugQuery = ''">
                <Icon name="close" :size="12" :weight="2.4" />
              </button>
            </div>
            <div class="segmented site-seg" role="group" aria-label="站点过滤">
              <button
                v-for="s in siteOptions"
                :key="s.value"
                :data-site="s.value"
                :aria-pressed="debugSite === s.value"
                @click="debugSite = s.value"
              >
                {{ s.label }}
              </button>
            </div>
            <button class="btn btn--prominent" :disabled="debugBusy" @click="runDebug">
              {{ debugBusy ? '检索中…' : '执行混合检索' }}
            </button>
          </div>

          <p class="identity-hint">
            当前身份：<strong>{{ currentUserText }}</strong>
            <span class="muted">（ACL 权限过滤始终开启，不同账号返回的文档不同）</span>
          </p>

          <p v-if="debugError" class="error-text"><Icon name="alert" :size="15" />{{ debugError }}</p>

          <div v-if="!hasDebugResult" class="debug-empty">
            <p class="muted">尚未执行检索。可以直接点上方「执行混合检索」，或试试：</p>
            <div class="debug-empty-chips">
              <button class="chip-btn" @click="debugQuery = '渠道结算底价 成本'; runDebug()">渠道结算底价 成本</button>
              <button class="chip-btn" @click="debugQuery = '退货窗口多少天'; runDebug()">退货窗口多少天</button>
              <button class="chip-btn" @click="debugQuery = 'SOP 内部接待规范'; runDebug()">SOP 内部接待规范</button>
            </div>
          </div>

          <div v-else class="debug-grid">
            <div v-for="col in debugCols" :key="col.key" class="debug-col">
              <h4>{{ col.title }} <span class="count-chip num">{{ (debugResult[col.key] || []).length }}</span></h4>
              <div v-for="(r, i) in debugResult[col.key] || []" :key="r.chunk_id + i" class="debug-item">
                <div class="debug-rank num">{{ i + 1 }}</div>
                <div class="debug-main">
                  <div class="debug-path">{{ r.section_path }}</div>
                  <div class="debug-meta">
                    <span class="site-badge">{{ r.site }}</span>
                    <span class="cls-badge" :class="'cls-' + r.classification">密级 L{{ r.classification }}</span>
                    <span class="muted tiny">分数 {{ fmtScore(r) }}</span>
                  </div>
                  <div class="score-bar" aria-hidden="true"><i :style="{ width: scorePercent(r) + '%' }"></i></div>
                  <p class="debug-text">{{ r.text.slice(0, 70) }}…</p>
                </div>
              </div>
              <p v-if="(debugResult[col.key] || []).length === 0" class="muted small debug-none">该路无结果</p>
            </div>
          </div>
        </section>

        <!-- Tab 3: 运行与指标 -->
        <section v-if="tab === 'metrics'" class="metrics-tab">
          <div class="metric-cards">
            <div class="metric-card">
              <div class="metric-label">累计售后工单数</div>
              <div class="big-num num">{{ metrics.total_tickets ?? '-' }}</div>
              <div class="metric-cap">审批通过并幂等落库的工单</div>
            </div>
            <div class="metric-card">
              <div class="metric-label">累计运行次数</div>
              <div class="big-num num">{{ metrics.total_runs ?? '-' }}</div>
              <div class="metric-cap">已记录审计日志的会话轮次</div>
            </div>
            <div class="metric-card">
              <div class="metric-label">当前模型模式</div>
              <div class="big-num mode-text">{{ metrics.mode ?? '-' }}</div>
              <div class="metric-cap">mock 为规则模拟，live 为真实模型</div>
            </div>
          </div>
          <details class="panel raw-json">
            <summary>
              <span class="sum-title">查看接口原始 JSON</span>
              <span class="sum-right"><Icon name="chevron" :size="14" class="sum-chev" /></span>
            </summary>
            <div class="panel-body">
              <pre class="json-box">{{ JSON.stringify(metrics, null, 2) }}</pre>
            </div>
          </details>
        </section>
      </main>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, reactive, watch, nextTick, onMounted } from 'vue'
import { Icon } from './icons.js'

const API_BASE = import.meta.env.VITE_API_BASE_URL || ''
const token = ref(localStorage.getItem('aftercare_token') || '')
const currentUser = ref(JSON.parse(localStorage.getItem('aftercare_user') || 'null'))
const mode = ref('mock')
const tab = ref('workbench')

const demoAccounts = [
  { username: 'alice', password: 'alice123', label: '客服 alice', short: '客服', badge: '客服', desc: '可发起退款工单 · 只可读公开及客服权限文档' },
  { username: 'boss', password: 'boss123', label: '主管 boss', short: '主管', badge: '主管', desc: '具备审批权限 · 可批准或拒绝他人工单' },
  { username: 'bob', password: 'bob123', label: '客服 bob', short: '客服B', badge: '客服', desc: '用于验证他人会话隔离（访问他人会话返回 404）' },
  { username: 'fin_mgr', password: 'fin123', label: '财务 fin_mgr', short: '财务', badge: '财务', desc: '可读取内部渠道结算底价 L2 文档 · 无审批权限' },
]

// LangGraph 真实节点归并为 7 个展示阶段（仅用于前端表达，不改变后端任何逻辑）
const STAGES = [
  { key: 'understand', label: '理解', nodes: ['parse_request', 'clarify'] },
  { key: 'facts', label: '核实', nodes: ['agent_tools', 'tools', 'ensure_order_facts'] },
  { key: 'retrieve', label: '检索', nodes: ['retrieve', 'grade_evidence', 'rewrite_query'] },
  { key: 'generate', label: '生成', nodes: ['generate'] },
  { key: 'verify', label: '校验', nodes: ['verify'] },
  { key: 'approve', label: '审批', nodes: ['approval_gate'] },
  { key: 'persist', label: '落库', nodes: ['execute_action', 'finalize'] },
]
const NODE_STAGE = Object.fromEntries(STAGES.flatMap((s) => s.nodes.map((n) => [n, s.key])))
const STAGE_INDEX = Object.fromEntries(STAGES.map((s, i) => [s.key, i]))

const loginForm = reactive({ username: '', password: '' })
const loggingIn = ref(false)
const loginError = ref('')

const inputText = ref('')
const selectedQuickTags = ref([])
const items = ref([])
const chatBox = ref(null)
watch(
  items,
  async () => {
    await nextTick()
    if (chatBox.value) chatBox.value.scrollTop = chatBox.value.scrollHeight
  },
  { deep: true },
)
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
const debugBusy = ref(false)
const debugError = ref('')
const metrics = ref({})
const memories = ref([])
const memoryError = ref('')
const ssoProviders = ref({ feishu: false, wecom: false })

const siteOptions = [
  { value: '', label: '全部站点' },
  { value: 'US', label: 'US' },
  { value: 'EU', label: 'EU' },
  { value: 'UK', label: 'UK' },
]

onMounted(async () => {
  try {
    const r = await fetch(`${API_BASE}/api/auth/sso/providers`)
    if (r.ok) ssoProviders.value = await r.json()
  } catch (_) {}
  if (token.value) {
    loadMode()
    loadMemories()
  }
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
    memoryError.value = ''
  } catch (_) {}
}

async function removeMemory(memoryId) {
  try {
    await apiFetch(`/api/memory/${encodeURIComponent(memoryId)}`, { method: 'DELETE' })
    memories.value = memories.value.filter((m) => m.memory_id !== memoryId)
    memoryError.value = ''
  } catch (e) {
    memoryError.value = e.message || '删除失败'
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

const currentUserText = computed(() => (currentUser.value ? `${currentUser.value.username}（${roleText(currentUser.value.role)}）` : ''))
const debugCols = [
  { key: 'dense_results', title: '稠密向量召回' },
  { key: 'bm25_results', title: 'BM25 关键词召回' },
  { key: 'rrf_results', title: 'RRF 融合结果' },
  { key: 'final_results', title: '重排 / 最终前 N' },
]
const hasDebugResult = computed(() => Object.keys(debugResult.value || {}).length > 0)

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
function scorePercent(r) {
  const v = r.rrf_score ?? r.bm25_score ?? r.dense_score
  if (v === null || v === undefined) return 0
  const n = Number(v)
  if (!Number.isFinite(n)) return 0
  // RRF 分数很小（约 0.016~0.033），按上限 0.035 归一化；BM25/稠密分数本身在 0~1
  const scaled = r.rrf_score !== null && r.rrf_score !== undefined ? Math.min(n / 0.035, 1) : Math.min(Math.max(n, 0), 1)
  return Math.round(scaled * 100)
}
function stageState(it, stageKey, stageIdx) {
  const seen = it.nodes || []
  if (!seen.length) return stageIdx === 0 && it.streaming ? 'active' : 'idle'
  const lastStage = NODE_STAGE[seen[seen.length - 1].node]
  const seenIdx = STAGE_INDEX[lastStage] ?? 0
  const thisIdx = STAGE_INDEX[stageKey]
  const seenThisStage = seen.some((n) => NODE_STAGE[n.node] === stageKey)
  if (!seenThisStage) return 'idle'
  if (!it.streaming) return 'done'
  if (thisIdx === seenIdx) return 'active'
  return thisIdx < seenIdx ? 'done' : 'idle'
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
    loadMemories()
  } catch (e) {
    loginError.value = e.message
  } finally {
    loggingIn.value = false
  }
}

async function switchUser(username) {
  const acc = demoAccounts.find((a) => a.username === username)
  if (!acc || currentUser.value?.username === username) return
  const savedThread = threadId.value
  const savedApproval = approvalCard.value
  const savedItems = [...items.value]
  const savedCitations = [...citations.value]
  const savedFacts = factsSummary.value
  await quickLogin(acc)
  // 仅在「有待审批工单且切换到主管 boss」时保留当前会话上下文以便继续审批；
  // 其他账号切换一律开新会话，避免把上一位客服的会话上下文带给他人（越权由服务端 404/403 兜底）。
  if (username === 'boss' && savedApproval) {
    threadId.value = savedThread
    approvalCard.value = savedApproval
    items.value = savedItems
    citations.value = savedCitations
    factsSummary.value = savedFacts
  }
}

async function switchToBoss() {
  const boss = demoAccounts.find((a) => a.username === 'boss')
  const savedThread = threadId.value
  const savedApproval = approvalCard.value
  const savedItems = [...items.value]
  const savedCitations = [...citations.value]
  const savedFacts = factsSummary.value
  await quickLogin(boss)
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
        try {
          onEvent(evName, JSON.parse(dataLines.join('\n')))
        } catch (e) {
          console.error(e)
        }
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
      progItem.nodes.push({ node: data.node, label: data.label })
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
  const prog = { kind: 'progress', steps: [], nodes: [], streaming: true }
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
  const label = `提交审批决定：${decision === 'approve' ? '批准' : '拒绝'}`
  const prog = { kind: 'progress', steps: [label], nodes: [{ node: 'approval_gate', label }], streaming: true }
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
  if (debugBusy.value) return
  debugBusy.value = true
  debugError.value = ''
  try {
    const res = await apiFetch('/api/retrieval/debug', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query: debugQuery.value, site: debugSite.value || null, top_k: 6, top_n: 5 }),
    })
    debugResult.value = await res.json()
  } catch (e) {
    debugError.value = e.message || '检索失败'
  } finally {
    debugBusy.value = false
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
