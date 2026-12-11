/**
 * The OpenCode plugin: what it sends, and what it never does.
 *
 * The plugin runs inside OpenCode, so it is not a library the backend can
 * import. It is tested here instead: the payloads it builds are the
 * contract with the backend, and this is where that contract is written
 * down.
 *
 * The plugin is written for the shape of OpenCode v2: an object with an
 * id and a setup that asks for what it wants to hear.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';

import AgentPool from '../../plugin/opencode/agentpool';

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
  return new Promise((resolve) => setTimeout(resolve, 10));
}

const SESSION = {
  id: 'ses_000000000001aaaaaaaaaaaaaa',
  directory: '/home/user/project',
  title: 'OpenCode desteği',
  agent: 'build',
  model: { id: 'muse-ember-1.1-free', providerID: 'opencode', variant: 'medium' },
};

/** The OpenCode the plugin talks to, in a test. */
function fakeOpencode() {
  // A subscription is alive: it waits for the events that come after it.
  const queue: any[] = [];
  const waiters: ((event: any) => void)[] = [];
  const tools: Record<string, (event: any) => Promise<void>> = {};
  const sessions: Record<string, (event: any) => Promise<void>> = {};
  let cleanup: (() => void) | undefined;

  const ctx = {
    event: {
      subscribe: ({ types, signal }: { types: string[]; signal?: AbortSignal }) => ({
        [Symbol.asyncIterator]: () => ({
          next: (): Promise<{ value: any; done: boolean }> =>
            new Promise((resolve) => {
              const finish = () => resolve({ value: undefined, done: true });
              const take = () => {
                if (signal?.aborted) return finish();
                const event = queue.shift();
                if (event) return resolve({ value: event, done: false });
                waiters.push((next) => {
                  if (signal?.aborted) return finish();
                  if (!types.includes(next.type)) return take();
                  resolve({ value: next, done: false });
                });
                return undefined;
              };
              take();
              signal?.addEventListener?.('abort', finish);
            }),
        }),
      }),
    },
    tool: {
      hook: async (name: string, callback: (event: any) => Promise<void>) => {
        tools[name] = callback;
      },
    },
    session: {
      hook: async (name: string, callback: (event: any) => Promise<void>) => {
        sessions[name] = callback;
      },
    },
  };

  return {
    ctx,
    /** Put an event on the bus. */
    emit(event: any) {
      const waiter = waiters.shift();
      if (waiter) waiter(event);
      else queue.push(event);
    },
    tools,
    sessions,
    /** The plugin's cleanup, once it has been set up. */
    unload: () => cleanup?.(),
    setup: async () => {
      cleanup = await AgentPool.setup(ctx as any);
    },
  };
}

test('the plugin has the name OpenCode shows', () => {
  assert.equal(AgentPool.id, 'agentpool');
});

test('a session that appears is sent to the backend', async () => {
  const net = capture();
  const oc = fakeOpencode();
  try {
    await oc.setup();
    oc.emit({
      id: 'evt_1',
      type: 'session.created',
      properties: { sessionID: SESSION.id, info: SESSION },
    });
    await tick();

    assert.equal(net.deliveries.length, 1);
    const delivery = net.deliveries[0];
    assert.equal(delivery.url, 'http://127.0.0.1:38000/ingest/opencode');
    assert.equal(delivery.body.hook, 'event');
    assert.equal(delivery.body.event.type, 'session.created');
    assert.equal(delivery.body.event.properties.info.title, 'OpenCode desteği');
    assert.equal(delivery.body.session.id, SESSION.id);
    assert.equal(delivery.body.session.directory, '/home/user/project');
    assert.ok(delivery.body.delivery_id);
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
  const oc = fakeOpencode();
  try {
    await oc.setup();
    oc.emit({
      id: 'evt_1',
      type: 'session.created',
      properties: { sessionID: SESSION.id, info: SESSION },
    });
    await tick();

    assert.equal(net.checks.length, 1);
    assert.equal(net.checks[0], 'http://127.0.0.1:38000/api/health');
    assert.equal(net.deliveries.length, 1);
  } finally {
    net.restore();
  }
});

test('a prompt is sent with the text of it', async () => {
  const net = capture();
  const oc = fakeOpencode();
  try {
    await oc.setup();
    await oc.sessions['prompt']({
      sessionID: SESSION.id,
      messageID: 'msg_1',
      prompt: { text: 'selam' },
    });
    await tick();

    assert.equal(net.deliveries.length, 1);
    const body = net.deliveries[0].body;
    assert.equal(body.hook, 'chat.message');
    assert.equal(body.session_id, SESSION.id);
    assert.equal(body.prompt, 'selam');
  } finally {
    net.restore();
  }
});

test('a tool call is sent before and after it runs', async () => {
  const net = capture();
  const oc = fakeOpencode();
  try {
    await oc.setup();
    await oc.tools['execute.before']({
      tool: 'bash',
      sessionID: SESSION.id,
      messageID: 'msg_1',
      id: 'call_1',
      input: { command: 'make test' },
    });
    await oc.tools['execute.after']({
      tool: 'bash',
      sessionID: SESSION.id,
      messageID: 'msg_1',
      id: 'call_1',
      input: { command: 'make test' },
      status: 'completed',
    });
    await tick();

    assert.equal(net.deliveries.length, 2);
    assert.equal(net.deliveries[0].body.hook, 'tool.execute.before');
    assert.equal(net.deliveries[0].body.tool, 'bash');
    assert.deepEqual(net.deliveries[0].body.args, { command: 'make test' });
    assert.equal(net.deliveries[1].body.hook, 'tool.execute.after');
    assert.equal(net.deliveries[1].body.status, 'completed');
  } finally {
    net.restore();
  }
});

test('a broken event never breaks the session', async () => {
  const net = capture();
  const oc = fakeOpencode();
  try {
    await oc.setup();
    // None of these is what the plugin expects.
    oc.emit({ id: 'evt_1', type: 'session.created' });
    oc.emit({ id: 'evt_2', type: 'session.created', properties: {} });
    oc.emit({});
    await oc.tools['execute.before']({});
    await oc.tools['execute.after']({});
    await oc.sessions['prompt']({});
    await tick();
    // Nothing was sent, and nothing was thrown.
    assert.equal(net.deliveries.length, 0);
  } finally {
    net.restore();
  }
});

test('the parent of a subagent is known, so it can be named', async () => {
  const net = capture();
  const oc = fakeOpencode();
  try {
    await oc.setup();
    oc.emit({
      id: 'evt_1',
      type: 'session.created',
      properties: { sessionID: 'ses_parent', info: { ...SESSION, id: 'ses_parent' } },
    });
    oc.emit({
      id: 'evt_2',
      type: 'session.created',
      properties: {
        sessionID: 'ses_child',
        info: { ...SESSION, id: 'ses_child', parentID: 'ses_parent' },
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

test('the plugin stops hearing when it is unloaded', async () => {
  const net = capture();
  const oc = fakeOpencode();
  try {
    await oc.setup();
    oc.unload();
    oc.emit({
      id: 'evt_1',
      type: 'session.created',
      properties: { sessionID: SESSION.id, info: SESSION },
    });
    await tick();
    assert.equal(net.deliveries.length, 0);
  } finally {
    net.restore();
  }
});
