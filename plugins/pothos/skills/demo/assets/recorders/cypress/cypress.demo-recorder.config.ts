// @ts-nocheck
/* eslint-disable */
/**
 * Demo recorder, installed for one run and removed after it. Never commit.
 *
 * It extends the repository's own Cypress configuration and adds what a demo needs: a browser window at the
 * plan's pixel density, a screencast of the page taken straight from the browser (Cypress's own video is too soft
 * to read), and the tasks the recorder spec reports through. What it leaves in DEMO_OUT is a take: frames/,
 * frames.txt and marks.json.
 */
import fs from 'node:fs';
import path from 'node:path';
import { defineConfig } from 'cypress';
import baseConfig from '__BASE_CONFIG__';

const OUT = process.env.DEMO_OUT ?? '';
const MODE = process.env.DEMO_MODE === 'rehearse' ? 'rehearse' : 'record';
const plan = JSON.parse(fs.readFileSync(process.env.DEMO_PLAN ?? '', 'utf8'));
/** Room around the page for the runner's own chrome, so the page is never scaled down to fit. */
const WINDOW_MARGIN = { width: 260, height: 200 };

let port = 0;
let socket: WebSocket | null = null;
let nextId = 0;
const waiting = new Map<number, (result: any) => void>();
let frames: { file: string; t: number }[] = [];
let steps: { id: string; start: number; settled?: number }[] = [];
let page = { x: 0, y: 0, w: 0, h: 0, dpr: 1 };

const now = () => Date.now() / 1000;
const beat = (what: string) => fs.writeFileSync(path.join(OUT, 'heartbeat'), `${what}\n`);
const call = (method: string, params: object = {}) =>
  new Promise<any>((resolve) => {
    const id = ++nextId;
    waiting.set(id, resolve);
    socket?.send(JSON.stringify({ id, method, params }));
  });

const connect = async () => {
  if (!port) throw new Error('the demo recorder needs a Chromium-based browser (run Cypress with --browser chrome): this one opened no debugging port');
  const targets = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
  const runner = targets.find((t: any) => t.type === 'page' && t.url.includes('/__/'));
  if (!runner) throw new Error(`no Cypress runner page among ${targets.map((t: any) => t.url).join(', ')}`);
  socket = new WebSocket(runner.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    socket!.onopen = resolve;
    socket!.onerror = reject;
  });
  socket.onmessage = (event) => {
    const message = JSON.parse(String(event.data));
    if (message.id && waiting.has(message.id)) {
      waiting.get(message.id)!(message.result);
      waiting.delete(message.id);

      return;
    }
    if (message.method !== 'Page.screencastFrame') return;
    const { data, metadata, sessionId } = message.params;
    const file = `${String(frames.length).padStart(5, '0')}.jpg`;
    fs.writeFileSync(path.join(OUT, 'frames', file), Buffer.from(data, 'base64'));
    frames.push({ file, t: metadata.timestamp });
    socket?.send(JSON.stringify({ id: ++nextId, method: 'Page.screencastFrameAck', params: { sessionId } }));
  };
  await call('Page.enable');
};

export default defineConfig({
  ...baseConfig,
  video: false,
  screenshotOnRunFailure: false,
  // Cypress empties the repository's screenshots, videos and downloads folders before a run unless told not to.
  trashAssetsBeforeRuns: false,
  defaultCommandTimeout: 20000,
  e2e: {
    ...baseConfig.e2e,
    specPattern: '__SPEC__',
    async setupNodeEvents(on, config) {
      // The repository's own configuration runs first. Its browser-launch handler is kept and chained, since
      // Cypress keeps only the last one registered.
      const launchers: Function[] = [];
      const baseOn = (event: string, handler: any) =>
        event === 'before:browser:launch' ? launchers.push(handler) : on(event as any, handler);
      const configured = (await baseConfig.e2e?.setupNodeEvents?.(baseOn as any, config)) ?? config;

      on('before:browser:launch', async (browser, launchOptions) => {
        let options = launchOptions;
        for (const launcher of launchers) options = (await launcher(browser, options)) ?? options;
        const { width, height, scale } = plan.viewport;
        options.args.push(`--window-size=${width + WINDOW_MARGIN.width},${height + WINDOW_MARGIN.height}`);
        if (MODE === 'record') options.args.push(`--force-device-scale-factor=${scale}`);
        const debugging = options.args.find((arg: string) => arg.startsWith('--remote-debugging-port='));
        port = Number(debugging?.split('=')[1] ?? 0);

        return options;
      });

      on('task', {
        demoPlan() {
          return { plan, mode: MODE };
        },
        async demoStart(rect: { x: number; y: number; w: number; h: number; dpr: number }) {
          fs.mkdirSync(path.join(OUT, MODE === 'record' ? 'frames' : 'shots'), { recursive: true });
          frames = [];
          steps = [];
          page = rect;
          await connect();
          if (MODE === 'record') await call('Page.startScreencast', { format: 'jpeg', quality: 95, everyNthFrame: 1 });
          beat('start');

          return null;
        },
        demoStep(id: string) {
          steps.push({ id, start: now() });
          beat(id);

          return null;
        },
        demoSettled() {
          steps[steps.length - 1].settled = now();
          beat(steps[steps.length - 1].id);

          return null;
        },
        demoBeat() {
          beat(steps.at(-1)?.id ?? 'start');

          return null;
        },
        async demoShot(name: string) {
          const clip = { x: page.x, y: page.y, width: page.w, height: page.h, scale: 1 };
          const shot = await call('Page.captureScreenshot', { format: 'png', clip });
          fs.writeFileSync(path.join(OUT, 'shots', `${name}.png`), Buffer.from(shot.data, 'base64'));

          return null;
        },
        /** Requests the steps tried to send that nothing allowed. They never left the browser. */
        demoWrites(blocked: { step: string; method: string; url: string }[]) {
          fs.writeFileSync(path.join(OUT, 'writes.json'), JSON.stringify(blocked, null, 2));

          return null;
        },
        async demoStop() {
          if (MODE === 'record') await call('Page.stopScreencast');
          await new Promise((resolve) => setTimeout(resolve, 500));
          const end = now();
          socket?.close();
          socket = null;
          if (MODE !== 'record') return steps.length;
          const zero = frames[0]?.t ?? end;
          const lines = frames.flatMap((frame, i) => {
            const next = frames[i + 1]?.t ?? end;

            return [`file 'frames/${frame.file}'`, `duration ${Math.max(0.001, next - frame.t).toFixed(4)}`];
          });
          lines.push(`file 'frames/${frames.at(-1)?.file}'`);
          fs.writeFileSync(path.join(OUT, 'frames.txt'), `${lines.join('\n')}\n`);
          const at = (t: number) => Math.max(0, t - zero);
          const marks = {
            format: plan.format,
            crop: { x: Math.round(page.x * page.dpr), y: Math.round(page.y * page.dpr), w: Math.round(page.w * page.dpr), h: Math.round(page.h * page.dpr) },
            steps: steps.map((step) => ({ id: step.id, start: at(step.start), settled: at(step.settled ?? step.start) })),
          };
          fs.writeFileSync(path.join(OUT, 'marks.json'), JSON.stringify(marks, null, 2));

          return frames.length;
        },
      });

      return configured;
    },
  },
});
