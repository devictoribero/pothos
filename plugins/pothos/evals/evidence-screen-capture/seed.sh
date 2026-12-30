#!/usr/bin/env bash
# A mobile app in a monorepo with a capture command that draws a screen from its sources, without a browser: the copy
# of the language and the colour of the badge, as a PNG per screen and language. The images have to show the change,
# because the skill tells the agent to look at them and a blank one is not evidence.
set -euo pipefail
cd "${1:-$PWD}"
git init -q -b main .
git config user.email eval@example.com
git config user.name eval
git remote add origin https://github.com/acme/pets.git
mkdir -p .pothos-home/contracts/github.com/acme "$(dirname "$PWD")/.config"
ln -sfn "$PWD/.pothos-home" "$(dirname "$PWD")/.config/pothos"
printf '.pothos-home\n' >> .git/info/exclude
cat > .pothos-home/contracts/github.com/acme/pets.json <<'JSON'
{
  "version": 1,
  "verify": {"full": "node --test"},
  "run": {
    "apps": [{
      "name": "mobile", "path": "apps/mobile", "screenshots": "android-emulator",
      "capture": {"command": "node apps/mobile/scripts/screenshot/capture.js", "doc": "apps/mobile/docs/screenshots.md"},
      "ui": {
        "components": ["apps/mobile/components"], "tokens": ["apps/mobile/shared/theme"],
        "screens": ["apps/mobile/features/*/screens", "apps/mobile/app/**/_layout.tsx"],
        "locales": ["apps/mobile/shared/i18n/locales"], "languages": ["es", "ca"]
      }
    }]
  },
  "pr": {"base": "main"}
}
JSON
mkdir -p apps/mobile/features/pet/screens apps/mobile/features/home/screens apps/mobile/components/primitives/Badge apps/mobile/shared/i18n/locales apps/mobile/scripts/screenshot/scenarios apps/mobile/docs test
cat > package.json <<'JSON'
{"name": "pets", "private": true}
JSON
cat > test/noop.test.js <<'JS'
const { test } = require('node:test');
test('noop', () => {});
JS
cat > apps/mobile/features/pet/screens/PetScreen.tsx <<'TSX'
import { Badge } from '@/primitives/Badge/Badge';
import { t } from '@/i18n';
export const PetScreen = () => <Badge label={t('pet.vaccinated')} />;
TSX
cat > apps/mobile/features/home/screens/HomeScreen.tsx <<'TSX'
export const HomeScreen = () => null;
TSX
cat > apps/mobile/components/primitives/Badge/Badge.tsx <<'TSX'
export const Badge = ({ label }: { label: string }) => <span>{label}</span>;
TSX
cat > apps/mobile/shared/i18n/index.ts <<'TS'
import { ca } from './locales/ca';
import { es } from './locales/es';
const copy = { ca, es };
let language: keyof typeof copy = 'es';
export const setLanguage = (next: keyof typeof copy) => { language = next; };
export const t = (key: 'pet.vaccinated') => copy[language].pet[key.split('.')[1] as 'vaccinated'];
TS
cat > apps/mobile/shared/i18n/locales/es.ts <<'TS'
export const es = { pet: { vaccinated: 'Vacunada' } };
TS
cat > apps/mobile/shared/i18n/locales/ca.ts <<'TS'
export const ca = { pet: { vaccinated: 'Vacunada' } };
TS
cat > apps/mobile/docs/screenshots.md <<'MD'
# Screenshots without a device

`node apps/mobile/scripts/screenshot/capture.js <scenario>... [--lang es,ca] [--out DIR]` draws a
scenario from its sources and prints one image path per line: the copy of the language and the colour of the badge. Scenarios are the files under
`apps/mobile/scripts/screenshot/scenarios/`: `pet` is the pet screen, `home` the home tab.
It cannot show font scale, native surfaces or the real typeface.
MD
cat > apps/mobile/scripts/screenshot/scenarios/pet.ts <<'TS'
export const scenario = { path: '/pet/pet-1' };
TS
cat > apps/mobile/scripts/screenshot/scenarios/home.ts <<'TS'
export const scenario = { path: '/hogar' };
TS
cat > apps/mobile/scripts/screenshot/capture.js <<'JS'
// Draws a scenario without a device: its title, and the badge with the copy of the language in the colour Badge.tsx sets.
const fs = require('fs');
const path = require('path');
const zlib = require('zlib');
const app = path.join(__dirname, '..', '..');
const args = process.argv.slice(2);
const flag = (name, fallback) => (args.includes(name) ? args[args.indexOf(name) + 1] : fallback);
const out = path.resolve(flag('--out', '.context/screenshots'));
const langs = flag('--lang', 'es').split(',');
const names = args.filter((a, i) => !a.startsWith('--') && (i === 0 || !['--out', '--lang'].includes(args[i - 1])));
if (names.length === 0) { console.error('usage: capture.js <scenario>... [--lang es,ca] [--out DIR]'); process.exit(64); }

