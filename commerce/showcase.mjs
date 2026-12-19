import { createRequire } from 'node:module'
import assert from 'node:assert/strict'
const require = createRequire(import.meta.url)
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright')
const base = process.env.DEMO_URL || new URL('../docs/index.html', import.meta.url).href
const errors = []
const browser = await chromium.launch({ channel: 'chrome', headless: true })
try {
  const page = await browser.newPage({ locale: 'zh-CN', reducedMotion: 'reduce' })
  page.setDefaultTimeout(12000)
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('response', (r) => {
    if (r.status() >= 400) errors.push(r.url() + ' ' + r.status())
  })
  const at = (selector) => page.locator(selector)
  const click = (selector) => at(selector).click()
  const read = (selector) => at(selector).innerText()
  const navigate = async (name) => {
    await page.goto(base + '#' + name, { waitUntil: 'domcontentloaded' })
    await at('main > section:not([hidden]) h1').waitFor()
  }
  const fits = async () => {
    const result = await page.evaluate(() => {
      const rows = [document.documentElement, ...document.querySelectorAll('dialog[open]')]
      return rows
        .filter((el) => el.scrollWidth > el.clientWidth + 1)
        .map((el) => [el.tagName, el.scrollWidth, el.clientWidth])
    })
    assert.deepEqual(result, [], page.url() + ' @ ' + page.viewportSize().width)
  }
  const movie = async () => {
    await at('dialog[open] video').waitFor()
    await page.waitForFunction(
      () => {
        const v = document.querySelector('video')
        return v?.readyState >= 2 && v.duration > 20 && v.videoWidth === 1920 && v.videoHeight === 1080
      },
      null,
      { timeout: 45000 },
    )
    await at('video').evaluate((v) => {
      v.pause()
      v.currentTime = v.duration - 1
    })
    await page.waitForFunction(
      () => {
        const v = document.querySelector('video')
        return v.readyState >= 2 && !v.seeking && v.currentTime > v.duration - 2
      },
      null,
      { timeout: 45000 },
    )
    await fits()
    await page.keyboard.press('Escape')
    await at('video').waitFor({ state: 'detached' })
    assert(!page.url().endsWith('#video'))
  }
  await navigate('main')
  const stock = async (values) => {
    assert.deepEqual((await at('.qty strong').allTextContents()).map(Number), values)
    assert.deepEqual(
      await at('.units').evaluateAll((rows) =>
        rows.map((el) => el.querySelectorAll('.parcel:not(.ghost)').length),
      ),
      values,
    )
  }
  await at('#compare-view').waitFor()
  await click('#reset')
  await stock([5, 2, 5, 2])
  await click('#advance')
  assert((await read('#orders')).includes('人工导入'))
  await stock([5, 2, 5, 2])
  await click('#advance')
  await stock([7, 3, 5, 3])
  assert.equal(await at('.parcel.over').count(), 2)
  await click('#advance')
  await stock([5, 2, 5, 3])
  assert.equal(await at('.parcel.fresh').count(), 1)
  await click('#proof summary')
  assert((await read('#raw')).includes('A 7 件'))
  assert((await read('#raw')).includes('整单标记为是'))
  await click('#advance')
  await at('#approve-view').waitFor()
  for (const [state, n, text] of [
    ['fresh', 2, '写入 1 次'],
    ['changed', 3, '写入 0 次'],
    ['roundtrip', 4, '写入 0 次'],
  ]) {
    await click('[data-variant="' + state + '"]')
    assert.equal(await at('#check .stop').count(), n)
    assert((await read('#check')).includes(text))
  }
  await click('#approve-view .cta')
  await at('#restart-view').waitFor()
  const exits = await at('#breaks option').evaluateAll((opts) => opts.map((el) => el.value))
  assert.equal(exits.length, 9)
  const results = { resumed: 0, write: 0, verified: 0, review: 0, unknown: 0 }
  for (const key of exits) {
    await click('[data-exit="' + key + '"]')
    assert.equal(await at('#breaks').inputValue(), key)
    const detail = await read('#trace')
    assert(!detail.includes('undefined'))
    if (detail.includes('允许显式续跑')) results.resumed++
    if (detail.includes('新增写入 1 次')) results.write++
    if (detail.includes('已完成，不再写入')) results.verified++
    if (detail.includes('转人工复查')) results.review++
    if (detail.includes('结果未知')) results.unknown++
  }
  assert.deepEqual(results, { resumed: 3, write: 1, verified: 3, review: 5, unknown: 5 })
  await click('#restart-view .cta')
  await at('#results-view').waitFor()
  assert.equal(await at('#results-table article').count(), 5)
  assert((await read('#results-table')).includes('59 → 2'))
  await navigate('blind')
  await stock([7, 3, 5, 3])
  await navigate('no_receipt')
  assert((await read('#trace')).includes('已完成，不再写入'))
  for (const width of [1440, 1024, 920, 776, 768, 390, 320]) {
    await page.setViewportSize({ width, height: 844 })
    await navigate('compare')
    for (const name of ['initial', 'trace', 'blind', 'safe']) {
      await click('[data-step="' + name + '"]')
      await fits()
    }
    if (!(await at('#proof').evaluate((el) => el.open))) await click('#proof summary')
    await fits()
    await click('#reset')
    assert(!(await at('#proof').evaluate((el) => el.open)))
    await navigate('approve')
    for (const name of ['fresh', 'changed', 'roundtrip']) {
      await click('[data-variant="' + name + '"]')
      await fits()
    }
    await navigate('restart')
    for (const key of exits) {
      if (await at('#breaks').isVisible()) await at('#breaks').selectOption(key)
      else await click('[data-exit="' + key + '"]')
      assert.equal(await at('[data-exit="' + key + '"]').getAttribute('aria-pressed'), 'true')
      await fits()
    }
    await navigate('results')
    await at('#results-view').waitFor()
    await fits()
  }
  if (!process.argv.includes('--skip-video')) {
    await click('.film')
    await movie()
    await page.goto('about:blank')
    await navigate('video')
    await movie()
  }
  assert.deepEqual(errors, [])
  console.log('Passed', base)
} finally {
  await browser.close()
}
