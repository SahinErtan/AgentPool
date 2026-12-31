/**
 * The walkers on the deck.
 *
 * The observer watched the pool and found two agents that walked the same
 * narrow strip along the pool's long wall and stood on one another for
 * half a minute: on the screen they were one figure with two heads. This
 * measures the same thing in the demo crowd, without a browser.
 *
 * The measure is the share of the frames in which two bodies on the deck
 * are closer than half a metre, and the longest time any pair stays that
 * close. Two agents that pass each other are close for a moment; two that
 * stand on one another are close for a minute.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { createDemoState, demoAgents } from '../src/scene/demo/demoFeed';
import type { EntryBusy } from '../src/scene/pool3d/entries';
import {
  applyPresentation,
  createBody,
  ladderBusy,
  ladderLoad,
  settle,
  stepBody,
  type Body,
  type FlowContext,
} from '../src/scene/pool3d/flow';
import { buildWorld, queueSpot } from '../src/scene/pool3d/world';
import type { Walker } from '../src/scene/pool3d/nav';

const DT = 1 / 15;
/** Two bodies closer than this read as one figure on the screen. */
const CLOSE = 0.5;
/** The longest time two of them may stay that close, in seconds. */
const CLOSE_MAX_S = 2;
/** The share of the frames that may have a pair that close. */
const CLOSE_MAX_SHARE = 0.05;

function hash(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i += 1) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return h >>> 0;
}

interface Deck {
  closeFrames: number;
  frames: number;
  closest: number;
  closestAt: string;
  longest: number;
  longestAt: string;
}

/** Runs the demo crowd the way the scene runs it, and measures the deck. */
function measureDeck(n: number, seconds: number, warmup = 60): Deck {
  const start = 1_700_000_000;
  const state = createDemoState(n, start);
  let now = start;
  demoAgents(n, now, state);
  const world = buildWorld(state.payload);
  const bodies = new Map<string, Body>();

  const busyFor = (self: Body): EntryBusy => {
    let slide = false;
    let board = false;
    for (const o of bodies.values()) {
      if (o === self || o.entry === null) continue;
      if (o.entry.kind === 'slide' && o.entry.phase !== 'wait') slide = true;
      if (o.entry.kind === 'board') board = true;
    }
    return {
      slide,
      board,
      block: (lane) => [...bodies.values()].some((o) => o !== self && o.entry?.kind === 'block' && o.lane === lane),
      waterNear: (x, z, r) =>
        [...bodies.values()].some(
          (o) => o !== self && o.inWater && o.swim !== null && Math.hypot(o.swim.x - x, o.swim.z - z) < r,
        ),
      waterHeld: (x, z, r) =>
        [...bodies.values()].some(
          (o) => o !== self && o.inWater && o.swim?.holding === true && Math.hypot(o.swim.x - x, o.swim.z - z) < r,
        ),
    };
  };
  const ctx: FlowContext = {
    exited: (id) => {
      bodies.delete(id);
    },
    ladderLoad: (index, self) => ladderLoad(bodies.values(), index, self),
    crowd: () => bodies.values(),
    entries: { busy: busyFor, reducedMotion: false },
    swimGap: () => Number.POSITIVE_INFINITY,
  };

  const deck: Deck = {
    closeFrames: 0,
    frames: 0,
    closest: Number.POSITIVE_INFINITY,
    closestAt: '',
    longest: 0,
    longestAt: '',
  };
  const runs = new Map<string, { run: number; first: number; last: number; info: string }>();

  let first = true;
  for (let t = 0; t < seconds; t += DT) {
    now += DT;
    const agents = demoAgents(n, now, state);
    const present = new Set<string>();
    for (const a of agents) {
      present.add(a.id);
      let body = bodies.get(a.id);
      if (!body) {
        if (a.presentation.mode === 'offscreen') continue;
        body = createBody(a.id, 1.55 + (hash(a.id) % 30) / 100, 0.5, 0.9 + (hash(a.id) % 20) / 100, queueSpot(world, 0));
        applyPresentation(body, a.presentation, world, () => null, () => 0);
        if (first) settle(body, world);
        bodies.set(a.id, body);
      }
      applyPresentation(body, a.presentation, world, () => null, () => 0);
    }
    first = false;
    // An agent that is not in the list any more is gone, as in the scene: a
    // session that ends walks out and the next one takes its place.
    for (const id of [...bodies.keys()]) if (!present.has(id)) bodies.delete(id);

    const walkers: Walker[] = [];
    for (const b of bodies.values()) {
      if (b.inWater || b.seat !== null || b.climbing !== 0 || b.entry !== null || b.edgeOut !== null) continue;
      walkers.push({ id: b.id, x: b.x, z: b.z, moving: b.path.length > 0 });
    }
    for (const body of [...bodies.values()]) {
      stepBody(body, world, DT, walkers, ctx, (i) => ladderBusy(bodies.values(), i, body));
      body.events.length = 0;
    }
    if (t < warmup) continue;
    deck.frames += 1;

    // Everyone who stands on the deck: the walkers, and the ones that wait
    // for their turn at a way into the water. They are on the deck too, and
    // they stood on one another: every one of them waited for the same
    // entry on the same spot.
    const onDeck = [...bodies.values()].filter(
      (b) =>
        !b.inWater &&
        b.seat === null &&
        b.climbing === 0 &&
        b.edgeOut === null &&
        (b.entry === null || b.entry.phase === 'wait'),
    );
    for (let i = 0; i < onDeck.length; i += 1) {
      for (let j = i + 1; j < onDeck.length; j += 1) {
        const a = onDeck[i];
        const b = onDeck[j];
        const d = Math.hypot(a.x - b.x, a.z - b.z);
        const key = `${a.id} ~ ${b.id}`;
        const info = `${a.id} at ${a.x.toFixed(2)},${a.z.toFixed(2)} and ${b.id} at ${b.x.toFixed(2)},${b.z.toFixed(2)}`;
        const e = runs.get(key) ?? { run: 0, first: t, last: t, info };
        if (d < CLOSE) {
          deck.closeFrames += 1;
          e.run += 1;
          e.last = t;
          e.info = info;
          if (e.run * DT > deck.longest) {
            deck.longest = e.run * DT;
            deck.longestAt = `${key}: ${info}`;
          }
          runs.set(key, e);
        } else {
          e.run = 0;
          runs.set(key, e);
        }
        if (d < deck.closest) {
          deck.closest = d;
          deck.closestAt = `t=${t.toFixed(0)} ${key} ${info}`;
        }
      }
    }
  }
  return deck;
}

test('sixty agents over twenty minutes: nobody stands on top of another on the deck', () => {
  const deck = measureDeck(60, 1200);
  const share = deck.closeFrames / deck.frames;
  console.log(
    `deck: the closest two were ${deck.closest.toFixed(3)} m apart at ${deck.closestAt}; ` +
      `${deck.closeFrames} of ${deck.frames} frames had a pair under ${CLOSE} m (${(share * 100).toFixed(2)} per cent); ` +
      `the longest time two of them stood on one another was ${deck.longest.toFixed(1)} s — ${deck.longestAt}`,
  );
  assert.ok(
    deck.longest <= CLOSE_MAX_S,
    `two bodies stood on one another for ${deck.longest.toFixed(1)} s — ${deck.longestAt}`,
  );
  assert.ok(
    share <= CLOSE_MAX_SHARE,
    `${(share * 100).toFixed(2)} per cent of the frames had two bodies under ${CLOSE} m apart`,
  );
});