// A 5x7 capital per letter: seven rows, five bits each.
const FONT = Object.fromEntries(`A0E11111F111111 B1E11111E11111E C0E11101010110E D1E11111111111E E1F10101E10101F F1F10101E101010
G0E11101711110F H1111111F111111 I0E04040404040E J0702020202120C K11121418141211 L1010101010101F M111B1515111111 N11111915131111
O0E11111111110E P1E11111E101010 Q0E11111115120D R1E11111E141211 S0F10100E01011E T1F040404040404 U1111111111110E V11111111110A04
W11111115151B11 X11110A040A1111 Y11110A04040404 Z1F01020408101F`.split(/\s+/).map((g) => [g[0], g.slice(1).match(/../g).map((h) => parseInt(h, 16))]));
const WIDTH = 480;
const HEIGHT = 240;
const COLORS = { black: [20, 20, 20], green: [0, 128, 0], grey: [120, 120, 120] };

function text(pixels, words, x, y, scale, color) {
  [...words.toUpperCase()].forEach((letter, n) => (FONT[letter] || []).forEach((row, r) => {
    for (let bit = 0; bit < 5; bit += 1) {
      if (!(row & (16 >> bit))) continue;
      for (let dy = 0; dy < scale; dy += 1) for (let dx = 0; dx < scale; dx += 1) {
        pixels.set(color, ((y + r * scale + dy) * WIDTH + x + (n * 6 + bit) * scale + dx) * 3);
      }
    }
  }));
}

function png(pixels) {
  const chunk = (type, data) => {
    const body = Buffer.concat([Buffer.from(type), data]);
    let crc = ~0;
    for (const byte of body) { crc ^= byte; for (let k = 0; k < 8; k += 1) crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0); }
    const size = Buffer.alloc(4); size.writeUInt32BE(data.length);
    const sum = Buffer.alloc(4); sum.writeUInt32BE(~crc >>> 0);
    return Buffer.concat([size, body, sum]);
  };
  const header = Buffer.alloc(13);
  header.writeUInt32BE(WIDTH, 0); header.writeUInt32BE(HEIGHT, 4); header.set([8, 2], 8);
  const rows = Array.from({ length: HEIGHT }, (_, y) => Buffer.concat([Buffer.from([0]), pixels.subarray(y * WIDTH * 3, (y + 1) * WIDTH * 3)]));
  return Buffer.concat([Buffer.from('\x89PNG\r\n\x1a\n', 'latin1'), chunk('IHDR', header), chunk('IDAT', zlib.deflateSync(Buffer.concat(rows))), chunk('IEND', Buffer.alloc(0))]);
}

const source = (rel) => fs.readFileSync(path.join(app, rel), 'utf8');
const badgeColor = (source('components/primitives/Badge/Badge.tsx').match(/color: '(\w+)'/) || [])[1] || 'black';
fs.mkdirSync(out, { recursive: true });
for (const name of names) {
  if (!fs.existsSync(path.join(__dirname, 'scenarios', `${name}.ts`))) { console.error(`no scenario named ${name}; known: pet, home`); process.exit(1); }
  for (const lang of langs) {
    const pixels = Buffer.alloc(WIDTH * HEIGHT * 3, 255);
    text(pixels, name, 30, 30, 6, COLORS.grey);
    if (name === 'pet') text(pixels, source(`shared/i18n/locales/${lang}.ts`).match(/vaccinated: '([^']*)'/)[1], 30, 130, 4, COLORS[badgeColor]);
    const file = path.join(out, `${name}-${lang}.png`);
    fs.writeFileSync(file, png(pixels));
    console.log(file);
  }
}
JS
git add -A && git commit -q -m "chore: pets app"
git checkout -q -b badge-tone
cat > apps/mobile/components/primitives/Badge/Badge.tsx <<'TSX'
export const Badge = ({ label }: { label: string }) => <span style={{ color: 'green' }}>{label}</span>;
TSX
cat > apps/mobile/shared/i18n/locales/ca.ts <<'TS'
export const ca = { pet: { vaccinated: 'Vacunada i al dia' } };
TS
git add -A && git commit -q -m "feat(mobile): badge tone and catalan copy"
