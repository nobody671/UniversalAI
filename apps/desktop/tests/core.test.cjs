const test = require('node:test')
process.env.UNIVERSAL_TEST = '1'
const assert = require('node:assert/strict')
const { start, modelStorage, storageDirectory } = require('../dist/backend')

test('model storage uses profile or an explicit override', () => {
  const env = {USERPROFILE:'C:/Users/test'}
  assert.deepEqual(modelStorage(env), {path:'C:\\Users\\test\\.ollama\\models',configured:false})
  const override = modelStorage({...env,OLLAMA_MODELS:'"D:\\Models folder"'})
  assert.deepEqual(override,{path:'D:\\Models folder',configured:true})
})

test('storage action only opens an existing local directory', async () => {
  await assert.rejects(storageDirectory(__filename))
  await assert.rejects(storageDirectory('https://invalid.example'))
  await assert.rejects(storageDirectory('\\\\server\\share'))
  await assert.rejects(storageDirectory(__filename + '.missing'))
  assert.equal(await storageDirectory(__dirname),__dirname)
})
const delay = require('node:timers/promises').setTimeout

test('missing interpreter', async () => {
  const core = start(require('node:path').join(__dirname, 'missing-fixture', 'python.exe'))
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
