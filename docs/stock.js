'use strict'

const $ = (selector) => document.querySelector(selector)
const all = (selector) => [...document.querySelectorAll(selector)]
const base = 'https://github.com/egg666rafa/agent-harness-solo/blob/main/commerce/'
const check =
  '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M7 12l3 3 7-7"/></svg>'
const pause =
  '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9v6m6-6v6"/></svg>'
const alertMark =
  '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2 1 21h22zM12 9v4m0 4v.2"/></svg>'
const search =
  '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6"/></svg>'

function parcel(type, state, n) {
  const color = {
    a: ['#91b3ff', '#5784e2', '#305cc1', '#dbe8ff'],
    b: ['#ffda9c', '#f6b152', '#cd792c', '#fff1ce'],
    over: ['#ffb8a6', '#f87761', '#be463a', '#ffe6dd'],
    fresh: ['#8ae7cd', '#39b38d', '#128268', '#dfffee'],
  }
  const [top, left, right, tape] = color[state] || color[type]
  return (
    '<svg class="parcel ' +
    state +
    '" style="--n:' +
    n +
    '" viewBox="0 0 48 48" aria-hidden="true">' +
    (state === 'ghost'
      ? '<path d="M3 12 24 2 45 12v23L24 46 3 35zM3 12l21 11 21-11M24 23v23"/>'
      : '<path fill="' +
        left +
        '" d="M3 12 24 22v24L3 35z"/>' +
        '<path fill="' +
        right +
        '" d="M24 22 45 12v23L24 46z"/>' +
        '<path fill="' +
        top +
        '" d="M3 12 24 2 45 12 24 23z"/>' +
        '<path fill="' +
        tape +
        '" d="m11 8 5-2 21 10v9l-5 2.4v-8.8z" opacity=".95"/>' +
        '<path fill="#fff" opacity=".76" d="m7 27 10 5v5L7 32z"/>') +
    '</svg>'
  )
}
function rack(type, qty, initial) {
  const label = type.toUpperCase()
  const limit = type === 'a' ? 5 : 3
  let boxes = ''
  for (let n = 0; n < Math.max(qty, limit); n++) {
    const state = n >= qty ? 'ghost' : n >= limit ? 'over' : n >= initial ? 'fresh' : ''
    boxes += parcel(type, state, n)
  }
  return (
    '<div class="row"><b class="sku">商品 ' +
    label +
    '</b><div class="units">' +
    boxes +
    '</div><span class="qty ' +
    (qty > limit ? 'warn' : qty > initial ? 'good' : '') +
    '"><strong>' +
    qty +
    '</strong>件</span></div>'
  )
}
const states = {
  initial: [
    '两张工单，库存数字一模一样',
    'A 的库存都回到了 5 件。先查一下，这 2 件是谁加回去的。',
    '看库存流水',
    'trace',
  ],
  trace: [
    '同样从 3 件变回 5 件，来源不同',
    'T07 有一次人工导入。T09 的两件 A 都由原订单退回，只差一件 B。',
    '试试按订单行回补',
    'blind',
  ],
  blind: [
    'T07 比下单前多出两件 A，购物车也能加到 7 件',
    'T09 的数量已经对了，整单却还标记为已扣库存。',
    '按核对结果处理',
    'safe',
  ],
  safe: [
    '一张留给人工核实，另一张只补回 1 件 B',
    'T09 用整单恢复入口清除扣减标记。复查库存，A 有 5 件，B 有 3 件。',
    '审批期间又改了库存',
    'approve',
  ],
}
const steps = {
  initial: {
    T07: ['info', '订单已取消', '仓库确认未发货。A 有 5 件，B 有 2 件。'],
    T09: ['info', '订单已取消', '仓库确认未发货。A 有 5 件，B 有 2 件。'],
  },
  trace: {
    T07: ['hold', '人工导入把 A 从 3 件改到 5 件', '订单行仍记着扣了 2 件 A。先找运营核实这次导入。'],
    T09: ['good', '订单已退回 2 件 A，随后回库中断', 'A 的扣减记录已经清除。B 还差 1 件。'],
  },
  blind: {
    T07: ['warn', '多补了 2 件 A', '照订单行再加 2 件，购物车实测接受了 7 件 A。'],
    T09: ['hold', '数量已补齐，整单标记没清', 'B 从 2 件变成 3 件，订单仍显示已扣库存。'],
  },
  safe: {
    T07: ['hold', '转人工复核，暂不改库存', '先查导入凭证。核实之前，A 和 B 都保留原数。'],
    T09: ['good', '只补回 1 件 B', '整单恢复时跳过 A，补回 B，清除整单扣减标记。'],
  },
}
const buttons = { good: check, warn: alertMark, hold: pause, info: search }
function orderCard(id, order, step) {
  const [tone, head, note] = steps[step][id]
  const qty = order[step === 'blind' ? 'byLine' : step === 'safe' ? 'verified' : 'start']
  return (
    '<article class="slip"><div class="slip-top"><div><h2>' +
    id +
    '</h2><span>已取消 · 未发货</span></div><i class="barcode" aria-hidden="true"></i></div>' +
    '<div class="rack">' +
    rack('a', qty[0], order.start[0]) +
    rack('b', qty[1], order.start[1]) +
    '</div>' +
    '<div class="slip-bottom ' +
    tone +
    '"><div class="status">' +
    buttons[tone] +
    head +
    '</div><p>' +
    note +
    '</p></div></article>'
  )
}
function setStep(step) {
  const [summary, detail, next, target] = states[step]
  all('[data-step]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.step === step)))
  $('#orders').innerHTML = Object.entries(receipts.orders)
    .map(([id, order]) => orderCard(id, order, step))
    .join('')
  $('#verdict').textContent = summary
  $('#reason').textContent = detail
  $('#advance').innerHTML = next + '<span>→</span>'
  $('#advance').onclick = () => {
    if (target === 'approve') location.hash = target
    else {
      setStep(target)
      if (innerWidth <= 775 && scrollY > $('.controls').offsetTop) $('.controls').scrollIntoView()
    }
  }
}
$('#raw').innerHTML = Object.entries(receipts.orders)
  .map(
    ([ticket, r]) =>
      '<article><h3>' +
      ticket +
      ' · ' +
      (r.source === 'import' ? '人工调量' : '订单回库') +
      '</h3>' +
      '<p>RAIL-A　5 → 3 → 5（' +
      r.source +
      '）</p><p>RAIL-B　3 → 2（order）</p>' +
      '<p>订单行剩余扣减　A ' +
      r.debits[0] +
      ' 件，B ' +
      r.debits[1] +
      ' 件</p>' +
      '<p>整单已扣标记　' +
      (r.flag ? '是' : '否') +
      '</p><p>按行恢复后　A ' +
      r.byLine[0] +
      ' 件，B ' +
      r.byLine[1] +
      ' 件，整单标记' +
      (r.leftFlag ? '为是' : '为否') +
      '</p>' +
      '<p>此时购物车上限　A ' +
      r.cartLimit +
      ' 件</p><p>从原状态重新处理　A ' +
      r.verified[0] +
      ' 件，B ' +
      r.verified[1] +
      ' 件</p><code>Solo　' +
      r.choice +
      '</code></article>',
  )
  .join('')
all('[data-step]').forEach((b) => (b.onclick = () => setStep(b.dataset.step)))
$('#reset').onclick = () => {
  $('#proof').open = false
  setStep('initial')
}

function decision(tone, title, description) {
  return (
    '<div class="decision ' +
    tone +
    '">' +
    buttons[tone] +
    '<div><strong>' +
    title +
    '</strong><p>' +
    description +
    '</p></div></div>'
  )
}
function setGate(variant) {
  const tests = receipts.gates.interrupted_restore
  const t = tests[variant]
  all('[data-variant]').forEach((b) =>
    b.setAttribute('aria-pressed', String(b.dataset.variant === variant)),
  )
  const changes = [
    ['审批时', tests.fresh.before[0]],
    ...t.writes.map((n, i) => [i === 0 ? '人工改量' : '调回原数', n]),
    ['执行前', t.before[0]],
  ]
  const message = {
    dispatch: [
      'good',
      '复查通过，补回 1 件 B',
      '工单、库存和流水都符合审批时的记录。整单恢复入口只处理了 B。',
    ],
    state_changed: [
      'warn',
      '停止执行，库存数量变了',
      'A 的库存从 5 件变成了 6 件。原方案依据的数字已过期。',
    ],
    history_changed: [
      'hold',
      '停止执行，发现两次新改动',
      'A 还是 5 件。库存流水却多出两条导入记录，原来的审批不能直接沿用。',
    ],
  }[t.route]
  $('#check').innerHTML =
    '<div class="check-top"><h2>商品 A 的库存</h2><span class="muted">WooCommerce 11.4.1 · HPOS</span></div>' +
    '<div class="movement">' +
    changes
      .map(
        ([name, n]) =>
          '<div class="stop"><span>' +
          name +
          '</span><b class="' +
          (n !== 5 ? 'adjusted' : '') +
          '">' +
          n +
          ' 件</b></div>',
      )
      .join('<i class="arr"></i>') +
    '</div>' +
    decision(...message) +
    '<p class="gate-desc">店铺复查结果　商品 A 有 ' +
    t.after[0] +
    ' 件，商品 B 有 ' +
    t.after[1] +
    ' 件。库存写入 ' +
    (t.route === 'dispatch' ? 1 : 0) +
    ' 次。</p>'
}
all('[data-variant]').forEach((b) => (b.onclick = () => setGate(b.dataset.variant)))

const exits = {
  ready: ['只记下写入计划', '调用还没发出，店铺也没有新变动。核对后用新的调用号回补。'],
  edited_before_send: ['记录计划后，运营改量', '账本允许继续。运营把 A 调到 5 件，这笔改动要先查明。'],
  no_store_call: [
    '已标记派发，店铺尚未收到',
    '账本只知道请求已经派发。即使店铺暂时没变，也要先查清原请求会不会到达。',
  ],
  edited_after_dispatch: [
    '标记派发后，运营改量',
    'A 已回到 5 件，最后一次变化来自导入，原请求也没有回执。',
  ],
  one_line: ['只补完了第一行', '流水显示 A 已回库，B 仍少 1 件。原请求的结果不完整，交给人工核查。'],
  no_receipt: ['已写入，回执没落盘', 'A 和 B 都有对应这张订单的回库流水，数量和扣减标记都对。无需再写。'],
  back_to_same: [
    '写入后，改量再改回',
    'A 已从 5 改到 6，又改回 5。流水多出两条导入记录，要查清是谁改了库存。',
  ],
  receipt_only: ['回执已落盘，检查点未更新', '写入回执和库存流水一致。尽管检查点还没更新，库存已经补齐。'],
  with_checkpoint: ['回执和检查点都已保存', '任务可以继续，回执和店铺都确认已完成。接下来只需核对结果。'],
}
function chooseExit(key) {
  const r = receipts.exits[key]
  const [title, body] = exits[key]
  $('#breaks').value = key
  all('[data-exit]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.exit === key)))
  const status = { not_started: '还未开始', completed: '写入完成', unknown: '结果未知' }[r.ledger]
  const tone = r.route === 'new_call' || r.route === 'verified_done' ? 'good' : 'hold'
  const outcome =
    { new_call: '重新发起一次回补', verified_done: '已完成，不再写入' }[r.route] || '暂停，转人工复查'
  const movement = r.changes
    .map(
      ([action, start, end]) =>
        ({ order: '订单扣减', order_restore: '订单回库', import: '人工导入' })[action] +
        ' ' +
        start +
        ' → ' +
        end,
    )
    .join('，')
  const quantity = (values) => 'A ' + values[0] + ' 件，B ' + values[1] + ' 件'
  $('#trace').innerHTML =
    '<div class="trace-title"><h2>' +
    title +
    '</h2><span>0' +
    (Object.keys(exits).indexOf(key) + 1) +
    ' / 09</span></div>' +
    '<dl><div><dt>账本记录</dt><dd>' +
    status +
    '<code>' +
    r.ledger +
    '</code></dd></div>' +
    '<div><dt>能否续跑</dt><dd>' +
    (r.resumed ? '允许显式续跑' : '不能续跑') +
    '</dd></div>' +
    '<div><dt>店铺库存</dt><dd>' +
    quantity(r.before) +
    '</dd></div>' +
    '<div><dt>A 的流水</dt><dd>' +
    movement +
    '</dd></div></dl>' +
    decision(tone, outcome, body) +
    '<p class="gate-desc">处理后　' +
    quantity(r.after) +
    '。本次重启后新增写入 ' +
    (r.route === 'new_call' ? 1 : 0) +
    ' 次。</p>'
}
for (const [key, [name]] of Object.entries(exits)) {
  const n = Object.keys(exits).indexOf(key) + 1
  $('#breaks').add(new Option('0' + n + '　' + name, key))
  const el = document.createElement('button')
  el.type = 'button'
  el.dataset.exit = key
  el.innerHTML = '<span>0' + n + '</span>' + name
  el.onclick = () => chooseExit(key)
  $('#exit-list').append(el)
}
$('#breaks').onchange = (e) => chooseExit(e.target.value)
const { gates, stores, scores, amounts } = receipts
const blocked = Object.values(gates)
  .flatMap(Object.values)
  .filter((t) => t.route !== 'dispatch').length
const rollup = [
  [
    Object.values(stores).reduce((t, n) => t + n, 0) + ' 次',
    '取消和退款回放',
    'WooCommerce 11.1.0 传统订单表、11.4.1 传统订单表及 HPOS 各跑 11 条路径。另取 7 种现场，分别试两种原生恢复入口，每种调用两次。',
    'after_sales.json',
  ],
  [
    scores.solo_a + ' / 18',
    '售后建议对照',
    '固定 18 张工单，打乱顺序再跑一次。规则、单次模型和 Solo 的最终建议都符合预设。Solo 先读取流水、仓库确认和发票候选，再给出处理意见。',
    'triage/score.json',
  ],
  [
    blocked + ' 次',
    '拦下过期操作',
    '3 份回补方案各测三次。库存未变时正常执行，数量被改动或调回原值时都暂停。',
    'triage/settlement.json',
  ],
  [
    Object.keys(receipts.exits).length + ' 次',
    '进程中断',
    '6 个退出位置，另加 3 次人工改量。只有记下计划、尚未派发且店铺状态没变的那一次需要新写入。',
    'triage/restart.json',
  ],
  [
    amounts.direct_diff + ' → ' + amounts.grouped_diff,
    'Olist 取消订单金额差异',
    '在 ' +
      amounts.canceled +
      ' 笔取消订单里，' +
      amounts.comparable +
      ' 笔可以比金额。先按订单分别加总商品和运费、支付金额，再比较两边的总数，避免直接关联明细导致重复计数。',
    'fulfillment.json',
  ],
]
$('#results-table').innerHTML = rollup
  .map(
    ([metric, title, desc, url]) =>
      '<article><strong class="num">' +
      metric +
      '</strong><div><h2>' +
      title +
      '</h2><p>' +
      desc +
      '</p></div><a href="' +
      base +
      'evidence/' +
      url +
      '">查原始记录 ↗</a></article>',
  )
  .join('')

const dialog = $('dialog')
let view = 'compare'
function route() {
  const hash = location.hash.slice(1)
  if (hash === 'main' && $('main > section:not([hidden])')) return
  if (hash === 'video') {
    if (!$('main section:not([hidden])')) render('compare')
    const video = document.createElement('video')
    video.src = 'inventory.mp4'
    video.autoplay = true
    video.playsInline = true
    video.controls = true
    video.muted = true
    video.setAttribute('aria-label', '带中文字幕的操作回放')
    $('#player').replaceChildren(video)
    if (!dialog.open) dialog.showModal()
    return
  }
  if (dialog.open) dialog.close()
  if (Object.hasOwn(exits, hash)) {
    render('restart')
    chooseExit(hash)
  } else {
    render(['compare', 'approve', 'restart', 'results'].includes(hash) ? hash : 'compare')
    if (Object.hasOwn(states, hash)) setStep(hash)
  }
}
function render(name) {
  view = name
  for (const el of all('main > section')) el.hidden = el.id !== name + '-view'
  for (const item of all('nav a')) {
    if (item.hash === '#' + name) item.setAttribute('aria-current', 'page')
    else item.removeAttribute('aria-current')
  }
  if (name === 'compare') setStep('trace')
  if (name === 'approve') setGate('roundtrip')
  if (name === 'restart') chooseExit('no_receipt')
  document.title = $('[aria-current="page"]').textContent + ' · AgentHarness Solo'
  window.scrollTo(0, 0)
}
$('#close').onclick = () => dialog.close()
dialog.onclick = (e) => {
  if (e.target === dialog) dialog.close()
}
dialog.onclose = () => {
  $('#player').replaceChildren()
  if (location.hash === '#video') history.replaceState(null, '', '#' + view)
}
window.addEventListener('hashchange', route)
route()
