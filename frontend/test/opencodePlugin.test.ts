/**
 * The OpenCode plugin: what it sends, and what it never does.
 *
 * The plugin runs inside OpenCode, so it is not a library the backend can
 * import. It is tested here instead: the payloads it builds are the
 * contract with the backend, and this is where that contract is written
 * down.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { AgentPoolPlugin } from '../../plugin/opencode/agentpool';

/** What the plugin posted, and where. */
type Delivery = { url: string; body: any };

/** Take the place of the backend and keep what the plugin sends. */
function capture(): {
  deliveries: Delivery[];
  checks: string[];
  restore: () => void;
} {
  const deliveries: Delivery[] = [];
  const checks: string[] = [];
  const original = globalThis.fetch;
  globalThis.fetch = ((url: string, init: any) => {
    if (String(url).endsWith('/api/health')) {
      // The plugin asks whether the pool is running before it posts.
      checks.push(String(url));
      return Promise.resolve({ ok: true } as any);
    }
    deliveries.push({ url: String(url), body: JSON.parse(init.body) });
    return Promise.resolve({ ok: true } as any);
  }) as any;
  return {
    deliveries,
    checks,
    restore: () => {
      globalThis.fetch = original;
    },
  };
}

/** Let the promises the plugin started settle. */
function tick(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 5));
}

const SESSION = {
  id: 'ses_000000000001aaaaaaaaaaaaaa',
  directory: '/home/user/project',
  title: 'OpenCode desteği',
  agent: 'build',
  model: { id: 'muse-ember-1.1-free', providerID: 'opencode', variant: 'medium' },
};

test('a session that appears is sent to the backend', async () => {
  const net = capture();
  try {
    const hooks = await AgentPoolPlugin();
    await hooks.event({
      event: {
        id: 'evt_1',
        type: 'session.created',
        properties: { sessionID: SESSION.id, info: SESSION },
      },
    });
    await tick();

    assert.equal(net.deliveries.length, 1);
    const delivery = net.deliveries[0];
    assert.equal(delivery.url, 'http://127.0.0.1:38000/ingest/opencode');
    assert.equal(delivery.body.hook, 'event');
    assert.equal(delivery.body.event.type, 'session.created');
    assert.equal(delivery.body.session.id, SESSION.id);
    assert.equal(delivery.body.session.directory, '/home/user/project');
    assert.ok(delivery.body.delivery_id);
  } finally {
    net.restore();
  }
});

test('a prompt is sent with the text of it', async () => {
  const net = capture();
  try {
    const hooks = await AgentPoolPlugin();
    await hooks.event({
      event: {
        id: 'evt_1',
        type: 'session.created',
        properties: { sessionID: SESSION.id, info: SESSION },
      },
    });
    await tick();
    net.deliveries.length = 0;

    await hooks['chat.message'](
      { sessionID: SESSION.id, messageID: 'msg_1', model: SESSION.model, agent: 'build' },
      { message: { id: 'msg_1', role: 'user' }, parts: [{ type: 'text', text: 'selam' }] },
    );
    await tick();

    assert.equal(net.deliveries.length, 1);
    const body = net.deliveries[0].body;
    assert.equal(body.hook, 'chat.message');
    assert.equal(body.session_id, SESSION.id);
    assert.deepEqual(body.parts, [{ type: 'text', text: 'selam' }]);
    assert.equal(body.model.variant, 'medium');
  } finally {
    net.restore();
  }
});

test('a tool call is sent before and after it runs', async () => {
  const net = capture();
  try {
    const hooks = await AgentPoolPlugin();
    await hooks.event({
      event: {
        id: 'evt_1',
        type: 'session.created',
        properties: { sessionID: SESSION.id, info: SESSION },
      },
    });
    await tick();
    net.deliveries.length = 0;

    await hooks['tool.execute.before'](
      { tool: 'bash', sessionID: SESSION.id, callID: 'call_1' },
      { args: { command: 'make test' } },
    );
    await hooks['tool.execute.after'](
      { tool: 'bash', sessionID: SESSION.id, callID: 'call_1', args: { command: 'make test' } },
      { title: 'make test', output: 'ok' },
    );
    await tick();

    assert.equal(net.deliveries.length, 2);
    assert.equal(net.deliveries[0].body.hook, 'tool.execute.before');
    assert.equal(net.deliveries[0].body.tool, 'bash');
    assert.deepEqual(net.deliveries[0].body.args, { command: 'make test' });
    assert.equal(net.deliveries[1].body.hook, 'tool.execute.after');
    assert.equal(net.deliveries[1].body.title, 'make test');
  } finally {
    net.restore();
  }
});

test('the pool is asked whether it is running before the first event', async () => {
  /**
   * The Claude Code plugin starts the backend on SessionStart, so a pool
   * that is opened with a Claude Code session is always there. An
   * OpenCode session that comes first must find the same thing.
   */
  const net = capture();
  try {
    const hooks = await AgentPoolPlugin();
    await hooks.event({
      event: {
        id: 'evt_1',
        type: 'session.created',
        properties: { sessionID: SESSION.id, info: SESSION },
      },
    });
    await tick();

    assert.equal(net.checks.length, 1);
    assert.equal(net.checks[0], 'http://127.0.0.1:38000/api/health');
    // The event went out after the check, not before it.
    assert.equal(net.deliveries.length, 1);
  } finally {
    net.restore();
  }
});

test('a broken event never breaks the session', async () => {
  const net = capture();
  try {
    const hooks = await AgentPoolPlugin();
    // Nothing here is what the plugin expects.
    await hooks.event({ event: null });
    await hooks.event({ event: { type: 'session.created' } });
    await hooks.event({});
    await hooks['chat.message']({}, {});
    await hooks['tool.execute.before']({}, {});
    await hooks['tool.execute.after']({}, {});
    await tick();
    // Nothing was sent, and nothing was thrown.
    assert.equal(net.deliveries.length, 0);
  } finally {
    net.restore();
  }
});

test('the parent of a subagent is known, so it can be named', async () => {
  const net = capture();
  try {
    const hooks = await AgentPoolPlugin();
    await hooks.event({
      event: {
        id: 'evt_1',
        type: 'session.created',
        properties: { sessionID: 'ses_parent', info: { ...SESSION, id: 'ses_parent' } },
      },
    });
    await hooks.event({
      event: {
        id: 'evt_2',
        type: 'session.created',
        properties: {
          sessionID: 'ses_child',
          info: { ...SESSION, id: 'ses_child', parentID: 'ses_parent' },
        },
      },
    });
    await tick();

    const last = net.deliveries[net.deliveries.length - 1].body;
    assert.equal(last.session.parentID, 'ses_parent');
    // The parent is a session, so it has no parent of its own.
    assert.equal(last.session.parentParentID, undefined);
  } finally {
    net.restore();
  }
});
