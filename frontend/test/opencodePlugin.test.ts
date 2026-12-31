/**
 * The OpenCode plugin: what it sends, and what it never does.
 *
 * The plugin runs inside OpenCode, so it is not a library the backend can
 * import. It is tested here instead: the payloads it builds are the
 * contract with the backend, and this is where that contract is written
 * down.
 *
 * The plugin is written for the shape of OpenCode v2: an object with an
 * id and a setup that asks for what it wants to hear. The events and the
 * answers of the fake OpenCode below have the shapes that were captured from
 * a running OpenCode 2.7.0: the payload of an event is in `data`.
 */

import { mock, test } from 'node:test';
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

/** A session, as `ctx.session.get` answers. */
const SESSION = {
  id: 'ses_000000000001aaaaaaaaaaaaaa',
  projectID: 'prj_1',
  cost: 0,
  location: { directory: '/home/user/project' },
  title: 'OpenCode desteği',
  agent: 'build',
  model: { id: 'muse-ember-1.1-free', providerID: 'opencode', variant: 'medium' },
};
const CHILD = { ...SESSION, id: 'ses_child', parentID: SESSION.id, title: 'look around', agent: 'general' };

let lastEvent = 0;

/** An event of the bus. */
function busEvent(type: string, data: Record<string, unknown>) {
  lastEvent += 1;
  return { id: `evt_${lastEvent}`, created: 1798726120713, type, data };
}

/** The OpenCode the plugin talks to, in a test. */
function fakeOpencode(records: any[] = []) {
  const questions: string[] = [];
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
      get: async ({ sessionID }: { sessionID: string }) => {
        questions.push(sessionID);
        const record = records.find((item) => item.id === sessionID);
        if (!record) throw new Error(`Session not found: ${sessionID}`);
        return record;
      },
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
    /** The sessions the plugin asked about. */
    questions,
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
    oc.emit(busEvent('session.created', { sessionID: SESSION.id, location: SESSION.location, title: SESSION.title }));
    await tick();

    assert.equal(net.deliveries.length, 1);
    const delivery = net.deliveries[0];
    assert.equal(delivery.url, 'http://127.0.0.1:38000/ingest/opencode');
    assert.equal(delivery.body.hook, 'event');
    assert.equal(delivery.body.event.type, 'session.created');
    assert.equal(delivery.body.event.data.title, 'OpenCode desteği');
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
    oc.emit(busEvent('session.created', { sessionID: SESSION.id, location: SESSION.location, title: SESSION.title }));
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
      tool: 'shell',
      sessionID: SESSION.id,
      messageID: 'msg_1',
      id: 'call_1',
      input: { command: 'make test' },
    });
    await oc.tools['execute.after']({
      tool: 'shell',
      sessionID: SESSION.id,
      messageID: 'msg_1',
      id: 'call_1',
      input: { command: 'make test' },
      status: 'completed',
    });
    await tick();

    assert.equal(net.deliveries.length, 2);
    assert.equal(net.deliveries[0].body.hook, 'tool.execute.before');
    assert.equal(net.deliveries[0].body.tool, 'shell');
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
    oc.emit({ id: 'evt_2', type: 'session.created', data: {} });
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
  const oc = fakeOpencode([SESSION, CHILD, { ...CHILD, id: 'ses_grandchild', parentID: CHILD.id }]);
  try {
    await oc.setup();
    // The tools are all the plugin hears of them: it was loaded later.
    await oc.tools['execute.before']({ tool: 'read', sessionID: CHILD.id, id: 'call_c', input: {} });
    await oc.tools['execute.before']({ tool: 'read', sessionID: 'ses_grandchild', id: 'call_g', input: {} });
    await tick();

    const [child, grandchild] = net.deliveries.map((delivery) => delivery.body.session);
    assert.equal(child.parentID, SESSION.id);
    assert.equal(child.agent, 'general');
    assert.equal(child.directory, '/home/user/project');
    // The parent is a session, so it has no parent of its own.
    assert.equal(child.parentParentID, undefined);
    assert.equal(grandchild.parentID, CHILD.id);
    assert.equal(grandchild.parentParentID, SESSION.id);
    // Every session is asked about once, however often it is heard of.
    assert.equal(new Set(oc.questions).size, oc.questions.length);
  } finally {
    net.restore();
  }
});

test('every way a turn can end is heard', async () => {
  const net = capture();
  const oc = fakeOpencode([SESSION]);
  const ends = ['session.execution.succeeded', 'session.execution.failed', 'session.execution.interrupted'];
  try {
    await oc.setup();
    for (const type of ends) {
      oc.emit(busEvent(type, { sessionID: SESSION.id }));
      await tick();
    }
    assert.deepEqual(net.deliveries.map((delivery) => delivery.body.event.type), ends);
  } finally {
    net.restore();
  }
});

test('a question names its session inside its form', async () => {
  const net = capture();
  const oc = fakeOpencode([SESSION]);
  try {
    await oc.setup();
    oc.emit(busEvent('form.created', { form: { id: 'frm_1', sessionID: SESSION.id, fields: [] } }));
    await tick();
    assert.equal(net.deliveries.length, 1);
    assert.equal(net.deliveries[0].body.session.id, SESSION.id);
  } finally {
    net.restore();
  }
});

