const assert = require('node:assert/strict');
const test = require('node:test');
const resolve = require('./resolve-release-artifact.cjs');
module.exports = async ({ github: nativeGithub, context: nativeContext, core: nativeCore } = {}) => {
  const context = nativeContext ?? { repo: { owner: 'lightnow-ai', repo: 'client' }, sha: 'exact' };
  const good = { id: 7, head_sha: context.sha, head_branch: 'main', event: 'push', status: 'completed', conclusion: 'success' };

  async function check(responses) {
    let calls = 0;
    const outputs = [];
    const github = nativeGithub ?? { rest: { actions: {} } };
    // Keep the action's real Octokit/context/core boundary, but never call GitHub
    // or select a real release in this source-only contract test.
    github.rest.actions.listWorkflowRuns = async options => {
      assert.equal(options.owner, context.repo.owner);
      assert.equal(options.repo, context.repo.repo);
      assert.equal(options.head_sha, context.sha);
      assert.equal(options.branch, 'main');
      return { data: { workflow_runs: responses[Math.min(calls++, responses.length - 1)] } };
    };
    const core = {
      setOutput: (key, value) => { outputs.push([key, value]); nativeCore?.setOutput(key, value); },
      info: nativeCore?.info ?? (() => {}),
    };
    await resolve({ github, context, core, wait: async () => {} });
    assert.deepEqual(outputs, [['run-id', 7]]);
  }

  const cases = [
    test('reuse exact successful native main run', () => check([[good]])),
    test('wait for the same source run to finish', () => check([[{ ...good, status: 'in_progress' }], [good]])),
  ];
  for (const changed of [{ head_sha: 'other' }, { head_branch: 'other' }, { event: 'pull_request' }, { conclusion: 'failure' }]) {
    cases.push(test(`reject incompatible source evidence ${JSON.stringify(changed)}`, async () => {
      await assert.rejects(check([[{ ...good, ...changed }]]));
    }));
  }
  cases.push(test('missing native evidence never triggers rebuilding', async () => {
    await assert.rejects(check([[]]));
  }));
  await Promise.all(cases);
};

if (require.main === module) module.exports();
