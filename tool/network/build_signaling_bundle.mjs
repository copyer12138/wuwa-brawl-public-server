// The base bundle contains signaling only. --with-battle adds the pinned runtime.
// Requires Node.js and tar; run from any working directory.
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFileSync } from 'node:child_process';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const args = process.argv.slice(2);
if (args.length && (args.length !== 1 || args[0] !== '--with-battle')) {
  throw Error('Usage: node tool/network/build_signaling_bundle.mjs [--with-battle]');
}
const withBattle = args.includes('--with-battle');
const files = new Map();
for (const name of [
  'project.godot',
  'requirements.txt',
  'README.md',
  'doc/architecture.md',
  'doc/protocol.md',
  'doc/security.md',
  'doc/deployment.md',
  'doc/authority_runtime.md',
  'doc/load_logging.md',
  'doc/development_progress.md',
  '0-src/core/network/signaling/signaling_server.gd',
  '0-src/core/network/ice_configuration.gd',
  '0-src/core/network/room_name.gd',
  '0-src/server/main.gd',
  '0-src/server/turn_credentials.gd',
  '0-src/server/wss_gateway.py',
  '0-src/server/community_gateway.py',
  '0-src/server/region_directory.py',
  'tool/network/linux/run_signaling.sh',
  'tool/network/linux/load_log.py',
  'tool/network/linux/room_turn_cleanup.py',
  'tool/network/linux/systemd/wuwa-room-turn-cleanup.service.example',
  'tool/network/linux/systemd/wuwa-load-log.service',
  'tool/network/configure_server.py',
  'tool/network/linux/systemd/wuwa-signaling.service',
  'tool/network/linux/systemd/wuwa-wss.service',
  'tool/network/linux/systemd/wuwa-turn.service',
]) {
  // LF makes the same checkout usable on Linux even with core.autocrlf enabled.
  files.set(name, Buffer.from(readFileSync(join(root, name), 'utf8').replaceAll('\r\n', '\n')));
}
const sha256 = data => createHash('sha256').update(data).digest('hex');
if (withBattle) {
  const releaseDir = 'releases/linux-x86_64';
  const checksums = readFileSync(join(root, releaseDir, 'SHA256SUMS'), 'utf8').replaceAll('\r\n', '\n');
  for (const line of checksums.trimEnd().split('\n')) {
    const match = /^([a-f0-9]{64})  (wuwa-authority-battle-[a-z0-9-]+-linux-x86_64\.tar\.gz)$/.exec(line);
    if (!match) throw Error('Invalid authority release checksum entry');
    const name = releaseDir + '/' + match[2];
    const archive = readFileSync(join(root, name));
    if (sha256(archive) !== match[1]) throw Error('Authority archive checksum mismatch: ' + name);
    files.set(name, archive);
  }
  files.set(releaseDir + '/SHA256SUMS', Buffer.from(checksums));
  files.set('releases/.gdignore', Buffer.alloc(0));
}
const manifest = {
  purpose: withBattle ? 'self-hosted WSS and TURN with Linux authority runtime' : 'self-hosted WSS signaling and TURN credential service; configure private endpoints before use',
  godot: '4.7.2-stable',
  files: Object.fromEntries([...files].map(([name, data]) => [name, sha256(data)])),
};
const manifestText = JSON.stringify(manifest, null, 2) + '\n';
const revision = sha256(manifestText).slice(0, 16);
const output = join(root, 'build/signaling-server');
const bundle = join(output, revision);
for (const [name, data] of files) {
  const target = join(bundle, name);
  mkdirSync(dirname(target), { recursive: true });
  writeFileSync(target, data);
}
writeFileSync(join(bundle, 'manifest.json'), manifestText);
const archive = join(output, `${withBattle ? 'wuwa-server' : 'wuwa-signaling'}-${revision}.tar.gz`);
// Explicit allowlist: later Godot imports/logs in the bundle cannot enter the archive.
execFileSync('tar', ['-czf', archive, '-C', bundle, ...files.keys(), 'manifest.json']);
console.log(JSON.stringify({ bundle, archive, sha256: sha256(readFileSync(archive)) }, null, 2));
