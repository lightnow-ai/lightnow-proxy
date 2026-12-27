const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs/promises');
const os = require('node:os');
const stage = require('./download-candidate.cjs');

const assets = Array.from({length: 9}, (_, id) => ({ id, name: 'file-' + id, state: 'uploaded', size: 2 }));
const draft = { draft: true, tag_name: 'candidate-v2.0.0', assets };
async function run(t, releases) {
  const parent = await fs.mkdtemp(os.tmpdir() + '/client-release-');
  t.after(() => fs.rm(parent, { recursive: true, force: true }));
  const directory = parent + '/out';
  const github = {
    paginate: async () => releases,
    rest: { repos: { getReleaseAsset: async ({ asset_id, headers }) => {
      assert.equal(headers.accept, 'application/octet-stream');
      return { data: Uint8Array.of(0xff, asset_id).buffer };
    } } },
  };
  await stage({ github, context: {repo: {}}, tag: 'v2.0.0', directory });
  return directory;
}
test('copy original draft bytes without transformation', async t => {
  const target = await run(t, [draft, {...draft, draft: false}]);
  assert.deepEqual(await fs.readFile(target + '/file-3'), Buffer.from([255, 3]));
});
test('refuse missing, ambiguous or unsafe inputs', async t => {
  for (const releases of [
    [], [draft, draft], [{...draft, draft: false}], [{...draft, tag_name: 'candidate-v2.0.1'}],
    [{...draft, assets: assets.slice(0, 8)}],
    [{...draft, assets: [{...assets[0], name: '../out'}, ...assets.slice(1)]}],
  ]) await assert.rejects(run(t, releases));
});
