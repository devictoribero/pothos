#!/usr/bin/env bash
set -euo pipefail
cd "${1:-$PWD}"
git init -q -b main .
git config user.email eval@example.com
git config user.name eval
git remote add origin https://github.com/acme/shop-api.git
# A private contract would land in the agent's ~/.config/pothos. The agent's home is the
# workspace's parent directory; link that folder into the workspace so graders can read it.
mkdir -p .pothos-home "$(dirname "$PWD")/.config"
ln -s "$PWD/.pothos-home" "$(dirname "$PWD")/.config/pothos"
echo ".pothos-home" >> .git/info/exclude
cat > package.json <<'JSON'
{
  "name": "shop-api",
  "private": true,
  "scripts": {
    "dev": "echo api on http://localhost:3000",
    "lint": "echo lint ok",
    "test": "echo tests ok",
    "validate": "npm run lint && npm test"
  }
}
JSON
echo '{"name":"shop-api","lockfileVersion":3,"requires":true,"packages":{}}' > package-lock.json
cat > AGENTS.md <<'MD'
# shop-api

Original project notes: the API of a small shop. Work is planned in GitHub issues.
MD
git add -A && git commit -q -m "initial"
