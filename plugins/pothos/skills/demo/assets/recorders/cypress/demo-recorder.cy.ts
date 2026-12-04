// @ts-nocheck
/* eslint-disable */
/**
 * Demo recorder, installed for one run and removed after it. Never commit.
 *
 * It plays the plan the config hands it: for each step it performs the actions, then rests until the step has
 * lasted as long as its line takes to say. The stage beside it (demo-recorder.stage) signs in and prepares the data.
 * While the steps play, a request that would change something is stopped in the browser unless the stage answered
 * it or the plan allows it, and the run fails naming it: a demo never writes by accident.
 */
import * as stage from './demo-recorder.stage';

const noScroll = { scrollBehavior: false } as const;
const quiet = { log: false } as const;

let plan: any;
let mode = 'record';
let playing: string | null = null;
const blocked: { step: string; method: string; url: string }[] = [];

/** A rehearsal only checks that every step works and looks right, so it does not sit through the pauses. */
const pause = (seconds: number) =>
  cy.wait(Math.round(seconds * 1000 * (mode === 'rehearse' ? plan.timing.rehearsal_pace : 1)), quiet);

/** A cursor dot, a click ripple and a ring around what is pointed at, drawn into the page so they read on video. */
const installOverlay = (win: Window) => {
  const doc = win.document;
  if (doc.getElementById('demo-cursor')) return;
  const style = doc.createElement('style');
  style.textContent = `
    .demo-ripple { position: fixed; width: 34px; height: 34px; margin: -17px 0 0 -17px; border-radius: 50%;
      border: 3px solid #f97316; background: rgba(249,115,22,.25); pointer-events: none; z-index: 2147483646;
      animation: demo-ripple .7s ease-out forwards; }
    @keyframes demo-ripple { from { transform: scale(.4); opacity: 1 } to { transform: scale(1.5); opacity: 0 } }
    #demo-cursor { position: fixed; width: 14px; height: 14px; margin: -7px 0 0 -7px; border-radius: 50%;
      background: #f97316; border: 2px solid #fff; box-shadow: 0 0 0 1px rgba(0,0,0,.3); pointer-events: none;
      z-index: 2147483646; display: none; transition: left .35s ease, top .35s ease; }
    #demo-ring { position: fixed; box-sizing: border-box; border: 3px solid #f97316; border-radius: 10px;
      box-shadow: 0 0 0 6px rgba(249,115,22,.18); pointer-events: none; z-index: 2147483645; opacity: 0;
      transition: left .35s ease, top .35s ease, width .35s ease, height .35s ease, opacity .25s ease; }`;
  doc.head.appendChild(style);
  for (const id of ['demo-ring', 'demo-cursor']) {
    const mark = doc.createElement('div');
    mark.id = id;
    doc.body.append(mark);
  }
  const cursor = doc.getElementById('demo-cursor')!;
  doc.addEventListener(
    'pointerdown',
    (event) => {
      if (!event.clientX && !event.clientY) return;
      Object.assign(cursor.style, { left: `${event.clientX}px`, top: `${event.clientY}px`, display: 'block' });
      const ripple = doc.createElement('div');
      ripple.className = 'demo-ripple';
      Object.assign(ripple.style, { left: `${event.clientX}px`, top: `${event.clientY}px` });
      doc.body.appendChild(ripple);
      win.setTimeout(() => ripple.remove(), 800);
    },
    true,
  );
};

/** A target is a CSS selector, or a text to find, optionally inside a selector. */
const find = (target: any, options = {}) => {
  if (typeof target === 'string') return cy.get(target, options).first();

  return target.in ? cy.get(target.in, options).contains(target.text) : cy.contains(target.text, options);
};

/** Moves the cursor dot to the element. Before a click it sits where the click lands, so the click is seen
 * coming; when pointing, a ring marks the element and the dot rests on the ring's corner, off the words. */
const moveCursor = (target: any, ring: boolean) =>
  find(target).then(($el) => {
    const doc = $el[0].ownerDocument;
    installOverlay(doc.defaultView!);
    const rect = $el[0].getBoundingClientRect();
    const gap = 6;
    Object.assign(doc.getElementById('demo-cursor')!.style, {
      left: `${ring ? rect.right + gap : rect.left + Math.min(rect.width / 2, 60)}px`,
      top: `${ring ? rect.bottom + gap : rect.top + rect.height / 2}px`,
      display: 'block',
    });
    if (!ring) return;
    Object.assign(doc.getElementById('demo-ring')!.style, {
      left: `${rect.left - gap}px`,
      top: `${rect.top - gap}px`,
      width: `${rect.width + gap * 2}px`,
      height: `${rect.height + gap * 2}px`,
      opacity: '1',
    });
  });
