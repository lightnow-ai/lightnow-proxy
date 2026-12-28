// Only the signed assets are eligible. Never publish or mutate the staging draft.
const { mkdir, writeFile } = require('node:fs/promises');
module.exports = async ({ github, context, tag, directory = 'candidate' }) => {
  const repo = context.repo;
  const releases = await github.paginate(github.rest.repos.listReleases, { ...repo, per_page: 100 });
  const drafts = releases.filter(r => r.draft && r.tag_name === 'candidate-' + tag);
  if (drafts.length !== 1 || drafts[0].assets.length !== 9) {
    throw new Error('Expected exactly one candidate draft with nine signed release assets');
  }
  await mkdir(directory);
  for (const asset of drafts[0].assets) {
    if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]+$/.test(asset.name) || asset.state !== 'uploaded' ||
        asset.size < 1 || asset.size > 64 * 1024 * 1024) throw new Error('Invalid candidate asset');
    const { data } = await github.rest.repos.getReleaseAsset({
      ...repo, asset_id: asset.id, headers: { accept: 'application/octet-stream' },
    });
    await writeFile(directory + '/' + asset.name, Buffer.from(data), { flag: 'wx' });
  }
};
