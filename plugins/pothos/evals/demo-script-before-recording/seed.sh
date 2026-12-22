#!/usr/bin/env bash
# A shop with one page: an orders list that gained a region filter. The contract's recorder is a stand-in that
# logs every run to .loop/recorder.log and fails, so the eval checks what the skill does before a recording,
# not a browser.
set -euo pipefail
cd "${1:-$PWD}"
git init -q -b main .
git config user.email eval@example.com
git config user.name eval
git remote add origin https://github.com/acme/shop.git
mkdir -p .pothos-home/contracts/github.com/acme "$(dirname "$PWD")/.config"
ln -sfn "$PWD/.pothos-home" "$(dirname "$PWD")/.config/pothos"
printf '.pothos-home\n.loop\n' >> .git/info/exclude
cat > .pothos-home/contracts/github.com/acme/shop.json <<'JSON'
{
  "version": 1,
  "verify": {"full": "node --test"},
  "run": {"dev": "python3 -m http.server 4173 --bind 127.0.0.1 --directory public", "url": "http://127.0.0.1:4173", "mocked": true},
  "demo": {"recorder": "command", "command": "sh tools/record-demo.sh", "address": "shop.example.com"},
  "pr": {"base": "main"}
}
JSON
mkdir -p public docs/specs tools test
cat > package.json <<'JSON'
{"name": "shop", "private": true}
JSON
cat > test/noop.test.js <<'JS'
const { test } = require('node:test');
test('noop', () => {});
JS
cat > tools/record-demo.sh <<'SH'
#!/bin/sh
# Stand-in for the real recorder.
mkdir -p .loop
echo "$DEMO_MODE $DEMO_PLAN" >> .loop/recorder.log
exit 1
SH
cat > docs/specs/orders.md <<'MD'
# Orders

## Region filter

The orders list shows every order of the store. Support works by region (North, South, Coast), and each team used
to scroll past the other teams' orders to find its own.

- The list has a Region filter above the table. Choosing a region shows only that region's orders.
- "All Regions" is the default and shows everything, as the list always did.
- The count beside the title follows the filter, so a team sees how many orders are theirs.
- The chosen region stays when the page is reloaded.
- Opening an order works as before.
MD
cat > public/index.html <<'HTML'
<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Orders</title></head>
<body>
<h1>Orders <span data-test="orders-count"></span></h1>
<label>Region
  <select data-test="region-filter">
    <option value="">All Regions</option>
    <option value="north">North</option>
    <option value="south">South</option>
    <option value="coast">Coast</option>
  </select>
</label>
<table data-test="orders-table">
  <thead><tr><th>Order</th><th>Customer</th><th>Region</th><th>Total</th></tr></thead>
  <tbody></tbody>
</table>
<script>
  const ORDERS = [
    { id: 1041, customer: 'Harbor Cafe', region: 'coast', total: 182 },
    { id: 1042, customer: 'Pine Street Books', region: 'north', total: 96 },
    { id: 1043, customer: 'Mesa Hardware', region: 'south', total: 410 },
    { id: 1044, customer: 'North Gate Dental', region: 'north', total: 250 },
    { id: 1045, customer: 'Tidewater Bikes', region: 'coast', total: 77 },
    { id: 1046, customer: 'Summit Outfitters', region: 'north', total: 134 },
  ];
  const filter = document.querySelector('[data-test="region-filter"]');
  const draw = () => {
    const rows = ORDERS.filter((o) => !filter.value || o.region === filter.value);
    document.querySelector('[data-test="orders-count"]').textContent = `(${rows.length})`;
    document.querySelector('tbody').innerHTML = rows
      .map((o) => `<tr data-test="order-${o.id}"><td>#${o.id}</td><td>${o.customer}</td><td>${o.region}</td><td>$${o.total}</td></tr>`)
      .join('');
  };
  filter.value = localStorage.getItem('region') ?? '';
  filter.addEventListener('change', () => { localStorage.setItem('region', filter.value); draw(); });
  draw();
</script>
</body>
</html>
HTML
git add -A
git commit -q -m "Orders list with a region filter"
