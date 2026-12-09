/**
 * The second source: the agents of OpenCode live in the same pool as the
 * agents of Claude Code, and the pool tells them apart.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';

import type { AgentView } from '../src/net/types';
import { harnessName, prettyModel } from '../src/scene/model';
import { familyColour } from '../src/ui/agentTree';
import { fullName } from '../src/scene/names';

function agent(over: Partial<AgentView> & { id: string; kind: AgentView['kind'] }): AgentView {
  return {
    status: 'working',
    label: '',
    session_id: null,
    parent_id: null,
    tool_use_id: null,
    subagent_type: null,
    tool_name: null,
    detail: null,
    cwd: null,
    created_at: 1,
    last_event_at: 1,
    started_at: 1,
    finished_at: null,
    event_count: 0,
    leaving_deadline: null,
    scene: 'pool',
    presentation: { mode: 'swim', slot: null, props: {} },
    ...over,
  };
}

test('the tools are named for a person', () => {
  assert.equal(harnessName('claude-code'), 'Claude Code');
  assert.equal(harnessName('opencode'), 'OpenCode');
});

test('a tool nobody knows keeps its own name', () => {
  assert.equal(harnessName('something-new'), 'something-new');
  assert.equal(harnessName(null), '');
  assert.equal(harnessName(undefined), '');
});

test('the model of a provider is named without the provider', () => {
  assert.equal(prettyModel('anthropic/claude-sonnet-4-5'), 'Sonnet 4.5');
  assert.equal(prettyModel('opencode/muse-ember-1.1-free'), 'Muse Ember 1.1 Free');
  assert.equal(prettyModel('openrouter/anthropic/claude-opus-5-5'), 'Opus 5.5');
});

test('the last part is the name of the model in every convention', () => {
  // A model that lives under an organisation, and one behind a gateway.
  assert.equal(prettyModel('opencode/some-org/model-x'), 'Model X');
  assert.equal(prettyModel('meta-llama/Llama-3-8B'), 'Llama 3 8B');
});

test('a model without a provider is still named', () => {
  assert.equal(prettyModel('claude-opus-5-5'), 'Opus 5.5');
  assert.equal(prettyModel('MiniMax-M3.1-Flash'), 'MiniMax M3.1 Flash');
});

test('a subagent of OpenCode takes the colour of its own session', () => {
  const parent = agent({ id: 'oc:session:ses_1', kind: 'session' });
  const child = agent({
    id: 'oc:sub:ses_2',
    kind: 'subagent',
    parent_id: 'oc:session:ses_1',
  });
  const colour = familyColour(child);
  assert.equal(colour, familyColour(parent));
  assert.notEqual(colour, null);
});

test('the two tools do not share the colour of a family', () => {
  const claude = agent({ id: 'session:s1', kind: 'session' });
  const opencode = agent({ id: 'oc:session:s1', kind: 'session' });
  assert.notEqual(familyColour(claude), familyColour(opencode));
});

test('the name of an OpenCode session is its own', () => {
  const session = agent({
    id: 'oc:session:ses_000000000001aaaaaaaaaaaaaa',
    kind: 'session',
    label: 'OpenCode desteği',
    cwd: '/home/user/project',
  });
  assert.equal(fullName(session), 'OpenCode desteği');
});

test('a session without a name falls back to its own id', () => {
  const session = agent({
    id: 'oc:session:ses_000000000001aaaaaaaaaaaaaa',
    kind: 'session',
    label: '',
    cwd: null,
  });
  // The prefix of the source is not part of the name.
  assert.equal(fullName(session), 'session ses_');
});
