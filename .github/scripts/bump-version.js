// Write the released version into the README badge. Live version badges can't read private repos.
const fs = require('fs');

const version = process.argv[2];
if (!/^\d+\.\d+\.\d+$/.test(version || '')) throw new Error(`Unexpected version: ${version}`);

const readme = fs.readFileSync('README.md', 'utf8');
const badge = /(img\.shields\.io\/badge\/version-)[^-)]+(-)/;
if (!badge.test(readme)) throw new Error('Version badge not found in README.md');
fs.writeFileSync('README.md', readme.replace(badge, `$1v${version}$2`));