const point = (target: any) => moveCursor(target, true);
const clearRing = () =>
  cy.window(quiet).then((win) => {
    const ring = win.document.getElementById('demo-ring');
    if (ring) ring.style.opacity = '0';
  });

/** A native scroll that centres the element in every scrolling box around it: smooth on camera, instant in a
 * rehearsal, whose screenshot must not catch it halfway. */
const reveal = (target: any) =>
  find(target).then(($el) => {
    $el[0].scrollIntoView({ block: 'center', behavior: mode === 'rehearse' ? 'instant' : 'smooth' });
  });

const helpers = () => ({ url: plan.url, find, point, reveal, pause });

/** One handler per verb of the plan's action list. `lead` is the pause between showing the cursor and acting. */
const handlers: Record<string, (action: any, lead: number) => void> = {
  go: (action) => cy.visit(`${plan.url}${action.go}`),
  wait_for: (action) => find(action.wait_for, { timeout: 40000 }).should('be.visible'),
  reveal: (action) => reveal(action.reveal),
  point: (action) => point(action.point),
  press: (action, lead) => {
    moveCursor(action.press, false);
    pause(lead);
    find(action.press).click(noScroll);
  },
  type: (action, lead) => {
    moveCursor(action.type, false);
    pause(lead);
    const delay = mode === 'rehearse' ? 0 : plan.timing.type_delay * 1000;
    find(action.type).type(action.text, { ...noScroll, delay, parseSpecialCharSequences: false });
  },
  pause: (action) => pause(action.pause),
  run: (action) => {
    const custom = stage.actions?.[action.run];
    if (!custom) throw new Error(`the stage has no action named "${action.run}"`);
    custom(action.args ?? {}, helpers());
  },
};

const perform = (action: any) => {
  cy.task('demoBeat', null, quiet);
  const verb = Object.keys(action).find((key) => key in plan.timing.actions);
  const handler = verb && handlers[verb];
  if (!handler) throw new Error(`this recorder has no handler for the action ${JSON.stringify(action)}`);
  if (verb !== 'point') clearRing();
  const pace = plan.timing.actions[verb];
  handler(action, pace.lead);
  pause(action.after ?? pace.after);
};

/** Stops what would change something. Registered before the stage, so the stage's own answers come first and
 * what reaches this one was answered by nobody. */
const guardWrites = () => {
  const allowed = [...(plan.allowWrites ?? []), ...(stage.allowWrites ?? [])].map((rule) => new RegExp(rule));
  cy.intercept({ method: /^(POST|PUT|PATCH|DELETE)$/i }, (req) => {
    const request = `${req.method} ${req.url}`;
    if (!playing || allowed.some((rule) => rule.test(request))) return;
    blocked.push({ step: playing, method: req.method, url: req.url });
    req.destroy();
  });
};

describe('demo', { retries: 0 }, () => {
  it('plays the script', () => {
    cy.task('demoPlan').then((given: any) => {
      plan = given.plan;
      mode = given.mode;
      cy.viewport(plan.viewport.width, plan.viewport.height);
      guardWrites();
      stage.before?.({ url: plan.url, plan });
      cy.visit(`${plan.url}${plan.start.path}`);
      if (plan.start.ready) find(plan.start.ready, { timeout: 40000 }).should('be.visible');
      pause(2.5);
      cy.window(quiet).then(installOverlay);
      cy.then(() => {
        const top = window.top!;
        const rect = top.document.querySelector('iframe.aut-iframe')!.getBoundingClientRect();

        return cy.task('demoStart', { x: rect.left, y: rect.top, w: rect.width, h: rect.height, dpr: top.devicePixelRatio });
      });

      plan.steps.forEach((step: any, index: number) => {
        let began = 0;
        cy.task('demoStep', step.id, quiet).then(() => {
          began = Date.now();
          playing = step.id;
        });
        cy.window(quiet).then(installOverlay);
        const actions = step.do ?? [];
        if (!(actions[0] && 'point' in actions[0])) clearRing();
        actions.forEach(perform);
        cy.task('demoSettled', null, quiet);
        if (mode === 'rehearse') {
          cy.task('demoShot', `${String(index + 1).padStart(2, '0')}-${step.id}`, quiet);

          return;
        }
        // Rest until the step has lasted as long as its line takes to say.
        cy.then(() => {
          const left = (step.seconds ?? 0) - (Date.now() - began) / 1000;
          cy.wait(Math.round(Math.max(left, plan.timing.min_rest) * 1000), quiet);
        });
      });
      cy.then(() => {
        playing = null;
        if (!blocked.length) return;
        cy.task('demoWrites', blocked, quiet).then(() => {
          throw new Error(`${blocked.length} request(s) that would change something were stopped: ${blocked.map((b) => `${b.method} ${b.url} (step ${b.step})`).join('; ')}`);
        });
      });
      cy.task('demoStop', null, { timeout: 60000 });
    });
  });
});