test('a new title is the title from then on', async () => {
  const net = capture();
  const oc = fakeOpencode([{ ...SESSION, id: 'ses_renamed', title: 'old' }]);
  try {
    await oc.setup();
    oc.emit(busEvent('session.renamed', { sessionID: 'ses_renamed', title: 'new' }));
    await tick();
    assert.equal(net.deliveries[0].body.session.title, 'new');
    // What the bus did not say comes from the record.
    assert.equal(net.deliveries[0].body.session.agent, 'build');
  } finally {
    net.restore();
  }
});

test('what happened first arrives first, however slow the backend is', async () => {
  /**
   * A turn can be over in a tenth of a second. Sent side by side, its end may
   * overtake its beginning, and the pool keeps an agent that works for ever.
   */
  const net = capture();
  const answer = globalThis.fetch;
  let slow = 30;
  globalThis.fetch = (async (url: string, init: any) => {
    // Every answer is faster than the one before it.
    slow = Math.max(0, slow - 5);
    await new Promise((resolve) => setTimeout(resolve, slow));
    return answer(url, init);
  }) as any;
  const oc = fakeOpencode([SESSION]);
  try {
    await oc.setup();
    void oc.sessions['prompt']({ sessionID: SESSION.id, messageID: 'msg_order', prompt: { text: 'x' } });
    void oc.tools['execute.before']({ tool: 'read', sessionID: SESSION.id, id: 'call_order', input: {} });
    void oc.tools['execute.after']({ tool: 'read', sessionID: SESSION.id, id: 'call_order', status: 'completed' });
    await new Promise((resolve) => setTimeout(resolve, 150));
    assert.deepEqual(
      net.deliveries.map((delivery) => delivery.body.hook),
      ['chat.message', 'tool.execute.before', 'tool.execute.after'],
    );
  } finally {
    net.restore();
  }
});

/** A background command, as OpenCode 2.7.0 tells about it. */
const JOB = {
  kind: 'shell',
  id: 'sh_2cc8fb6b8001tHEjamcOK4Zdph',
  sessionID: SESSION.id,
  status: 'running',
  title: 'npm run build',
  time: { started: 1798728300332 },
  shellID: 'sh_2cc8fb6b8001tHEjamcOK4Zdph',
  command: 'npm run build',
};
const jobEvent = (over: Record<string, unknown> = {}) =>
  busEvent('experimental.job.updated', { info: { ...JOB, ...over } });

test('a background job is told once when it starts and once when it ends', async () => {
  const net = capture();
  const oc = fakeOpencode([SESSION]);
  try {
    await oc.setup();
    oc.emit(jobEvent());
    await tick();
    oc.emit(jobEvent({ progress: { progress: 0.5, previews: ['a whole picture'] } }));
    await tick();
    oc.emit(jobEvent({ status: 'completed' }));
    await tick();

    const told = net.deliveries.map((d) => d.body.event.data.info);
    assert.deepEqual(told.map((info) => info.status), ['running', 'completed']);
    assert.equal(told[0].command, 'npm run build');
    assert.equal(net.deliveries[0].body.session.directory, '/home/user/project');
  } finally {
    oc.unload();
    net.restore();
  }
});

test('the plugin speaks for a job while it runs, and does not start the pool for it', async () => {
  mock.timers.enable({ apis: ['setInterval'] });
  const net = capture();
  const oc = fakeOpencode([SESSION, CHILD]);
  try {
    await oc.setup();
    oc.emit(jobEvent());
    await tick();
    oc.emit(jobEvent({ kind: 'subagent', id: CHILD.id, childSessionID: CHILD.id }));
    await tick();
    const beats = () => net.deliveries.filter((d) => d.body.hook === 'job.alive');
    const checks = net.checks.length;

    mock.timers.tick(30000);
    await tick();
    mock.timers.tick(30000);
    await tick();
    assert.deepEqual(beats().map((d) => d.body.job.id), [JOB.id, JOB.id], 'only the command, twice');
    assert.notEqual(beats()[0].body.delivery_id, beats()[1].body.delivery_id);
    assert.equal(net.checks.length, checks, 'a pool that was stopped stays stopped');

    oc.emit(jobEvent({ status: 'completed' }));
    await tick();
    mock.timers.tick(30000);
    await tick();
    assert.equal(beats().length, 2, 'a job that is over is silent');
  } finally {
    oc.unload();
    net.restore();
    mock.timers.reset();
  }
});

test('the plugin stops hearing when it is unloaded', async () => {
  const net = capture();
  const oc = fakeOpencode();
  try {
    await oc.setup();
    oc.unload();
    oc.emit(busEvent('session.created', { sessionID: SESSION.id, location: SESSION.location, title: SESSION.title }));
    await tick();
    assert.equal(net.deliveries.length, 0);
  } finally {
    net.restore();
  }
});
