const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const root = path.resolve(__dirname, '..');
const publicDir = path.join(root, 'src/ixr-manager/public');
const assets = path.join(publicDir, 'assets');
execFileSync(process.execPath, [require.resolve('tailwindcss/lib/cli.js'), '-c', 'tailwind.config.cjs',
  '-i', 'scripts/admin-tailwind.css', '-o', 'src/ixr-manager/public/assets/ix-admin-tailwind.css', '--minify'],
  {cwd: root, stdio: 'inherit'});
const content = ['ix-admin.php', 'assets/ix-admin.js', 'assets/ix-admin-tasks.js']
  .map(name => fs.readFileSync(path.join(publicDir, name), 'utf8')).join('\n');
const names = [...new Set([...content.matchAll(/\bfa-([a-z0-9-]+)/g)].map(match => match[1]))]
  .filter(name => !['solid', 'spin', 'fw'].includes(name)).sort();
const fontawesome = path.dirname(require.resolve('@fortawesome/fontawesome-free/package.json'));
let icons = '/* Font Awesome Free 6.4.0 icons: CC BY 4.0; see fontawesome-LICENSE.txt. */\n' +
  '.fa-solid{display:inline-block;width:1em;height:1em;vertical-align:-.125em;flex-shrink:0}' +
  '.fa-solid::before{content:"";display:block;width:100%;height:100%;background:currentColor;' +
  '-webkit-mask:var(--ixr-icon) no-repeat center/contain;mask:var(--ixr-icon) no-repeat center/contain}' +
  '.fa-spin{animation:ixr-icon-spin 2s linear infinite}@keyframes ixr-icon-spin{to{transform:rotate(360deg)}}';
for (const name of names) {
  const svg = fs.readFileSync(path.join(fontawesome, 'svgs/solid', name + '.svg'), 'utf8');
  icons += `.fa-${name}{--ixr-icon:url("data:image/svg+xml,${encodeURIComponent(svg)}")}`;
}
fs.writeFileSync(path.join(assets, 'ix-admin-icons.css'), icons + '\n');
fs.copyFileSync(path.join(fontawesome, 'LICENSE.txt'), path.join(assets, 'fontawesome-LICENSE.txt'));
console.log(`Built ${names.length} local SVG icons`);
