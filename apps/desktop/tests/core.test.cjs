const test = require('node:test')
process.env.UNIVERSAL_TEST = '1'
const assert = require('node:assert/strict')
const { start } = require('../dist/backend')
const delay = require('node:timers/promises').setTimeout

test('missing interpreter', async () => {
  const core = start('Z:/nonexistent-universalai/python.exe')
  await core.exited
  assert.equal(await core.check(), 'missing')
})

test('real startup timeout', async () => {
  const core = start(undefined, 1)
  await core.exited
  assert.equal(await core.check(), 'timeout')
})

test('real health and shutdown', async t => {
  const core = start()
  t.after(() => core.stop())
  while (await core.check() === 'starting') await delay(50)
  assert.equal(await core.check(), 'online')
})
